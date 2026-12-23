import base64, importlib.util, sys, tempfile, unittest, wave
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
ROOT = HERE.parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = sys.modules[name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mac = load("mac", ROOT / "local-mac" / "mac.py")
model = load("tts_b_model", HERE / "model.py")
server = load("tts_b_server", HERE / "server.py")  # the checks import no FastAPI and no MLX
Ctx = mac.Ctx
SERVED = model.SERVED_MODEL
REF = "data:audio/wav;base64," + base64.b64encode(b"RIFF....WAVE").decode()


def body(**kw):
    return {"model": SERVED, "input": "Hello.", "ref_audio": REF, "ref_text": "Hi.", **kw}


class Hooks(unittest.TestCase):
    def test_command_env_has_no_secret_and_the_mac_values(self):
        ctx = Ctx(repo=Path("/r"), dir=Path("/r/.local/tts-b"), port=8689,
                  env={"LOCAL_API_KEY": "k" * 32, "HF_TOKEN": "x", "GOOGLE_APPLICATION_CREDENTIALS": "y", "PATH": "/bin"})
        argv, env = model.command(ctx)
        self.assertEqual(argv, ["/r/.local/tts-b/venv/bin/python", str(HERE / "server.py")])
        self.assertEqual((env["HOST"], env["PORT"], env["HF_HUB_OFFLINE"]), ("127.0.0.1", "8689", "1"))
        self.assertEqual(env["MODEL_DIR"], "/r/.local/tts-b/weights/qwen3-tts")
        self.assertEqual(env["SERVED_MODEL"], SERVED)
        for k in ("LOCAL_API_KEY", "HF_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS"):
            self.assertNotIn(k, env)

    def test_served_model_is_the_cloud_name(self):
        self.assertIn(f'served_model = "{SERVED}"', (HERE.parent / "main.tf").read_text())

    def test_real_model_json_is_valid(self):
        models = mac.load_models(ROOT)
        self.assertEqual(mac.validate(models, ROOT, 16), [])
        tts = [x for x in models if x["name"] == "tts-b"]
        self.assertEqual([(x["port"], x.get("default")) for x in tts], [(8689, False)])

    def test_check_wav(self):
        with tempfile.TemporaryDirectory() as d:
            good, out = Path(d) / "a.wav", Path(d) / "out.wav"
            with wave.open(str(good), "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(24000), w.writeframes(b"\0\0" * 36000)
            self.assertIsNone(model.check_wav(good.read_bytes(), out))
            self.assertIn("not a WAV", model.check_wav(b"nope", out))


class RequestChecks(unittest.TestCase):
    def bad(self, b, words):
        with self.assertRaises(server.BadRequest) as e:
            server.check_request(b, SERVED)
        self.assertIn(words, str(e.exception))

    def test_a_good_body_gives_the_generate_arguments(self):
        args = server.check_request(body(language="English", speed=1, max_new_tokens=99), SERVED)
        self.assertEqual((args["lang_code"], args["format"], args["stream"]), ("english", "wav", False))
        self.assertEqual(args["ref"], b"RIFF....WAVE")

    def test_a_stream_is_raw_pcm(self):
        args = server.check_request(body(stream=True, response_format="pcm", stream_format="audio"), SERVED)
        self.assertEqual((args["format"], args["stream"]), ("pcm", True))
        self.assertEqual(server.check_request(body(stream=True), SERVED)["format"], "pcm")
        self.bad(body(stream=True, response_format="wav"), "raw PCM only")
        self.bad(body(stream=True, response_format="pcm", stream_format="event"), "raw PCM only")

    def test_ref_audio_must_be_a_data_url(self):
        for value in ("/etc/hosts", "https://example.com/a.wav", "aGVsbG8=", None, 5):
            self.bad(body(ref_audio=value), "data URL")
        self.bad(body(ref_audio="data:audio/wav,plain"), "base64 data URL")
        self.bad(body(ref_audio="data:audio/wav;base64,%%%"), "not valid base64")
        self.bad(body(ref_audio="data:audio/wav;base64," + "A" * (server.MAX_REF_BYTES * 2)), "10 MB")

    def test_model_must_be_the_served_one_or_missing(self):
        self.bad(body(model="mlx-community/Kokoro-82M-bf16"), "model must be")
        self.assertTrue(server.check_request({k: v for k, v in body().items() if k != "model"}, SERVED))

    def test_the_other_fields(self):
        self.bad(body(input=""), "input")
        self.bad(body(input="a" * (server.MAX_INPUT + 1)), "longer than")
        self.bad(body(ref_text=" "), "ref_text")
        self.bad(body(voice="alloy"), "no fixed voices")
        self.bad(body(language="klingon"), "language")
        self.bad(body(response_format="aac"), "response_format")
        self.bad(body(stream="yes"), "stream")
        self.bad([], "JSON object")


if __name__ == "__main__":
    unittest.main()
