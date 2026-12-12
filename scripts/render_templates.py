"""Render every post (and optionally Reel) layout with sample copy, for a visual check.

    python scripts/render_templates.py --photo path/to/product.jpg
    python scripts/render_templates.py --reels --seconds 8 --tone premium --font "Playfair Display"

Writes PNGs/MP4s (and each page's index.html) to renders/templates/ (gitignored). Needs
CHROME_BINARY for posts and HyperFrames + GSAP_JS_PATH for Reels, as in real mode (see
README). No LLM, database or MinIO is involved, so it is the quickest way to see a layout
change.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "services" / "agent_worker"), str(ROOT / "libs" / "common")]

from worker.renderers import fonts, html_media, templates  # noqa: E402
from worker.renderers.palette import VARIANTS, Palette  # noqa: E402

POST = templates.PostCopy(
    headline="Rainy evenings call for masala chai",
    emphasis="masala chai",
    subline="Ginger chai and hot samosas, fresh from the kettle till 10pm.",
    badge="20% off",
    cta="Visit today",
)
REEL = templates.ReelCopy(
    hook="Rainy evening? Chai is ready",
    emphasis="Chai",
    detail="Masala chai and hot samosas, 20% off all week",
    badge="20% off",
    cta="Visit today",
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--photo", type=Path, help="product photo (default: none)")
    parser.add_argument("--out", type=Path, default=ROOT / "renders" / "templates")
    parser.add_argument("--shop", default="Chai Corner")
    parser.add_argument("--primary", default="#7B3F00")
    parser.add_argument("--secondary", default="#F5DEB3")
    parser.add_argument("--font", default="Poppins")
    parser.add_argument("--tone", default="friendly")
    parser.add_argument("--layouts", nargs="*", help="only these layouts")
    parser.add_argument("--schemes", nargs="*", default=list(VARIANTS), choices=VARIANTS)
    parser.add_argument("--reels", action="store_true", help="also render the Reels (slow)")
    parser.add_argument("--seconds", type=int, default=10)
    parser.add_argument("--cta", help="override the sample call to action")
    args = parser.parse_args()
    args.out = args.out.resolve()  # Chrome needs an absolute file:// URL

    post, reel = POST, REEL
    if args.cta:
        post, reel = replace(POST, cta=args.cta), replace(REEL, cta=args.cta)
    pair = fonts.pick_fonts(args.font, args.tone)
    palette = Palette.from_brand(args.primary, args.secondary)
    print(f"fonts: {pair}")
    jobs = [("post", name) for name in templates.POST_LAYOUTS]
    if args.reels:
        jobs += [("reel", name) for name in templates.REEL_LAYOUTS]
    for kind, layout in jobs:
        if args.layouts and layout not in args.layouts:
            continue
        for scheme in args.schemes if kind == "post" else args.schemes[:1]:
            job = args.out / f"{kind}-{layout}-{scheme}"
            shutil.rmtree(job, ignore_errors=True)
            job.mkdir(parents=True)
            photo = None
            if args.photo:
                photo = f"product{args.photo.suffix.lower()}"
                shutil.copyfile(args.photo, job / photo)
            brand = templates.Brand(args.shop, palette, pair, fonts.stage_fonts(job, pair.families),
                                    photo)  # fmt: skip
            if kind == "post":
                page = templates.build_post(layout, scheme, post, brand)
                (job / "index.html").write_text(page, encoding="utf-8")
                out = html_media.render_post(job, args.out / f"{job.name}.png")
            else:
                html_media.stage_gsap(job)
                page = templates.build_reel(layout, scheme, reel, brand, seconds=args.seconds)
                (job / "index.html").write_text(page, encoding="utf-8")
                out = html_media.render_reel(job, args.out / f"{job.name}.mp4")
            print(f"{out}")


if __name__ == "__main__":
    main()
