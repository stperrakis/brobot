"""Security headers, and protection against requests forged by other websites."""
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse

_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                               "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
                               "form-action 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
MAX_BODY = 64 * 1024


class SecurityMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in _HEADERS.items():
                    headers[name] = value
            await send(message)

        headers = Headers(scope=scope)
        if scope["method"] not in {"GET", "HEAD"}:
            # Browsers only let our own pages send this custom header.
            if headers.get("x-requested-with") != "brobot":
                return await JSONResponse({"detail": "Forbidden"}, 403)(
                    scope, receive, send_with_headers)
            length = headers.get("content-length", "")
            if "transfer-encoding" in headers or (length and int(length) > MAX_BODY):
                return await JSONResponse({"detail": "Request too large"}, 413)(
                    scope, receive, send_with_headers)
        await self.app(scope, receive, send_with_headers)
