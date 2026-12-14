"""Request middleware: request IDs and one structured access-log line per request.

Every request gets a `request_id` (reused from an incoming `X-Request-ID` header, e.g.
set by nginx, or generated). It is bound to the logging context, so every log line
written while handling the request carries it, and it is returned in the response
header so a user-reported error can be found in Kibana.

The access line logs `route` as the *template* (`/api/v1/shops/{shop_id}`), not the raw
path, so Kibana can aggregate request rate and latency per endpoint.
"""

from __future__ import annotations

import re
import time
import uuid

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from common.logger import bind_context, clear_context, get_logger

log = get_logger("app.access")

# K8s probes hit these every few seconds; log them at DEBUG to keep INFO logs useful.
_QUIET_PATHS = frozenset({"/api/v1/healthz", "/api/v1/readyz"})

# Cap bodies before JSON/multipart parsing so one large request cannot OOM the 512Mi pod.
DEFAULT_MAX_BODY_BYTES = 1 * 1024 * 1024  # 1 MiB for JSON/form endpoints
UPLOAD_MAX_BODY_BYTES = 12 * 1024 * 1024  # 12 MiB for 10 MB image uploads + multipart headers
_UPLOAD_PATH = re.compile(r"^/api/v1/shops/[^/]+/assets$")


def max_body_bytes_for(method: str, path: str) -> int:
    if method == "POST" and _UPLOAD_PATH.match(path):
        return UPLOAD_MAX_BODY_BYTES
    return DEFAULT_MAX_BODY_BYTES


def _content_length(scope: Scope) -> int | None:
    for name, value in scope.get("headers", ()):
        if name.lower() == b"content-length":
            return int(value)
    return None


class BodySizeLimitMiddleware:
    """Reject oversized requests before FastAPI buffers or parses the body.

    Checks Content-Length up front and counts streamed bytes in `receive()` so chunked
    requests without Content-Length cannot bypass the cap.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = max_body_bytes_for(scope.get("method", ""), scope.get("path", ""))
        try:
            declared = _content_length(scope)
        except ValueError:
            resp = JSONResponse({"detail": "Invalid Content-Length header"}, status_code=400)
            await resp(scope, receive, send)
            return

        if declared is not None and declared > limit:
            resp = JSONResponse(
                {"detail": f"Request body exceeds {limit} byte limit"}, status_code=413
            )
            await resp(scope, receive, send)
            return

        received = 0
        too_large = False
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received, too_large
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    too_large = True
                    return {"type": "http.disconnect"}
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            if too_large and not response_started:
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        await self.app(scope, limited_receive, tracked_send)
        if too_large and not response_started:
            resp = JSONResponse(
                {"detail": f"Request body exceeds {limit} byte limit"}, status_code=413
            )
            await resp(scope, receive, send)


def route_template(scope: dict) -> str:
    """Full route template for the matched endpoint, e.g. `/api/v1/shops/{shop_id}`.

    With nested routers, the matched route object only knows its own path
    (`/shops/{shop_id}`), so the router prefix is recovered from the real request path.
    Unmatched requests (404 scans like `/wp-admin`) are grouped under one value, so
    random URLs cannot create unbounded distinct values in Elasticsearch.
    """
    path: str = scope["path"]
    template = getattr(scope.get("route"), "path", None)
    if template is None:
        return "<unmatched>"
    params = {k: str(v) for k, v in scope.get("path_params", {}).items()}
    try:
        rendered = template.format(**params)
    except (KeyError, IndexError, ValueError):
        return template
    if path.endswith(rendered):
        return path[: len(path) - len(rendered)] + template
    return template


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",  # never guess a JSON reply is HTML
    "X-Frame-Options": "DENY",  # no page may frame the API (clickjacking)
    "Referrer-Policy": "strict-origin-when-cross-origin",
}


def install_request_logging(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_logging(request: Request, call_next) -> Response:
        clear_context()  # never leak context from a previous request on this worker
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        bind_context(request_id=request_id)
        start = time.perf_counter()

        try:
            response = await call_next(request)
        except Exception:
            log.exception(
                "http_request_failed",
                method=request.method,
                path=request.url.path,
                duration_ms=round((time.perf_counter() - start) * 1000),
            )
            response = JSONResponse(
                {"detail": "Internal server error", "request_id": request_id}, status_code=500
            )

        fields = {
            "method": request.method,
            "route": route_template(request.scope),
            "status_code": response.status_code,
            "duration_ms": round((time.perf_counter() - start) * 1000),
        }
        if request.url.path in _QUIET_PATHS and response.status_code < 400:
            log.debug("http_request", **fields)
        else:
            log.info("http_request", **fields)

        response.headers["X-Request-ID"] = request_id
        # The API is reached directly through the K8s ingress (not via the frontend's
        # nginx), so it sets its own browser-safety headers. No CSP here: the
        # interactive docs (/api/v1/docs) load Swagger UI from a CDN.
        response.headers.update(SECURITY_HEADERS)
        clear_context()
        return response
