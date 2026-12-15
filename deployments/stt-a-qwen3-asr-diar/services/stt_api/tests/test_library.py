"""The speaker library routes and the library part of transcribe, against a fake store and a fake GPU."""
import json
import unittest
from unittest import mock

from stt_api import speakers
from tests.fakes import FID, GEMINI, FakeGpu, FakeStore, call, stored_file

WAV = 44 + 3 * 32000  # 3 s at 16 kHz, 16 bit


def add_speaker(store, name="Alice", samples=1, emb=None):
    code, p = call("POST", "/v1beta/speakers", {"name": f" {name} "}, store)
    assert code == 201, p
    ids = []
    for i in range(samples):
        code, a = call("POST", f"/v1beta/speakers/{p['id']}/samples",
                       {"file_id": FID, "version_id": "v", "start": i, "end": i + 3, "size_bytes": WAV}, store)
        assert code == 201, a
        smp = a["sample"]["id"]
        store.put(f"speakers/{p['id']}/samples/{smp}.wav", b"RIFF")
        if emb:
            name_ = f"speakers/{p['id']}/samples/{smp}.json"
            data, md, _ = store.objects[name_]
            store.put(name_, data, {**md, "emb": emb, "emb_model": "pyannote/x"})
        ids.append(smp)
    return p["id"], ids


class SpeakersTest(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        stored_file(self.store)

    def test_create_list_rename(self):
        sid, (smp,) = add_speaker(self.store)
        code, a = call("GET", "/v1beta/speakers", None, self.store)
        self.assertEqual(code, 200)
        p = a["speakers"][0]
        self.assertEqual((p["id"], p["name"]), (sid, "Alice"))
        self.assertEqual(p["samples"][0]["id"], smp)
        self.assertEqual((p["samples"][0]["file_name"], p["samples"][0]["seconds"]), ("a.mp3", 3.0))
        self.assertNotIn("_emb", p["samples"][0])
        self.assertFalse([c for c in self.store.calls[-1:] if c[0] == "read"], "the list reads no object bodies")
        self.assertEqual(call("PUT", f"/v1beta/speakers/{sid}", {"name": "Alice B."}, self.store)[1]["name"], "Alice B.")
        self.assertEqual(call("GET", "/v1beta/speakers", None, self.store)[1]["speakers"][0]["name"], "Alice B.")

    def test_sample_without_clip_is_hidden(self):
        sid, _ = add_speaker(self.store, samples=0)
        call("POST", f"/v1beta/speakers/{sid}/samples", {"file_id": FID, "start": 0, "end": 3, "size_bytes": WAV}, self.store)
        self.assertEqual(call("GET", "/v1beta/speakers", None, self.store)[1]["speakers"][0]["samples"], [])

    def test_bad_input(self):
        sid, _ = add_speaker(self.store, samples=0)
        for body in [{}, {"name": ""}, {"name": "x" * 41}]:
            self.assertEqual(call("POST", "/v1beta/speakers", body, self.store)[0], 400)
        for body in [{"file_id": FID, "start": 0, "end": 0.5, "size_bytes": WAV},  # too short
                     {"file_id": FID, "start": 0, "end": 31, "size_bytes": WAV},  # too long
                     {"file_id": "x", "start": 0, "end": 3, "size_bytes": WAV},
                     {"file_id": FID, "start": 0, "end": 3, "size_bytes": 10**7}]:
            self.assertEqual(call("POST", f"/v1beta/speakers/{sid}/samples", body, self.store)[0], 400, body)
        other = "1c9f4a7b-2d3e-4f60-9bac-1d2e3f4a5b6c"
        self.assertEqual(call("POST", f"/v1beta/speakers/{sid}/samples",
                              {"file_id": other, "start": 0, "end": 3, "size_bytes": WAV}, self.store)[0], 404)
        self.assertEqual(call("PUT", "/v1beta/speakers/bad", {"name": "x"}, self.store)[0], 400)
        self.assertEqual(call("PUT", f"/v1beta/speakers/{other}", {"name": "x"}, self.store)[0], 404)
        self.assertEqual(call("GET", f"/v1beta/speakers/{sid}", None, self.store)[0], 404)

    def test_known_full_library(self):
        cached, (c1,) = add_speaker(self.store, "Cached", emb="AAAA")
        fresh, (f1,) = add_speaker(self.store, "Fresh")
        code, a = call("POST", "/v1beta/speakers/known", None, self.store)
        self.assertEqual(code, 200, a)
        self.assertEqual(a["embedding_model"], "pyannote/x")
        sent = {k["id"]: k["samples"][0] for k in a["known_speakers"]}
        self.assertEqual(set(sent), {cached, fresh})
        self.assertEqual(sent[cached], {"id": c1, "embedding": "AAAA"})
        self.assertIn(f"/speakers/{fresh}/samples/{f1}.wav?", sent[fresh]["uri"])

    def test_known_subset(self):
        sid1, _ = add_speaker(self.store, "One")
        add_speaker(self.store, "Two")
        code, a = call("POST", "/v1beta/speakers/known", {"speakers": [sid1]}, self.store)
        self.assertEqual((code, [k["id"] for k in a["known_speakers"]]), (200, [sid1]))

    def test_known_unknown_id(self):
        add_speaker(self.store)
        other = "1c9f4a7b-2d3e-4f60-9bac-1d2e3f4a5b6c"
        self.assertEqual(call("POST", "/v1beta/speakers/known", {"speakers": [other]}, self.store)[0], 400)

    def test_known_bad_body(self):
        for body in [{"speakers": "x"}, {"speakers": ["bad"]}, [], "x"]:
            self.assertEqual(call("POST", "/v1beta/speakers/known", body, self.store)[0], 400, body)
        self.assertEqual(call("GET", "/v1beta/speakers/known", None, self.store)[0], 404)

    def test_known_too_many(self):
        add_speaker(self.store, "One")
        add_speaker(self.store, "Two")
        with mock.patch.object(speakers, "MAX_KNOWN", 1):
            self.assertEqual(call("POST", "/v1beta/speakers/known", None, self.store)[0], 400)

    def test_sample_limit(self):
        sid, _ = add_speaker(self.store, samples=speakers.MAX_SAMPLES)
        code, a = call("POST", f"/v1beta/speakers/{sid}/samples",
                       {"file_id": FID, "start": 0, "end": 3, "size_bytes": WAV}, self.store)
        self.assertEqual(code, 400)

    def test_sample_audio_and_delete(self):
        sid, (smp,) = add_speaker(self.store)
        code, a = call("GET", f"/v1beta/speakers/{sid}/samples/{smp}/audio", None, self.store)
        self.assertEqual(code, 200)
        self.assertIn(f"/B/speakers/{sid}/samples/{smp}.wav?", a["url"])
        self.assertEqual(call("DELETE", f"/v1beta/speakers/{sid}/samples/{smp}", None, self.store)[0], 200)
        self.assertFalse([n for n in self.store.objects if smp in n])
        self.assertEqual(call("DELETE", f"/v1beta/speakers/{sid}/samples/{smp}", None, self.store)[0], 404)

    def test_delete_speaker_clips_first(self):
        sid, _ = add_speaker(self.store, samples=2)
        self.store.calls.clear()
        self.assertEqual(call("DELETE", f"/v1beta/speakers/{sid}", None, self.store)[0], 200)
        deleted = [c[1] for c in self.store.calls if c[0] == "delete"]
        self.assertTrue(deleted[0].endswith(".wav") and deleted[1].endswith(".wav"))
        self.assertFalse([n for n in self.store.objects if n.startswith("speakers/")])

    def test_transcribe_sends_library_and_caches_new_embeddings(self):
        cached, (c1,) = add_speaker(self.store, "Cached", emb="AAAA")
        fresh, (f1,) = add_speaker(self.store, "Fresh")
        answer = {**GEMINI, "setup": {"diarization": "pyannote/x"},
                  "speaker_match": {"clusters": [], "moved_turns": 0, "sample_embeddings": {f1: "BBBB"}}}
        gpu = FakeGpu(body=answer)
        code, v = call("POST", f"/v1beta/files/{FID}/transcribe", {"diarization": True, "num_speakers": 2}, self.store, gpu)
        self.assertEqual(code, 201, v)
        tc = gpu.calls[0][1]["generation_config"]["transcription_config"]
        self.assertEqual(tc["num_speakers"], 2)
        self.assertEqual(tc["embedding_model"], "pyannote/x")
        sent = {k["id"]: k["samples"][0] for k in tc["known_speakers"]}
        self.assertEqual(sent[cached], {"id": c1, "embedding": "AAAA"})
        self.assertIn(f"/speakers/{fresh}/samples/{f1}.wav?", sent[fresh]["uri"])
        self.assertNotIn("sample_embeddings", v["response"]["speaker_match"])
        self.assertEqual(v["settings"]["num_speakers"], 2)
        self.assertEqual({k["id"] for k in v["settings"]["known_speakers"]}, {cached, fresh})
        md = self.store.objects[f"speakers/{fresh}/samples/{f1}.json"][1]
        self.assertEqual((md["emb"], md["emb_model"]), ("BBBB", "pyannote/x"))
        self.assertEqual(json.loads(self.store.objects[f"speakers/{fresh}/samples/{f1}.json"][0])["file_id"], FID)

    def test_cache_takes_the_model_of_the_gpu_answer(self):
        # Between an apply and the Vertex AI deploy the GPU can still run the old model: tag the vector with its model.
        sid, (s1,) = add_speaker(self.store, "Fresh")
        answer = {**GEMINI, "setup": {"diarization": "pyannote/old"}, "speaker_match": {"sample_embeddings": {s1: "BBBB"}}}
        self.assertEqual(call("POST", f"/v1beta/files/{FID}/transcribe", {"diarization": True}, self.store,
                              FakeGpu(body=answer))[0], 201)
        md = self.store.objects[f"speakers/{sid}/samples/{s1}.json"][1]
        self.assertEqual(md["emb_model"], "pyannote/old")
        gpu = FakeGpu()  # our env model is pyannote/x, so the next run sends the clip URL, not the old vector
        call("POST", f"/v1beta/files/{FID}/transcribe", {"diarization": True}, self.store, gpu)
        self.assertIn("uri", gpu.calls[0][1]["generation_config"]["transcription_config"]["known_speakers"][0]["samples"][0])

    def test_cache_error_keeps_the_version(self):
        sid, (s1,) = add_speaker(self.store, "Fresh")
        answer = {**GEMINI, "setup": {"diarization": "pyannote/x"}, "speaker_match": {"sample_embeddings": {s1: "BBBB"}}}
        write = self.store.write

        def flaky(name, *a, **k):
            if name.startswith("speakers/"):
                raise OSError("GCS 503")
            return write(name, *a, **k)
        self.store.write = flaky
        code, v = call("POST", f"/v1beta/files/{FID}/transcribe", {"diarization": True}, self.store, FakeGpu(body=answer))
        self.assertEqual(code, 201, v)
        self.assertIn(f"files/{FID}/versions/{v['id']}.json", self.store.objects)

    def test_transcribe_subset_off_and_no_diarization(self):
        a, _ = add_speaker(self.store, "A")
        b, _ = add_speaker(self.store, "B")
        for body, want in [({"diarization": True, "speakers": [b]}, [b]), ({"diarization": True, "speakers": False}, None),
                           ({"diarization": False}, None)]:
            gpu = FakeGpu()
            self.assertEqual(call("POST", f"/v1beta/files/{FID}/transcribe", body, self.store, gpu)[0], 201)
            known = gpu.calls[0][1]["generation_config"]["transcription_config"].get("known_speakers")
            self.assertEqual([k["id"] for k in known] if known else None, want, body)
        self.assertEqual(call("POST", f"/v1beta/files/{FID}/transcribe", {"diarization": True, "speakers": ["x"]},
                              self.store)[0], 400)
        self.assertEqual(call("POST", f"/v1beta/files/{FID}/transcribe", {"diarization": True, "num_speakers": 9},
                              self.store)[0], 400)


if __name__ == "__main__":
    unittest.main()
