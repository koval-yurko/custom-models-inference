"""Key check and CORS for the engine on a Mac, where no API Gateway or CORS proxy sits in front of it (LOCAL_API_KEY).
Pure ASGI, because BaseHTTPMiddleware does not see WebSocket scopes. Same rules as infra/modules/cors-proxy."""
import hmac
import json

CORS = {
    "access-control-allow-origin": "*",
    "access-control-allow-methods": "GET, POST, OPTIONS",
    "access-control-allow-headers": "content-type, x-api-key, authorization",
    "access-control-max-age": "600",
}
OPEN_PATHS = ("/health", "/ping")


def client_key(headers) -> str:
    """x-api-key, else the value of Authorization: Bearer or Token."""
    key = headers.get("x-api-key") or ""
    if not key:
        scheme, _, value = (headers.get("authorization") or "").partition(" ")
        key = value.strip() if scheme.lower() in ("bearer", "token") else ""
    return key


class KeyCheck:
    def __init__(self, app, api_key: str):
        self.app, self.api_key = app, api_key

    def ok(self, scope) -> bool:
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        key = client_key(headers)
        # An empty configured key must never allow all.
        return bool(self.api_key) and bool(key) and hmac.compare_digest(key.encode(), self.api_key.encode())

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            if self.ok(scope):
                return await self.app(scope, receive, send)
            await receive()  # websocket.connect
            return await send({"type": "websocket.close", "code": 1008})
        if scope["type"] != "http":  # lifespan
            return await self.app(scope, receive, send)

        async def cors_send(message):
            if message["type"] == "http.response.start":
                have = {k.lower() for k, _ in message["headers"]}
                message = {**message, "headers": list(message["headers"]) + [
                    (k.encode(), v.encode()) for k, v in CORS.items() if k.encode() not in have]}
            await send(message)

        if scope["method"] == "OPTIONS":
            return await self.respond(cors_send, 204, b"")
        if scope["method"] == "GET" and scope["path"] in OPEN_PATHS or self.ok(scope):
            return await self.app(scope, receive, cors_send)
        await self.respond(cors_send, 401, json.dumps({"error": "unauthorized"}).encode())

    @staticmethod
    async def respond(send, status, body):
        headers = [(b"content-length", str(len(body)).encode())]
        if body:
            headers.append((b"content-type", b"application/json"))
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
