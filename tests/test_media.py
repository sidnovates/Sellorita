"""Product photo preparation, logos, the Reel music bed and the freeform animation presets.

The cutout network itself is not run here (the model file only exists in the worker
image): `_predict_alpha` is replaced by a fake mask, which is enough to test everything
around it (crop, quality gate, focus point). FFmpeg is needed for the muxing test.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from common.settings import get_settings
from worker.agents.production import ReelLayoutOut, ReelSceneOut
from worker.renderers import fonts, html_media, music, photo, templates, visual_qa
from worker.renderers.mock_media import render_mock_reel
from worker.renderers.palette import Palette

# --- Product photos ------------------------------------------------------------------------------


def _photo(path: Path, size=(2400, 1800), **save) -> Path:
    image = Image.new("RGB", size, (200, 180, 150))
    ImageDraw.Draw(image).ellipse([900, 500, 1500, 1300], fill=(240, 240, 240))
    image.save(path, **save)
    return path


def _mask(size, box, soft: bool = False) -> Image.Image:
    alpha = Image.new("L", size, 0)
    ImageDraw.Draw(alpha).ellipse(box, fill=128 if soft else 255)
    return alpha


@pytest.fixture
def no_model(monkeypatch):
    monkeypatch.setattr(photo, "_predict_alpha", lambda rgb: None)


def test_photo_is_resized_graded_and_exif_rotated(tmp_path, no_model):
    exif = Image.Exif()
    exif[0x0112] = 6  # "rotate 90 degrees clockwise to display"
    source = _photo(tmp_path / "in.jpg", exif=exif)
    job = tmp_path / "job"
    job.mkdir()

    prepared = photo.prepare_product_photo(source, job)
    assert prepared == photo.PreparedPhoto("product.jpg")
    with Image.open(job / "product.jpg") as out:
        assert out.size == (1200, 1600)  # portrait now, and at most 1600 px


def test_unreadable_photo_is_passed_through(tmp_path):
    source = tmp_path / "in.jpg"
    source.write_bytes(b"\xff\xd8\xff not really a jpeg")
    job = tmp_path / "job"
    job.mkdir()
    assert photo.prepare_product_photo(source, job) == photo.PreparedPhoto("product.jpg")
    assert (job / "product.jpg").read_bytes() == source.read_bytes()


def test_clean_mask_gives_a_cropped_cutout_and_focus(tmp_path, monkeypatch):
    # Product in the right half of the photo: the focus point must follow it.
    monkeypatch.setattr(photo, "_predict_alpha",
                        lambda rgb: _mask(rgb.size, [900, 300, 1500, 1100]))  # fmt: skip
    job = tmp_path / "job"
    job.mkdir()
    prepared = photo.prepare_product_photo(_photo(tmp_path / "in.png", size=(1600, 1200)), job)

    assert prepared.cutout == "product-cutout.png"
    assert prepared.focus[0] > 70 and 45 < prepared.focus[1] < 65
    with Image.open(job / "product-cutout.png") as cut:
        assert cut.mode == "RGBA" and cut.width < 700  # cropped to the product
        assert cut.getpixel((0, 0))[3] == 0  # transparent corner


@pytest.mark.parametrize(
    ("box", "soft"),
    [
        ([-900, -700, 2500, 1900], False),
        ([790, 590, 810, 610], False),
        ([400, 300, 1200, 900], True),
    ],
    ids=["everything", "speck", "fuzzy"],
)
def test_doubtful_cutouts_are_dropped(tmp_path, monkeypatch, box, soft):
    monkeypatch.setattr(photo, "_predict_alpha", lambda rgb: _mask(rgb.size, box, soft))
    job = tmp_path / "job"
    job.mkdir()
    prepared = photo.prepare_product_photo(_photo(tmp_path / "in.png", size=(1600, 1200)), job)
    assert prepared.cutout is None and not (job / "product-cutout.png").exists()


def test_transparent_product_png_is_its_own_cutout(tmp_path, no_model):
    source = tmp_path / "in.png"
    image = Image.new("RGBA", (800, 800), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle([200, 100, 600, 700], fill=(30, 120, 200, 255))
    image.save(source)
    job = tmp_path / "job"
    job.mkdir()
    assert photo.prepare_product_photo(source, job).cutout == "product-cutout.png"


def test_missing_model_file_means_no_cutout(tmp_path, monkeypatch):
    monkeypatch.setenv("CUTOUT_MODEL_PATH", str(tmp_path / "nope.onnx"))
    get_settings.cache_clear()
    try:
        job = tmp_path / "job"
        job.mkdir()
        assert photo.prepare_product_photo(_photo(tmp_path / "in.jpg"), job).cutout is None
    finally:
        monkeypatch.delenv("CUTOUT_MODEL_PATH")
        get_settings.cache_clear()


@pytest.mark.parametrize(("colour", "light"), [((250, 250, 250, 255), True),
                                                ((20, 40, 160, 255), False)])  # fmt: skip
def test_logo_is_trimmed_and_light_logos_get_a_dark_chip(tmp_path, colour, light):
    source = tmp_path / "logo.png"
    image = Image.new("RGBA", (1000, 600), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle([300, 200, 700, 400], fill=colour)
    image.save(source)
    job = tmp_path / "job"
    job.mkdir()
    logo = photo.prepare_logo(source, job)
    assert logo == photo.PreparedLogo("logo.png", light=light)
    with Image.open(job / "logo.png") as out:
        assert out.size == (401, 201)  # transparent margin trimmed


def test_broken_logo_is_ignored(tmp_path):
    source = tmp_path / "logo.png"
    source.write_bytes(b"\x89PNG\r\n\x1a\n broken")
    assert photo.prepare_logo(source, tmp_path) is None


# --- Layouts with cutouts and logos ---------------------------------------------------------------


def _brand(tmp_path, **extra) -> templates.Brand:
    pair = fonts.pick_fonts("Poppins", "friendly")
    return templates.Brand("Chai Corner", Palette.from_brand("#7B3F00", "#F5DEB3"), pair,
                           fonts.stage_fonts(tmp_path, pair.families), "product.jpg",
                           **extra)  # fmt: skip


@pytest.mark.parametrize("layout", ["offer_burst", "poster", "showcase"])
def test_cutout_layouts_float_the_product(tmp_path, layout):
    copy = templates.PostCopy(headline="Masala chai", badge="20% OFF", cta="Visit")
    page = templates.build_post(layout, "brand", copy,
                                _brand(tmp_path, cutout="product-cutout.png"))  # fmt: skip
    assert 'class="cutout" src="product-cutout.png"' in page


def test_photos_are_cropped_around_the_product_and_logos_lead_the_name(tmp_path):
    brand = _brand(tmp_path, focus=(72.5, 40.0), logo="logo.png", logo_on_dark=True)
    page = templates.build_post("split", "brand", templates.PostCopy(headline="Hi"), brand)
    assert 'style="object-position:72.5% 40%"' in page
    assert '<span class="logo-chip on-dark "><img src="logo.png"' in page
    reel = templates.build_reel("kinetic", "brand", templates.ReelCopy("Hi", "Chai", "Visit"),
                                brand, seconds=8)  # fmt: skip
    assert "logo-end" in reel  # the end card shows the logo too


# --- Music --------------------------------------------------------------------------------------


@pytest.mark.parametrize("mood", music.MOODS)
def test_every_mood_synthesises_clean_audio_of_the_exact_length(mood):
    audio = music.synthesize(mood, 5, cues=[1.5, 3.0])
    assert audio.shape == (5 * music.SR, 2) and audio.dtype == np.float32
    assert np.isfinite(audio).all() and 0.5 < np.abs(audio).max() <= 0.9 + 1e-6
    assert np.abs(audio[-10:]).max() < 0.01  # faded out, no click at the end
    assert np.array_equal(audio, music.synthesize(mood, 5, cues=[1.5, 3.0]))  # deterministic


def test_tone_picks_a_mood():
    assert music.mood_for_tone("Premium, elegant") == "elegant"
    assert music.mood_for_tone("cosy cafe") == "chill"
    assert music.mood_for_tone("friendly") == "upbeat"


def test_music_is_muxed_under_the_video(tmp_path):
    video = render_mock_reel(tmp_path / "silent.mp4", "#7B3F00", "#F5DEB3")
    out = music.add_music(video, tmp_path / "reel.mp4", mood="chill", seconds=3, cues=[1.0])
    streams = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(out)],
        capture_output=True, text=True, check=True).stdout)["streams"]  # fmt: skip
    assert sorted(s["codec_type"] for s in streams) == ["audio", "video"]
    assert next(s for s in streams if s["codec_type"] == "audio")["codec_name"] == "aac"


def test_reel_slots_default_to_upbeat_music_and_accept_none():
    slots = {"layout": "kinetic", "scheme": "brand", "hook": "Chai time", "detail": "Masala chai",
             "cta": "Visit"}  # fmt: skip
    assert ReelLayoutOut(**slots).music == "upbeat"
    assert ReelLayoutOut(**slots, music="none").music == "none"


# --- Freeform animation presets -----------------------------------------------------------------


def test_freeform_reels_can_animate_with_presets_only():
    scene = ReelSceneOut(css="", body='<h1 id="hook" class="clip">Chai time</h1>',
                         timeline_js='words("#hook", 0.2); pulse("#hook", 2, 2);')  # fmt: skip
    page = html_media.build_reel_html(**scene.model_dump(), primary="#000000",
                                      secondary="#FFFFFF", font="Poppins", seconds=5)  # fmt: skip
    assert page.index("function enter(") < page.index('words("#hook", 0.2)')
    with pytest.raises(ValueError, match="presets"):
        ReelSceneOut(css="", body='<h1 class="clip">Chai</h1>', timeline_js="parseFloat(1)")


# --- Alternative layouts and visual QA ----------------------------------------------------------


def test_alternatives_skip_the_chosen_layout_and_vary_the_scheme(tmp_path):
    copy = templates.PostCopy(headline="Chai", cta="Visit")  # no offer: no offer_burst
    alts = templates.alternate_layouts("photo_hero", "brand", copy, _brand(tmp_path), 3)
    assert alts == [("split", "brand"), ("polaroid", "light"), ("frame", "dark")]
    cut = templates.alternate_layouts("split", "dark", copy, _brand(tmp_path, cutout="c.png"), 2)
    assert cut[0] == ("showcase", "dark")


needs_chrome = pytest.mark.skipif(
    not shutil.which(get_settings().chrome_binary), reason="chrome-headless-shell not installed"
)
PAGE = """<!doctype html><html><head><style>
html, body, #stage {{ width: 1080px; height: 1080px; margin: 0; }}
#stage {{ position: relative; background: #FFFFFF; font: 60px sans-serif; color: #111111; }}
p {{ position: absolute; margin: 0; }}
{css}</style></head><body><div id="stage">{body}</div></body></html>"""


def _audit(tmp_path, body: str, css: str = "") -> list[str]:
    (tmp_path / "index.html").write_text(PAGE.format(css=css, body=body), encoding="utf-8")
    return visual_qa.audit_page(tmp_path, (1080, 1080))


@needs_chrome
def test_audit_passes_a_clean_page(tmp_path):
    assert _audit(tmp_path, '<p style="left:60px;top:60px">Masala chai</p>'
                            '<p style="left:60px;top:300px">Visit today</p>') == []  # fmt: skip


@needs_chrome
@pytest.mark.parametrize(
    ("body", "problem"),
    [
        ('<p style="left:900px;top:60px">Masala chai</p>', "runs off the canvas"),
        ('<p style="left:60px;top:60px">Masala chai</p><p style="left:80px;top:70px">Visit</p>',
         "overlaps"),
        ('<p style="left:60px;top:60px;font-size:12px">Terms apply</p>', "too small"),
        ('<p style="left:60px;top:60px;color:#EEEEEE">Masala chai</p>', "too little contrast"),
    ],
    ids=["off-canvas", "overlap", "tiny", "contrast"],
)  # fmt: skip
def test_audit_finds_broken_text(tmp_path, body, problem):
    problems = _audit(tmp_path, body)
    assert any(problem in p for p in problems), problems
    assert not (tmp_path / "__audit.html").exists()


def test_blank_image_is_reported(tmp_path):
    Image.new("RGB", (100, 100), (120, 60, 0)).save(tmp_path / "flat.png")
    assert visual_qa.blank_problems(tmp_path / "flat.png")
    image = Image.new("RGB", (100, 100), (120, 60, 0))
    ImageDraw.Draw(image).text((10, 40), "Chai", fill=(255, 255, 255))
    image.save(tmp_path / "text.png")
    assert visual_qa.blank_problems(tmp_path / "text.png") == []
