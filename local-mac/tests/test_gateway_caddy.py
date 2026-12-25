"""The generated Caddyfile, run by the real Caddy in front of a stub server. Skipped when caddy is not installed."""
import http.server, importlib.util, json, os, shutil, socket, subprocess, sys, tempfile, threading, time, unittest
import urllib.error, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("mac", HERE.parent / "mac.py")
m = sys.modules["mac"] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
KEY = "k" * 40


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Stub(http.server.BaseHTTPRequestHandler):
    """Answers 200 with the method and the path it got."""

    def answer(self):
        body = json.dumps({"method": self.command, "path": self.path}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PUT = do_DELETE = answer

    def log_message(self, *a):
        pass


class CutStub(Stub):
    """Promises 1000 bytes and sends 5: Caddy logs 'aborting with incomplete response' with the request headers."""

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "1000")
        self.end_headers()
        self.wfile.write(b"short")
        self.close_connection = True


def start_caddy(text, env_text, port, log=subprocess.DEVNULL):
    d = tempfile.mkdtemp()
    (Path(d) / "Caddyfile").write_text(text)
    (Path(d) / ".env").write_text(env_text)
    p = subprocess.Popen([shutil.which("caddy"), "run", "--config", f"{d}/Caddyfile", "--adapter", "caddyfile",
                          "--envfile", f"{d}/.env"], env={"PATH": os.environ["PATH"], "HOME": d},
                         stdout=log, stderr=log)
    for _ in range(100):
        if m.health_code(port, "/gateway/health") == 200:
            return p, d
        time.sleep(0.1)
    p.kill()
    raise RuntimeError("caddy did not start")


def call(port, path, method="GET", headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


@unittest.skipUnless(shutil.which("caddy"), "caddy is not installed (brew install caddy)")
class Gateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        threading.Thread(target=cls.stub.serve_forever, daemon=True).start()
        cls.models = [{"name": "stt-b", "port": cls.stub.server_port, "serve": True},
                      {"name": "off", "port": 1, "serve": False}]
        cls.port = free_port()
        cls.caddy, cls.dir = start_caddy(m.caddyfile(cls.models, cls.port), f"# test\nLOCAL_API_KEY={KEY}\n", cls.port)

    @classmethod
    def tearDownClass(cls):
        cls.caddy.terminate()
        cls.caddy.wait(10)
        cls.stub.shutdown()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def seen(self, path, method="GET", headers=None):
        code, _, body = call(self.port, path, method, {"x-api-key": KEY, **(headers or {})})
        self.assertEqual(code, 200, body)
        return json.loads(body)

    def test_key_forms(self):
        for h in ({"x-api-key": KEY}, {"Authorization": f"Bearer {KEY}"}, {"Authorization": f"bearer {KEY}"},
                  {"Authorization": f"Token {KEY}"}, {"Authorization": f"TOKEN {KEY}"}):
            self.assertEqual(call(self.port, "/stt-b/v1/x", headers=h)[0], 200, h)
        for h in ({}, {"x-api-key": "wrong"}, {"x-api-key": KEY + "x"}, {"Authorization": f"Bearer x{KEY}"},
                  {"Authorization": f"Basic {KEY}"}, {"Authorization": KEY}, {"x-api-key": ""}):
            code, headers, body = call(self.port, "/stt-b/v1/x", headers=h)
            self.assertEqual((code, json.loads(body)), (401, {"error": "unauthorized"}), h)
            self.assertEqual(headers["Access-Control-Allow-Origin"], "*")

    def test_any_host_header(self):
        self.assertEqual(call(self.port, "/stt-b/v1/x", headers={"x-api-key": KEY, "Host": "example.trycloudflare.com"})[0], 200)

    def test_prefix_removed_and_no_default(self):
        self.assertEqual(self.seen("/stt-b/v1/x?a=1")["path"], "/v1/x?a=1")
        for path in ("/v1/x", "/health", "/off/v1/x"):  # no prefix, or a stopped model: no route
            code, headers, body = call(self.port, path, headers={"x-api-key": KEY})
            self.assertEqual((code, json.loads(body)["error"]), (404, "unknown model: use /<model>/..."), path)
            self.assertEqual(headers["Access-Control-Allow-Origin"], "*")

    def test_open_paths_and_options(self):
        for path in ("/stt-b/health", "/gateway/health"):
            self.assertEqual(call(self.port, path)[0], 200, path)
        for path in ("/health", "/ping", "/off/health"):
            self.assertEqual(call(self.port, path)[0], 401, path)
        code, headers, _ = call(self.port, "/v1/listen", "OPTIONS")
        self.assertEqual(code, 204)
        for k, v in m.CORS.items():
            self.assertEqual(headers[k], v)
        _, headers, _ = call(self.port, "/stt-b/v1/x", headers={"x-api-key": KEY})
        self.assertEqual(headers["Access-Control-Allow-Methods"], "GET, POST, PUT, DELETE, OPTIONS")

    def test_delete_passes_with_key(self):
        self.assertEqual(self.seen("/stt-b/v1beta/speakers/1", "DELETE")["method"], "DELETE")

    def test_websocket_upgrade_without_key(self):
        h = {"Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Version": "13",
             "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="}
        self.assertEqual(call(self.port, "/v1/listen", headers=h)[0], 401)

    def test_empty_configured_key_allows_nothing(self):
        port = free_port()
        caddy, d = start_caddy(m.caddyfile(self.models, port), "LOCAL_API_KEY=\n", port)
        try:
            for h in ({}, {"x-api-key": ""}, {"Authorization": "Bearer "}, {"Authorization": "Bearer  "}, {"x-api-key": KEY}):
                self.assertEqual(call(port, "/v1/x", headers=h)[0], 401, h)
        finally:
            caddy.terminate()
            caddy.wait(10)
            shutil.rmtree(d, ignore_errors=True)


@unittest.skipUnless(shutil.which("caddy"), "caddy is not installed (brew install caddy)")
class GatewayLog(unittest.TestCase):
    def test_key_not_in_log(self):
        stub = http.server.ThreadingHTTPServer(("127.0.0.1", 0), CutStub)
        threading.Thread(target=stub.serve_forever, daemon=True).start()
        port, log = free_port(), tempfile.NamedTemporaryFile(suffix=".log", delete=False)
        caddy, d = start_caddy(m.caddyfile([{"name": "tts-b", "port": stub.server_port, "serve": True}], port),
                               f"LOCAL_API_KEY={KEY}\n", port, log)
        try:
            for h in ({"x-api-key": KEY}, {"Authorization": f"Bearer {KEY}"}):
                try:
                    call(port, "/tts-b/v1/audio/speech", headers=h)
                except Exception:  # the cut body: the client side does not matter here
                    pass
            text = ""
            for _ in range(50):
                text = Path(log.name).read_text()
                if text.count("aborting with incomplete response") >= 2:
                    break
                time.sleep(0.1)
            self.assertEqual(text.count("aborting with incomplete response"), 2, text[-2000:])
            self.assertNotIn(KEY, text)
            self.assertIn('"X-Api-Key":"REDACTED"', text)
            self.assertIn('"Authorization":"REDACTED"', text)
        finally:
            caddy.terminate()
            caddy.wait(10)
            stub.shutdown()
            stub.server_close()
            shutil.rmtree(d, ignore_errors=True)
            log.close()
            os.unlink(log.name)


if __name__ == "__main__":
    unittest.main()
