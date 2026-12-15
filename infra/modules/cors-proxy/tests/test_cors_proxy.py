import base64, importlib.util, json, pathlib, unittest

_spec = importlib.util.spec_from_file_location("cors_proxy", pathlib.Path(__file__).parent.parent / "cors_proxy.py")
cp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cp)
cp.API_KEY = "k1"  # the handler tests send x-api-key: k1

T = {
    "vertex": {"url": "https://v/x:rawPredict", "append_path": False, "auth": "google"},
    "runpod": {"url": "https://r", "append_path": True, "auth": "runpod"},
    "modal": {"url": "https://ws--m.modal.run", "append_path": True, "auth": "modal"},
}


class Pick(unittest.TestCase):
    def test_prefix_selects_target(self):
        self.assertEqual(cp.pick("/runpod/v1/chat/completions", T, "vertex"), ("runpod", "/v1/chat/completions"))

    def test_old_path_uses_default(self):
        self.assertEqual(cp.pick("/v1/chat/completions", T, "vertex"), ("vertex", "/v1/chat/completions"))

    def test_bare_prefix(self):
        self.assertEqual(cp.pick("/runpod", T, "vertex"), ("runpod", "/"))

    def test_similar_segment_is_not_a_prefix(self):
        self.assertEqual(cp.pick("/runpodx/v1", T, "vertex"), ("vertex", "/runpodx/v1"))

    def test_query_string_kept(self):
        pid, rest = cp.pick("/runpod/v1/x?a=1", T, "vertex")
        self.assertEqual((pid, rest), ("runpod", "/v1/x?a=1"))
        self.assertEqual(cp.upstream_url(T["runpod"], rest), "https://r/v1/x?a=1")


class Wake(unittest.TestCase):
    def test_get_on_wake_route_of_google_target(self):
        self.assertTrue(cp.is_wake("GET", "google", "/health", "/health"))

    def test_query_string_ignored(self):
        self.assertTrue(cp.is_wake("GET", "google", "/health?x=1", "/health"))

    def test_other_platforms_forward_the_get(self):
        self.assertFalse(cp.is_wake("GET", "modal", "/health", "/health"))
        self.assertFalse(cp.is_wake("GET", "runpod", "/health", "/health"))

    def test_post_or_other_path_or_no_wake_is_not_a_wake(self):
        self.assertFalse(cp.is_wake("POST", "google", "/health", "/health"))
        self.assertFalse(cp.is_wake("GET", "google", "/v1/chat/completions", "/health"))
        self.assertFalse(cp.is_wake("GET", "google", "/health", ""))

    def test_429_means_starting(self):
        self.assertEqual(cp.wake_answer(429)[0], 429)

    def test_any_other_answer_means_awake(self):
        for code in (200, 400, 404, 405, 422, 500):
            self.assertEqual(cp.wake_answer(code), (200, {"awake": True, "upstream_status": code}))


class Upstream(unittest.TestCase):
    def test_fixed_url_ignores_rest(self):
        self.assertEqual(cp.upstream_url(T["vertex"], "/v1/chat/completions"), "https://v/x:rawPredict")


class Auth(unittest.TestCase):
    def test_google_auth_uses_token(self):
        self.assertEqual(cp.auth_header("google", {}, lambda: "tok"), "Bearer tok")

    def test_key_auth_reads_env(self):
        self.assertEqual(cp.auth_header("runpod", {"RUNPOD_API_KEY": "k"}, None), "Bearer k")

    def test_missing_key_raises(self):
        with self.assertRaises(KeyError):
            cp.auth_header("runpod", {}, None)


class ColdAnswer(unittest.TestCase):
    def test_runpod_no_workers_is_cold(self):
        self.assertTrue(cp.cold_answer("runpod", 503, b'{"error":"No workers available"}'))

    def test_runpod_no_workers_on_400_is_cold(self):
        self.assertTrue(cp.cold_answer("runpod", 400, b"no workers available"))

    def test_runpod_singular_no_worker_is_cold(self):
        self.assertTrue(cp.cold_answer("runpod", 503, b'{"error":"No worker available"}'))

    def test_runpod_other_error_is_not_cold(self):
        self.assertFalse(cp.cold_answer("runpod", 500, b'{"error":"CUDA out of memory"}'))

    def test_good_answer_is_never_cold(self):
        self.assertFalse(cp.cold_answer("runpod", 200, b"no workers"))

    def test_vertex_is_not_mapped(self):
        self.assertFalse(cp.cold_answer("google", 503, b"no workers available"))


class Handler(unittest.TestCase):
    def test_missing_key_gives_502_with_cors(self):
        import http.client, threading
        from http.server import ThreadingHTTPServer
        cp.TARGETS, cp.DEFAULT, cp.TIMEOUT, cp.COLD_WAIT, cp.WARM_SECONDS = T, "vertex", 5, 1, 300
        srv = ThreadingHTTPServer(("127.0.0.1", 0), cp.H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            c.request("POST", "/runpod/v1/chat/completions", b"{}", {"Content-Type": "application/json", "x-api-key": "k1"})
            r = c.getresponse()
            self.assertEqual(r.status, 502)
            self.assertEqual(r.getheader("Access-Control-Allow-Origin"), "*")
            self.assertIn(b"RUNPOD_API_KEY", r.read())
        finally:
            srv.shutdown()


class FakeUpstream:
    """Stands in for http.client.HTTPSConnection: answers with a fixed status, headers and body.
    answer = None: no answer headers in time (getresponse raises TimeoutError, as a socket timeout does)."""
    answer = (200, [("Content-Type", "text/event-stream")], b"data: 1\n\n")

    def __init__(self, *a, **k):
        pass

    def request(self, *a, **k):
        pass

    def getresponse(self):
        import io
        if self.answer is None:
            raise TimeoutError("timed out")
        status, headers, body = self.answer
        r = io.BufferedReader(io.BytesIO(body))
        r.status, r.getheaders = status, lambda: headers
        return r

    def close(self):
        pass


class Mapping(unittest.TestCase):
    def call(self, answer):
        import http.client, os, threading
        from http.server import ThreadingHTTPServer
        from unittest import mock
        cp.TARGETS, cp.DEFAULT, cp.TIMEOUT, cp.COLD_WAIT, cp.WARM_SECONDS = T, "vertex", 5, 1, 300
        FakeUpstream.answer = answer
        srv = ThreadingHTTPServer(("127.0.0.1", 0), cp.H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with mock.patch.object(cp.http.client, "HTTPSConnection", FakeUpstream), mock.patch.dict(os.environ, {"RUNPOD_API_KEY": "k"}):
                c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
                c.request("POST", "/runpod/v1/chat/completions", b"{}", {"Content-Type": "application/json", "x-api-key": "k1"})
                r = c.getresponse()
                return r.status, r.getheader("Retry-After"), r.getheader("Access-Control-Allow-Origin"), r.read()
        finally:
            srv.shutdown()

    def test_no_workers_becomes_429_with_cors(self):
        status, retry, cors, body = self.call((503, [("Content-Type", "application/json"), ("retry-after", "5")], b'{"error":"no workers available"}'))
        self.assertEqual((status, retry, cors), (429, "30", "*"))
        self.assertIn(b"no workers", body)

    def test_other_error_keeps_status_and_body(self):
        status, retry, _, body = self.call((500, [("Content-Type", "application/json")], b'{"error":"boom"}'))
        self.assertEqual((status, retry, body), (500, None, b'{"error":"boom"}'))

    def test_no_answer_in_cold_wait_becomes_429(self):
        cp._ok.clear()
        status, retry, cors, body = self.call(None)
        self.assertEqual((status, retry, cors), (429, "30", "*"))
        self.assertIn(b"is starting", body)

    def test_no_answer_after_a_recent_answer_is_504(self):
        import time
        cp._ok["runpod"] = time.time()  # a worker answered just now: the request is slow, a retry would repeat it
        status, retry, cors, _ = self.call(None)
        self.assertEqual((status, retry, cors), (504, None, "*"))

    def test_good_answer_marks_the_target_warm(self):
        cp._ok.clear()
        self.call((200, [("Content-Type", "application/json")], b"{}"))
        self.assertIn("runpod", cp._ok)

    def test_wait_answer(self):
        self.assertEqual(cp.wait_answer("runpod", 0.0, 1000.0, 280, 300)[0], 429)
        self.assertEqual(cp.wait_answer("runpod", 800.0, 1000.0, 280, 300)[0], 504)

    def test_no_key_is_401_with_cors_and_no_upstream_call(self):
        import http.client, threading
        from http.server import ThreadingHTTPServer
        from unittest import mock
        cp.TARGETS, cp.DEFAULT, cp.TIMEOUT, cp.COLD_WAIT, cp.WARM_SECONDS = T, "vertex", 5, 1, 300
        srv = ThreadingHTTPServer(("127.0.0.1", 0), cp.H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with mock.patch.object(cp.http.client, "HTTPSConnection", side_effect=AssertionError("upstream called")):
                for headers, want in (({}, 401), ({"Authorization": "Bearer k1"}, 401)):
                    c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
                    c.request("POST", "/runpod/v1/chat/completions", b"{}", {"Content-Type": "application/json", **headers})
                    r = c.getresponse()
                    self.assertEqual((r.status, r.getheader("Access-Control-Allow-Origin")), (want, "*"))
                    self.assertEqual(json.loads(r.read())["error"]["code"], "invalid_api_key")
        finally:
            srv.shutdown()

    def test_bearer_key_from_the_gateway_reaches_the_platform(self):
        import http.client, os, threading
        from http.server import ThreadingHTTPServer
        from unittest import mock
        cp.TARGETS, cp.DEFAULT, cp.TIMEOUT, cp.COLD_WAIT, cp.WARM_SECONDS = T, "vertex", 5, 1, 300
        FakeUpstream.answer = (200, [("Content-Type", "application/json")], b"{}")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), cp.H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with mock.patch.object(cp.http.client, "HTTPSConnection", FakeUpstream), mock.patch.dict(os.environ, {"RUNPOD_API_KEY": "k"}):
                c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
                c.request("POST", "/runpod/v1/chat/completions", b"{}",
                          {"Content-Type": "application/json", "Authorization": GW, "X-Forwarded-Authorization": "Bearer k1"})
                self.assertEqual(c.getresponse().status, 200)
        finally:
            srv.shutdown()

    def test_good_answer_streams_through(self):
        status, _, cors, body = self.call((200, [("Content-Type", "text/event-stream")], b"data: 1\n\ndata: 2\n\n"))
        self.assertEqual((status, cors, body), (200, "*", b"data: 1\n\ndata: 2\n\n"))


class WakeHandler(unittest.TestCase):
    """GET /vertex/health with WAKE=/health: the proxy sends POST {} to the fixed Vertex AI URL."""

    def call(self, answer):
        import http.client, threading
        from http.server import ThreadingHTTPServer
        from unittest import mock
        sent = []

        class Rec(FakeUpstream):
            def request(self, method, path, body=None, headers=None):
                sent.append((method, path, body))

        cp.TARGETS, cp.DEFAULT, cp.TIMEOUT, cp.COLD_WAIT, cp.WARM_SECONDS = T, "vertex", 5, 1, 300
        Rec.answer = answer
        srv = ThreadingHTTPServer(("127.0.0.1", 0), cp.H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with mock.patch.object(cp, "WAKE", "/health"), mock.patch.object(cp.http.client, "HTTPSConnection", Rec), \
                    mock.patch.object(cp, "token", lambda: "tok"):
                c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
                c.request("GET", "/vertex/health", headers={"x-api-key": "k1"})
                r = c.getresponse()
                return r.status, r.getheader("Retry-After"), r.getheader("Access-Control-Allow-Origin"), sent
        finally:
            srv.shutdown()

    def test_cold_vertex_answers_429(self):
        status, retry, cors, sent = self.call((429, [], b"Model is not yet ready for inference"))
        self.assertEqual((status, retry, cors), (429, "30", "*"))
        self.assertEqual(sent, [("POST", "/x:rawPredict", b"{}")])

    def test_warm_vertex_answers_200(self):
        status, retry, cors, _ = self.call((400, [], b"bad request"))
        self.assertEqual((status, retry, cors), (200, None, "*"))


class Redirect(unittest.TestCase):
    def test_modal_303_is_followed(self):
        self.assertEqual(cp.redirect("modal", 303, [("Location", "/v1/x?__modal_function_call_id=fc-1")], "https://m/v1/x"),
                         "https://m/v1/x?__modal_function_call_id=fc-1")

    def test_absolute_location_kept(self):
        self.assertEqual(cp.redirect("modal", 302, [("location", "https://other/r")], "https://m/v1/x"), "https://other/r")

    def test_other_platforms_and_codes_are_not_followed(self):
        self.assertIsNone(cp.redirect("runpod", 303, [("Location", "/r")], "https://r/v1/x"))
        self.assertIsNone(cp.redirect("modal", 200, [("Location", "/r")], "https://m/v1/x"))
        self.assertIsNone(cp.redirect("modal", 303, [], "https://m/v1/x"))

    def test_modal_key(self):
        self.assertEqual(cp.auth_header("modal", {"MODAL_API_KEY": "wk-1.ws-2"}, None), "Bearer wk-1.ws-2")


class FakeHops:
    """Like FakeUpstream, but each connection takes the next answer of answers and logs (method, netloc, path, headers)."""
    answers, log, bodies = [], [], []

    def __init__(self, netloc, timeout=None):
        self.netloc, self.timeout = netloc, timeout

    def request(self, method, path, body=None, headers=None):
        FakeHops.log.append((method, self.netloc, path, headers, self.timeout))
        FakeHops.bodies.append(body)

    def getresponse(self):
        import io
        a = FakeHops.answers.pop(0)
        if a is None:
            raise TimeoutError("timed out")
        status, headers, body = a
        r = io.BufferedReader(io.BytesIO(body))
        r.status, r.getheaders = status, lambda: headers
        return r

    def close(self):
        pass


class ModalHops(unittest.TestCase):
    def call(self, answers, cold_wait=5, path="/modal/v1beta/interactions", body=b"{}", ctype="application/json"):
        import http.client, os, threading
        from http.server import ThreadingHTTPServer
        from unittest import mock
        cp.TARGETS, cp.DEFAULT, cp.TIMEOUT, cp.COLD_WAIT, cp.WARM_SECONDS = T, "vertex", 5, cold_wait, 300
        FakeHops.answers, FakeHops.log, FakeHops.bodies = list(answers), [], []
        cp._ok.clear()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), cp.H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with mock.patch.object(cp.http.client, "HTTPSConnection", FakeHops), mock.patch.dict(os.environ, {"MODAL_API_KEY": "k"}):
                c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
                c.request("POST", path, body, {"Content-Type": ctype, "x-api-key": "k1"})
                r = c.getresponse()
                return r.status, r.getheader("Retry-After"), r.getheader("Access-Control-Allow-Origin"), r.read()
        finally:
            srv.shutdown()

    def test_303_is_followed_with_get_and_the_key(self):
        loc = [("Location", "/v1beta/interactions?__modal_function_call_id=fc-1")]
        status, _, cors, body = self.call([(303, loc, b""), (200, [("Content-Type", "application/json")], b'{"ok":1}')])
        self.assertEqual((status, cors, body), (200, "*", b'{"ok":1}'))
        (m1, n1, p1, h1, _), (m2, n2, p2, h2, t2) = FakeHops.log
        self.assertEqual((m1, p1, m2, n2, p2), ("POST", "/v1beta/interactions", "GET", "ws--m.modal.run",
                                                 "/v1beta/interactions?__modal_function_call_id=fc-1"))
        self.assertEqual(h2, {"Authorization": "Bearer k"})
        self.assertLessEqual(t2, 5)  # the hop gets only the rest of COLD_WAIT

    def test_no_answer_after_a_hop_is_429(self):
        status, retry, cors, _ = self.call([(303, [("Location", "/r")], b""), None])
        self.assertEqual((status, retry, cors), (429, "30", "*"))

    def test_post_wait_replaces_cold_wait_for_a_post(self):
        from unittest import mock
        with mock.patch.object(cp, "POST_WAIT", 1780):  # a long job: the first call and each hop may wait longer
            self.assertEqual(self.call([(303, [("Location", "/r")], b""), (200, [], b"{}")])[0], 200)
        self.assertEqual(FakeHops.log[0][4], 1780)
        self.assertGreater(FakeHops.log[1][4], 1700)

    def test_hops_stop_at_max(self):
        hops = [(303, [("Location", "/r")], b"")] * (cp.MAX_HOPS + 1)
        status, _, _, _ = self.call(hops)
        self.assertEqual(status, 303)  # MAX_HOPS redirects followed; the last 303 goes back as is


    def test_multipart_body_and_content_type_pass_unchanged(self):
        # OpenAI /v1/audio/transcriptions: the engine reads the form only with the client boundary.
        body = b'--b1\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n\r\nRIFF\x00\xff\r\n--b1--\r\n'
        status, *_ = self.call([(200, [("Content-Type", "application/json")], b"{}")], path="/modal/v1/audio/transcriptions",
                               body=body, ctype="multipart/form-data; boundary=b1")
        self.assertEqual(status, 200)
        self.assertEqual(FakeHops.log[0][2], "/v1/audio/transcriptions")
        self.assertEqual(FakeHops.log[0][3]["Content-Type"], "multipart/form-data; boundary=b1")
        self.assertEqual(FakeHops.bodies[0], body)

class Headers(unittest.TestCase):
    def test_post_always_sends_json(self):
        # As before the multi-target change: a client without a JSON Content-Type still reaches the model as JSON.
        self.assertEqual(cp.upstream_headers("POST", "Bearer k"), {"Authorization": "Bearer k", "Content-Type": "application/json"})

    def test_post_keeps_client_content_type(self):
        # A multipart body (OpenAI /v1/audio/transcriptions) is useless without its boundary.
        ct = "multipart/form-data; boundary=abc"
        self.assertEqual(cp.upstream_headers("POST", "Bearer k", ct), {"Authorization": "Bearer k", "Content-Type": ct})

    def test_get_has_no_content_type(self):
        self.assertEqual(cp.upstream_headers("GET", "Bearer k"), {"Authorization": "Bearer k"})


class Load(unittest.TestCase):
    def test_load_targets_rejects_unknown_default(self):
        with self.assertRaises(ValueError):
            cp.load_targets({"TARGETS": json.dumps(T), "DEFAULT": "x"})

    def test_load_targets(self):
        self.assertEqual(cp.load_targets({"TARGETS": json.dumps(T), "DEFAULT": "vertex"}), (T, "vertex"))


def id_token(email):
    """A Cloud Run ID token as the container sees it: the signature is removed."""
    payload = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).decode().rstrip("=")
    return f"Bearer eyJhbGciOiJSUzI1NiJ9.{payload}.SIGNATURE_REMOVED_BY_GOOGLE"


GW = id_token("gw@p.iam.gserviceaccount.com")
STT_API = "stt-api@p.iam.gserviceaccount.com"


class ApiKey(unittest.TestCase):
    def test_x_api_key(self):
        self.assertTrue(cp.allowed({"authorization": GW, "x-api-key": "k1"}, "k1", set()))

    def test_bearer_from_the_gateway(self):
        self.assertTrue(cp.allowed({"authorization": GW, "x-forwarded-authorization": "Bearer k1"}, "k1", set()))
        self.assertTrue(cp.allowed({"authorization": GW, "x-forwarded-authorization": "bearer  k1"}, "k1", set()))

    def test_wrong_or_missing_key(self):
        self.assertFalse(cp.allowed({"authorization": GW, "x-api-key": "k2"}, "k1", set()))
        self.assertFalse(cp.allowed({"authorization": GW, "x-forwarded-authorization": "Bearer k2"}, "k1", set()))
        self.assertFalse(cp.allowed({"authorization": GW, "x-forwarded-authorization": "Basic k1"}, "k1", set()))
        self.assertFalse(cp.allowed({"authorization": GW}, "k1", set()))

    def test_gateway_token_alone_is_not_a_key(self):
        # The gateway ID token sits in Authorization; only X-Forwarded-Authorization holds the client value.
        self.assertFalse(cp.allowed({"authorization": "Bearer k1"}, "k1", set()))

    def test_no_api_key_configured_fails_closed(self):
        self.assertFalse(cp.allowed({"authorization": GW, "x-api-key": ""}, "", set()))
        self.assertFalse(cp.allowed({"authorization": GW}, "", set()))

    def test_trusted_direct_caller_needs_no_key(self):
        self.assertTrue(cp.allowed({"authorization": id_token(STT_API)}, "k1", {STT_API}))

    def test_untrusted_caller_needs_a_key(self):
        self.assertFalse(cp.allowed({"authorization": id_token("other@p.iam.gserviceaccount.com")}, "k1", {STT_API}))

    def test_unreadable_token_is_not_trusted(self):
        for auth in ("", "Bearer", "Bearer x.%%%.y", "Bearer onlyonepart"):
            self.assertEqual(cp.caller_email(auth), "")
            self.assertFalse(cp.allowed({"authorization": auth}, "k1", {""}))


class TokenKey(unittest.TestCase):
    def test_token_scheme_from_the_gateway(self):
        # Deepgram clients send "Authorization: Token <key>"; the gateway moves it to X-Forwarded-Authorization.
        self.assertTrue(cp.allowed({"authorization": GW, "x-forwarded-authorization": "Token k1"}, "k1", set()))
        self.assertFalse(cp.allowed({"authorization": GW, "x-forwarded-authorization": "Token k2"}, "k1", set()))


class WebSocketHelpers(unittest.TestCase):
    def test_is_websocket(self):
        self.assertTrue(cp.is_websocket({"upgrade": "websocket"}))
        self.assertTrue(cp.is_websocket({"upgrade": "WebSocket"}))
        self.assertFalse(cp.is_websocket({}))
        self.assertFalse(cp.is_websocket({"upgrade": "h2c"}))

    def test_upgrade_request_has_the_platform_auth_and_no_client_key(self):
        hdrs = {"sec-websocket-key": "abc==", "sec-websocket-version": "13", "x-api-key": "k1",
                "x-forwarded-authorization": "Token k1", "authorization": GW}
        req = cp.ws_request("m.modal.run", "/v1/listen?language=en", "Bearer mk", hdrs).decode()
        self.assertTrue(req.startswith("GET /v1/listen?language=en HTTP/1.1\r\n"))
        self.assertTrue(req.endswith("\r\n\r\n"))
        for line in ("Host: m.modal.run", "Upgrade: websocket", "Connection: Upgrade", "Authorization: Bearer mk",
                     "Sec-WebSocket-Key: abc==", "Sec-WebSocket-Version: 13"):
            self.assertIn(line + "\r\n", req)
        self.assertNotIn("k1", req)
        self.assertNotIn(GW, req)

    def test_pipe_copies_and_closes_the_write_side(self):
        import socket
        a, b = socket.socketpair()
        src = io_reader(b"hello", b"world")
        stats = cp.pipe(src, a)
        self.assertEqual(stats["bytes"], 10)
        self.assertEqual((stats["end"], stats["close"]), ("eof", None))
        self.assertEqual(b.recv(100), b"helloworld")
        self.assertEqual(b.recv(100), b"")  # the write side of a is shut down
        a.close(), b.close()


    def test_close_code_server_and_masked_client_frames(self):
        self.assertEqual(cp.close_code(b"\x88\x02\x03\xe8"), "1000")  # server: unmasked
        self.assertEqual(cp.close_code(b"\x88\x06\x03\xe8idle"), "1000 idle")  # with a reason
        mask = b"\x01\x02\x03\x04"
        payload = bytes(x ^ mask[i % 4] for i, x in enumerate(b"\x03\xf3"))  # 1011
        self.assertEqual(cp.close_code(b"\x88\x82" + mask + payload), "1011")
        for chunk in (b"", b"\x81\x02hi", b"\x88\x00", b"\x88\x82\x01\x02"):
            self.assertIsNone(cp.close_code(chunk))

    def test_pipe_reports_the_close_code(self):
        import socket
        a, b = socket.socketpair()
        self.assertEqual(cp.pipe(io_reader(b"\x82\x01x", b"\x88\x02\x03\xe9"), a)["close"], "1001")
        a.close(), b.close()


def io_reader(*chunks):
    it = iter(chunks)
    return lambda n: next(it, b"")


class FakeWsUpstream:
    """A plain TCP server for 1 connection: reads the upgrade request, answers `head`, then echoes the bytes back."""

    def __init__(self, head=b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                 b"Sec-WebSocket-Accept: x\r\n\r\n", echo=True):
        import socket, threading
        self.head, self.echo, self.request = head, echo, b""
        self.srv = socket.create_server(("127.0.0.1", 0))
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        c, _ = self.srv.accept()
        f = c.makefile("rb")
        while (line := f.readline()) not in (b"\r\n", b""):
            self.request += line
        c.sendall(self.head)
        while self.echo and (b := f.read1(4096)):
            c.sendall(b)
        c.close()

    def connect(self, host, port, timeout):
        import socket
        self.connected = (host, port)
        return socket.create_connection(self.srv.getsockname(), timeout=timeout)


class WebSocketHandler(unittest.TestCase):
    def open(self, upstream, key="k1", path="/modal/v1/listen?language=en"):
        import os, socket, threading
        from http.server import ThreadingHTTPServer
        from unittest import mock
        cp.TARGETS, cp.DEFAULT, cp.TIMEOUT, cp.COLD_WAIT, cp.WARM_SECONDS = T, "modal", 5, 2, 300
        srv = ThreadingHTTPServer(("127.0.0.1", 0), cp.H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        p1 = mock.patch.object(cp, "connect", upstream.connect)
        p2 = mock.patch.dict(os.environ, {"MODAL_API_KEY": "mk"})
        p1.start(), p2.start()
        self.addCleanup(p1.stop), self.addCleanup(p2.stop)
        s = socket.create_connection(("127.0.0.1", srv.server_port), timeout=5)
        self.addCleanup(s.close)
        s.sendall((f"GET {path} HTTP/1.1\r\nHost: gw\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: abc==\r\nSec-WebSocket-Version: 13\r\n"
                   + (f"x-forwarded-authorization: Token {key}\r\n" if key else "") + "\r\n").encode())
        f = s.makefile("rb")
        head = b""
        while (line := f.readline()) not in (b"\r\n", b""):
            head += line
        return s, f, head.decode()

    def test_upgrade_passes_and_bytes_flow_both_ways(self):
        up = FakeWsUpstream()
        s, f, head = self.open(up)
        self.assertTrue(head.startswith("HTTP/1.1 101"), head)
        s.sendall(b"\x82\x02ab")
        self.assertEqual(f.read(4), b"\x82\x02ab")
        self.assertEqual(up.connected, ("ws--m.modal.run", 443))
        req = up.request.decode()
        self.assertTrue(req.startswith("GET /v1/listen?language=en HTTP/1.1"), req)
        self.assertIn("Authorization: Bearer mk", req)
        self.assertNotIn("k1", req)

    def test_no_key_is_401_and_no_upstream_call(self):
        up = FakeWsUpstream()
        s, f, head = self.open(up, key="")
        self.assertTrue(head.startswith("HTTP/1.1 401"), head)
        self.assertIn("access-control-allow-origin: *", head.lower())
        self.assertFalse(hasattr(up, "connected"))

    def test_upstream_refusal_keeps_its_status(self):
        up = FakeWsUpstream(head=b"HTTP/1.1 401 Unauthorized\r\nContent-Type: text/plain\r\nContent-Length: 6\r\n\r\nno key", echo=False)
        s, f, head = self.open(up)
        self.assertTrue(head.startswith("HTTP/1.1 401"), head)
        self.assertIn("access-control-allow-origin: *", head.lower())

    def test_no_handshake_answer_in_cold_wait_is_429(self):
        import socket, threading
        quiet = socket.create_server(("127.0.0.1", 0))  # accepts, never answers
        self.addCleanup(quiet.close)

        class Quiet(FakeWsUpstream):
            def __init__(self):
                pass
        up = Quiet()
        up.connect = lambda h, p, t: socket.create_connection(quiet.getsockname(), timeout=t)
        s, f, head = self.open(up)
        self.assertTrue(head.startswith("HTTP/1.1 429"), head)
        self.assertIn("retry-after: 30", head.lower())


if __name__ == "__main__":
    unittest.main()
