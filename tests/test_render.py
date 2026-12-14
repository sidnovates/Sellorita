"""html_media (templates, safety checks, lint parsing) and the weather/news sources.

The last two tests drive real HyperFrames and Chrome. They run only where those are
installed (the worker image) and are skipped elsewhere.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import date
from pathlib import Path

import httpx
import pytest

from common.settings import get_settings
from worker import sources
from worker.agents.production import PostDesignOut, ReelSceneOut
from worker.renderers import html_media
from worker.renderers.mock_media import RenderError, probe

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


def test_font_name_cannot_break_out_of_css():
    evil = 'Evil"; } body { x: url('
    html = html_media.build_post_html(
        css="", body="<p>x</p>", primary="#000000", secondary="#FFFFFF", font=evil
    )
    assert '"Evil  body  x url", "Liberation Sans"' in html


def test_templates_include_strict_csp():
    reel = html_media.build_reel_html(
        css="", body='<h1 id="h" class="clip">Hi</h1>', timeline_js="tl.set('#h', {}, 0);",
        primary="#7B3F00", secondary="#F5DEB3", font="Poppins", seconds=2,
    )  # fmt: skip
    post = html_media.build_post_html(
        css="", body="<p>Hi</p>", primary="#7B3F00", secondary="#F5DEB3", font="Poppins",
    )
    assert 'http-equiv="Content-Security-Policy"' in reel
    assert "connect-src 'none'" in reel
    assert "script-src 'self' 'unsafe-inline'" in reel
    assert 'http-equiv="Content-Security-Policy"' in post
    assert "connect-src 'none'" in post
    assert "script-src 'none'" in post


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
