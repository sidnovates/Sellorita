"""Product photo preparation: orient, size, grade, cut out the product, find its focus.

Shop owners upload phone photos: sideways (EXIF rotation), 4000 px wide, a little flat,
and with the product somewhere off-centre on a cluttered counter. Before a layout uses
one, this module:

1. applies the EXIF rotation and downsizes to at most 1600 px (Chrome and HyperFrames
   then decode a small file on every frame instead of a 12 MP one);
2. grades it gently (a touch more contrast, colour and sharpness: phone photos are
   tuned to look natural, ads are tuned to pop);
3. cuts the product out with a small background-removal network (U^2-Net "silueta",
   ONNX on CPU, about a second) when the result looks clean. Layouts then float the
   product on the brand colours with a soft shadow, which reads as a designed ad rather
   than a snapshot. A cutout that looks wrong (tiny, everything, or fuzzy) is dropped and
   the layouts use the photo as before;
4. finds the product's centre from the same mask, so `object-position` keeps it in frame
   when a layout crops the photo to a circle or a narrow panel.

Everything degrades instead of failing: no model file -> no cutout; a file Pillow cannot
read -> it is passed through untouched. A campaign never fails because of a photo.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from common.logger import get_logger
from common.settings import get_settings

log = get_logger(__name__)

MAX_SIDE = 1600
CUTOUT_MAX_SIDE = 1200
MODEL_SIDE = 320  # U^2-Net family input size
# A usable cutout covers a sensible share of the photo and has a mostly crisp edge.
MIN_SUBJECT, MAX_SUBJECT = 0.04, 0.88
MAX_FUZZY = 0.35  # half-transparent pixels relative to the subject area


@dataclass(frozen=True)
class PreparedLogo:
    file: str  # logo.png in the job folder
    light: bool  # mostly light pixels: show it on a dark chip, or it disappears


@dataclass(frozen=True)
class PreparedPhoto:
    photo: str  # file name in the job folder
    cutout: str | None = None  # transparent PNG of just the product, if it looked clean
    focus: tuple[float, float] = (50.0, 50.0)  # product centre, % of width/height


def prepare_product_photo(source: Path, job_dir: Path) -> PreparedPhoto:
    """Turn the downloaded original into product.jpg (+ product-cutout.png) in job_dir."""
    try:
        from PIL import Image, ImageEnhance, ImageOps
    except ImportError:  # pragma: no cover - Pillow is a worker dependency
        return _passthrough(source, job_dir)

    try:
        with Image.open(source) as opened:
            image = ImageOps.exif_transpose(opened)
            image.load()
    except Exception as exc:  # not an image Pillow understands: keep the original bytes
        log.warning("photo_unreadable", error=str(exc))
        return _passthrough(source, job_dir)

    has_alpha = image.mode in ("RGBA", "LA") or "transparency" in image.info
    rgba = image.convert("RGBA")
    rgba.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)

    flat = Image.new("RGB", rgba.size, (255, 255, 255))
    flat.paste(rgba, mask=rgba.getchannel("A"))
    graded = ImageEnhance.Contrast(flat).enhance(1.06)
    graded = ImageEnhance.Color(graded).enhance(1.12)
    graded = ImageEnhance.Sharpness(graded).enhance(1.15)
    graded.save(job_dir / "product.jpg", quality=90, optimize=True)

    if has_alpha:  # the owner already uploaded a transparent product shot
        alpha = rgba.getchannel("A")
    else:
        alpha = _predict_alpha(graded)
    if alpha is None:
        return PreparedPhoto("product.jpg")

    focus = _focus(alpha)
    if not _clean(alpha):
        log.info("cutout_rejected", focus=focus)
        return PreparedPhoto("product.jpg", focus=focus)

    cut = graded.convert("RGBA")
    cut.putalpha(alpha)
    box = alpha.point(lambda a: 255 if a > 24 else 0).getbbox()
    if box:
        pad = int(max(cut.size) * 0.02)
        box = (max(0, box[0] - pad), max(0, box[1] - pad),
               min(cut.width, box[2] + pad), min(cut.height, box[3] + pad))  # fmt: skip
        cut = cut.crop(box)
    cut.thumbnail((CUTOUT_MAX_SIDE, CUTOUT_MAX_SIDE), Image.Resampling.LANCZOS)
    cut.save(job_dir / "product-cutout.png", optimize=True)
    log.info("cutout_ready", focus=focus, size=cut.size)
    return PreparedPhoto("product.jpg", "product-cutout.png", focus)


def prepare_logo(source: Path, job_dir: Path) -> PreparedLogo | None:
    """logo.png: oriented, trimmed to its visible pixels, at most 600 px."""
    try:
        from PIL import Image, ImageOps, ImageStat

        with Image.open(source) as opened:
            logo = ImageOps.exif_transpose(opened).convert("RGBA")
    except Exception as exc:  # a broken logo must not fail the campaign
        log.warning("logo_unusable", error=str(exc))
        return None
    alpha = logo.getchannel("A")
    # Only a logo drawn on transparency can vanish on a white chip; a JPEG logo brings
    # its own background.
    has_transparency = ImageStat.Stat(alpha).extrema[0][0] < 250
    box = alpha.point(lambda a: 255 if a > 8 else 0).getbbox()
    if box:
        logo = logo.crop(box)
    logo.thumbnail((600, 600), Image.Resampling.LANCZOS)
    logo.save(job_dir / "logo.png", optimize=True)
    # Mean brightness of the visible pixels (alpha-weighted).
    gray = logo.convert("L")
    weights = logo.getchannel("A")
    total = sum(weights.getdata()) or 1
    mean = sum(g * a for g, a in zip(gray.getdata(), weights.getdata(), strict=True)) / total
    return PreparedLogo("logo.png", light=has_transparency and mean > 200)


def _passthrough(source: Path, job_dir: Path) -> PreparedPhoto:
    name = f"product{source.suffix.lower() or '.jpg'}"
    if source.resolve() != (job_dir / name).resolve():
        shutil.copyfile(source, job_dir / name)
    return PreparedPhoto(name)


@lru_cache
def _session(model_path: str) -> Any | None:
    if not model_path or not Path(model_path).is_file():
        log.info("cutout_model_missing", path=model_path)
        return None
    try:
        import onnxruntime as ort
    except ImportError:  # pragma: no cover - a worker dependency
        return None
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2  # the pod has 2 CPUs and also runs Chrome
    options.log_severity_level = 3
    return ort.InferenceSession(model_path, options, providers=["CPUExecutionProvider"])


def _predict_alpha(rgb: Any) -> Any | None:
    """U^2-Net saliency mask as an 'L' image the size of `rgb`, or None."""
    settings = get_settings()
    if not settings.photo_cutout:
        return None
    session = _session(settings.cutout_model_path)
    if session is None:
        return None
    import numpy as np
    from PIL import Image

    small = rgb.resize((MODEL_SIDE, MODEL_SIDE), Image.Resampling.LANCZOS)
    x = np.asarray(small, dtype=np.float32)
    x = x / max(float(x.max()), 1e-6)
    x = (x - np.array([0.485, 0.456, 0.406], np.float32)) / np.array(
        [0.229, 0.224, 0.225], np.float32
    )
    x = x.transpose(2, 0, 1)[None]
    try:
        out = session.run(None, {session.get_inputs()[0].name: x})[0][0, 0]
    except Exception as exc:
        log.warning("cutout_failed", error=str(exc))
        return None
    lo, hi = float(out.min()), float(out.max())
    mask = (out - lo) / max(hi - lo, 1e-6)
    alpha = Image.fromarray((mask * 255).astype(np.uint8), "L")
    return alpha.resize(rgb.size, Image.Resampling.LANCZOS)


def _clean(alpha: Any) -> bool:
    hist = alpha.histogram()
    total = sum(hist)
    subject = sum(hist[128:]) / total
    fuzzy = sum(hist[38:217]) / total
    return MIN_SUBJECT <= subject <= MAX_SUBJECT and fuzzy <= MAX_FUZZY * max(subject, 1e-6)


def _focus(alpha: Any) -> tuple[float, float]:
    """Alpha-weighted centre of the subject, in % (50, 50 if there is no subject)."""
    import numpy as np

    a = np.asarray(alpha, dtype=np.float32)
    weight = float(a.sum())
    if weight < 1:
        return (50.0, 50.0)
    ys, xs = np.indices(a.shape)
    cx = float((xs * a).sum() / weight) / max(a.shape[1] - 1, 1) * 100
    cy = float((ys * a).sum() / weight) / max(a.shape[0] - 1, 1) * 100
    return (round(cx, 1), round(cy, 1))
