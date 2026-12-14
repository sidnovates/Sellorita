"""Vendor the brand fonts the renderers use into the worker package.

Usage:  python scripts/vendor_fonts.py        (needs `npm` on PATH, network access)

Why vendored files instead of system fonts: the worker image only has Liberation/Noto, so
a shop that picked "Poppins" silently rendered in an Arial lookalike. Fontsource
(https://fontsource.org) publishes Google Fonts as npm packages, all under the SIL Open
Font License, which allows bundling. We copy only the weights the templates use and only
the Latin, Latin Extended (has the rupee sign) and Devanagari subsets, so the whole set
stays around 1-2 MB, and write `fonts.json` (file + unicode-range per face) for
`worker/renderers/fonts.py`. Renders load the files by relative path, so they never need
the network, on Windows dev machines as much as in the worker image.

Re-run after changing FAMILIES below; commit the result.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "services" / "agent_worker" / "worker" / "assets" / "fonts"
SUBSETS = ("latin", "latin-ext", "devanagari")

# family -> (fontsource package, version, category, weights)
FAMILIES: dict[str, tuple[str, str, str, tuple[int, ...]]] = {
    "Poppins": ("poppins", "5.3.1", "sans-serif", (400, 600, 800)),
    "Inter": ("inter", "5.3.2", "sans-serif", (400, 600, 800)),
    "Montserrat": ("montserrat", "5.3.1", "sans-serif", (500, 800)),
    "Nunito": ("nunito", "5.3.1", "sans-serif", (400, 800)),
    "Space Grotesk": ("space-grotesk", "5.3.1", "sans-serif", (500, 700)),
    "Baloo 2": ("baloo-2", "5.3.1", "display", (500, 800)),
    "Anton": ("anton", "5.3.1", "display", (400,)),
    "Bebas Neue": ("bebas-neue", "5.3.1", "display", (400,)),
    "Playfair Display": ("playfair-display", "5.3.1", "serif", (700, 900)),
    "DM Serif Display": ("dm-serif-display", "5.3.1", "serif", (400,)),
    "Caveat": ("caveat", "5.3.1", "handwriting", (700,)),
}

_FACE = re.compile(
    r"src:\s*url\(\./files/(?P<file>[^)]+?\.woff2)\).*?unicode-range:\s*(?P<range>[^;]+);",
    re.S,
)


def _pack(package: str, version: str, workdir: Path) -> Path:
    npm = shutil.which("npm") or "npm"
    name = subprocess.run(
        [npm, "pack", f"@fontsource/{package}@{version}", "--silent"],
        cwd=workdir, check=True, capture_output=True, text=True,
    ).stdout.strip().splitlines()[-1]  # fmt: skip
    target = workdir / package
    with tarfile.open(workdir / name) as tar:
        tar.extractall(target, filter="data")
    return target / "package"


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    manifest: dict[str, dict] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for family, (package, version, category, weights) in FAMILIES.items():
            src = _pack(package, version, Path(tmp))
            dest = OUT / package
            dest.mkdir()
            shutil.copyfile(src / "LICENSE", dest / "OFL.txt")
            faces = []
            for weight in weights:
                css = (src / f"{weight}.css").read_text(encoding="utf-8")
                files = []
                for match in _FACE.finditer(css):
                    file = match["file"]
                    if not any(f"-{subset}-{weight}-normal" in file for subset in SUBSETS):
                        continue
                    shutil.copyfile(src / "files" / file, dest / file)
                    files.append({"file": f"{package}/{file}", "unicode_range": match["range"]})
                if not files:
                    raise SystemExit(f"{family} {weight}: no woff2 for {SUBSETS}")
                faces.append({"weight": weight, "files": files})
            manifest[family] = {"package": f"@fontsource/{package}@{version}",
                                "category": category, "faces": faces}  # fmt: skip
            print(f"{family}: {', '.join(map(str, weights))}")
    manifest_text = json.dumps(manifest, indent=1) + "\n"
    (OUT / "fonts.json").write_text(manifest_text, encoding="utf-8", newline="\n")
    size = sum(p.stat().st_size for p in OUT.rglob("*.woff2"))
    print(f"wrote {OUT} ({size / 1024:.0f} KiB of woff2)")


if __name__ == "__main__":
    main()
