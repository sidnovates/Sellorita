"""The render sandbox: what a page under headless Chrome may load.

Pages can contain LLM-written HTML/CSS/JS (VISUAL_MODE=freeform), so they are treated as
hostile. Two pieces, used for every page Chrome opens (post screenshots, the visual-QA
audit) and, via HyperFrames' own local server, for Reels:

* `serve_job()` serves ONE job folder over http://127.0.0.1:<free port>/. Opening the
  page as a file:// URL let `<img src="/etc/passwd">` or `../../secret.png` read any file
  in the pod into the rendered PNG (finding M7), and a CSP cannot stop that: for file://
  pages Chrome's 'self' matches no file at all, not even the page's own photo. Over
  HTTP, every path, absolute or `..`, resolves inside the job folder or is a 404.
* `csp_meta()` is the page's Content-Security-Policy: only same-origin files, no
  connections (fetch/XHR/WebSocket/beacon), no frames, no plugins, no form posts. It
  holds however the model obfuscates a URL or a call (finding M6), because the browser
  enforces it, not a regex.
"""

from __future__ import annotations

import contextlib
import functools
import threading
from collections.abc import Iterator
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class _JobFolderHandler(SimpleHTTPRequestHandler):
    """Static files from one folder. `translate_path` already drops `..` and drive
    letters; directory listings are refused so a page cannot enumerate the job."""

    def list_directory(self, path):  # type: ignore[override]
        self.send_error(404)
        return None

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass  # Chrome's requests are not worth a log line each


@contextlib.contextmanager
def serve_job(job_dir: Path) -> Iterator[str]:
    """Serve job_dir on 127.0.0.1 (a free port) for as long as the block runs; yields
    the base URL ending in '/'."""
    handler = functools.partial(_JobFolderHandler, directory=str(job_dir))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, name="render-sandbox", daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()


# Chrome flags for a sandboxed page: no host name resolves, and anything but our own
# loopback server would have to go through a proxy that does not exist.
OFFLINE_FLAGS = (
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
    "--proxy-server=http://127.0.0.1:0",
    "--proxy-bypass-list=127.0.0.1",
)


def csp_meta(*, allow_scripts: bool) -> str:
    script_src = "'self' 'unsafe-inline'" if allow_scripts else "'none'"
    policy = (
        "default-src 'self'; "
        f"script-src {script_src}; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "font-src 'self' data:; "
        "media-src 'self' data: blob:; "
        "connect-src 'none'; "
        "frame-src 'none'; "
        "worker-src 'none'; "
        "object-src 'none'; "
        "base-uri 'none'; "
        "form-action 'none'"
    )
    return f'<meta http-equiv="Content-Security-Policy" content="{policy}">'
