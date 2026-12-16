import tempfile, importlib.util, pathlib, plistlib, unittest

HERE = pathlib.Path(__file__).resolve().parent.parent
ROOT = HERE.parent
spec = importlib.util.spec_from_file_location("stt_b_local", HERE / "stt-b-local.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class Pure(unittest.TestCase):
    def test_check_key(self):
        self.assertIsNotNone(m.check_key(None))
        self.assertIsNotNone(m.check_key(""))
        self.assertIsNotNone(m.check_key("k" * 31))
        self.assertIsNone(m.check_key("k" * 32))

    def test_whisper_revision_from_the_real_dockerfile(self):
        text = (ROOT / "deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/Dockerfile").read_text()
        self.assertEqual(m.whisper_revision(text), "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf")
        self.assertEqual(m.whisper_revision(text, m.NEMOTRON_REPO), "52a432672732425e4c19765b9fec9b5810e6f4ba")
        self.assertTrue(all(f"'{f}'" in text for f in m.NEMOTRON_FILES))  # the same files as the image

    def test_rotate_keeps_one_copy_and_empties_the_log(self):
        with tempfile.TemporaryDirectory() as d:
            log = pathlib.Path(d) / "server.log"
            log.write_bytes(b"x" * 20)
            m.rotate(log, max_bytes=50)
            self.assertEqual(log.stat().st_size, 20)  # under the limit: no change
            m.rotate(log, max_bytes=10)
            self.assertEqual(log.stat().st_size, 0)
            self.assertEqual((pathlib.Path(d) / "server.log.1").read_bytes(), b"x" * 20)
            m.rotate(pathlib.Path(d) / "missing.log")  # no file: no error

    def test_server_env(self):
        env = m.server_env({"LOCAL_API_KEY": "k" * 32, "HF_TOKEN": "x", "GOOGLE_APPLICATION_CREDENTIALS": "y", "PATH": "/bin"}, pathlib.Path("/r/.local/stt-b"), 8080)
        self.assertEqual((env["STT_DEVICE"], env["LIVE_PARTIAL_SECONDS"], env["HOST"], env["PORT"]),
                         ("mps", "2", "127.0.0.1", "8080"))
        self.assertEqual(env["WHISPER_DIR"], "/r/.local/stt-b/weights/whisper")
        self.assertEqual(env["DIAR_DIR"], "/r/.local/stt-b/weights/nemotron-diar")
        self.assertEqual(env["SPEAKERS_DIR"], "/r/.local/stt-b/speakers")  # the local speaker library
        self.assertEqual(env["MODEL"], "/r/.local/stt-b/weights/pyannote")
        self.assertEqual((env["WHISPER_COMPUTE"], env["HF_HUB_OFFLINE"]), ("float16", "1"))
        self.assertEqual(env["LOCAL_API_KEY"], "k" * 32)
        self.assertNotIn("HF_TOKEN", env)
        self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", env)
        paths = env["PYTHONPATH"].split(":")
        self.assertTrue(paths[0].endswith("services/whisper_engine") and paths[1].endswith("services/speech_engine"))

    def test_pyannote_revision_from_the_real_main_tf(self):
        text = (ROOT / "deployments/stt-b-whisper-turbo-fastapi/main.tf").read_text()
        self.assertEqual(m.pyannote_revision(text), "3533c8cf8e369892e6b79ff1bf80f7b0286a54ee")

    def test_gcs_files_drops_folders_and_keeps_relative_paths(self):
        src = "gs://p-models/stt-a-qwen3-asr-diar/pyannote"
        listing = f"{src}/:\n{src}/config.yaml\n{src}/embedding/:\n{src}/embedding/pytorch_model.bin\n"
        self.assertEqual(m.gcs_files(listing, src), ["config.yaml", "embedding/pytorch_model.bin"])

    def test_plist_has_no_secret_and_has_homebrew_path(self):
        data = plistlib.loads(m.plist("com.custom-models.stt-b-local", ["/r/scripts/stt-b-local.py", "start"], pathlib.Path("/r/l.log")))
        self.assertTrue(data["RunAtLoad"] and data["KeepAlive"])
        self.assertEqual(data["ThrottleInterval"], 10)
        self.assertIn("/opt/homebrew/bin", data["EnvironmentVariables"]["PATH"])
        self.assertEqual(list(data["EnvironmentVariables"]), ["PATH"])
        self.assertEqual(data["ProgramArguments"], ["/r/scripts/stt-b-local.py", "start"])
        self.assertEqual((data["StandardOutPath"], data["StandardErrorPath"]), ("/r/l.log", "/r/l.log"))
        self.assertEqual(data["WorkingDirectory"], str(ROOT))
