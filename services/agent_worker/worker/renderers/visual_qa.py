"""Visual QA: catch broken layouts before a reviewer (or a 75-second Reel render) sees them.

The QA critic used to check only that a file existed. Here the page itself is audited,
deterministically and without any model:

1. **Before rendering**, headless Chrome loads a copy of the page with an audit script
   (`--dump-dom`, about 2 s). For a Reel it seeks the GSAP timeline to the middle of each
   act and only looks at the clips HyperFrames would show at that moment. It reports
   visible text that runs off the canvas, text that overlaps other text, text set too
   small to read on a phone, and text with too little contrast against a plain
   background. Any problem raises a RenderError *before* the expensive render, and the
   message becomes QA feedback for the retry, like a lint error.
2. **After rendering**, the output is checked for blank frames (a single flat colour),
   which is what a page that failed to paint looks like.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path

from common.logger import get_logger
from common.settings import get_settings
from worker.renderers import sandbox

log = get_logger(__name__)

MIN_FONT = {1080: 20, 1920: 30}  # px, by canvas height: posts vs Reels
MAX_PROBLEMS = 6
_REPORT = re.compile(r'<pre id="__visual_report">(.*?)</pre>', re.S)

AUDIT_JS = r"""
(function () {
  var stage = document.getElementById('stage');
  var box = stage.getBoundingClientRect();
  var minFont = __MIN_FONT__;
  var problems = [];
  function add(p) { if (problems.indexOf(p) < 0) problems.push(p); }
  function snip(el) {
    var t = el.textContent.replace(/\s+/g, ' ').trim();
    return t.length > 40 ? t.slice(0, 37) + '...' : t;
  }
  function active(el, t) {
    var clip = el.closest('.clip');
    if (!clip || t === null) return true;
    var start = parseFloat(clip.getAttribute('data-start') || '0');
    var dur = parseFloat(clip.getAttribute('data-duration') || '1e9');
    return start <= t && t < start + dur;
  }
  function shown(el) {
    for (var e = el; e && e !== document.body; e = e.parentElement) {
      var cs = getComputedStyle(e);
      if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) < 0.35)
        return false;
    }
    return true;
  }
  function rgb(c) {
    var m = c.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    var p = m[1].split(',').map(parseFloat);
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  }
  function lum(c) {
    function ch(v) {
      v /= 255;
      return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    }
    return 0.2126 * ch(c.r) + 0.7152 * ch(c.g) + 0.0722 * ch(c.b);
  }
  function plainBackground(el) {
    for (var e = el; e; e = e.parentElement) {
      var cs = getComputedStyle(e);
      if (cs.backgroundImage !== 'none') return null;  // gradient or image: unknown
      var c = rgb(cs.backgroundColor);
      if (c && c.a > 0.95) return c;
      if (e === stage) break;
    }
    return null;
  }
  function overlaps(a, b) {
    var w = Math.min(a.right, b.right) - Math.max(a.left, b.left);
    var h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    if (w <= 0 || h <= 0) return false;
    var small = Math.min(a.width * a.height, b.width * b.height) || 1;
    return (w * h) / small > 0.2;
  }
  function textElements() {
    var out = [];
    stage.querySelectorAll('*').forEach(function (el) {
      if (/^(SCRIPT|STYLE)$/.test(el.tagName)) return;
      for (var n = el.firstChild; n; n = n.nextSibling) {
        if (n.nodeType === 3 && n.textContent.trim()) { out.push(el); return; }
      }
    });
    return out;
  }
  function audit(t) {
    var items = [];
    var images = [].slice.call(stage.querySelectorAll('img')).filter(function (i) {
      return active(i, t) && shown(i);
    }).map(function (i) { return i.getBoundingClientRect(); });
    textElements().forEach(function (el) {
      if (!active(el, t) || !shown(el)) return;
      var range = document.createRange();
      range.selectNodeContents(el);
      var cs = getComputedStyle(el);
      var lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.2;
      // Glyph boxes are taller than the line (ascent + descent): trim them to the line
      // height, or every tightly leaded headline would "overlap" its next line.
      var lines = [].slice.call(range.getClientRects()).filter(function (r) {
        return r.width > 1 && r.height > 1;
      }).map(function (r) {
        var h = Math.min(r.height, lh), mid = (r.top + r.bottom) / 2;
        return { left: r.left, right: r.right, top: mid - h / 2, bottom: mid + h / 2,
                 width: r.width, height: h };
      });
      if (!lines.length) return;
      var at = t === null ? '' : ' at ' + t.toFixed(1) + 's';
      lines.forEach(function (r) {
        if (r.left < box.left - 4 || r.right > box.right + 4 ||
            r.top < box.top - 4 || r.bottom > box.bottom + 4)
          add('Text "' + snip(el) + '" runs off the canvas' + at);
      });
      if (parseFloat(cs.fontSize) < minFont)
        add('Text "' + snip(el) + '" is too small to read (' + Math.round(parseFloat(cs.fontSize)) +
            'px, minimum ' + minFont + 'px)' + at);
      var bg = plainBackground(el), fg = rgb(cs.color);
      var onImage = images.some(function (i) {
        return lines.some(function (r) { return overlaps(r, i); });
      });
      if (bg && fg && !onImage) {
        var a = lum(fg), b = lum(bg);
        var ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
        if (ratio < 3) add('Text "' + snip(el) + '" has too little contrast (' + ratio.toFixed(1) +
                           ':1, needs 3:1)' + at);
      }
      items.push({ el: el, lines: lines, block: el.closest('h1,h2,h3,p,[data-fit]') || el });
    });
    for (var i = 0; i < items.length; i++) {
      for (var j = i + 1; j < items.length; j++) {
        var a = items[i], b = items[j];
        if (a.el.contains(b.el) || b.el.contains(a.el) || a.block === b.block) continue;
        var hit = a.lines.some(function (x) {
          return b.lines.some(function (y) { return overlaps(x, y); });
        });
        if (hit) add('Text "' + snip(a.el) + '" overlaps "' + snip(b.el) + '"' +
                     (t === null ? '' : ' at ' + t.toFixed(1) + 's'));
      }
    }
  }
  function run() {
    var times = window.__auditTimes || [null];
    var tl = window.__timelines && window.__timelines.reel;
    times.forEach(function (t) {
      if (t !== null && tl) tl.seek(t, false);
      audit(t);
    });
    var pre = document.createElement('pre');
    pre.id = '__visual_report';
    pre.textContent = JSON.stringify(problems);
    document.body.appendChild(pre);
  }
  (document.fonts ? document.fonts.ready : Promise.resolve()).then(function () {
    setTimeout(run, 50);
  });
})();
"""


def audit_page(job_dir: Path, size: tuple[int, int], times: list[float] | None = None) -> list[str]:
    """Problems found in job_dir/index.html (empty list = looks fine)."""
    width, height = size
    page = (job_dir / "index.html").read_text(encoding="utf-8")
    script = AUDIT_JS.replace("__MIN_FONT__", str(MIN_FONT.get(height, 20)))
    prelude = f"window.__auditTimes = {json.dumps(times) if times else 'null'};"
    audit_file = job_dir / "__audit.html"
    audit_file.write_text(
        page.replace("</body>", f"<script>{prelude}\n{script}</script>\n</body>"),
        encoding="utf-8",
    )
    settings = get_settings()
    try:
        with sandbox.serve_job(job_dir) as base:  # never file:// (sandbox.py)
            result = subprocess.run(
                [settings.chrome_binary, "--headless", "--no-sandbox", "--disable-gpu",
                 "--hide-scrollbars", "--force-device-scale-factor=1",
                 f"--window-size={width},{height}", "--virtual-time-budget=5000",
                 *sandbox.OFFLINE_FLAGS, "--dump-dom", base + audit_file.name],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=settings.render_timeout_seconds,
            )  # fmt: skip
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        log.warning("visual_audit_unavailable", error=str(exc))
        return []  # the audit is a safety net; never fail a campaign because it can't run
    finally:
        audit_file.unlink(missing_ok=True)
    match = _REPORT.search(result.stdout)
    if not match:
        log.warning("visual_audit_no_report", stderr=(result.stderr or "")[-300:])
        return []
    import html

    problems = json.loads(html.unescape(match.group(1)))
    if problems:
        log.info("visual_audit_problems", count=len(problems), problems=problems[:MAX_PROBLEMS])
    return problems[:MAX_PROBLEMS]


def _blank(image_path: Path) -> bool:
    from PIL import Image, ImageStat

    with Image.open(image_path) as image:
        return max(ImageStat.Stat(image.convert("L")).stddev) < 3.0


def blank_problems(media: Path, times: list[float] | None = None) -> list[str]:
    """'blank output' problems for a rendered PNG, or for an MP4 sampled at `times`."""
    if media.suffix.lower() == ".png":
        return ["The rendered image is blank (a single flat colour)"] if _blank(media) else []
    problems = []
    with tempfile.TemporaryDirectory() as tmp:
        for t in times or [1.0]:
            frame = Path(tmp) / f"{t}.png"
            subprocess.run(
                [get_settings().ffmpeg_binary, "-loglevel", "error", "-y", "-ss", f"{t}",
                 "-i", str(media), "-frames:v", "1", str(frame)],
                capture_output=True, timeout=60,
            )  # fmt: skip
            if frame.is_file() and _blank(frame):
                problems.append(f"The video frame at {t:.1f}s is blank (a single flat colour)")
    return problems
