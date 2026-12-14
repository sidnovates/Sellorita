"""Designed layouts for posts and Reels. The LLM fills in slots; the code owns the design.

Asking a small free model to write a whole post or animation as raw CSS/GSAP gave
plain, often broken layouts (overflowing text, unreadable colours, lint failures). Here
every layout is hand-made and the model only chooses a layout and a colour scheme
and writes short text (headline, emphasised word, subline, badge, CTA). Everything
visual comes from code:

* colours from `palette.Palette` (contrast-checked for every scheme),
* fonts from `fonts.pick_fonts` (bundled files, never a silent Arial fallback),
* headline size estimated from the text length here, then shrunk by a small page script
  until it fits its box (`data-fit`), so long text can never spill off the canvas.

Model text is always HTML-escaped and only ever placed in text nodes; template ids and
schemes are fixed lists, so nothing the model writes reaches CSS or JS.
"""

from __future__ import annotations

import html
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from string import Template
from urllib.parse import quote

from worker.renderers import fonts as font_lib
from worker.renderers import sandbox
from worker.renderers.fonts import FontPair
from worker.renderers.palette import Palette, Variant

POST_W = POST_H = 1080
REEL_W, REEL_H = 1080, 1920
COMPOSITION_ID = "reel"
MIN_REEL_SECONDS = 5


@dataclass(frozen=True)
class Brand:
    name: str
    palette: Palette
    fonts: FontPair
    font_css: str  # @font-face rules for the staged font files
    photo: str | None  # file name next to index.html
    cutout: str | None = None  # transparent PNG of just the product (photo.py)
    focus: tuple[float, float] = (50.0, 50.0)  # product centre in the photo, %
    logo: str | None = None  # logo.png next to index.html
    logo_on_dark: bool = False  # a light logo: put it on a dark chip


@dataclass(frozen=True)
class PostCopy:
    headline: str
    emphasis: str = ""
    subline: str = ""
    badge: str = ""
    cta: str = ""


@dataclass(frozen=True)
class ReelCopy:
    hook: str
    detail: str
    cta: str
    emphasis: str = ""
    badge: str = ""


# --- Text helpers ------------------------------------------------------------------------


def esc(text: str) -> str:
    return html.escape(text, quote=True)


def rich(text: str, emphasis: str, cls: str = "em", *, words: bool = False) -> str:
    """Escape `text`, wrapping the first occurrence of `emphasis` in <span class=cls>.
    With words=True every word becomes its own inline-block span (for word-by-word
    animation), and the words inside the emphasis get `cls` too."""
    text = " ".join(text.split())
    lo = text.lower().find(emphasis.strip().lower()) if emphasis.strip() else -1
    hi = lo + len(emphasis.strip()) if lo >= 0 else -1
    if not words:
        if lo < 0:
            return esc(text)
        return f'{esc(text[:lo])}<span class="{cls}">{esc(text[lo:hi])}</span>{esc(text[hi:])}'
    out = []
    for match in re.finditer(r"\S+", text):
        inside = lo >= 0 and match.start() < hi and match.end() > lo
        out.append(f'<span class="w{" " + cls if inside else ""}">{esc(match.group())}</span>')
    return " ".join(out)


def monogram(name: str) -> str:
    letter = next((c for c in name if c.isalnum()), "★")
    return esc(letter.upper())


def fit_size(text: str, width: int, height: int, family: str, *, lo: int, hi: int,
             leading: float = 1.05) -> int:  # fmt: skip
    """Starting font size for `text` in a width x height box (the page script refines it)."""
    char = font_lib.AVG_CHAR_WIDTH.get(family, 0.58)
    n = max(len(text), 1)
    by_area = math.sqrt(width * height * 0.78 / (n * char * leading))
    longest = max((len(w) for w in text.split()), default=1)
    by_word = width / (max(longest, 1) * char * 1.04)
    return int(max(lo, min(hi, by_area, by_word)))


def badge_size(text: str, diameter: int) -> int:
    words = text.split() or [""]
    longest = max(len(w) for w in words) or 1
    return int(max(22, min(diameter * 0.3, diameter * 0.62 / (longest * 0.58),
                           diameter * 0.55 / len(words))))  # fmt: skip


# --- Shared page pieces ------------------------------------------------------------------

_GRAIN_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' width='220' height='220'>"
    "<filter id='n'><feTurbulence type='fractalNoise' baseFrequency='.9' numOctaves='3' "
    "stitchTiles='stitch'/><feColorMatrix values='0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 .6 0'/>"
    "</filter><rect width='100%' height='100%' filter='url(#n)'/></svg>"
)
GRAIN_CSS = (
    "#stage::after { content: ''; position: absolute; inset: 0; pointer-events: none; "
    "z-index: 50; opacity: .13; mix-blend-mode: soft-light; "
    f'background-image: url("data:image/svg+xml,{quote(_GRAIN_SVG)}"); }}'
)

BASE_CSS = """
* { margin: 0; padding: 0; box-sizing: border-box; }
html, body { overflow: hidden; background: var(--bg); }
#stage { position: relative; overflow: hidden; background: var(--bg); color: var(--fg);
  font-family: var(--body); font-weight: var(--body-weight);
  -webkit-font-smoothing: antialiased; text-rendering: geometricPrecision; }
.abs { position: absolute; }
.display { font-family: var(--display); font-weight: var(--display-weight);
  line-height: var(--display-leading); letter-spacing: var(--display-tracking);
  text-transform: var(--display-transform); text-wrap: balance; overflow-wrap: normal; }
.em { color: var(--accent); }
.tag { color: var(--on-accent); padding: 0 .14em; border-radius: .1em;
  background: linear-gradient(transparent 10%, var(--accent) 10% 94%, transparent 94%);
  -webkit-box-decoration-break: clone; box-decoration-break: clone; }
.sub { color: var(--muted); line-height: 1.28; text-wrap: pretty; }
/* Fitted text is sized by FIT_JS against data-h, never clipped (clipping cut descenders). */
[data-fit] { max-height: none !important; overflow: visible !important; }
.shop { font-weight: var(--body-strong); text-transform: uppercase; letter-spacing: .16em;
  font-size: 26px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.cta { display: inline-flex; align-items: center; justify-content: center;
  background: var(--accent); color: var(--on-accent); font-weight: var(--body-strong);
  font-size: 34px; line-height: 1; padding: .7em 1.3em; border-radius: 999px;
  white-space: nowrap; max-width: 100%; box-shadow: 0 12px 30px rgba(0,0,0,.2); }
.badge { position: absolute; display: flex; align-items: center; justify-content: center;
  text-align: center; border-radius: 50%; background: var(--accent); color: var(--on-accent);
  box-shadow: 0 16px 40px rgba(0,0,0,.28); z-index: 5; }
.badge::before { content: ''; position: absolute; inset: 12px; border-radius: 50%;
  border: 3px dashed currentColor; opacity: .45; }
.badge span { display: block; max-width: 72%;
  font-family: var(--display); font-weight: var(--display-weight); text-transform: uppercase;
  line-height: .95; letter-spacing: 0; overflow-wrap: normal; }
.photo { position: absolute; display: block; object-fit: cover; }
.mono { position: absolute; font-family: var(--display); font-weight: var(--display-weight);
  line-height: 1; text-align: center; }
.script { font-family: var(--accent-font); font-weight: var(--accent-weight); }
.mark { display: inline-flex; align-items: center; gap: 18px; max-width: 100%; min-width: 0; }
.mark .shop { min-width: 0; }
.logo-chip { flex: none; display: inline-flex; align-items: center; justify-content: center;
  height: 64px; padding: 8px 14px; border-radius: 16px; background: #FFFFFF;
  box-shadow: 0 6px 18px rgba(0,0,0,.16); }
.logo-chip.on-dark { background: #161616; }
.logo-chip img { display: block; height: 100%; width: auto; max-width: 220px; object-fit: contain; }
.logo-end { height: 190px; padding: 20px 30px; border-radius: 32px; }
.logo-end img { max-width: 560px; }
.cutout { position: absolute; display: block; object-fit: contain;
  filter: drop-shadow(0 28px 34px rgba(0,0,0,.34)); }
.floor { position: absolute; border-radius: 50%;
  background: radial-gradient(closest-side, rgba(0,0,0,.32), transparent); }
.vignette { position: absolute; inset: 0; pointer-events: none;
  background: radial-gradient(ellipse at 50% 42%, transparent 52%, rgba(0,0,0,.30) 100%); }
"""

# Shrinks every [data-fit] element until it fits: no taller than its data-h (px) and no
# word wider than the box. Heights come from layout (offsetHeight), not scrollHeight: with
# tight display leading the glyphs always overflow the line box a little, which made
# scrollHeight shrink every headline to its minimum. It runs once with whatever font is
# available and again when the bundled fonts have loaded (Chrome's screenshot and
# HyperFrames both wait for document.fonts.ready before capturing).
FIT_JS = """
(function () {
  function over(el, maxH) {
    if (el.offsetHeight > maxH + 1) return true;
    var line = el.querySelector('.line');  // single-line pills: the text must clear the padding
    if (line) {
      var cs = getComputedStyle(el);
      var room = el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
      return line.offsetWidth > room + 1;
    }
    return el.scrollWidth > el.clientWidth + 1;
  }
  function fit() {
    document.querySelectorAll('[data-fit]').forEach(function (el) {
      var min = parseFloat(el.getAttribute('data-fit')) || 24;
      var maxH = parseFloat(el.getAttribute('data-h')) || Infinity;
      if (!el.dataset.base) el.dataset.base = parseFloat(getComputedStyle(el).fontSize);
      var size = parseFloat(el.dataset.base);
      el.style.fontSize = size + 'px';
      for (var i = 0; i < 80 && size > min && over(el, maxH); i++) {
        size = Math.max(min, size * 0.95);
        el.style.fontSize = size + 'px';
      }
    });
  }
  fit();
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(fit);
})();
"""


def _page(*, width: int, height: int, brand: Brand, variant: Variant, css: str, body: str,
          stage_attrs: str = "", scripts: str = "") -> str:  # fmt: skip
    root = brand.palette.css_vars(variant) + " " + font_lib.font_css_vars(brand.fonts)
    return f"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
{sandbox.csp_meta(allow_scripts=True)}
<style>
{brand.font_css}
:root {{ {root} }}
html, body, #stage {{ width: {width}px; height: {height}px; }}
{BASE_CSS}
{css}
</style>
</head>
<body>
<div id="stage"{stage_attrs}>
{body}
</div>
<script>{FIT_JS}</script>
{scripts}
</body>
</html>
"""


def _img(brand: Brand, element_id: str = "") -> str:
    """The product photo, cropped around the product (object-position = its centre)."""
    x, y = brand.focus
    ident = f' id="{element_id}"' if element_id else ""
    return (f'<img{ident} class="photo" src="{esc(brand.photo or "")}" alt="" '
            f'style="object-position:{x:g}% {y:g}%">')  # fmt: skip


def _photo_or(brand: Brand, element_id: str, fallback: str) -> str:
    return _img(brand, element_id) if brand.photo else fallback


def _cutout(brand: Brand, element_id: str) -> str:
    return f'<img id="{element_id}" class="cutout" src="{esc(brand.cutout or "")}" alt="">'


def _mark(brand: Brand) -> str:
    """Shop name, led by its logo on a chip when the shop uploaded one."""
    name = f'<span class="shop">{esc(brand.name)}</span>'
    if not brand.logo:
        return name
    return f'<span class="mark">{_logo_chip(brand)}{name}</span>'


def _logo_chip(brand: Brand, cls: str = "") -> str:
    tone = " on-dark" if brand.logo_on_dark else ""
    return (f'<span class="logo-chip{tone} {cls}"><img src="{esc(brand.logo or "")}" '
            f'alt=""></span>')  # fmt: skip


def _end_logo(brand: Brand) -> str:
    return _logo_chip(brand, "logo-end") if brand.logo else ""


def _badge(text: str, element_id: str, diameter: int, extra_class: str = "") -> str:
    if not text.strip():
        return ""
    size = badge_size(text, diameter)
    return (f'<div id="{element_id}" class="badge {extra_class}">'
            f'<span data-fit="20" data-h="{int(diameter * 0.6)}" style="font-size:{size}px">'
            f"{esc(text)}</span></div>")  # fmt: skip


def _headline(copy_text: str, emphasis: str, brand: Brand, box: tuple[int, int], *,
              lo: int, hi: int, cls: str = "em", element_id: str = "headline",
              words: bool = False) -> str:  # fmt: skip
    size = fit_size(copy_text, *box, brand.fonts.display, lo=lo, hi=hi)
    text = rich(copy_text, emphasis, cls, words=words)
    return (f'<h1 id="{element_id}" class="display" data-fit="{lo}" data-h="{box[1]}" '
            f'style="font-size:{size}px">{text}</h1>')  # fmt: skip


def _sub(text: str, max_h: int, element_id: str = "sub") -> str:
    if not text.strip():
        return ""
    return f'<p id="{element_id}" class="sub" data-fit="22" data-h="{max_h}">{esc(text)}</p>'


def _cta(text: str, element_id: str = "cta") -> str:
    # data-fit shrinks a long CTA ("Swing by Scoop Street today!") instead of letting the
    # pill run past its card: it is nowrap and capped at its container's width.
    if not text.strip():
        return ""
    line = f'<span class="line">{esc(text)}</span>'
    return f'<div id="{element_id}" class="cta" data-fit="20">{line}</div>'


# --- Post layouts (1080x1080) ---------------------------------------------------------------


def post_photo_hero(c: PostCopy, b: Brand) -> tuple[str, str]:
    css = """
#photo { left: 0; top: 0; width: 1080px; height: 1080px; }
#art { position: absolute; inset: 0; background:
  radial-gradient(circle at 80% 22%, var(--soft) 0 230px, transparent 231px),
  radial-gradient(circle at 8% 108%, var(--bg-2) 0 430px, transparent 431px), var(--bg); }
#art .mono { right: 30px; top: -60px; font-size: 640px; color: var(--soft); }
#scrim { position: absolute; inset: 0; background: linear-gradient(to top, var(--bg) 0%,
  color-mix(in srgb, var(--bg) 95%, transparent) 38%, color-mix(in srgb, var(--bg) 65%,
  transparent) 58%, transparent 80%); }
#top { position: absolute; left: 60px; top: 60px; max-width: 640px; display: flex;
  align-items: center; gap: 14px; background: var(--bg); color: var(--fg);
  padding: 16px 28px; border-radius: 999px; }
#top::before { content: ''; flex: none; width: 14px; height: 14px; border-radius: 50%;
  background: var(--accent); }
#badge { right: 60px; top: 60px; width: 250px; height: 250px; transform: rotate(-10deg); }
#copy { position: absolute; left: 60px; right: 60px; bottom: 60px; display: flex;
  flex-direction: column; align-items: flex-start; gap: 22px; }
#headline { width: 960px; max-height: 390px; }
#sub { font-size: 34px; max-width: 880px; max-height: 92px; }
#cta { margin-top: 8px; }
#copy .display { text-shadow: 0 2px 28px color-mix(in srgb, var(--bg) 70%, transparent); }
"""
    art = f'<div id="art"><div class="mono">{monogram(b.name)}</div></div>'
    body = f"""
{_photo_or(b, "photo", art)}
{'<div class="vignette"></div>' if b.photo else ""}
<div id="scrim"></div>
<div id="top">{_mark(b)}</div>
{_badge(c.badge, "badge", 250)}
<div id="copy">
  {_headline(c.headline, c.emphasis, b, (960, 390), lo=56, hi=150)}
  {_sub(c.subline, 92)}
  {_cta(c.cta)}
</div>"""
    return css, body


def post_split(c: PostCopy, b: Brand) -> tuple[str, str]:
    css = """
#photo, #art { left: 520px; top: 0; width: 560px; height: 1080px;
  clip-path: polygon(90px 0, 100% 0, 100% 100%, 0 100%); }
#art { position: absolute; background:
  radial-gradient(color-mix(in srgb, var(--on-accent) 28%, transparent) 3px, transparent 4px)
  0 0 / 34px 34px, var(--accent); }
#art .mono { left: 90px; right: 0; top: 300px; font-size: 460px;
  color: color-mix(in srgb, var(--on-accent) 35%, transparent); }
#shopline { left: 60px; top: 64px; width: 440px; display: flex; align-items: center; gap: 16px; }
#shopline::before { content: ''; flex: none; width: 40px; height: 4px; background: var(--accent); }
#copy { position: absolute; left: 60px; top: 150px; width: 460px; height: 700px;
  display: flex; flex-direction: column; justify-content: center; gap: 28px; }
#headline { max-height: 470px; }
#sub { font-size: 31px; max-height: 160px; }
#cta { position: absolute; left: 60px; bottom: 64px; max-width: 470px; }
#badge { left: 800px; top: 70px; width: 220px; height: 220px; transform: rotate(8deg); }
"""
    art = f'<div id="art"><div class="mono">{monogram(b.name)}</div></div>'
    body = f"""
{_photo_or(b, "photo", art)}
<div id="shopline" class="abs">{_mark(b)}</div>
<div id="copy">
  {_headline(c.headline, c.emphasis, b, (460, 470), lo=46, hi=120)}
  {_sub(c.subline, 160)}
</div>
{_cta(c.cta)}
{_badge(c.badge, "badge", 220)}"""
    return css, body


def _star(points: int = 18, inner: float = 0.8) -> str:
    coords = []
    for i in range(points * 2):
        r = 50 if i % 2 == 0 else 50 * inner
        angle = math.pi * i / points - math.pi / 2
        coords.append(f"{50 + r * math.cos(angle):.2f}% {50 + r * math.sin(angle):.2f}%")
    return f"polygon({', '.join(coords)})"


def post_offer_burst(c: PostCopy, b: Brand) -> tuple[str, str]:
    burst_text = c.badge or c.emphasis
    css = f"""
#rings {{ position: absolute; right: -300px; top: 80px; width: 1080px; height: 1080px;
  border-radius: 50%; background: repeating-radial-gradient(circle, var(--soft) 0 3px,
  transparent 4px 52px); }}
#photo, #disc {{ right: 60px; top: 300px; width: 560px; height: 560px; border-radius: 50%;
  border: 14px solid var(--accent); box-shadow: 0 30px 70px rgba(0,0,0,.28); }}
#disc {{ position: absolute; background: var(--bg-2); }}
#product {{ right: 40px; top: 210px; width: 600px; height: 620px; z-index: 3;
  object-position: 50% 100%; }}
#disc .mono {{ inset: 0; top: 70px; font-size: 360px; color: var(--soft); }}
#burst-wrap {{ position: absolute; left: 50px; top: 330px; width: 430px; height: 430px;
  filter: drop-shadow(0 18px 28px rgba(0,0,0,.3)); z-index: 4; }}
#burst {{ width: 100%; height: 100%; clip-path: {_star()}; background: var(--accent);
  color: var(--on-accent); display: flex; align-items: center; justify-content: center;
  transform: rotate(-10deg); }}
#burst span {{ display: block; max-width: 250px; max-height: 210px; overflow: hidden;
  text-align: center; font-family: var(--display); font-weight: var(--display-weight);
  text-transform: uppercase; line-height: .95; overflow-wrap: normal; }}
#headline {{ position: absolute; left: 60px; top: 60px; width: 960px; max-height: 230px; }}
#sub {{ position: absolute; left: 60px; bottom: 156px; width: 560px; font-size: 30px;
  max-height: 120px; }}
#cta {{ position: absolute; left: 60px; bottom: 60px; max-width: 500px; }}
#shopname {{ position: absolute; right: 60px; bottom: 70px; max-width: 440px;
  display: flex; justify-content: flex-end; color: var(--muted); }}
"""
    mono = "" if b.cutout else f'<div class="mono">{monogram(b.name)}</div>'
    disc = f'<div id="disc">{mono}</div>'
    size = badge_size(burst_text, 330)
    burst = (f'<div id="burst-wrap"><div id="burst"><span data-fit="22" data-h="210" '
             f'style="font-size:{size}px">{esc(burst_text)}</span></div></div>')  # fmt: skip
    body = f"""
<div id="rings"></div>
{disc if b.cutout else _photo_or(b, "photo", disc)}
{_cutout(b, "product") if b.cutout else ""}
{burst}
{_headline(c.headline, c.emphasis if c.badge else "", b, (960, 230), lo=48, hi=110)}
{_sub(c.subline, 120)}
{_cta(c.cta)}
<div id="shopname">{_mark(b)}</div>"""
    return css, body


def post_poster(c: PostCopy, b: Brand) -> tuple[str, str]:
    narrow = bool(b.photo or b.cutout)
    sub_w = 580 if narrow else (740 if c.badge.strip() else 960)
    css = f"""
#dots {{ position: absolute; right: 60px; top: 56px; width: 280px; height: 200px;
  background: radial-gradient(color-mix(in srgb, var(--accent) 55%, transparent) 3px,
  transparent 4px) 0 0 / 28px 28px; }}
#blob {{ position: absolute; left: -220px; bottom: -300px; width: 780px; height: 780px;
  border-radius: 50%; background: var(--bg-2); }}
#shopline {{ left: 60px; top: 64px; display: flex; align-items: center; gap: 16px;
  max-width: 600px; }}
#shopline::before {{ content: ''; flex: none; width: 48px; height: 4px;
  background: var(--accent); }}
#headline {{ position: absolute; left: 60px; top: 150px; width: 960px; }}
#photo {{ right: 60px; bottom: 60px; width: 310px; height: 310px; border-radius: 50%;
  border: 10px solid var(--accent); transform: rotate(-6deg);
  box-shadow: 0 20px 50px rgba(0,0,0,.25); }}
#product {{ right: 40px; bottom: 50px; width: 380px; height: 400px;
  object-position: 50% 100%; }}
#sub {{ position: absolute; left: 60px; bottom: 170px; width: {sub_w}px;
  font-size: 32px; max-height: 124px; }}
#cta {{ position: absolute; left: 60px; bottom: 60px; max-width: 580px; }}
#badge {{ right: {220 if narrow else 60}px; bottom: {220 if narrow else 60}px;
  width: 180px; height: 180px; transform: rotate(10deg); }}
"""
    body = f"""
<div id="blob"></div>
<div id="dots"></div>
<div id="shopline" class="abs">{_mark(b)}</div>
{_headline(c.headline, c.emphasis, b, (960, 500), lo=60, hi=190, cls="tag")}
{_cutout(b, "product") if b.cutout else _photo_or(b, "photo", "")}
{_sub(c.subline, 124)}
{_cta(c.cta)}
{_badge(c.badge, "badge", 180)}"""
    return css, body


def post_polaroid(c: PostCopy, b: Brand) -> tuple[str, str]:
    css = """
#stripes { position: absolute; inset: 0; background: repeating-linear-gradient(-45deg,
  transparent 0 26px, color-mix(in srgb, var(--soft) 70%, transparent) 26px 52px); }
#card { position: absolute; left: 295px; top: 48px; width: 490px; height: 572px;
  background: #FFFFFF; padding: 30px 30px 0; transform: rotate(-3deg);
  box-shadow: 0 30px 60px rgba(0,0,0,.3); }
#card .photo, #card .fill { position: static; width: 430px; height: 430px; }
#card .fill { background: var(--accent); display: flex; align-items: center;
  justify-content: center; }
#card .fill .mono { position: static; font-size: 300px; color: var(--on-accent); }
#card .cap { color: #2B2B2B; font-size: 48px; line-height: 112px; text-align: center;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
#tape { position: absolute; left: 465px; top: 26px; width: 160px; height: 48px;
  background: color-mix(in srgb, var(--accent) 72%, transparent); transform: rotate(4deg); }
#badge { left: 720px; top: 400px; width: 210px; height: 210px; transform: rotate(12deg); }
#copy { position: absolute; left: 60px; top: 640px; width: 960px; height: 300px;
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  gap: 18px; text-align: center; }
#headline { width: 960px; }
#sub { width: 900px; font-size: 30px; white-space: nowrap; }
#cta-row { position: absolute; left: 0; right: 0; bottom: 46px; display: flex;
  justify-content: center; }
"""
    if b.photo:
        picture = _img(b)
    else:
        picture = f'<div class="fill"><div class="mono">{monogram(b.name)}</div></div>'
    body = f"""
<div id="stripes"></div>
<div id="card">{picture}<div class="cap script">{esc(b.name)}</div></div>
<div id="tape"></div>
{_badge(c.badge, "badge", 210)}
<div id="copy">
  {_headline(c.headline, c.emphasis, b, (960, 200), lo=44, hi=104)}
  {_sub(c.subline, 44)}
</div>
<div id="cta-row">{_cta(c.cta)}</div>"""
    return css, body


def post_frame(c: PostCopy, b: Brand) -> tuple[str, str]:
    css = """
#frame { position: absolute; inset: 36px; border: 2px solid var(--accent); }
#frame::after { content: ''; position: absolute; inset: 10px;
  border: 1px solid color-mix(in srgb, var(--accent) 50%, transparent); }
#photo, #arch { right: 96px; top: 110px; width: 420px; height: 760px;
  border-radius: 210px 210px 0 0; }
#arch { position: absolute; background: linear-gradient(160deg, var(--bg-2), var(--soft)); }
#arch .mono { left: 0; right: 0; top: 230px; font-size: 300px; color: var(--bg); opacity: .7; }
#shop { position: absolute; left: 96px; top: 100px; width: 440px; }
#shop .shop { letter-spacing: .3em; font-size: 22px; color: var(--muted); }
#headline { position: absolute; left: 96px; top: 176px; width: 450px; max-height: 450px; }
#rule { position: absolute; left: 96px; top: 662px; width: 90px; height: 3px;
  background: var(--accent); }
#sub { position: absolute; left: 96px; top: 694px; width: 400px; font-size: 29px;
  max-height: 150px; }
#cta { position: absolute; left: 96px; bottom: 112px; max-width: 450px; background: none;
  color: var(--fg); box-shadow: none; padding: 0 0 10px; border-radius: 0;
  border-bottom: 3px solid var(--accent); font-size: 28px; letter-spacing: .14em;
  text-transform: uppercase; }
#badge { left: 500px; top: 700px; width: 180px; height: 180px; background: var(--bg);
  color: var(--fg); border: 2px solid var(--accent); }
"""
    arch = f'<div id="arch"><div class="mono">{monogram(b.name)}</div></div>'
    body = f"""
<div id="frame"></div>
{_photo_or(b, "photo", arch)}
<div id="shop">{_mark(b)}</div>
{_headline(c.headline, c.emphasis, b, (450, 450), lo=44, hi=110)}
<div id="rule"></div>
{_sub(c.subline, 150)}
{_cta(c.cta)}
{_badge(c.badge, "badge", 180)}"""
    return css, body


def post_showcase(c: PostCopy, b: Brand) -> tuple[str, str]:
    css = """
#halo { position: absolute; left: 400px; top: 150px; width: 780px; height: 780px;
  border-radius: 50%; background: radial-gradient(circle at 40% 35%, var(--soft),
  var(--bg-2) 70%); }
#ring { position: absolute; left: 450px; top: 200px; width: 680px; height: 680px;
  border-radius: 50%; border: 3px dashed color-mix(in srgb, var(--accent) 60%, transparent); }
#floor { left: 520px; top: 840px; width: 520px; height: 70px; }
#product { left: 500px; top: 170px; width: 560px; height: 700px; object-position: 50% 100%; }
#photo, #art { left: 500px; top: 250px; width: 580px; height: 580px; border-radius: 50%;
  border: 12px solid var(--accent); }
#art { position: absolute; background: var(--accent); }
#art .mono { inset: 0; top: 90px; font-size: 380px; color: var(--on-accent); opacity: .5; }
#shopline { left: 60px; top: 64px; max-width: 600px; }
#copy { position: absolute; left: 60px; top: 150px; width: 470px; height: 700px;
  display: flex; flex-direction: column; justify-content: center; gap: 28px; }
#sub { font-size: 31px; }
#cta { position: absolute; left: 60px; bottom: 64px; max-width: 470px; }
#badge { right: 60px; top: 60px; width: 210px; height: 210px; transform: rotate(10deg); }
"""
    if b.cutout:
        product = f'<div id="floor" class="floor"></div>{_cutout(b, "product")}'
    else:
        art = f'<div id="art"><div class="mono">{monogram(b.name)}</div></div>'
        product = _photo_or(b, "photo", art)
    body = f"""
<div id="halo"></div>
<div id="ring"></div>
{product}
<div id="shopline" class="abs">{_mark(b)}</div>
<div id="copy">
  {_headline(c.headline, c.emphasis, b, (470, 470), lo=46, hi=120)}
  {_sub(c.subline, 160)}
</div>
{_cta(c.cta)}
{_badge(c.badge, "badge", 210)}"""
    return css, body


@dataclass(frozen=True)
class Layout:
    description: str  # shown to the model, so it can choose
    build: Callable


POST_LAYOUTS: dict[str, Layout] = {
    "photo_hero": Layout("Full-bleed product photo, headline over a soft fade at the bottom. "
                         "Best when the product photo is the star.", post_photo_hero),
    "split": Layout("Text panel on the left, photo on the right with a diagonal edge. "
                    "Balanced, works for most posts.", post_split),
    "offer_burst": Layout("Big starburst sticker with the offer next to a round photo. "
                          "Use only when there is a concrete offer for the badge.",
                          post_offer_burst),
    "poster": Layout("Huge typographic headline with the emphasised word highlighted, small "
                     "round photo. Best for a short, punchy headline.", post_poster),
    "polaroid": Layout("Tilted instant-photo card with a handwritten shop name, headline "
                       "below. Warm and personal: cafes, bakeries, gifts.", post_polaroid),
    "frame": Layout("Elegant editorial frame with an arch-shaped photo window. Premium, "
                    "calm, refined brands.", post_frame),
    "showcase": Layout("The product cut out and floating on a glowing stage next to the text, "
                       "like a studio product ad. Best when a cutout is available.",
                       post_showcase),
}  # fmt: skip


NEXT_SCHEME: dict[str, Variant] = {"brand": "light", "light": "dark", "dark": "brand"}


def alternate_layouts(chosen: str, scheme: Variant, copy: PostCopy, brand: Brand,
                      count: int) -> list[tuple[str, Variant]]:  # fmt: skip
    """Other layouts that suit this post, best first: the reviewer's alternatives. The
    first keeps the model's colour scheme, the next ones try another scheme."""
    if brand.cutout:
        order = ["showcase", "offer_burst", "split", "photo_hero", "poster", "polaroid", "frame"]
    elif brand.photo:
        order = ["photo_hero", "split", "polaroid", "frame", "poster", "offer_burst", "showcase"]
    else:
        order = ["poster", "split", "offer_burst", "frame", "showcase", "polaroid", "photo_hero"]
    if not (copy.badge or copy.emphasis).strip():
        order.remove("offer_burst")
    picks = [layout for layout in order if layout != chosen][:count]
    schemes = [scheme] + [NEXT_SCHEME[scheme], NEXT_SCHEME[NEXT_SCHEME[scheme]]]
    return [(layout, schemes[i % len(schemes)]) for i, layout in enumerate(picks)]


def build_post(layout: str, variant: Variant, copy: PostCopy, brand: Brand) -> str:
    if layout == "offer_burst" and not (copy.badge or copy.emphasis).strip():
        layout = "poster"  # nothing to put in the burst
    css, body = POST_LAYOUTS[layout].build(copy, brand)
    return _page(width=POST_W, height=POST_H, brand=brand, variant=variant,
                 css=css + GRAIN_CSS, body=body)  # fmt: skip


# --- Reel layouts (1080x1920, GSAP timeline seeked by HyperFrames) ---------------------------


@dataclass(frozen=True)
class Beats:
    """Three acts: hook [0, t1), product + detail [t1, t2), end card [t2, seconds]."""

    seconds: float
    t1: float
    t2: float

    @classmethod
    def for_length(cls, seconds: float) -> Beats:
        if seconds < MIN_REEL_SECONDS:
            raise ValueError(f"a Reel needs at least {MIN_REEL_SECONDS} seconds")
        end_card = min(3.5, max(2.0, seconds * 0.3))
        t2 = round(seconds - end_card, 2)
        t1 = round(min(max(1.2, t2 * 0.45), t2 - 1.0), 2)
        return cls(float(seconds), t1, t2)

    def audit_times(self) -> list[float]:
        """One moment per act, once its entrance animations have settled."""
        hook = max(self.t1 - 0.6, self.t1 * 0.6)
        return [round(hook, 2), round((self.t1 + self.t2) / 2 + 0.3, 2),
                round((self.t2 + self.seconds) / 2 + 0.2, 2)]  # fmt: skip

    def js(self, script: str) -> str:
        pulses = max(1, int((self.seconds - self.t2 - 1.4) / 0.5))
        pulses -= 1 - pulses % 2  # odd repeat count: a yoyo ends back at full size
        return Template(script).substitute(S=self.seconds, t1=self.t1, t2=self.t2,
                                           pulses=max(1, pulses))  # fmt: skip


def _clip(element_id: str, start: float, end: float, track: int, inner: str,
          cls: str = "") -> str:  # fmt: skip
    timing = f'data-start="{start:g}" data-duration="{end - start:g}" data-track-index="{track}"'
    return f'<div id="{element_id}" class="clip full {cls}" {timing}>{inner}</div>'


REEL_BASE_CSS = """
.clip { position: absolute; }
.clip.full { left: 0; top: 0; width: 1080px; height: 1920px; }
.w { display: inline-block; }
.cta { font-size: 56px; }
.shop { font-size: 32px; }
.mark .logo-chip { height: 86px; padding: 10px 18px; border-radius: 20px; }
"""


def reel_kinetic(c: ReelCopy, b: Brand, t: Beats) -> tuple[str, str, str]:
    css = """
#bg { background: var(--bg); }
.blob { position: absolute; border-radius: 50%; }
#blob1 { left: -260px; top: -200px; width: 900px; height: 900px; background: var(--soft); }
#blob2 { right: -320px; bottom: -260px; width: 1000px; height: 1000px; background: var(--bg-2); }
#kicker { position: absolute; left: 80px; top: 230px; display: flex; align-items: center;
  gap: 18px; max-width: 920px; }
#kicker::before { content: ''; flex: none; width: 20px; height: 20px; border-radius: 50%;
  background: var(--accent); }
#hook-text { position: absolute; left: 80px; top: 520px; width: 920px; max-height: 900px; }
#card { position: absolute; left: 110px; top: 360px; width: 860px; height: 860px;
  border-radius: 56px; overflow: hidden; box-shadow: 0 40px 80px rgba(0,0,0,.3); }
#card .photo { position: static; width: 100%; height: 100%; }
#card .fill { width: 100%; height: 100%; background: var(--accent); display: flex;
  align-items: center; justify-content: center; }
#card .fill .mono { position: static; font-size: 520px; color: var(--on-accent); }
#card.cut { overflow: visible; box-shadow: none;
  background: radial-gradient(circle at 50% 42%, var(--soft), var(--bg-2) 72%); }
#kcut { left: 40px; top: -60px; width: 780px; height: 860px; object-position: 50% 100%; }
#kfloor { left: 160px; top: 760px; width: 540px; height: 80px; }
#detail { position: absolute; left: 80px; top: 1300px; width: 920px; max-height: 420px; }
#badge { right: 70px; top: 270px; width: 270px; height: 270px; transform: rotate(-12deg); }
#wipe { position: absolute; inset: 0; background: var(--accent); color: var(--on-accent);
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  gap: 90px; padding: 0 80px; clip-path: circle(0% at 50% 62%); }
#end-name { width: 920px; max-height: 620px; text-align: center; color: var(--on-accent); }
#end-cta { background: var(--on-accent); color: var(--accent); }
"""
    card_cls = ' class="cut"' if b.cutout else ""
    if b.cutout:
        picture = f'<div id="kfloor" class="floor"></div>{_cutout(b, "kcut")}'
    elif b.photo:
        picture = _img(b)
    else:
        picture = f'<div class="fill"><div class="mono">{monogram(b.name)}</div></div>'
    hook = _headline(c.hook, c.emphasis, b, (920, 900), lo=72, hi=210, cls="tag",
                     element_id="hook-text", words=True)  # fmt: skip
    detail = _headline(c.detail, "", b, (920, 420), lo=52, hi=110, element_id="detail")
    name = _headline(b.name, "", b, (920, 620), lo=80, hi=220, element_id="end-name")
    body = "\n".join([
        _clip("bg", 0, t.seconds, 0, '<div id="blob1" class="blob"></div>'
              '<div id="blob2" class="blob"></div>'),
        _clip("hook", 0, t.t1, 1, f'<div id="kicker">{_mark(b)}</div>{hook}'),
        _clip("product", t.t1, t.t2, 2, f'<div id="card"{card_cls}>{picture}</div>{detail}'
              f"{_badge(c.badge, 'badge', 270)}"),
        _clip("end", t.t2, t.seconds, 3, f'<div id="wipe">{_end_logo(b)}{name}'
              f'{_cta(c.cta, "end-cta")}</div>'),
    ])  # fmt: skip
    js = t.js("""
tl.to("#blob1", { x: 160, y: 220, duration: $S, ease: "sine.inOut" }, 0);
tl.to("#blob2", { x: -180, y: -160, duration: $S, ease: "sine.inOut" }, 0);
tl.from("#kicker", { x: -60, opacity: 0, duration: 0.5, ease: "power3.out" }, 0.1);
tl.from("#hook-text .w", { y: 140, opacity: 0, scale: 0.8, duration: 0.55,
  ease: "back.out(1.7)", stagger: 0.11 }, 0.2);
tl.to("#hook-text, #kicker", { y: -160, opacity: 0, duration: 0.4, ease: "power2.in" }, $t1 - 0.45);
tl.from("#card", { y: 320, scale: 0.9, opacity: 0, duration: 0.8, ease: "power3.out" }, $t1);
tl.from("#card .photo, #card .fill", { scale: 1.25, duration: $t2 - $t1, ease: "none" }, $t1);
tl.fromTo("#kcut", { y: 40, scale: 0.92 }, { y: -30, scale: 1, duration: $t2 - $t1,
  ease: "sine.inOut" }, $t1);
tl.from("#detail", { y: 90, opacity: 0, duration: 0.6, ease: "power3.out" }, $t1 + 0.35);
tl.from("#badge", { scale: 0, rotation: -140, duration: 0.7, ease: "back.out(2)" }, $t1 + 0.6);
tl.to("#card, #detail, #badge", { opacity: 0, y: -80, duration: 0.35, ease: "power2.in" },
  $t2 - 0.35);
tl.to("#wipe", { clipPath: "circle(150% at 50% 62%)", duration: 0.8, ease: "power3.inOut" }, $t2);
tl.from("#end-name, .logo-end", { y: 80, opacity: 0, duration: 0.6, ease: "power3.out" },
  $t2 + 0.35);
tl.from("#end-cta", { scale: 0.6, opacity: 0, duration: 0.5, ease: "back.out(2)" }, $t2 + 0.6);
tl.to("#end-cta", { scale: 1.07, duration: 0.25, yoyo: true, repeat: $pulses,
  ease: "sine.inOut" }, $t2 + 1.2);
""")
    return css, body, js


def reel_reveal(c: ReelCopy, b: Brand, t: Beats) -> tuple[str, str, str]:
    css = """
#bg .photo { left: 0; top: 0; width: 1080px; height: 1920px; transform-origin: 60% 40%; }
#art { position: absolute; inset: 0; background:
  radial-gradient(circle at 75% 25%, var(--soft) 0 360px, transparent 361px),
  radial-gradient(circle at 15% 80%, var(--bg-2) 0 520px, transparent 521px), var(--bg); }
#art .mono { left: 0; right: 0; top: 260px; font-size: 900px; color: var(--soft); }
#scrim { position: absolute; inset: 0; background: linear-gradient(to top, var(--bg) 0%,
  color-mix(in srgb, var(--bg) 92%, transparent) 28%, transparent 62%); }
#hook-box { position: absolute; left: 80px; right: 80px; bottom: 240px; display: flex;
  flex-direction: column; gap: 34px; }
#hook-text { max-height: 720px;
  text-shadow: 0 2px 30px color-mix(in srgb, var(--bg) 70%, transparent); }
#panel { position: absolute; left: 60px; right: 60px; bottom: 260px; background: var(--bg);
  border-radius: 44px; padding: 64px 60px; display: flex; flex-direction: column; gap: 34px;
  box-shadow: 0 30px 80px rgba(0,0,0,.35); }
#pill { align-self: flex-start; background: var(--accent); color: var(--on-accent);
  font-family: var(--display); font-weight: var(--display-weight);
  text-transform: uppercase; font-size: 52px; line-height: 1; padding: 20px 34px;
  border-radius: 999px; max-width: 840px; white-space: nowrap; overflow: hidden; }
#detail { max-height: 460px; }
#sheet { position: absolute; left: 0; right: 0; bottom: 0; height: 1060px;
  background: var(--bg); border-radius: 64px 64px 0 0; display: flex; flex-direction: column;
  align-items: center; justify-content: center; gap: 80px; padding: 0 80px;
  box-shadow: 0 -20px 80px rgba(0,0,0,.3); }
#end-name { width: 920px; max-height: 560px; text-align: center; }
"""
    art = f'<div id="art"><div class="mono">{monogram(b.name)}</div></div>'
    pill = f'<div id="pill">{esc(c.badge)}</div>' if c.badge.strip() else ""
    hook = _headline(c.hook, c.emphasis, b, (920, 720), lo=72, hi=190, element_id="hook-text")
    detail = _headline(c.detail, "", b, (840, 460), lo=50, hi=110, element_id="detail")
    name = _headline(b.name, "", b, (920, 560), lo=80, hi=210, element_id="end-name")
    body = "\n".join([
        _clip("bg", 0, t.seconds, 0, _photo_or(b, "bgphoto", art)
              + ('<div class="vignette"></div>' if b.photo else "") + '<div id="scrim"></div>'),
        _clip("hook", 0, t.t1, 1, f'<div id="hook-box"><span id="kicker">{_mark(b)}</span>'
              f"{hook}</div>"),
        _clip("product", t.t1, t.t2, 2, f'<div id="panel">{pill}{detail}</div>'),
        _clip("end", t.t2, t.seconds, 3, f'<div id="sheet">{_end_logo(b)}{name}'
              f'{_cta(c.cta, "end-cta")}</div>'),
    ])  # fmt: skip
    js = t.js("""
tl.fromTo("#bgphoto, #art .mono", { scale: 1.0, x: 0 }, { scale: 1.18, x: -40,
  duration: $S, ease: "none" }, 0);
tl.from("#kicker", { y: 40, opacity: 0, duration: 0.5, ease: "power3.out" }, 0.15);
tl.from("#hook-text", { yPercent: 35, opacity: 0, duration: 0.8, ease: "power3.out" }, 0.3);
tl.to("#hook-box", { y: 80, opacity: 0, duration: 0.4, ease: "power2.in" }, $t1 - 0.45);
tl.from("#panel", { x: -1100, duration: 0.75, ease: "power4.out" }, $t1);
tl.from("#pill", { scale: 0.4, opacity: 0, duration: 0.5, ease: "back.out(2)" }, $t1 + 0.5);
tl.to("#panel", { x: 1100, duration: 0.45, ease: "power2.in" }, $t2 - 0.45);
tl.from("#sheet", { yPercent: 100, duration: 0.8, ease: "power4.out" }, $t2);
tl.from("#end-name, .logo-end", { y: 70, opacity: 0, duration: 0.6, ease: "power3.out" },
  $t2 + 0.4);
tl.from("#end-cta", { scale: 0.6, opacity: 0, duration: 0.5, ease: "back.out(2)" }, $t2 + 0.65);
tl.to("#end-cta", { scale: 1.07, duration: 0.25, yoyo: true, repeat: $pulses,
  ease: "sine.inOut" }, $t2 + 1.25);
""")
    return css, body, js


def reel_cards(c: ReelCopy, b: Brand, t: Beats) -> tuple[str, str, str]:
    css = """
#bg { background: radial-gradient(color-mix(in srgb, var(--accent) 35%, transparent) 3px,
  transparent 4px) 0 0 / 44px 44px, var(--bg); }
#ring { position: absolute; left: 140px; top: 560px; width: 800px; height: 800px;
  border-radius: 50%; border: 60px solid var(--soft); }
.card { position: absolute; left: 90px; top: 330px; width: 900px; height: 1260px;
  border-radius: 60px; overflow: hidden; box-shadow: 0 40px 90px rgba(0,0,0,.35);
  display: flex; flex-direction: column; }
#card1 { background: var(--accent); color: var(--on-accent); justify-content: center;
  padding: 90px 70px; gap: 50px; }
#card1 .shop { color: var(--on-accent); }
#card1 .mark, #card1 > .shop { align-self: flex-start; }
#card1 .em { color: inherit; text-decoration: underline; text-decoration-thickness: .08em;
  text-underline-offset: .12em; }
#hook-text { max-height: 920px; }
#card2 { background: var(--bg); border: 3px solid var(--soft); }
#card2 .photo, #card2 .fill { position: static; width: 100%; height: 720px; flex: none; }
#card2 .fill { background: var(--bg-2); display: flex; align-items: center;
  justify-content: center; }
#card2 .fill .mono { position: static; font-size: 420px; color: var(--soft); }
#detail { margin: 56px 64px 0; max-height: 400px; }
#badge { right: 40px; top: 590px; width: 250px; height: 250px; transform: rotate(10deg); }
#card3 { background: var(--fg); color: var(--bg); align-items: center; justify-content: center;
  gap: 90px; padding: 0 70px; }
#end-name { width: 760px; max-height: 620px; text-align: center; }
"""
    if b.photo:
        picture = _img(b)
    else:
        picture = f'<div class="fill"><div class="mono">{monogram(b.name)}</div></div>'
    hook = _headline(c.hook, c.emphasis, b, (760, 920), lo=72, hi=200, element_id="hook-text")
    detail = _headline(c.detail, "", b, (772, 400), lo=50, hi=110, element_id="detail")
    name = _headline(b.name, "", b, (760, 620), lo=80, hi=210, element_id="end-name")
    body = "\n".join([
        _clip("bg", 0, t.seconds, 0, '<div id="ring"></div>'),
        _clip("c1", 0, t.t1 + 0.6, 1, f'<div id="card1" class="card">{_mark(b)}{hook}</div>'),
        _clip("c2", t.t1 - 0.1, t.t2 + 0.6, 2, f'<div id="card2" class="card">{picture}{detail}'
              f"</div>{_badge(c.badge, 'badge', 250)}"),
        _clip("c3", t.t2 - 0.1, t.seconds, 3, f'<div id="card3" class="card">{_end_logo(b)}'
              f"{name}{_cta(c.cta, 'end-cta')}</div>"),
    ])  # fmt: skip
    js = t.js("""
tl.to("#ring", { rotation: 90, scale: 1.15, duration: $S, ease: "none" }, 0);
tl.from("#card1", { x: 1200, rotation: 14, duration: 0.7, ease: "power3.out" }, 0.05);
tl.from("#card1 > *", { y: 60, opacity: 0, duration: 0.5, ease: "power3.out",
  stagger: 0.15 }, 0.45);
tl.to("#card1", { scale: 0.86, y: -70, opacity: 0, duration: 0.6, ease: "power2.in" }, $t1);
tl.from("#card2", { x: 1200, rotation: 14, duration: 0.7, ease: "power3.out" }, $t1 - 0.1);
tl.from("#card2 .photo, #card2 .fill", { scale: 1.2, duration: $t2 - $t1 + 0.6,
  ease: "none" }, $t1 - 0.1);
tl.from("#detail", { y: 60, opacity: 0, duration: 0.5, ease: "power3.out" }, $t1 + 0.4);
tl.from("#badge", { scale: 0, rotation: -120, duration: 0.6, ease: "back.out(2)" }, $t1 + 0.7);
tl.to("#card2, #badge", { scale: 0.86, y: -70, opacity: 0, duration: 0.6, ease: "power2.in" }, $t2);
tl.from("#card3", { x: 1200, rotation: 14, duration: 0.7, ease: "power3.out" }, $t2 - 0.1);
tl.from("#end-name, .logo-end", { y: 60, opacity: 0, duration: 0.5, ease: "power3.out" },
  $t2 + 0.4);
tl.from("#end-cta", { scale: 0.6, opacity: 0, duration: 0.5, ease: "back.out(2)" }, $t2 + 0.65);
tl.to("#end-cta", { scale: 1.07, duration: 0.25, yoyo: true, repeat: $pulses,
  ease: "sine.inOut" }, $t2 + 1.25);
""")
    return css, body, js


def reel_spotlight(c: ReelCopy, b: Brand, t: Beats) -> tuple[str, str, str]:
    css = """
#bg { background: radial-gradient(circle at 50% 62%, var(--bg-2) 0 520px, var(--bg) 900px); }
#hook-text { position: absolute; left: 80px; top: 200px; width: 920px; max-height: 520px;
  text-align: center; }
#detail-box { position: absolute; left: 80px; top: 180px; width: 920px; display: flex;
  flex-direction: column; align-items: center; gap: 40px; }
#detail { max-height: 400px; text-align: center; }
#pill { background: var(--accent); color: var(--on-accent); font-family: var(--display);
  font-weight: var(--display-weight); text-transform: uppercase; font-size: 56px;
  line-height: 1; padding: 22px 40px; border-radius: 999px; max-width: 900px;
  white-space: nowrap; overflow: hidden; }
#halo { position: absolute; left: 70px; top: 780px; width: 940px; height: 940px;
  border-radius: 50%; border: 6px solid var(--accent); }
#spot .photo, #spot .fill { position: absolute; left: 90px; top: 800px; width: 900px;
  height: 900px; border-radius: 50%; clip-path: circle(0% at 50% 50%); }
#spot .fill { background: var(--accent); display: flex; align-items: center;
  justify-content: center; }
#spot .fill .mono { position: static; font-size: 520px; color: var(--on-accent); }
#scut { left: 120px; top: 660px; width: 840px; height: 1000px; object-position: 50% 100%; }
#wipe { position: absolute; inset: 0; background: var(--accent); color: var(--on-accent);
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  gap: 90px; padding: 0 80px; clip-path: circle(0% at 50% 65%); }
#end-name { width: 920px; max-height: 620px; text-align: center; color: var(--on-accent); }
#end-cta { background: var(--on-accent); color: var(--accent); }
"""
    if b.cutout:
        picture = f'<div class="fill"></div>{_cutout(b, "scut")}'
    elif b.photo:
        picture = _img(b)
    else:
        picture = f'<div class="fill"><div class="mono">{monogram(b.name)}</div></div>'
    pill = f'<div id="pill">{esc(c.badge)}</div>' if c.badge.strip() else ""
    hook = _headline(c.hook, c.emphasis, b, (920, 520), lo=64, hi=170, element_id="hook-text",
                     words=True)  # fmt: skip
    detail = _headline(c.detail, "", b, (920, 400), lo=50, hi=110, element_id="detail")
    name = _headline(b.name, "", b, (920, 620), lo=80, hi=220, element_id="end-name")
    body = "\n".join([
        _clip("bg", 0, t.seconds, 0, ""),
        _clip("text", 0, t.t2, 1, f'{hook}<div id="detail-box">{pill}{detail}</div>'),
        _clip("spot", 0, t.t2, 2, f'<div id="halo"></div>{picture}'),
        _clip("end", t.t2, t.seconds, 3, f'<div id="wipe">{_end_logo(b)}{name}'
              f'{_cta(c.cta, "end-cta")}</div>'),
    ])  # fmt: skip
    js = t.js("""
tl.set("#detail-box", { opacity: 0 }, 0);
tl.from("#scut", { scale: 0.4, y: 260, opacity: 0, duration: 0.9, ease: "back.out(1.6)" }, 1.2);
tl.to("#scut", { y: -24, duration: 1.2, yoyo: true, repeat: 3, ease: "sine.inOut" }, 2.1);
tl.from("#hook-text .w", { y: 50, opacity: 0, duration: 0.5, ease: "power3.out",
  stagger: 0.09 }, 0.15);
tl.from("#halo", { scale: 0.2, opacity: 0, duration: 0.9, ease: "power3.out" }, 0.5);
tl.to("#spot .photo, #spot .fill", { clipPath: "circle(50% at 50% 50%)", duration: 1.0,
  ease: "power3.inOut" }, 0.7);
tl.from("#spot .photo, #spot .fill", { scale: 1.2, duration: $t2, ease: "none" }, 0);
tl.to("#halo", { scale: 1.06, duration: 0.6, yoyo: true, repeat: 3, ease: "sine.inOut" }, 1.6);
tl.to("#hook-text", { y: -60, opacity: 0, duration: 0.4, ease: "power2.in" }, $t1 - 0.4);
tl.to("#detail-box", { opacity: 1, duration: 0.01 }, $t1);
tl.from("#detail", { y: 70, opacity: 0, duration: 0.6, ease: "power3.out" }, $t1);
tl.from("#detail-box #pill", { scale: 0.3, opacity: 0, duration: 0.55,
  ease: "back.out(2)" }, $t1 + 0.3);
tl.to("#wipe", { clipPath: "circle(150% at 50% 65%)", duration: 0.8, ease: "power3.inOut" }, $t2);
tl.from("#end-name, .logo-end", { y: 80, opacity: 0, duration: 0.6, ease: "power3.out" },
  $t2 + 0.35);
tl.from("#end-cta", { scale: 0.6, opacity: 0, duration: 0.5, ease: "back.out(2)" }, $t2 + 0.6);
tl.to("#end-cta", { scale: 1.07, duration: 0.25, yoyo: true, repeat: $pulses,
  ease: "sine.inOut" }, $t2 + 1.2);
""")
    return css, body, js


REEL_LAYOUTS: dict[str, Layout] = {
    "kinetic": Layout("Hook words pop in one by one, then the product card slides up, then "
                      "a colour wipe to the shop name. Energetic, works for anything.",
                      reel_kinetic),
    "reveal": Layout("Full-screen product photo with a slow zoom, text cards slide over it. "
                     "Best when the product photo is attractive.", reel_reveal),
    "cards": Layout("Story-style cards swipe in one after another: hook, product, call to "
                    "action. Clear and friendly.", reel_cards),
    "spotlight": Layout("A circle opens to reveal the product under the hook, then the "
                        "offer. Dramatic: launches, new items, festive offers.",
                        reel_spotlight),
}  # fmt: skip


def build_reel(layout: str, variant: Variant, copy: ReelCopy, brand: Brand, *,
               seconds: int) -> str:  # fmt: skip
    beats = Beats.for_length(seconds)
    css, body, js = REEL_LAYOUTS[layout].build(copy, brand, beats)
    stage_attrs = (f' data-composition-id="{COMPOSITION_ID}" data-start="0" '
                   f'data-duration="{seconds}" data-width="{REEL_W}" '
                   f'data-height="{REEL_H}"')  # fmt: skip
    scripts = f"""<script src="gsap.min.js"></script>
<script>
const tl = gsap.timeline({{ paused: true }});
{js}
window.__timelines = window.__timelines || {{}};
window.__timelines["{COMPOSITION_ID}"] = tl;
</script>"""
    return _page(width=REEL_W, height=REEL_H, brand=brand, variant=variant,
                 css=REEL_BASE_CSS + css, body=body, stage_attrs=stage_attrs,
                 scripts=scripts)  # fmt: skip


def layout_menu(layouts: dict[str, Layout]) -> str:
    """The layout list as the prompt shows it."""
    return "\n".join(f"- {name}: {layout.description}" for name, layout in layouts.items())
