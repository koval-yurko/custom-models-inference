import importlib.util, sys, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
ROOT = HERE.parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = sys.modules[name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mac = load("mac", ROOT / "local-mac" / "mac.py")
model = load("stt_b_model", HERE / "model.py")
Ctx = mac.Ctx


class Pure(unittest.TestCase):
    def test_whisper_revision_from_the_real_dockerfile(self):
        text = (model.engine(ROOT) / "Dockerfile").read_text()
        self.assertEqual(model.whisper_revision(text), "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf")
        self.assertEqual(model.whisper_revision(text, model.NEMOTRON_REPO), "52a432672732425e4c19765b9fec9b5810e6f4ba")
        self.assertTrue(all(f"'{f}'" in text for f in model.NEMOTRON_FILES))  # the same files as the image

    def test_pyannote_revision_from_the_real_main_tf(self):
        text = (model.stt_b(ROOT) / "main.tf").read_text()
        self.assertEqual(model.pyannote_revision(text), "3533c8cf8e369892e6b79ff1bf80f7b0286a54ee")

    def test_gcs_files_drops_folders_and_keeps_relative_paths(self):
        src = "gs://p-models/stt-a-qwen3-asr-diar/pyannote"
        listing = f"{src}/:\n{src}/config.yaml\n{src}/embedding/:\n{src}/embedding/pytorch_model.bin\n"
        self.assertEqual(model.gcs_files(listing, src), ["config.yaml", "embedding/pytorch_model.bin"])

    def test_gcloud_env_maps_the_key_file(self):
        env = model.gcloud_env(Path("/r"), {"GOOGLE_APPLICATION_CREDENTIALS": "/k.json"})
        self.assertEqual((env["CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE"], env["CLOUDSDK_CONFIG"]), ("/k.json", "/r/.gcloud"))

    def test_pyannote_ready_needs_the_marker(self):
        self.assertFalse(model.pyannote_ready(Path("/nowhere")))

    def test_command_env_has_no_secret_and_the_mac_values(self):
        ctx = Ctx(repo=Path("/r"), dir=Path("/r/.local/stt-b"), port=8688,
                  env={"LOCAL_API_KEY": "k" * 32, "HF_TOKEN": "x", "GOOGLE_APPLICATION_CREDENTIALS": "y", "PATH": "/bin"})
        argv, env = model.command(ctx)
        self.assertEqual(argv, ["/r/.local/stt-b/venv/bin/python", "-m", "whisper_engine.main"])
        self.assertEqual((env["HOST"], env["PORT"], env["STT_DEVICE"]), ("127.0.0.1", "8688", "mps"))
        self.assertEqual((env["WHISPER_COMPUTE"], env["HF_HUB_OFFLINE"], env["LIVE_PARTIAL_SECONDS"]), ("float16", "1", "2"))
        self.assertEqual(env["WHISPER_DIR"], "/r/.local/stt-b/weights/whisper")
        self.assertEqual(env["DIAR_DIR"], "/r/.local/stt-b/weights/nemotron-diar")
        self.assertEqual(env["SPEAKERS_DIR"], "/r/.local/stt-b/speakers")
        self.assertEqual(env["MODEL"], "/r/.local/stt-b/weights/pyannote")
        self.assertEqual(env["PYTHONPATH"], "/r/deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine:"
                                            "/r/deployments/stt-a-qwen3-asr-diar/services/speech_engine")
        for k in ("LOCAL_API_KEY", "HF_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS"):
            self.assertNotIn(k, env)

    def test_real_model_json_is_valid(self):
        models = mac.load_models(ROOT)
        self.assertEqual(mac.validate(models, ROOT, 16), [])
        self.assertEqual([x["port"] for x in models if x["name"] == "stt-b"], [8688])

    def test_requirements_point_at_the_engine(self):
        first = (HERE / "requirements.txt").read_text().splitlines()[0]
        self.assertEqual(first, "-r ../services/whisper_engine/requirements.txt")
        self.assertTrue((HERE / "../services/whisper_engine/requirements.txt").resolve().exists())


if __name__ == "__main__":
    unittest.main()
