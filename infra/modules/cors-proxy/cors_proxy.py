# Runs in the stock python image (python3 -u -c <this file>). Not a package: stdlib only, no build step.
# The gateway calls this service. It adds CORS headers to every answer (also the 429 and 5xx of the platforms,
# which come without them) and forwards GET and POST to the target of the platform with its credential.
# TARGETS (JSON) maps a platform id to {url, append_path, auth}. The first path segment picks the target
# (/vertex/v1/x -> vertex, path /v1/x). Any other path goes to DEFAULT with the full path (the old paths).
# A Runpod answer "no workers available" becomes 429 with Retry-After: 30 (cold_answer), so the UI retries.
# Runpod holds a request at 0 workers until a worker is up, longer than the 300 s gateway deadline for a slow
# cold start. So a non-google target that sends no answer headers in COLD_WAIT seconds also gets 429 (wait_answer).
# Modal stops a web request after 150 s with a 303 to a result URL (a cold start takes about 160 s): the proxy follows
# it with a GET (redirect), and the time of all hops counts against COLD_WAIT.
# POST_WAIT (optional, seconds) replaces COLD_WAIT for a POST: a long job (STT-B, 2 hours of audio) sends its headers only
# at the end. A 429 after COLD_WAIT would make the client start the same job again.
# WAKE (optional): the health route of the model. A GET on it is a wake-up call of the UI. Vertex AI routes no GET, but
# any POST at 0 replicas starts the scale-up (it answers 429 at once), so for a google target the proxy sends POST {}
# instead and answers 429 (starting) or 200 (a replica answered). Tested 2026-12-01: target_replicas went 0 -> 1.
# API key: the gateway does not check it on the paths to this proxy, so OpenAI-style clients can send
# "Authorization: Bearer <key>". The gateway moves that header to X-Forwarded-Authorization and puts its own ID token in
# Authorization. The proxy accepts the key (API_KEY, a secret) from x-api-key or from that Bearer header, else 401.
# TRUSTED_CALLERS (comma-separated SA emails, the extra_invokers such as stt_api) call the proxy directly: IAM already
# allows only them and the gateway, so they need no key. Cloud Run checks the ID token and passes it on without the
# signature, so the proxy reads only its email claim.
# WebSocket (STT-B /v1/listen): a GET with "Upgrade: websocket" gets the same key check (also "Authorization: Token",
# the Deepgram form). The proxy sends the upgrade to the platform with the platform credential, sends the answer back,
# and after a 101 copies the raw bytes both ways until one side closes. It does not read WebSocket frames.
import base64, hmac, http.client, json, os, socket, ssl, sys, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urljoin, urlsplit

CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "content-type, x-api-key, authorization",
    "Access-Control-Max-Age": "600",
}
META = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
_tok = {"value": "", "exp": 0.0}
KEYS = {"runpod": "RUNPOD_API_KEY", "modal": "MODAL_API_KEY"}  # auth -> env var (a Secret Manager secret)
MAX_HOPS = 12  # Modal allows 20 redirects; 12 x 150 s = 1800 s, the longest POST_WAIT
POST_WAIT = int(os.environ.get("POST_WAIT", "0"))  # 0: COLD_WAIT
WAKE = os.environ.get("WAKE", "")  # the health route of the model, or "" (no wake route)
API_KEY = os.environ.get("API_KEY", "")  # the gateway API key; missing: only TRUSTED_CALLERS get in (fail closed)
TRUSTED = {e for e in os.environ.get("TRUSTED_CALLERS", "").split(",") if e}  # SA emails that need no key
_ok = {}  # platform id -> time of its last answer below 500 (in this instance)


def load_targets(environ):
    targets, default = json.loads(environ["TARGETS"]), environ["DEFAULT"]
    if default not in targets:
        raise ValueError(f"DEFAULT {default!r} is not in TARGETS {sorted(targets)}")
    return targets, default


def pick(path, targets, default):
    """Return (platform id, path for the upstream). The query string stays on the path."""
    head, sep, tail = path[1:].partition("/")
    seg, q, query = head.partition("?")
    if seg in targets:
        return seg, ("/" + tail) if sep else ("/" + q + query if q else "/")
    return default, path


def upstream_headers(method, authorization, content_type=""):
    # A POST keeps the client Content-Type (a multipart body needs its boundary, OpenAI /v1/audio/transcriptions).
    # Without one it goes upstream as JSON (as before).
    return {"Authorization": authorization, **({"Content-Type": content_type or "application/json"} if method == "POST" else {})}


def upstream_url(target, rest):
    # append_path: the target is a base URL (Vertex AI :invoke, Runpod). Else one fixed URL (:rawPredict).
    return target["url"] + rest if target["append_path"] else target["url"]


def token():
    if time.time() > _tok["exp"] - 60:
        r = urllib.request.Request(META, headers={"Metadata-Flavor": "Google"})
        d = json.load(urllib.request.urlopen(r, timeout=5))
        _tok.update(value=d["access_token"], exp=time.time() + d["expires_in"])
    return _tok["value"]


def auth_header(auth, environ, google_token):
    """google: the metadata server token. Else the API key of the platform. A missing key raises KeyError (502)."""
    return f"Bearer {google_token()}" if auth == "google" else f"Bearer {environ[KEYS[auth]]}"


def redirect(auth, status, headers, url):
    """The absolute URL of a Modal 303 (or 302) to follow, else None. Only Modal: other platforms keep their answer."""
    loc = next((v for k, v in headers if k.lower() == "location"), None)
    return urljoin(url, loc) if auth == "modal" and status in (302, 303) and loc else None


def caller_email(authorization):
    """The email claim of the Cloud Run ID token in Authorization, or "" when it cannot be read."""
    try:
        payload = authorization.split(" ", 1)[1].split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("email", "")
    except (IndexError, ValueError, AttributeError):
        return ""


def client_key(headers):
    """The API key of the client: x-api-key, else the Bearer (or Token) value of X-Forwarded-Authorization (set by the
    gateway)."""
    key = headers.get("x-api-key") or ""
    if not key:
        scheme, _, value = (headers.get("x-forwarded-authorization") or "").partition(" ")
        key = value.strip() if scheme.lower() in ("bearer", "token") else ""
    return key


def allowed(headers, api_key, trusted):
    """True for a trusted direct caller, or for a request with the right key. No API_KEY: nobody else gets in."""
    email = caller_email(headers.get("authorization") or "")
    if email and email in trusted:
        return True
    key = client_key(headers)
    return bool(api_key) and bool(key) and hmac.compare_digest(key.encode(), api_key.encode())


def path_of(u):
    return u.path + ("?" + u.query if u.query else "")


def cold_answer(auth, status, body):
    """True: the platform has no worker yet, so the proxy answers 429 (the UI retries every 30 s).
    The Runpod status and body are a guess until the first cold call (spec Open points): change only this function."""
    return auth == "runpod" and 400 <= status < 600 and b"no worker" in body.lower()  # "no worker(s) available"


def wait_answer(pid, last_ok, now, cold_wait, warm_seconds):
    """(status, message) when a non-google target sent no answer headers in cold_wait seconds.
    It answered within warm_seconds (its idle timeout): a worker is up and the request is only slow, so 504.
    A retry would run the same long request again. Else the worker is starting: 429, so the client retries.
    shortcut: _ok is per proxy instance; a new instance treats a warm worker as cold (1 extra retry at most)."""
    if now - last_ok < warm_seconds:
        return 504, f"proxy: {pid} sent no answer in {cold_wait} s"
    return 429, f"proxy: {pid} is starting, retry in 30 s"


def is_wake(method, auth, rest, wake):
    """True: a GET on the WAKE route for a google target. The proxy answers it with wake_answer, not a GET upstream."""
    return bool(wake) and method == "GET" and auth == "google" and rest.partition("?")[0] == wake


def wake_answer(status):
    """(status, body) of a Vertex AI wake: 429 means the scale-up runs (the UI retries), any other code means a
    replica answered (the junk body {} gets a 4xx from the server, which is fine)."""
    if status == 429:
        return 429, {"error": "proxy: Vertex AI is starting a replica, retry in 30 s"}
    return 200, {"awake": True, "upstream_status": status}


WS_HEADERS = {"sec-websocket-key": "Sec-WebSocket-Key", "sec-websocket-version": "Sec-WebSocket-Version",
              "sec-websocket-protocol": "Sec-WebSocket-Protocol", "sec-websocket-extensions": "Sec-WebSocket-Extensions"}


def is_websocket(headers):
    return (headers.get("upgrade") or "").lower() == "websocket"


def ws_request(host, path, authorization, headers):
    """The upgrade request for the platform: the client WebSocket headers and the platform credential, no client key."""
    lines = [f"GET {path} HTTP/1.1", f"Host: {host}", "Upgrade: websocket", "Connection: Upgrade",
             f"Authorization: {authorization}"]
    lines += [f"{name}: {headers.get(k)}" for k, name in WS_HEADERS.items() if headers.get(k)]
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


def connect(host, port, timeout):
    """A TLS connection to the platform."""
    return ssl.create_default_context().wrap_socket(socket.create_connection((host, port), timeout=timeout),
                                                    server_hostname=host)


def close_code(chunk):
    """The status code and reason text of a WebSocket close frame at the start of chunk (masked or not), else None.
    shortcut: reads only a close frame that starts a chunk (a peer sends it in its own write); parse frames if it misses."""
    size = chunk[1] & 0x7F if len(chunk) > 1 else 0
    if len(chunk) < 4 or chunk[0] != 0x88 or not 2 <= size <= 125:
        return None
    mask, data = (chunk[2:6], chunk[6:6 + size]) if chunk[1] & 0x80 else (b"\0\0\0\0", chunk[2:2 + size])
    if len(mask) < 4 or len(data) < 2:
        return None
    data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))  # client to server frames are masked
    return f"{(data[0] << 8) | data[1]} {data[2:].decode('utf-8', 'replace')}".rstrip()


def pipe(read, sock, start=None):
    """Copy read(n) chunks to sock until the source ends, then end the write side of sock (the peer sees the close).
    Returns what the log needs: bytes, how and when (seconds after start) the source ended, its close code."""
    start = start or time.time()
    n, end, code = 0, "eof", None
    try:
        while chunk := read(65536):
            n += len(chunk)
            code = close_code(chunk) or code
            sock.sendall(chunk)
    except (OSError, ValueError) as e:  # the other side closed
        end = f"{type(e).__name__}: {e}"
    at = time.time() - start
    try:
        sock.shutdown(socket.SHUT_WR)
    except OSError:
        pass
    return {"bytes": n, "end": end, "at": round(at, 1), "close": code}


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, code, headers, chunks=()):
        self.send_response(code)
        for k, v in {**headers, **CORS}.items():
            self.send_header(k, v)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for c in chunks:
            self.wfile.write(b"%x\r\n%s\r\n" % (len(c), c))
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")

    def do_OPTIONS(self):
        # A 204 has no body: chunked encoding is a protocol error for the gateway (502).
        self.send_response(204)
        for k, v in CORS.items():
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def unauthorized(self):
        msg = {"error": {"message": "missing or invalid API key (x-api-key or Authorization: Bearer)",
                         "type": "invalid_request_error", "code": "invalid_api_key"}}
        self.reply(401, {"Content-Type": "application/json", "WWW-Authenticate": "Bearer"}, [json.dumps(msg).encode()])

    def error(self, code, msg, retry=False):
        self.reply(code, {"Content-Type": "application/json", **({"Retry-After": "30"} if retry else {})},
                   [json.dumps({"error": msg}).encode()])

    def websocket(self):
        self.close_connection = True
        if not allowed(self.headers, API_KEY, TRUSTED):
            return self.unauthorized()
        try:
            pid, rest = pick(self.path, TARGETS, DEFAULT)
            t = TARGETS[pid]
            u = urlsplit(upstream_url(t, rest))
            # The upgrade waits while the platform starts a container (Modal holds it): COLD_WAIT, then 429.
            up = connect(u.hostname, u.port or 443, COLD_WAIT)
            up.sendall(ws_request(u.netloc, path_of(u), auth_header(t["auth"], os.environ, token), self.headers))
            f = up.makefile("rb")
            head = []
            while (line := f.readline(65537)) not in (b"\r\n", b"\n", b""):
                head.append(line)
            status = int(head[0].split()[1])
        except TimeoutError:
            print(f"{pid} websocket: no upgrade answer in {COLD_WAIT} s", file=sys.stderr)
            return self.error(429, f"proxy: {pid} is starting, retry in 30 s", retry=True)
        except Exception as e:
            return self.error(502, f"proxy: {e}")
        if status != 101:
            hdrs = dict(h.decode("latin-1").rstrip().split(": ", 1) for h in head[1:] if b": " in h)
            low = {k.lower(): v for k, v in hdrs.items()}
            body = f.read(int(low.get("content-length") or 0))
            up.close()
            keep = {"Content-Type": low["content-type"]} if "content-type" in low else {}
            return self.reply(status, keep, [body] if body else [])
        _ok[pid] = time.time()
        self.wfile.write(b"".join(head) + b"\r\n")
        up.settimeout(None)
        self.connection.settimeout(None)
        # 1 log line per connection, to find who ended an early close (the query string stays out of the log).
        start, out = time.time(), {}
        print(f"{pid} websocket open {u.path}", file=sys.stderr)
        back = threading.Thread(target=lambda: out.update(pipe(f.read1, self.connection, start)), daemon=True)
        back.start()
        client = pipe(self.rfile.read1, up, start)
        back.join(10)
        up.close()
        first = "client" if not out or client["at"] <= out["at"] else "platform"
        print(f"{pid} websocket closed {u.path} after {time.time() - start:.1f}s, first end: {first}; "
              f"client->platform {client}; platform->client {out or 'still open after 10 s'}", file=sys.stderr)

    def forward(self, method):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) if method == "POST" else None
        if not allowed(self.headers, API_KEY, TRUSTED):
            return self.unauthorized()
        try:
            pid, rest = pick(self.path, TARGETS, DEFAULT)
            t = TARGETS[pid]
            if is_wake(method, t["auth"], rest, WAKE):
                return self.wake(t, rest)
            url = upstream_url(t, rest)
            u = urlsplit(url)
            headers = upstream_headers(method, auth_header(t["auth"], os.environ, token), self.headers.get("Content-Type"))
            cold = t["auth"] != "google"
            wait = POST_WAIT if method == "POST" and POST_WAIT else COLD_WAIT
            conn = http.client.HTTPSConnection(u.netloc, timeout=wait if cold else TIMEOUT)
            start = time.time()
            try:
                conn.request(method, path_of(u), body, headers)
                r = conn.getresponse()
                for _ in range(MAX_HOPS):
                    url = redirect(t["auth"], r.status, r.getheaders(), url)
                    if not url:
                        break
                    r.read()
                    conn.close()
                    left = wait - (time.time() - start)
                    if left <= 0:
                        raise TimeoutError(f"no answer in {wait} s")
                    u = urlsplit(url)
                    conn = http.client.HTTPSConnection(u.netloc, timeout=left)
                    conn.request("GET", path_of(u), None, {"Authorization": headers["Authorization"]})
                    r = conn.getresponse()
            except TimeoutError:
                if not cold:
                    raise
                conn.close()
                code, msg = wait_answer(pid, _ok.get(pid, 0.0), time.time(), wait, WARM_SECONDS)
                print(f"{pid} wait: {code} after {wait} s", file=sys.stderr)
                return self.reply(code, {"Content-Type": "application/json", **({"Retry-After": "30"} if code == 429 else {})},
                                  [json.dumps({"error": msg}).encode()])
            if cold and getattr(conn, "sock", None):  # the answer started: the body may take up to TIMEOUT
                conn.sock.settimeout(TIMEOUT)
        except Exception as e:  # the gateway must always get an answer with CORS headers
            msg = json.dumps({"error": f"proxy: {e}"}).encode()
            return self.reply(502, {"Content-Type": "application/json"}, [msg])
        keep = {k: v for k, v in r.getheaders() if k.lower() in ("content-type", "retry-after")}
        if r.status < 500:
            _ok[pid] = time.time()
        if t["auth"] != "google" and r.status >= 400:  # an error body is small: read it to check for a cold start
            body = r.read()
            conn.close()
            if cold_answer(t["auth"], r.status, body):
                print(f"{t['auth']} cold: {r.status} {body[:200]!r}", file=sys.stderr)
                keep = {k: v for k, v in keep.items() if k.lower() != "retry-after"}
                return self.reply(429, {**keep, "Retry-After": "30"}, [body])
            return self.reply(r.status, keep, [body] if body else [])
        self.reply(r.status, keep, iter(lambda: r.read1(8192), b""))  # stream good answers (SSE)
        conn.close()

    def wake(self, t, rest):
        u = urlsplit(upstream_url(t, rest))
        conn = http.client.HTTPSConnection(u.netloc, timeout=60)
        try:
            conn.request("POST", path_of(u), b"{}", upstream_headers("POST", auth_header(t["auth"], os.environ, token)))
            r = conn.getresponse()
            r.read()
        finally:
            conn.close()
        code, body = wake_answer(r.status)
        print(f"wake: upstream {r.status} -> {code}", file=sys.stderr)
        self.reply(code, {"Content-Type": "application/json", **({"Retry-After": "30"} if code == 429 else {})}, [json.dumps(body).encode()])

    def do_GET(self):
        if is_websocket(self.headers):
            return self.websocket()
        self.forward("GET")

    def do_POST(self):
        self.forward("POST")


if __name__ == "__main__":
    TARGETS, DEFAULT = load_targets(os.environ)
    TIMEOUT = int(os.environ.get("TIMEOUT", "300"))
    COLD_WAIT = int(os.environ.get("COLD_WAIT", "280"))  # below the 300 s gateway deadline
    WARM_SECONDS = int(os.environ.get("WARM_SECONDS", "300"))  # the idle timeout of the platform
    ThreadingHTTPServer(("", int(os.environ.get("PORT", "8080"))), H).serve_forever()
