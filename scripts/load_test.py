"""Phase 3 load test: fire N concurrent campaign generations and watch them drain.

    python scripts/load_test.py                                  # 15 campaigns via http://localhost
    python scripts/load_test.py --base-url http://localhost:8000 --count 15 --formats TWEET
    python scripts/load_test.py --shop-id <uuid>                 # reuse an existing shop

Control mock mode manually in one place (`k8s/configmap.yaml` on K3s, or `.env` locally):
* Set `MOCK_MODE: "true"` (and e.g. `MOCK_LLM_LATENCY_SECONDS: "15"` so the queue builds up
  for KEDA) and apply/restart workers before running a burst so you don't hit the
  rate-limited free OpenRouter model.
* Set `MOCK_MODE: "false"` and `MOCK_LLM_LATENCY_SECONDS: "0"` afterwards for real LLMs.

What it shows (run `watch -n 2 kubectl get hpa,deploy,pods -n sellorita` in another terminal):
1. The 15 `POST /api/v1/campaigns/generate` calls all return 202 at once: the API only
   enqueues, so its latency stays flat under load.
2. The Redis list `campaigns` fills up, KEDA scales `agent-worker` 1 -> 3 (one pod per
   2 queued tasks, capped for the 4 vCPU demo VM), and the queue drains.
3. Every campaign ends PENDING_REVIEW (or FAILED, with its error); Kibana shows the spike.

Standard library only, so it runs anywhere Python 3.10+ is (VM, host, CI) without a venv.
Exit code: 0 = all campaigns reached PENDING_REVIEW, 1 = some failed or timed out.
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
import time
import urllib.error
import urllib.request
import uuid
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

IN_FLIGHT = {"QUEUED", "PROCESSING"}
TRANSIENT_POLL_ERRORS = (urllib.error.URLError, TimeoutError, OSError)


def request(method: str, url: str, body: bytes | None = None, headers: dict | None = None):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def post_json(url: str, payload: dict):
    return request("POST", url, json.dumps(payload).encode(), {"Content-Type": "application/json"})


def solid_png(hex_color: str, size: int = 512) -> bytes:
    """A valid one-colour PNG built by hand, used as the product photo."""
    rgb = bytes.fromhex(hex_color.lstrip("#"))
    raw = b"".join(b"\x00" + rgb * size for _ in range(size))

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + crc

    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))  # fmt: skip


def create_shop(api: str) -> str:
    status, shop = post_json(f"{api}/shops", {
        "name": "Load Test Bakery", "category": "bakery", "city": "Bengaluru",
        "brand_primary_color": "#7A3E1D", "brand_secondary_color": "#F6E7D0",
    })  # fmt: skip
    if status != 201:
        sys.exit(f"Could not create shop: HTTP {status} {shop}")
    shop_id = shop["id"]

    boundary = uuid.uuid4().hex
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="title"\r\n\r\nButter croissant\r\n',
        f'--{boundary}\r\nContent-Disposition: form-data; name="discount"\r\n\r\n20% off today\r\n',
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="product.png"\r\n'
        "Content-Type: image/png\r\n\r\n",
    ]
    body = "".join(parts).encode() + solid_png("#F6E7D0") + f"\r\n--{boundary}--\r\n".encode()
    content_type = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    status, asset = request("POST", f"{api}/shops/{shop_id}/assets", body, content_type)
    if status != 201:
        sys.exit(f"Could not upload product photo: HTTP {status} {asset}")
    print(f"Created shop {shop_id} with one product photo")
    return shop_id


def poll_until_settled(
    api: str,
    ids: list[str],
    final: dict[str, dict],
    poll_seconds: int,
    deadline: float,
) -> None:
    """Poll GET /campaigns/{id} until all `ids` leave IN_FLIGHT or `deadline` passes."""
    while True:
        slow_error: Exception | None = None
        for cid in ids:
            if cid not in final:
                try:
                    status, body = request("GET", f"{api}/campaigns/{cid}")
                except TRANSIENT_POLL_ERRORS as exc:
                    slow_error = exc
                    break
                if status == 200 and body["status"] not in IN_FLIGHT:
                    final[cid] = body
        counts = Counter(body["status"] for body in final.values())
        waiting = len(ids) - len(final)
        if slow_error is not None:
            print(
                f"[{time.strftime('%H:%M:%S')}] VM slow, retrying ({slow_error}) "
                f"| in flight {waiting:2d}",
                flush=True,
            )
        else:
            summary = " ".join(f"{k} {v}" for k, v in sorted(counts.items()))
            print(f"[{time.strftime('%H:%M:%S')}] in flight {waiting:2d} | {summary}", flush=True)
        if waiting == 0 or time.monotonic() > deadline:
            break
        time.sleep(poll_seconds)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--base-url", default="http://localhost", help="Ingress origin")
    parser.add_argument("--count", type=int, default=15)
    parser.add_argument("--formats", default="TWEET,STATIC_POST,REEL",
                        help="Comma-separated, used round-robin")  # fmt: skip
    parser.add_argument("--shop-id", help="Use this shop instead of creating one")
    parser.add_argument("--timeout", type=int, default=1800, help="Seconds to wait for all")
    parser.add_argument("--poll", type=int, default=10, help="Seconds between status polls")
    args = parser.parse_args()
    return run(args)


def run(args: argparse.Namespace) -> int:
    api = args.base_url.rstrip("/") + "/api/v1"
    formats = [f.strip().upper() for f in args.formats.split(",") if f.strip()]
    shop_id = args.shop_id or create_shop(api)

    # 1. Burst: all requests at once.
    def generate(i: int):
        start = time.perf_counter()
        payload = {"shop_id": shop_id, "format": formats[i % len(formats)]}
        try:
            status, body = post_json(f"{api}/campaigns/generate", payload)
        except TRANSIENT_POLL_ERRORS as exc:
            status, body = 0, repr(exc)
        return status, body, (time.perf_counter() - start) * 1000

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.count) as pool:
        results = list(pool.map(generate, range(args.count)))
    latencies = sorted(ms for _, _, ms in results)
    ids = [body["campaign_id"] for status, body, _ in results if status == 202]
    print(f"Sent {args.count} requests in {time.perf_counter() - t0:.1f}s: "
          f"{len(ids)} accepted (202), p50 {latencies[len(latencies) // 2]:.0f} ms, "
          f"max {latencies[-1]:.0f} ms")  # fmt: skip
    for status, body, _ in results:
        if status != 202:
            print(f"  rejected: HTTP {status} {body}")
    if not ids:
        return 1

    # 2. Watch the queue drain.
    deadline = time.monotonic() + args.timeout
    final: dict[str, dict] = {}
    poll_until_settled(api, ids, final, args.poll, deadline)

    elapsed = time.perf_counter() - t0
    for body in final.values():
        if body["status"] == "FAILED":
            print(f"  FAILED {body['id']} ({body['format']}): {body.get('error_message')}")
    ok = sum(1 for body in final.values() if body["status"] == "PENDING_REVIEW")
    print(f"Done in {elapsed:.0f}s: {ok}/{len(ids)} PENDING_REVIEW, "
          f"{len(ids) - len(final)} still in flight")  # fmt: skip
    return 0 if ok == len(ids) else 1


if __name__ == "__main__":
    sys.exit(main())
