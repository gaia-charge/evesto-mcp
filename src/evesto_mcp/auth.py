"""Static bearer-token check for the HTTP transport."""

import hashlib
import hmac

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


def _digest(value: str) -> bytes:
    # Comparing fixed-length digests keeps the comparison time independent of the token length.
    return hashlib.sha256(value.encode()).digest()


class BearerAuthMiddleware:
    """Rejects every HTTP request whose `Authorization` header is not `Bearer <token>`.

    Lifespan events pass through untouched so the wrapped app can start and stop its session manager.
    """

    def __init__(self, app: ASGIApp, token: str) -> None:
        if not token:
            raise ValueError("BearerAuthMiddleware needs a non-empty token")
        self.app = app
        self._expected = _digest(token)

    def _authorized(self, scope: Scope) -> bool:
        for name, value in scope.get("headers", []):
            if name == b"authorization":
                scheme, _, credentials = value.decode("latin-1").partition(" ")
                if scheme.lower() != "bearer" or not credentials.strip():
                    return False
                return hmac.compare_digest(_digest(credentials.strip()), self._expected)
        return False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan" or self._authorized(scope):
            await self.app(scope, receive, send)
            return

        if scope["type"] == "http":
            response = JSONResponse(
                {"error": "unauthorized", "error_description": "Missing or invalid bearer token"},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="evesto-mcp"'},
            )
            await response(scope, receive, send)
            return

        # Any other connection type (e.g. websocket) is closed without being served.
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
