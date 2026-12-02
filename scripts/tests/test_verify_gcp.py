import importlib.util, pathlib, unittest

HERE = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("verify_gcp", HERE / "verify-gcp.py")
vg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vg)


class Tabs(unittest.TestCase):
    def test_host_drops_the_platform_path(self):
        self.assertEqual(vg.host("https://stt-b-x.ew.gateway.dev/modal"), "stt-b-x.ew.gateway.dev")
        self.assertEqual(vg.host("https://tts-a.gateway.dev"), "tts-a.gateway.dev")

    def test_targets_every_platform_and_the_wake_route(self):
        m = {"id": "stt-b", "type": "stt", "base_url": "https://g/modal", "features": {"wake": "/health"},
             "platforms": [{"id": "modal", "base_url": "https://g/modal"}, {"id": "vertex", "base_url": "https://g/vertex"}]}
        bases, routes = vg.targets(m)
        self.assertEqual(bases, [("stt-b@modal", "https://g/modal"), ("stt-b@vertex", "https://g/vertex")])
        self.assertEqual(routes[-1], ("GET", "/health"))
        self.assertEqual(vg.targets({"id": "t", "type": "tts", "base_url": "https://t"}), ([("t", "https://t")], [("POST", "/v1/audio/speech")]))
        self.assertIn(("GET", "/v1/audio/voices"), vg.targets({"id": "t", "type": "tts", "base_url": "u", "features": {"voices": True}})[1])


if __name__ == "__main__":
    unittest.main()
