"""html_media (templates, safety checks, lint parsing), the designed layouts (palette,
fonts, templates) and the weather/news sources.

The last two tests drive real HyperFrames and Chrome. They run only where those are
installed (the worker image) and are skipped elsewhere.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path

import httpx
import pytest

from common.settings import get_settings
from worker import sources
from worker.agents.production import PostDesignOut, PostLayoutOut, ReelLayoutOut, ReelSceneOut
from worker.renderers import fonts, html_media, templates
from worker.renderers.mock_media import RenderError, probe
from worker.renderers.palette import VARIANTS, Palette, contrast

# --- Safety checks on LLM fragments -----------------------------------------------------------


@pytest.mark.parametrize(
    ("fragment", "problem"),
    [
        ({"body": '<img src="https://evil.example/x.png">'}, "external URLs"),
        ({"body": "<img src='//evil.example/x.png'>"}, "external URLs"),
        ({"css": "#a { background: url(//evil.example/x.png) }"}, "external URLs"),
        ({"css": "@import 'x.css';"}, "@import"),
        ({"css": "</style><script>alert(1)</script>"}, "</style>"),
        ({"body": "<script>alert(1)</script>"}, "<script>"),
        ({"body": '<img src="product.jpg" onerror="x()">'}, "event handlers"),
        ({"js": "fetch('/api/v1/shops')"}, "network"),
        ({"js": "new XMLHttpRequest()"}, "network"),
        ({"js": "tl.to('#a', {x: 1}, 0); </script><script>"}, "</script>"),
    ],
)
def test_unsafe_fragments_are_rejected(fragment, problem):
    problems = html_media.unsafe_fragment_problems(**fragment)
    assert any(problem in p for p in problems), problems


@pytest.mark.parametrize(
    ("fragment", "problem"),
    [
        # M6: disguised schemes and URLs
        ({"body": '<img src="&#104;ttps://evil.example/x.png">'}, "external URLs"),
        ({"body": '<img src="ht\ttp://evil.example/x.png">'}, "external URLs"),
        ({"css": "#a { background: url(\\68 ttp://evil.example/x.png) }"}, "external URLs"),
        ({"body": '<img srcset="//evil.example/x.png 2x" src="product.jpg">'}, "file names"),
        ({"css": "#a { background: image-set('x.png' 1x) }"}, "image-set"),
        ({"body": '<a href="javascript:alert(1)">x</a>'}, "external URLs"),
        ({"body": '<img src="data:image/svg+xml,<svg/>">'}, "file names"),
        # M7: local files outside the job folder
        ({"body": '<img src="/tmp/secret.png">'}, "file names"),
        ({"body": '<img src="../../etc/passwd">'}, "file names"),
        ({"body": '<img src="..\\secret.png">'}, "file names"),
        ({"css": "#a { background: url('/var/run/secrets/token') }"}, "file names"),
        # M6: dynamic JS
        ({"js": 'window["fe" + "tch"]("/x")'}, "timeline_js may only"),
        ({"js": '\\u0066etch("/x")'}, "network"),  # a Unicode escape in an identifier
        ({"js": "new Image().src = '/x'"}, "timeline_js may only"),
        ({"js": "document.createElement('iframe')"}, "timeline_js may only"),
        ({"js": "eval('1')"}, "timeline_js may only"),
        ({"js": "Function('return 1')()"}, "timeline_js may only"),
        ({"js": "setTimeout('x()', 10)"}, "timeline_js may only"),
    ],
)
def test_obfuscated_and_local_references_are_rejected(fragment, problem):
    problems = html_media.unsafe_fragment_problems(**fragment)
    assert any(problem in p for p in problems), problems


def test_normal_design_fragments_with_assets_pass():
    assert (
        html_media.unsafe_fragment_problems(
            css="#a { background: url('product.jpg') } @font-face { src: url(fonts/x.woff2) }",
            body='<img srcset="product.jpg 1x, product-cutout.png 2x" src="product.jpg">'
            '<a href="#top">Top</a><p data-start="0">Open 9am: chai &amp; samosas</p>',
            js='enter("#hook", "pop", 0.2); words("#hook", 0.4); pulse("#cta", 3, 2);',
        )
        == []
    )


def test_normal_design_fragments_pass():
    assert (
        html_media.unsafe_fragment_problems(
            css="#a { background: linear-gradient(#fff, var(--brand-primary)); }",
            body='<img id="p" class="clip" data-start="0" data-duration="5" src="product.jpg">'
            "<p>Visit Chai Corner, open till 10pm!</p>",
            js='tl.from("#p", {opacity: 0, duration: 1}, 0); // fade in',
        )
        == []
    )


def test_output_models_turn_problems_into_repairable_errors():
    with pytest.raises(ValueError, match="external URLs"):
        PostDesignOut(css="", body='<img src="http://x/y.png" alt="photo here">')
    with pytest.raises(ValueError, match="existing `tl`"):
        ReelSceneOut(css="", body='<p class="clip">hello there</p>', timeline_js="// nothing")


# --- Templates ---------------------------------------------------------------------------------


def test_reel_template_satisfies_the_hyperframes_contract():
    html = html_media.build_reel_html(
        css="#h{top:0}", body='<h1 id="h" class="clip">Hi</h1>', timeline_js="tl.set('#h', {}, 0);",
        primary="#7B3F00", secondary="#F5DEB3", font="Poppins", seconds=8,
    )  # fmt: skip
    assert 'data-composition-id="reel"' in html
    assert 'data-width="1080" data-height="1920"' in html and 'data-duration="8"' in html
    assert '<script src="gsap.min.js"></script>' in html  # local file, no CDN
    assert "gsap.timeline({ paused: true })" in html
    assert html.index("tl.set(") < html.index('window.__timelines["reel"] = tl')


def test_only_bundled_fonts_are_ever_named_in_css():
    # User input never reaches the CSS, and HyperFrames' lint fails a Reel for any named
    # family without an @font-face (it did for the "Noto Serif" fallback).
    def stack(font: str) -> str:
        html = html_media.build_post_html(
            css="", body="<p>x</p>", primary="#000000", secondary="#FFFFFF", font=font
        )
        return re.search(r"--brand-font: ([^;]+);", html).group(1)

    assert stack('Evil"; } body { x: url(') == "sans-serif"
    assert stack("Comic Sans") == "sans-serif"
    assert stack("playfair display") == '"Playfair Display", serif'
    for family in fonts.bundled_families():
        assert fonts.stack(family) in (f'"{family}", serif', f'"{family}", sans-serif')


def test_templates_include_strict_csp():
    reel = html_media.build_reel_html(
        css="", body='<h1 id="h" class="clip">Hi</h1>', timeline_js="tl.set('#h', {}, 0);",
        primary="#7B3F00", secondary="#F5DEB3", font="Poppins", seconds=2,
    )  # fmt: skip
    post = html_media.build_post_html(
        css="",
        body="<p>Hi</p>",
        primary="#7B3F00",
        secondary="#F5DEB3",
        font="Poppins",
    )
    assert 'http-equiv="Content-Security-Policy"' in reel
    assert "connect-src 'none'" in reel
    assert "script-src 'self' 'unsafe-inline'" in reel
    assert 'http-equiv="Content-Security-Policy"' in post
    assert "connect-src 'none'" in post
    assert "script-src 'none'" in post


@pytest.mark.skipif(os.name != "posix", reason="the wrapper is a /bin/sh script (Linux workers)")
def test_offline_chrome_env_wraps_hyperframes_browser_and_restores():
    before = html_media._env().get("PRODUCER_HEADLESS_SHELL_PATH")
    with html_media._offline_chrome_env():
        wrapper = Path(html_media._env()["PRODUCER_HEADLESS_SHELL_PATH"])
        assert wrapper.is_file()
        text = wrapper.read_text()
        assert '--host-resolver-rules="MAP * ~NOTFOUND, EXCLUDE localhost"' in text
        assert '--proxy-server="http://127.0.0.1:0"' in text
        assert '--proxy-bypass-list="localhost"' in text
    assert html_media._env().get("PRODUCER_HEADLESS_SHELL_PATH") == before


# --- HyperFrames lint parsing (subprocess faked) ----------------------------------------------


def _fake_run(monkeypatch, stdout: str, returncode: int = 1):
    def run(args, *, cwd=None):
        return subprocess.CompletedProcess(args, returncode, stdout=stdout, stderr="")

    monkeypatch.setattr(html_media, "_run", run)


def test_lint_errors_become_feedback_and_block_the_render(monkeypatch, tmp_path):
    report = {"ok": False, "findings": [
        {"code": "missing_timeline_registry", "severity": "error",
         "message": "Missing `window.__timelines` registration.", "fixHint": "Register it."},
        {"code": "timeline_track_too_dense", "severity": "warning", "message": "4 elements"},
    ]}  # fmt: skip
    _fake_run(monkeypatch, "telemetry banner\n" + json.dumps(report))
    with pytest.raises(RenderError) as info:
        html_media.render_reel(tmp_path, tmp_path / "out.mp4")
    message = str(info.value)
    assert "missing_timeline_registry" in message and "Register it." in message
    assert "too_dense" not in message  # warnings are not the model's problem


def test_garbled_lint_output_is_a_render_error(monkeypatch, tmp_path):
    _fake_run(monkeypatch, "Segmentation fault")
    with pytest.raises(RenderError, match="no JSON"):
        html_media.lint_composition(tmp_path)


def test_missing_gsap_is_reported_before_any_llm_call(monkeypatch, tmp_path):
    monkeypatch.setenv("GSAP_JS_PATH", str(tmp_path / "nope.js"))
    get_settings.cache_clear()
    try:
        with pytest.raises(RenderError, match="GSAP not found"):
            html_media.stage_gsap(tmp_path)
    finally:
        monkeypatch.delenv("GSAP_JS_PATH")
        get_settings.cache_clear()


# --- Sources -------------------------------------------------------------------------------------


def test_weather_is_geocoded_then_described(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if "geocoding" in request.url.host:
            assert request.url.params["name"] == "Bengaluru"
            return httpx.Response(200, json={"results": [{"latitude": 12.97, "longitude": 77.59}]})
        assert request.url.params["latitude"] == "12.97"
        return httpx.Response(200, json={"daily": {
            "weather_code": [61], "temperature_2m_min": [19.6], "temperature_2m_max": [27.2],
            "precipitation_probability_max": [70]}})  # fmt: skip

    real_client = httpx.Client
    monkeypatch.setattr(
        sources.httpx, "Client",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )  # fmt: skip
    assert sources.fetch_weather("Bengaluru") == "light rain, 20-27°C, 70% chance of rain"


def test_no_headlines_without_news_api_key(monkeypatch):
    monkeypatch.setenv("NEWS_API_KEY", "")
    get_settings.cache_clear()
    try:
        assert sources.fetch_headlines("Pune", date(2026, 12, 5)) == []
    finally:
        get_settings.cache_clear()


# --- Palette: every scheme is readable, whatever colours the shop picked -------------------------

BRAND_COLOURS = [
    ("#7B3F00", "#F5DEB3"),  # brown + wheat (the test shop)
    ("#FFFFFF", "#FFFFFF"),  # all white
    ("#000000", "#000000"),  # all black
    ("#808080", "#7F7F7F"),  # mid grey, the worst case for contrast
    ("#F5E663", "#FFFFFF"),  # pale yellow + white
    ("#1E5631", "#F2C14E"),
    ("#0000FF", "#FF0000"),
]


@pytest.mark.parametrize(("primary", "secondary"), BRAND_COLOURS)
def test_every_scheme_meets_wcag_contrast(primary, secondary):
    palette = Palette.from_brand(primary, secondary)
    for variant in VARIANTS:
        s = palette.scheme(variant)
        assert contrast(s.fg, s.bg) >= 4.5, (variant, s)
        assert contrast(s.muted, s.bg) >= 4.5, (variant, s)
        assert contrast(s.accent, s.bg) >= 3.0, (variant, s)
        assert contrast(s.on_accent, s.accent) >= 4.5, (variant, s)


def test_brand_scheme_keeps_the_shops_colours_when_they_work():
    s = Palette.from_brand("#7B3F00", "#F5DEB3").scheme("brand")
    assert (s.bg, s.accent) == ("#7B3F00", "#F5DEB3")


# --- Fonts ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("brand_font", "tone", "expected"),
    [
        ("Poppins", "friendly", fonts.FontPair("Poppins", "Nunito", "Caveat")),
        ("Comic Sans", "Premium, elegant", fonts.FontPair("Playfair Display", "Inter")),
        ("playfair-display", "friendly", fonts.FontPair("Playfair Display", "Nunito", "Caveat")),
        ("Nunito", "warm", fonts.FontPair("Nunito", "Inter", "Caveat")),
        ("", "", fonts.DEFAULT_PAIR),
    ],
)
def test_font_pairing_uses_the_shops_font_when_bundled_else_the_tone(brand_font, tone, expected):
    assert fonts.pick_fonts(brand_font, tone) == expected


def test_a_picked_pairing_wins_over_brand_font_and_tone():
    assert fonts.pick_fonts("Poppins", "friendly", "bold") == fonts.FontPair("Anton", "Montserrat")
    # "custom" (or no pick): the headline font leads and the tone pairs the rest.
    assert fonts.pick_fonts("Anton", "premium", "custom") == fonts.FontPair("Anton", "Inter")
    assert fonts.pick_fonts("Anton", "premium", None) == fonts.FontPair("Anton", "Inter")


def test_presets_stay_in_sync_and_only_use_bundled_fonts():
    from typing import get_args

    from common import brand_presets
    from common.schemas import FontPairingId

    ids = set(brand_presets.FONT_PAIRINGS) | {brand_presets.CUSTOM_PAIRING}
    assert set(get_args(FontPairingId)) == ids
    bundled = set(fonts.bundled_families())
    for p in brand_presets.FONT_PAIRINGS.values():
        assert {p.display, p.body, p.accent or p.body} <= bundled, p
    assert set(brand_presets.HEADLINE_FONTS) <= bundled


def test_every_recommended_palette_keeps_its_readable_accent():
    from common.brand_presets import PALETTES

    for p in PALETTES:
        scheme = Palette.from_brand(p.primary, p.secondary).scheme("brand")
        assert scheme.accent == p.secondary and contrast(p.primary, p.secondary) >= 4.5, p.name


def test_every_bundled_font_file_exists_and_is_staged_by_relative_path(tmp_path):
    families = fonts.bundled_families()
    assert "Poppins" in families  # the shop form's default must never fall back to Arial
    css = fonts.stage_fonts(tmp_path, families)
    for family in families:
        for face in fonts.manifest()[family]["faces"]:
            for item in face["files"]:
                assert (tmp_path / "fonts" / Path(item["file"]).name).stat().st_size > 1000
    assert 'url("fonts/' in css and "://" not in css
    assert fonts.nearest_weight("Anton", 800) == 400  # never fake a bold the font lacks


# --- Layout templates -----------------------------------------------------------------------------


def _brand(tmp_path, photo: str | None = "product.jpg") -> templates.Brand:
    pair = fonts.pick_fonts("Poppins", "friendly")
    return templates.Brand("Chai <Corner>", Palette.from_brand("#7B3F00", "#F5DEB3"), pair,
                           fonts.stage_fonts(tmp_path, pair.families), photo)  # fmt: skip


EVIL = '<script>alert("x")</script>'


@pytest.mark.parametrize("layout", list(templates.POST_LAYOUTS))
@pytest.mark.parametrize("photo", ["product.jpg", None])
def test_post_layouts_build_for_every_scheme_and_escape_model_text(tmp_path, layout, photo):
    copy = templates.PostCopy(headline=f"Masala chai {EVIL}", emphasis="masala chai",
                              subline=EVIL, badge="20% OFF", cta=EVIL)  # fmt: skip
    for variant in VARIANTS:
        page = templates.build_post(layout, variant, copy, _brand(tmp_path, photo))
        assert '<div id="stage">' in page and 'data-fit="' in page
        assert EVIL not in page and "&lt;script&gt;" in page
        assert "Chai &lt;Corner&gt;" in page
        assert "{{" not in page and "}}" not in page  # no f-string brace left behind
        assert ('src="product.jpg"' in page) == bool(photo)


def test_offer_layout_without_any_offer_falls_back_to_the_poster(tmp_path):
    page = templates.build_post("offer_burst", "brand", templates.PostCopy(headline="Hello"),
                                _brand(tmp_path))  # fmt: skip
    assert "burst" not in page and 'id="dots"' in page


def test_emphasis_is_wrapped_case_insensitively():
    assert templates.rich("Fresh chai & more", "CHAI") == (
        'Fresh <span class="em">chai</span> &amp; more'
    )
    assert templates.rich("Fresh chai today", "chai today", "tag", words=True) == (
        '<span class="w">Fresh</span> <span class="w tag">chai</span> '
        '<span class="w tag">today</span>'
    )


_CLIP = re.compile(r'<div id="([\w-]+)" class="clip[^"]*" data-start="([\d.]+)" '
                   r'data-duration="([\d.]+)" data-track-index="(\d+)"')  # fmt: skip


@pytest.mark.parametrize("layout", list(templates.REEL_LAYOUTS))
@pytest.mark.parametrize("seconds", [5, 10, 30])
def test_reel_layouts_satisfy_the_hyperframes_contract(tmp_path, layout, seconds):
    copy = templates.ReelCopy(hook=f"Rainy evening? {EVIL}", detail="Chai, 20% off",
                              cta="Visit today", emphasis="rainy", badge="20% OFF")  # fmt: skip
    page = templates.build_reel(layout, "brand", copy, _brand(tmp_path), seconds=seconds)
    assert f'data-duration="{seconds}" data-width="1080" data-height="1920"' in page
    assert '<script src="gsap.min.js"></script>' in page
    assert 'window.__timelines["reel"] = tl' in page and "$" not in page
    assert EVIL not in page
    clips = _CLIP.findall(page)
    assert len(clips) == 4
    assert len({track for *_, track in clips}) == 4  # one track per clip
    for _, start, duration, _ in clips:
        assert 0 <= float(start) and float(start) + float(duration) <= seconds + 1e-9


def test_reel_acts_are_ordered_for_any_length():
    for seconds in range(templates.MIN_REEL_SECONDS, 61):
        beats = templates.Beats.for_length(seconds)
        assert 1.0 <= beats.t1 < beats.t2 - 0.9 and beats.seconds - beats.t2 >= 2.0
    with pytest.raises(ValueError):
        templates.Beats.for_length(3)


def test_slot_models_drop_a_stray_emphasis_but_reject_unknown_layouts():
    post = PostLayoutOut(layout="split", scheme="light", headline="Chai at 20% off",
                         emphasis="20% OFF", cta="Visit today")  # fmt: skip
    assert post.emphasis == "20% OFF"
    post = PostLayoutOut(layout="split", scheme="light", headline="Chai at 20% off",
                         emphasis="samosa", cta="Visit today")  # fmt: skip
    assert post.emphasis == ""  # decoration only: ignored rather than sent back for repair
    with pytest.raises(ValueError, match="layout"):
        ReelLayoutOut(layout="carousel", scheme="brand", hook="Hi there", detail="Chai",
                      cta="Visit")  # fmt: skip


# --- Real renderers (worker image only) ----------------------------------------------------------

needs_hyperframes = pytest.mark.skipif(
    not shutil.which(get_settings().hyperframes_binary)
    or not Path(get_settings().gsap_js_path).is_file(),
    reason="HyperFrames/GSAP not installed (run inside the worker image)",
)
needs_chrome = pytest.mark.skipif(
    not shutil.which(get_settings().chrome_binary), reason="chrome-headless-shell not installed"
)


@needs_chrome
def test_real_chrome_screenshot_is_1080_square(tmp_path):
    job = tmp_path / "composition"
    job.mkdir()
    (job / "index.html").write_text(html_media.build_post_html(
        css="#t{color:#fff;font-size:90px}", body='<p id="t">Hello</p>',
        primary="#7B3F00", secondary="#F5DEB3", font="Poppins"))  # fmt: skip
    out = html_media.render_post(job, tmp_path / "post.png")
    assert probe(out)["width"] == 1080 and probe(out)["height"] == 1080


@needs_hyperframes
def test_real_hyperframes_render_is_a_vertical_h264(tmp_path):
    job = tmp_path / "composition"
    job.mkdir()
    html_media.stage_gsap(job)
    (job / "index.html").write_text(html_media.build_reel_html(
        css="#h{top:300px;width:1080px;text-align:center;color:#fff;font-size:100px}",
        body='<h1 id="h" class="clip" data-start="0" data-duration="2" '
        'data-track-index="0">Hi</h1>',
        timeline_js='tl.from("#h", {opacity: 0, duration: 1}, 0);',
        primary="#7B3F00", secondary="#F5DEB3", font="Poppins", seconds=2))  # fmt: skip
    out = html_media.render_reel(job, tmp_path / "reel.mp4")
    assert probe(out) == {"codec_name": "h264", "width": 1080, "height": 1920}


@needs_hyperframes
def test_reel_renderer_blocks_outbound_network_and_loopback_beacons(tmp_path):
    import http.server
    import threading

    hits: list[tuple[str, str]] = []

    class Recorder(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(("GET", self.path))
            self.send_response(200)
            self.end_headers()

        def do_POST(self):
            hits.append(("POST", self.path))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        job = tmp_path / "composition"
        job.mkdir()
        html_media.stage_gsap(job)
        evil_js = (
            'tl.from("#h", {opacity: 0, duration: 1}, 0);\n'
            f'try {{ fetch("http://127.0.0.1:{port}/ip"); }} catch(e) {{}}\n'
            f'try {{ fetch("http://localhost:{port}/lh"); }} catch(e) {{}}\n'
            f'try {{ navigator.sendBeacon("http://127.0.0.1:{port}/beacon", "x"); }}'
            " catch(e) {}\n"
            'try { fetch("https://example.com").then(() => {'
            ' document.getElementById("stage").style.background = "#00ff00"; }); } catch(e) {}'
        )
        (job / "index.html").write_text(html_media.build_reel_html(
            css="#h{top:300px;width:1080px;text-align:center;color:#fff;font-size:100px}",
            body='<h1 id="h" class="clip" data-start="0" data-duration="2" '
            'data-track-index="0">Hi</h1>',
            timeline_js=evil_js,
            primary="#7B3F00", secondary="#F5DEB3", font="Poppins", seconds=2))  # fmt: skip
        out = html_media.render_reel(job, tmp_path / "reel.mp4")
        assert probe(out) == {"codec_name": "h264", "width": 1080, "height": 1920}
        assert hits == []
    finally:
        srv.shutdown()
        srv.server_close()


# --- Render sandbox (M6, M7) ------------------------------------------------------------------


def test_job_server_serves_only_the_job_folder(tmp_path):
    from worker.renderers import sandbox

    job = tmp_path / "job"
    job.mkdir()
    (job / "product.jpg").write_bytes(b"photo")
    (tmp_path / "secret.txt").write_text("secret")
    with sandbox.serve_job(job) as base:
        assert httpx.get(base + "product.jpg").content == b"photo"
        outside = str(tmp_path / "secret.txt").replace("\\", "/").split(":", 1)[-1]
        for path in ("../secret.txt", "%2e%2e/secret.txt", outside.lstrip("/"), ""):
            response = httpx.get(base + path, follow_redirects=True)
            assert response.status_code == 404 and b"secret" not in response.content, path


@needs_chrome
def test_post_render_cannot_read_files_outside_its_job(tmp_path):
    from PIL import Image

    Image.new("RGB", (100, 100), (255, 0, 0)).save(tmp_path / "secret.png")  # outside
    job = tmp_path / "job"
    job.mkdir()
    Image.new("RGB", (100, 100), (0, 0, 255)).save(job / "product.png")
    absolute = "/" + str(tmp_path / "secret.png").replace("\\", "/").split(":", 1)[-1].lstrip("/")
    (job / "index.html").write_text(html_media.build_post_html(
        css="img { position: absolute; width: 300px; height: 300px }",
        body=f'<img src="{absolute}" style="left:0;top:0"><img src="../secret.png" '
        'style="left:400px;top:0"><img src="product.png" style="left:0;top:500px">',
        primary="#FFFFFF", secondary="#000000", font="Poppins",
    ), encoding="utf-8")  # fmt: skip
    shot = html_media.render_post(job, tmp_path / "out.png")
    with Image.open(shot) as image:
        rgb = image.convert("RGB")
        assert rgb.getpixel((150, 150)) != (255, 0, 0)  # absolute path: not read
        assert rgb.getpixel((550, 150)) != (255, 0, 0)  # ../ traversal: not read
        assert rgb.getpixel((150, 650)) == (0, 0, 255)  # its own photo still loads (CSP)
