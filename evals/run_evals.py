"""LLM eval runner: put the golden set through the real pipeline and gate on quality.

    python evals/run_evals.py                      # all cases, gate at 80% QA pass rate
    python evals/run_evals.py --formats TWEET      # one format only
    python evals/run_evals.py --threshold 0.9 --min-score 0.8

Unit tests answer "does the code work?". Evals answer "is the *output* good enough?",
which changes whenever a prompt, a model or a setting changes, even with no code change.
So every case here is a fixed input (evals/golden_set.json), and every run produces
comparable numbers for the prompt versions it used:

* **QA pass rate**: the share of campaigns that reached PENDING_REVIEW (the pipeline's
  own QA critic accepted them, retries included). This is the Jenkins gate.
* **Rubric score**: extra deterministic checks the critic does not make (product or
  offer mentioned, hashtag hygiene, platform length, media present), 0..1 per case.
* **Cost, tokens, retries and latency** per case and in total, from `llm_usage`.

Each case gets its own temporary shop + product photo in the configured database and
bucket; they are deleted afterwards (unless --keep). MOCK_MODE decides whether this
measures the real LLM (MOCK_MODE=false) or just the pipeline's plumbing (CI smoke run).

Exit code: 0 = gate passed, 1 = below threshold, 2 = could not run (setup error).
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import struct
import sys
import time
import uuid
import zlib
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services" / "agent_worker"))  # import `worker`

from common.db import session_scope  # noqa: E402
from common.logger import configure_logging  # noqa: E402
from common.models import Campaign, ProductOffer, Shop  # noqa: E402
from common.schemas import (  # noqa: E402
    CAPTION_LIMIT,
    TWEET_LIMIT,
    CampaignFormat,
    CampaignStatus,
    ScheduleFrequency,
    tweet_length,
)
from common.settings import get_settings  # noqa: E402
from common.storage import get_storage, product_image_key  # noqa: E402

GOLDEN_SET = Path(__file__).resolve().parent / "golden_set.json"
REPORTS_DIR = Path(__file__).resolve().parent / "reports"
HASHTAG = re.compile(r"^#\w+$")


@dataclass
class CaseResult:
    id: str
    format: str
    status: str
    qa_passed: bool
    retries: int
    duration_s: float
    checks: dict[str, bool] = field(default_factory=dict)
    score: float = 0.0
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    prompt_versions: dict[str, str] = field(default_factory=dict)
    caption: str | None = None
    error: str | None = None


# --- Fixtures -------------------------------------------------------------------------------


def solid_png(hex_color: str, size: int = 512) -> bytes:
    """A valid PNG of one colour, built by hand (no imaging library needed): the
    product photo every case gets, so REEL/STATIC_POST have an image to place."""
    rgb = bytes.fromhex(hex_color.lstrip("#"))
    raw = b"".join(b"\x00" + rgb * size for _ in range(size))  # filter byte + pixels

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))  # fmt: skip

    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)  # 8-bit RGB
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))  # fmt: skip


def create_case_shop(case: dict[str, Any]) -> tuple[str, str]:
    """Shop + one product (with a photo in the bucket) + a QUEUED campaign."""
    spec = case["shop"]
    shop_id, product_id, campaign_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    key = product_image_key(shop_id, product_id, "png")
    get_storage().upload_bytes(key, solid_png(spec["brand_secondary_color"]), "image/png")
    with session_scope() as session:
        session.add(Shop(
            id=shop_id, name=spec["name"], category=spec["category"], city=spec["city"],
            brand_primary_color=spec["brand_primary_color"],
            brand_secondary_color=spec["brand_secondary_color"],
            brand_font=spec.get("brand_font", "Poppins"), tone=spec.get("tone", "friendly"),
            schedule_frequency=ScheduleFrequency.DAILY,
            products=[ProductOffer(id=product_id, title=case["product"]["title"],
                                   discount_text=case["product"].get("discount_text"),
                                   minio_image_key=key)],
        ))  # fmt: skip
        session.flush()
        session.add(Campaign(id=campaign_id, shop_id=shop_id, format=case["format"]))
    return str(shop_id), str(campaign_id)


def delete_shop(shop_id: str) -> None:
    storage = get_storage()
    listing = storage.internal.list_objects_v2(Bucket=storage.bucket, Prefix=f"shops/{shop_id}/")
    for obj in listing.get("Contents", []):
        storage.delete(obj["Key"])
    with session_scope() as session:
        shop = session.get(Shop, uuid.UUID(shop_id))
        if shop is not None:
            session.delete(shop)  # campaigns and products cascade


# --- Scoring ----------------------------------------------------------------------------------


def rubric(case: dict[str, Any], campaign: Campaign) -> dict[str, bool]:
    """Deterministic checks on the output, beyond what the QA critic enforces."""
    caption = (campaign.caption or "").lower()
    product = case["product"]
    source = f"{product['title']} {product.get('discount_text') or ''}".lower()
    words = re.findall(r"[a-z0-9%]{4,}", source)  # "masala", "chai", "20%"... not "off"
    tags = campaign.hashtags or []
    if campaign.format == CampaignFormat.TWEET:
        fits = tweet_length(campaign.caption or "", tags) <= TWEET_LIMIT
    else:
        fits = len(caption) <= CAPTION_LIMIT
    checks = {
        "brand_named": case["shop"]["name"].lower() in caption,
        "product_or_offer_mentioned": any(w in caption for w in words),
        "hashtags_clean": 1 <= len(tags) <= 5 and all(HASHTAG.match(t) for t in tags),
        "fits_platform": bool(caption) and fits,
    }
    if campaign.format != CampaignFormat.TWEET:
        key = campaign.minio_output_key
        checks["media_present"] = bool(key) and get_storage().head(key) is not None
        if checks["media_present"] and not get_settings().mock_mode:
            # Mock media is a flat colour on purpose, so this only means something for
            # real renders (the pipeline's own audit already retried anything broken).
            checks["media_not_blank"] = _not_blank(key)
    return checks


def _not_blank(key: str) -> bool:
    import tempfile

    from worker.renderers import visual_qa

    with tempfile.TemporaryDirectory() as tmp:
        media = Path(tmp) / Path(key).name
        get_storage().download_file(key, media)
        return not visual_qa.blank_problems(media, [1.5, 5.0])


def run_case(case: dict[str, Any], keep: bool) -> CaseResult:
    from worker.tasks import run_campaign_pipeline

    shop_id, campaign_id = create_case_shop(case)
    start = time.perf_counter()
    try:
        run_campaign_pipeline.apply(args=[campaign_id])  # in-process, retries included
        duration = time.perf_counter() - start
        with session_scope() as session:
            campaign = session.get(Campaign, uuid.UUID(campaign_id))
            usage = campaign.agent_metadata.get("llm_usage", [])
            checks = rubric(case, campaign)
            return CaseResult(
                id=case["id"], format=case["format"], status=campaign.status.value,
                qa_passed=campaign.status is CampaignStatus.PENDING_REVIEW,
                retries=campaign.retry_count, duration_s=round(duration, 1),
                checks=checks, score=round(sum(checks.values()) / len(checks), 3),
                cost_usd=round(sum(u.get("cost_usd", 0.0) for u in usage), 6),
                input_tokens=sum(u.get("input_tokens", 0) for u in usage),
                output_tokens=sum(u.get("output_tokens", 0) for u in usage),
                prompt_versions=campaign.agent_metadata.get("prompt_versions", {}),
                caption=campaign.caption, error=campaign.error_message,
            )  # fmt: skip
    finally:
        if not keep:
            delete_shop(shop_id)


# --- Report ---------------------------------------------------------------------------------


def summarize(results: list[CaseResult]) -> dict[str, Any]:
    def block(rs: list[CaseResult]) -> dict[str, Any]:
        durations = sorted(r.duration_s for r in rs)
        return {
            "cases": len(rs),
            "qa_pass_rate": round(sum(r.qa_passed for r in rs) / len(rs), 3),
            "avg_score": round(statistics.mean(r.score for r in rs), 3),
            "avg_retries": round(statistics.mean(r.retries for r in rs), 2),
            "p50_duration_s": durations[len(durations) // 2],
            "max_duration_s": durations[-1],
            "cost_usd": round(sum(r.cost_usd for r in rs), 6),
            "output_tokens": sum(r.output_tokens for r in rs),
        }

    by_format = {f: block([r for r in results if r.format == f])
                 for f in sorted({r.format for r in results})}  # fmt: skip
    versions = sorted({f"{a}={v}" for r in results for a, v in r.prompt_versions.items()})
    return {"overall": block(results), "by_format": by_format, "prompt_versions": versions}


def print_table(results: list[CaseResult], summary: dict[str, Any]) -> None:
    print(f"\n{'case':<28} {'status':<15} {'retry':>5} {'score':>6} {'secs':>6} {'cost $':>9}")
    for r in results:
        print(f"{r.id:<28} {r.status:<15} {r.retries:>5} {r.score:>6.2f} "
              f"{r.duration_s:>6.1f} {r.cost_usd:>9.5f}")  # fmt: skip
        failed = [name for name, ok in r.checks.items() if not ok]
        if failed:
            print(f"{'':<28} failed checks: {', '.join(failed)}")
        if r.error:
            print(f"{'':<28} error: {r.error[:150]}")
    o = summary["overall"]
    print(f"\nQA pass rate {o['qa_pass_rate']:.0%} | rubric {o['avg_score']:.2f} | "
          f"avg retries {o['avg_retries']} | p50 {o['p50_duration_s']}s | "
          f"cost ${o['cost_usd']:.5f}")  # fmt: skip
    print("prompts: " + ", ".join(summary["prompt_versions"]))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--golden-set", type=Path, default=GOLDEN_SET)
    parser.add_argument("--formats", nargs="+", choices=[f.value for f in CampaignFormat])
    parser.add_argument("--cases", nargs="+", help="Run only these case ids")
    parser.add_argument("--threshold", type=float, default=0.8, help="Min QA pass rate")
    parser.add_argument("--min-score", type=float, default=0.0, help="Min avg rubric score")
    parser.add_argument("--report", type=Path, help="JSON report path (default: reports/)")
    parser.add_argument("--keep", action="store_true", help="Keep the eval shops afterwards")
    parser.add_argument("--verbose", action="store_true", help="Show pipeline logs")
    args = parser.parse_args(argv)

    # Importing the worker configures its own logging; import it first, then override.
    import worker.tasks  # noqa: F401

    configure_logging(service_name="evals", level="INFO" if args.verbose else "WARNING")
    settings = get_settings()
    try:
        settings.require(db=True, storage=True, llm=True)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    cases = json.loads(args.golden_set.read_text(encoding="utf-8"))["cases"]
    if args.formats:
        cases = [c for c in cases if c["format"] in args.formats]
    if args.cases:
        cases = [c for c in cases if c["id"] in args.cases]
    if not cases:
        print("No cases selected", file=sys.stderr)
        return 2

    mode = "mock" if settings.mock_mode else f"llm ({settings.llm_model_smart})"
    print(f"Running {len(cases)} eval case(s), mode: {mode}")
    results: list[CaseResult] = []
    try:
        for case in cases:
            print(f"  {case['id']} ...", flush=True)
            results.append(run_case(case, args.keep))
    except Exception as exc:  # DB/MinIO down, bad golden set: not a quality verdict
        print(f"Eval run could not complete: {exc!r}", file=sys.stderr)
        return 2

    summary = summarize(results)
    print_table(results, summary)
    overall = summary["overall"]
    passed = overall["qa_pass_rate"] >= args.threshold and overall["avg_score"] >= args.min_score

    report = {
        "run_at": datetime.now(UTC).isoformat(),
        "mode": "mock" if settings.mock_mode else "llm",
        "models": {"fast": settings.llm_model_fast, "smart": settings.llm_model_smart},
        "llm_reasoning": settings.llm_reasoning,
        "gate": {"threshold": args.threshold, "min_score": args.min_score, "passed": passed},
        "summary": summary,
        "cases": [asdict(r) for r in results],
    }
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = args.report or REPORTS_DIR / f"eval-{stamp}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"report: {path}")
    print(f"GATE {'PASSED' if passed else 'FAILED'} (threshold {args.threshold:.0%})")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
