"""Brand palette: turn the shop's two colours into a full, contrast-safe set of tokens.

A shop gives us a primary and a secondary colour and nothing else. Asking the model to
pick text colours from those produced unreadable combinations (cream on yellow, navy on
black). Here the code derives everything a layout needs and *checks* contrast with the
WCAG 2 formula, so no template or variant can put text on a background it fails on:

* body text >= 4.5:1 against its background (WCAG AA for normal text);
* accents (badges, the emphasised word, buttons) >= 3:1 (WCAG AA for large text and UI).

Each layout is drawn in one of three schemes, all built from the same brand colours:
"brand" (primary background), "light" (a pale tint of primary) and "dark" (a deep shade).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Variant = Literal["brand", "light", "dark"]
VARIANTS: tuple[Variant, ...] = ("brand", "light", "dark")
WHITE, BLACK = "#FFFFFF", "#000000"
TEXT_MIN, ACCENT_MIN = 4.5, 3.0


def to_rgb(color: str) -> tuple[int, int, int]:
    value = color.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    if len(value) != 6:
        raise ValueError(f"not a hex colour: {color!r}")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def to_hex(rgb: tuple[float, float, float]) -> str:
    return "#" + "".join(f"{max(0, min(255, round(c))):02X}" for c in rgb)


def mix(a: str, b: str, amount: float) -> str:
    """`amount` of b mixed into a (0 = a, 1 = b)."""
    ra, rb = to_rgb(a), to_rgb(b)
    return to_hex(tuple(x + (y - x) * amount for x, y in zip(ra, rb, strict=True)))


def luminance(color: str) -> float:
    def channel(c: int) -> float:
        s = c / 255
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(c) for c in to_rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def readable(background: str, candidates: list[str], minimum: float = TEXT_MIN) -> str:
    """The first candidate that meets `minimum` on `background`, else the best of them."""
    for color in candidates:
        if contrast(color, background) >= minimum:
            return color
    return max(candidates, key=lambda c: contrast(c, background))


def push_apart(color: str, background: str, minimum: float = ACCENT_MIN) -> str:
    """Lighten or darken `color` (keeping its hue) until it stands out from background."""
    if contrast(color, background) >= minimum:
        return color
    target = BLACK if luminance(background) > 0.18 else WHITE
    for step in range(1, 11):
        candidate = mix(color, target, step / 10)
        if contrast(candidate, background) >= minimum:
            return candidate
    return target


@dataclass(frozen=True)
class Scheme:
    bg: str
    fg: str  # body text on bg
    accent: str  # badges, emphasis, buttons; >= 3:1 on bg
    on_accent: str  # text on the accent colour
    muted: str  # secondary text on bg, still >= 4.5:1
    soft: str  # decorative shapes: a quiet blend of bg and accent
    bg_2: str  # second gradient stop

    def css_vars(self) -> str:
        return (
            f"--bg: {self.bg}; --fg: {self.fg}; --accent: {self.accent}; "
            f"--on-accent: {self.on_accent}; --muted: {self.muted}; --soft: {self.soft}; "
            f"--bg-2: {self.bg_2};"
        )


@dataclass(frozen=True)
class Palette:
    primary: str
    secondary: str
    ink: str  # near-black tinted with the brand colour
    surface: str  # near-white tinted with the brand colour

    @classmethod
    def from_brand(cls, primary: str, secondary: str) -> Palette:
        primary, secondary = to_hex(to_rgb(primary)), to_hex(to_rgb(secondary))
        return cls(primary, secondary, ink=mix(primary, BLACK, 0.82),
                   surface=mix(primary, WHITE, 0.93))  # fmt: skip

    def _scheme(self, bg: str, accents: list[str]) -> Scheme:
        fg = readable(bg, [self.ink, self.surface, BLACK, WHITE])
        accent = next((a for a in accents if contrast(a, bg) >= ACCENT_MIN), None)
        accent = accent or push_apart(accents[0], bg)
        on_accent = readable(accent, [self.ink, self.surface, BLACK, WHITE])
        muted = mix(fg, bg, 0.22)
        if contrast(muted, bg) < TEXT_MIN:
            muted = fg
        shift = WHITE if luminance(bg) < 0.18 else BLACK
        return Scheme(bg=bg, fg=fg, accent=accent, on_accent=on_accent, muted=muted,
                      soft=mix(bg, accent, 0.16), bg_2=mix(bg, shift, 0.1))  # fmt: skip

    def scheme(self, variant: Variant) -> Scheme:
        p, s = self.primary, self.secondary
        if variant == "light":
            return self._scheme(self.surface, [p, s, mix(p, BLACK, 0.35), self.ink])
        if variant == "dark":
            return self._scheme(self.ink, [s, mix(p, WHITE, 0.45), p, self.surface])
        return self._scheme(p, [s, mix(s, WHITE, 0.5), mix(s, BLACK, 0.5)])

    def css_vars(self, variant: Variant) -> str:
        brand = (
            f"--brand-primary: {self.primary}; --brand-secondary: {self.secondary}; "
            f"--ink: {self.ink}; --surface: {self.surface}; "
        )
        return brand + self.scheme(variant).css_vars()
