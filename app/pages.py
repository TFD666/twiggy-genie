"""The web pages and the security headers. The pages are plain files in app/static."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

STATIC = Path(__file__).parent / "static"

# Only our own files run. No inline script or style, and the browser itself refuses innerHTML.
CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self'",
        "connect-src 'self'",
        "base-uri 'none'",
        "form-action 'none'",  # every form is sent by JavaScript
        "frame-ancestors 'none'",
        "require-trusted-types-for 'script'",
    ]
)

router = APIRouter(include_in_schema=False)


@router.get("/")
def get_start_page() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@router.get("/app")
def get_app_page() -> FileResponse:
    return FileResponse(STATIC / "app.html")


@router.get("/privacy")
def get_privacy_page() -> FileResponse:
    return FileResponse(STATIC / "privacy.html")


def headers_for(path: str) -> dict[str, str]:
    headers = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "same-origin",
        "Permissions-Policy": "camera=(), geolocation=(self), microphone=(self)",
        "Cache-Control": "no-cache",  # a new release must not run with old scripts
    }
    if not path.startswith("/docs") and path != "/redoc":  # FastAPI's own pages load from a CDN
        headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    return headers


class SecurityHeaders:
    """Adds the headers to every response, without buffering event streams."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in headers_for(scope["path"]).items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)
