"""Bundled brand fonts: pick a pairing for the shop, copy the files into the job folder.

The worker image only has Liberation/Noto system fonts, so before this module a shop
that chose "Poppins" (the default!) rendered in an Arial lookalike. The fonts in
`worker/assets/fonts/` (SIL Open Font License, vendored by scripts/vendor_fonts.py) are
copied next to `index.html` and loaded with `@font-face` by relative path, so renders
still never touch the network, on a Windows dev machine just as in a pod.

A pairing has three roles:
* display: the headline. The shop's own font when we bundle it, otherwise by tone.
* body: sublines, CTA, shop name. Chosen by tone, so it always reads well small.
* accent: an optional handwritten face for small flourishes (friendly/playful tones).
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from common.brand_presets import FONT_PAIRINGS

FONTS_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
# Generic families only. HyperFrames' lint rejects any *named* family without an
# @font-face it can see (font_family_without_font_face), and "Noto Serif" after a serif
# headline font failed every Elegant/Traditional Reel. Generic names still let Chrome
# fall back to an installed font (Noto via fontconfig) for glyphs the bundle lacks.
FALLBACKS = {
    "sans-serif": "sans-serif",
    "display": "sans-serif",
    "serif": "serif",
    "handwriting": "sans-serif",
}
# Condensed display faces read best in capitals, with tighter leading.
UPPERCASE_DISPLAY = {"Anton", "Bebas Neue"}
# Average glyph width in em, used to estimate a headline's starting size (as set by
# font_css_vars, so capitals for the condensed faces). The page script then shrinks it
# further if it still overflows its box.
AVG_CHAR_WIDTH = {
    "Poppins": 0.62, "Montserrat": 0.64, "Inter": 0.56, "Nunito": 0.55,
    "Space Grotesk": 0.58, "Baloo 2": 0.55, "Anton": 0.5, "Bebas Neue": 0.42,
    "Playfair Display": 0.56, "DM Serif Display": 0.53, "Caveat": 0.42,
}  # fmt: skip


@dataclass(frozen=True)
class FontPair:
    display: str
    body: str
    accent: str | None = None

    @property
    def families(self) -> list[str]:
        return [f for f in dict.fromkeys((self.display, self.body, self.accent)) if f]


def _preset(pairing_id: str) -> FontPair:
    p = FONT_PAIRINGS[pairing_id]
    return FontPair(p.display, p.body, p.accent)


# First matching keyword wins; tone is free text from the shop form ("friendly, witty").
# The pairings themselves live in common/brand_presets.py, shared with the Shop form.
TONE_PAIRS: list[tuple[tuple[str, ...], FontPair]] = [
    (("premium", "luxur", "elegan", "class", "sophisticat", "upscale", "fine"),
     _preset("premium")),
    (("playful", "fun", "witty", "quirky", "kid", "cheeky", "humor", "humour"),
     _preset("playful")),
    (("bold", "energ", "loud", "sport", "hype", "fitness", "street"), _preset("bold")),
    (("modern", "minimal", "clean", "tech", "sleek", "professional"), _preset("modern")),
    (("tradition", "heritage", "rustic", "homely", "authentic", "classic", "artisan"),
     _preset("traditional")),
    (("friendly", "warm", "casual", "cheer", "welcom", "cozy", "cosy"), _preset("friendly")),
]  # fmt: skip
DEFAULT_PAIR = _preset("friendly")


@lru_cache
def manifest() -> dict[str, dict]:
    return json.loads((FONTS_DIR / "fonts.json").read_text(encoding="utf-8"))


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def bundled(name: str) -> str | None:
    """'poppins' / 'Playfair-Display' -> the bundled family name, or None."""
    wanted = _key(name)
    return next((family for family in manifest() if _key(family) == wanted), None)


def bundled_families() -> list[str]:
    return list(manifest())


def pick_fonts(brand_font: str, tone: str = "", pairing: str | None = None) -> FontPair:
    """The shop's preset pairing when it picked one on the Shop page; otherwise (custom
    pairing, or a shop from before presets) the brand font leads and tone picks the rest."""
    if pairing in FONT_PAIRINGS:
        return _preset(pairing)
    tone = tone.lower()
    pair = next((p for words, p in TONE_PAIRS if any(w in tone for w in words)), DEFAULT_PAIR)
    own = bundled(brand_font)
    if own and own != pair.display:
        # The shop's own font leads; keep the tone's body unless it is the same face.
        body = pair.body if pair.body != own else ("Inter" if own != "Inter" else "Nunito")
        return FontPair(own, body, pair.accent)
    return pair


def weights(family: str) -> list[int]:
    return [face["weight"] for face in manifest()[family]["faces"]]


def nearest_weight(family: str, wanted: int) -> int:
    """The closest real weight, so the browser never fakes bold (which looks smeared)."""
    return min(weights(family), key=lambda w: (abs(w - wanted), -w))


def stack(family: str) -> str:
    category = manifest()[family]["category"] if family in manifest() else "sans-serif"
    return f'"{family}", {FALLBACKS[category]}'


def stage_fonts(job_dir: Path, families: list[str]) -> str:
    """Copy the families' files to job_dir/fonts/ and return their @font-face CSS."""
    target = job_dir / "fonts"
    target.mkdir(exist_ok=True)
    rules: list[str] = []
    for family in families:
        for face in manifest()[family]["faces"]:
            for item in face["files"]:
                source = FONTS_DIR / item["file"]
                shutil.copyfile(source, target / source.name)
                rules.append(
                    f'@font-face {{ font-family: "{family}"; font-style: normal; '
                    f"font-weight: {face['weight']}; font-display: block; "
                    f'src: url("fonts/{source.name}") format("woff2"); '
                    f"unicode-range: {item['unicode_range']}; }}"
                )
    return "\n".join(rules)


def font_css_vars(pair: FontPair) -> str:
    """CSS custom properties the templates read (`--display`, `--display-weight`, ...)."""
    display_weight = nearest_weight(pair.display, 800)
    upper = pair.display in UPPERCASE_DISPLAY
    serif = manifest()[pair.display]["category"] == "serif"
    accent = pair.accent or pair.display
    return (
        f"--display: {stack(pair.display)}; --display-weight: {display_weight}; "
        f"--display-transform: {'uppercase' if upper else 'none'}; "
        f"--display-tracking: {'0.01em' if upper else ('-0.01em' if serif else '-0.025em')}; "
        f"--display-leading: {0.95 if upper else 1.04}; "
        f"--body: {stack(pair.body)}; --body-weight: {nearest_weight(pair.body, 400)}; "
        f"--body-strong: {nearest_weight(pair.body, 800)}; "
        f"--accent-font: {stack(accent)}; --accent-weight: {nearest_weight(accent, 700)};"
    )
