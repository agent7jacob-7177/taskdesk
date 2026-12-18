"""App-wide Content-Security-Policy (task 997, docs/ATTACHMENTS_PLAN.md section 3).

A pure ASGI middleware, not BaseHTTPMiddleware: it only wraps ``send`` and adds the header to the
``http.response.start`` message, so streaming and Range responses pass through untouched. A response that already
carries its own Content-Security-Policy (the attachment file routes, the wiki SVGs) keeps it.
"""

CSP = ("default-src 'self'; img-src 'self'; media-src 'self'; object-src 'none'; frame-ancestors 'none'; "
       "base-uri 'none'; form-action 'self'; style-src 'self' 'unsafe-inline'")
_NAME = b"content-security-policy"
_VALUE = CSP.encode("latin-1")


class CSPMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_csp(message):
            if message["type"] == "http.response.start":
                headers = message.get("headers") or []
                if not any(name.lower() == _NAME for name, _ in headers):
                    message = {**message, "headers": [*headers, (_NAME, _VALUE)]}
            await send(message)

        await self.app(scope, receive, send_with_csp)
