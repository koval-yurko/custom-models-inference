import base64
import contextlib
import io
import shutil
import struct
import threading
import time
import unittest
import wave
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient

from speech_engine import main, pipeline, speakers
from speech_engine.logic import Word

SR = 16000
B64 = base64.b64encode(b"audio").decode()
SPK1, SPK2 = "0b8e3f6a-1c2d-4e5f-8a9b-0c1d2e3f4a5b", "1c9f4a7b-2d3e-4f60-9bac-1d2e3f4a5b6c"
SMP1, SMP2 = "2d0a5b8c-3e4f-4a71-8cbd-2e3f4a5b6c7d", "3e1b6c9d-4f50-4b82-9dce-3f4a5b6c7d8e"
DIAR = {"mode": {"type": "verbatim", "diarization_mode": "speaker", "timestamp_granularities": ["word"]}}


def body(tc=DIAR):
    return {"input": [{"type": "audio", "data": B64, "mime_type": "audio/wav"}],
            "generation_config": {"transcription_config": tc}}


class FakeModels:
    def __init__(self, texts=("Hello there.", "Hi."), detected="English", align_error=False):
        self.texts, self.detected, self.align_error = list(texts), detected, align_error
        self.transcribe_calls, self.align_calls = [], []

    clusters = {"A": np.array([1.0, 0, 0]), "B": np.array([0, 1.0, 0])}
    turn_vectors = None  # embed() answers for the turns; None: each turn as its cluster
    diarize_calls: list

    def diarize(self, audio, sr, num_speakers=None):
        self.diarize_calls = getattr(self, "diarize_calls", []) + [num_speakers]
        return [(0.0, 4.0, "A"), (5.0, 9.0, "B")], self.clusters

    def embed(self, clips, sr):
        self.embed_calls = getattr(self, "embed_calls", []) + [len(clips)]
        if len(clips) == 2 and self.turn_vectors is None:
            return [self.clusters["A"], self.clusters["B"]]
        if len(clips) == 2:
            return self.turn_vectors
        return [np.array([0, 0, 1.0]) for _ in clips]  # a sample from a URL

    def transcribe(self, clips, sr, language):
        self.transcribe_calls.append((len(clips), max(len(c) / sr for c in clips), language))
        if len(clips) == 1 and language is None:
            return [("Hello there.", self.detected)]
        return [(t, language or self.detected) for t in self.texts[:len(clips)]]

    def align(self, clip, sr, text, language):
        self.align_calls.append(text)
        if self.align_error:
            raise RuntimeError("aligner failed")
        return [Word(w, 0.1 * i, 0.1 * i + 0.1) for i, w in enumerate(text.split())]

    def read_audio(self, uri):
        return b"audio"


@contextlib.contextmanager
def ready_client(models):
    with mock.patch.object(pipeline, "decode", return_value=(np.zeros(10 * SR, np.float32), SR)):
        with TestClient(main.create_app(lambda: models, "B")) as c:
            for _ in range(100):
                if c.get("/health").status_code == 200:
                    break
                time.sleep(0.05)
            yield c


def words(resp):
    return resp.json()["steps"][0]["content"][0].get("annotations", [])


class MainTest(unittest.TestCase):
    def test_not_ready_503(self):
        gate = threading.Event()

        def load():
            gate.wait(5)
            return FakeModels()

        with TestClient(main.create_app(load, "B")) as c:
            self.assertEqual(c.get("/health").status_code, 503)
            r = c.post("/v1beta/interactions", json=body())
            self.assertEqual(r.status_code, 503)
            self.assertEqual(r.json()["error"]["status"], "UNAVAILABLE")
            gate.set()

    def test_not_ready_on_runpod_is_204(self):
        # Runpod load balancing stops a worker that answers anything but 200 or 204 for about 10 min.
        gate = threading.Event()

        def load():
            gate.wait(5)
            return FakeModels()

        with mock.patch.dict(main.SETUP, {"platform": "runpod"}), TestClient(main.create_app(load, "B")) as c:
            self.assertEqual(c.get("/health").status_code, 204)
            self.assertEqual(c.get("/ping").status_code, 204)  # the path the Runpod probe uses
            gate.set()

    def test_ready_prints_line(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), ready_client(FakeModels()) as c:
            self.assertEqual(c.get("/health").status_code, 200)
        self.assertIn("models ready", out.getvalue())

    def test_slack_ready_and_scaled_to_0(self):
        with mock.patch.dict("os.environ", {"SLACK_TITLE": "STT-A on Runpod"}), mock.patch.object(main, "slack") as s:
            with ready_client(FakeModels()):
                pass
        self.assertEqual([c.args[0] for c in s.call_args_list], ["🟢 STT-A on Runpod is ready", "⚪ STT-A on Runpod scaled to 0"])

    def test_slack_no_scaled_to_0_before_ready(self):
        gate = threading.Event()
        with mock.patch.object(main, "slack") as s:
            with TestClient(main.create_app(lambda: gate.wait(5), "B")):
                pass
            gate.set()
        s.assert_not_called()

    def test_slack_post(self):
        with mock.patch.dict("os.environ", {"SLACK_BOT_TOKEN": ""}), mock.patch("urllib.request.urlopen") as u:
            main.slack("x")  # Vertex AI: no token, no call
        u.assert_not_called()
        out = io.StringIO()
        with mock.patch.dict("os.environ", {"SLACK_BOT_TOKEN": "t", "SLACK_CHANNEL": "#m"}), contextlib.redirect_stdout(out), \
                mock.patch("urllib.request.urlopen", side_effect=OSError("down")) as u:
            main.slack("x")  # a failure is printed, never raised
        self.assertEqual(u.call_args.args[0].full_url, "https://slack.com/api/chat.postMessage")
        self.assertIn("slack: down", out.getvalue())

    def test_transcribe_two_speakers(self):
        with ready_client(FakeModels()) as c:
            r = c.post("/v1beta/interactions", json=body())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["output_text"], "Hello there.\nHi.")
        self.assertEqual({w["speaker"] for w in words(r)}, {"spk_1", "spk_2"})
        self.assertEqual(words(r)[2]["start_offset"], "5.000s")  # aligner time + turn start
        self.assertEqual(r.json()["audio_seconds"], 10.0)

    def test_answer_has_setup(self):
        setup = {"asr": "A", "aligner": "B", "diarization": "C", "image_tag": "9", "platform": "runpod"}
        m = FakeModels()
        m.gpu = "NVIDIA RTX A5000"
        with mock.patch.object(main, "SETUP", setup), ready_client(m) as c:
            r = c.post("/v1beta/interactions", json=body())
        self.assertEqual(r.json()["setup"], {**setup, "gpu": "NVIDIA RTX A5000"})

    def test_port(self):
        self.assertEqual(main.port({"PORT": "8000", "AIP_HTTP_PORT": "8080"}), 8000)
        self.assertEqual(main.port({"AIP_HTTP_PORT": "9000"}), 9000)
        self.assertEqual(main.port({}), 8080)

    def test_language_detected_once(self):
        m = FakeModels()
        with ready_client(m) as c:
            c.post("/v1beta/interactions", json=body())
        self.assertEqual(len(m.transcribe_calls), 2)
        n, longest, lang = m.transcribe_calls[0]
        self.assertEqual((n, lang), (1, None))
        self.assertLessEqual(longest, 30)
        self.assertEqual(m.transcribe_calls[1][0::2], (2, "English"))

    def test_given_language_skips_detection(self):
        m = FakeModels()
        with ready_client(m) as c:
            c.post("/v1beta/interactions", json=body({**DIAR, "language_codes": ["de-DE"]}))
        self.assertEqual([x[2] for x in m.transcribe_calls], ["German"])

    def test_non_aligner_language_estimates(self):
        m = FakeModels(texts=("สวัสดี ครับ", "ดี"), detected="Thai")
        with ready_client(m) as c:
            r = c.post("/v1beta/interactions", json=body())
        self.assertEqual(m.align_calls, [])
        for w in words(r):
            start, end = float(w["start_offset"][:-1]), float(w["end_offset"][:-1])
            self.assertTrue((0 <= start <= end <= 4) or (5 <= start <= end <= 9), w)

    def test_mixed_detected_language(self):
        m = FakeModels(detected="Chinese,English")
        with ready_client(m) as c:
            c.post("/v1beta/interactions", json=body())
        self.assertEqual(m.transcribe_calls[1][2], "Chinese")

    def test_empty_text_skips_aligner(self):
        m = FakeModels(texts=("", "Hi."))
        with ready_client(m) as c:
            r = c.post("/v1beta/interactions", json=body())
        self.assertEqual(m.align_calls, ["Hi."])
        self.assertEqual(r.json()["output_text"], "Hi.")

    def test_aligner_failure_falls_back(self):
        with ready_client(FakeModels(align_error=True)) as c:
            r = c.post("/v1beta/interactions", json=body())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(words(r)[0], {"type": "word_info", "text": "Hello", "speaker": "spk_1",
                                       "start_offset": "0.000s", "end_offset": "1.818s"})

    def test_no_annotations_skips_aligner(self):
        m = FakeModels()
        with ready_client(m) as c:
            r = c.post("/v1beta/interactions", json=body({"mode": "verbatim"}))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(m.align_calls, [])
        self.assertEqual(words(r), [])

    def test_internal_error_is_generic(self):
        m = FakeModels()
        m.diarize = mock.Mock(side_effect=RuntimeError("secret detail"))
        with contextlib.redirect_stderr(io.StringIO()) as err, ready_client(m) as c:
            r = c.post("/v1beta/interactions", json=body())
        self.assertEqual(r.status_code, 500)
        self.assertEqual(r.json()["error"]["message"], "internal error")
        self.assertIn("secret detail", err.getvalue())

    def test_bad_request(self):
        with ready_client(FakeModels()) as c:
            r = c.post("/v1beta/interactions", json=body({"mode": {"type": "smart", "diarization_mode": "speaker"}}))
            self.assertEqual(r.status_code, 400)
            self.assertEqual(r.json()["error"]["status"], "INVALID_ARGUMENT")
            r = c.post("/v1beta/interactions", content=b"not json", headers={"content-type": "application/json"})
            self.assertEqual(r.status_code, 400)

    def test_known_speakers_name_clusters_and_cache_new_embeddings(self):
        m = FakeModels()
        known = [{"id": SPK1, "samples": [{"id": SMP1, "embedding": speakers.to_b64(np.array([0.9, 0.1, 0]))}]},
                 {"id": SPK2, "samples": [{"id": SMP2, "uri": "https://storage.googleapis.com/B/speakers/x/s.wav"}]}]
        with mock.patch.dict(main.SETUP, {"diarization": "pyannote/x"}), ready_client(m) as c:
            r = c.post("/v1beta/interactions", json=body({**DIAR, "known_speakers": known,
                                                          "embedding_model": "pyannote/x", "num_speakers": 2}))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([w["speaker"] for w in words(r)][:1], [f"known:{SPK1}"])
        self.assertEqual(words(r)[-1]["speaker"], "spk_1")  # B matches no known speaker: the sample of SPK2 is [0,0,1]
        match = r.json()["speaker_match"]
        self.assertEqual(list(match["sample_embeddings"]), [SMP2])  # only the URL sample was embedded
        self.assertEqual(match["moved_turns"], 0)
        self.assertEqual({x["cluster"]: x["label"] for x in match["clusters"]}, {"A": f"known:{SPK1}", "B": "spk_1"})
        self.assertEqual(m.diarize_calls, [2])

    def test_known_speaker_takes_a_turn_of_another_cluster(self):
        m = FakeModels()
        m.turn_vectors = [np.array([1.0, 0, 0]), np.array([1.0, 0.05, 0])]  # turn 2 sounds like the known speaker
        known = [{"id": SPK1, "samples": [{"id": SMP1, "embedding": speakers.to_b64(np.array([1.0, 0, 0]))}]}]
        with mock.patch.dict(main.SETUP, {"diarization": "pyannote/x"}), ready_client(m) as c:
            r = c.post("/v1beta/interactions", json=body({**DIAR, "known_speakers": known, "embedding_model": "pyannote/x"}))
        self.assertEqual({w["speaker"] for w in words(r)}, {f"known:{SPK1}"})
        self.assertEqual(r.json()["speaker_match"]["moved_turns"], 1)

    def test_turn_move_compares_with_the_clusters_of_this_file(self):
        # The library sample is from another recording (cosine 0.6 with cluster A). Turn 1 is near A (0.8) and less near
        # B (0.6); against the library centroid (0.48) it would move to B.
        m = FakeModels()
        m.turn_vectors = [np.array([0.8, 0.6, 0]), np.array([0, 1.0, 0])]
        known = [{"id": SPK1, "samples": [{"id": SMP1, "embedding": speakers.to_b64(np.array([0.6, 0, 0.8]))}]}]
        with mock.patch.dict(main.SETUP, {"diarization": "pyannote/x"}), ready_client(m) as c:
            r = c.post("/v1beta/interactions", json=body({**DIAR, "known_speakers": known, "embedding_model": "pyannote/x"}))
        self.assertEqual(words(r)[0]["speaker"], f"known:{SPK1}")
        self.assertEqual(r.json()["speaker_match"]["moved_turns"], 0)

    def test_other_embedding_model_is_rejected(self):
        known = [{"id": SPK1, "samples": [{"id": SMP1, "embedding": speakers.to_b64(np.array([1.0, 0, 0]))}]}]
        with mock.patch.dict(main.SETUP, {"diarization": "pyannote/x"}), ready_client(FakeModels()) as c:
            r = c.post("/v1beta/interactions", json=body({**DIAR, "known_speakers": known, "embedding_model": "old"}))
        self.assertEqual(r.status_code, 400)

    def test_speaker_vectors_keep_labels_in_the_next_chunk(self):
        m = FakeModels()
        tc = {**DIAR, "speaker_vectors": True, "embedding_model": "pyannote/x"}
        with mock.patch.dict(main.SETUP, {"diarization": "pyannote/x"}), ready_client(m) as c:
            first = c.post("/v1beta/interactions", json=body(tc)).json()["speakers"]
            m.clusters = {"A": np.array([0, 0.9, 0.1]), "B": np.array([0, 0, 1.0])}  # A: spk_2 again; B: a new voice
            r = c.post("/v1beta/interactions", json=body({**tc, "known_speakers": first}))
            m.diarize = lambda *a: ([], {})  # a silent chunk loses nobody
            silent = c.post("/v1beta/interactions", json=body({**tc, "known_speakers": r.json()["speakers"]}))
        self.assertEqual([s["label"] for s in first], ["spk_1", "spk_2"])
        self.assertEqual([words(r)[0]["speaker"], words(r)[-1]["speaker"]], ["spk_2", "spk_3"])
        self.assertEqual(silent.json()["speakers"], r.json()["speakers"])

    def test_no_known_speakers_no_match_block(self):
        with ready_client(FakeModels()) as c:
            r = c.post("/v1beta/interactions", json=body())
        self.assertNotIn("speaker_match", r.json())

    def openai(self, c, **fields):
        return c.post("/v1/audio/transcriptions", files={"file": ("a.wav", b"audio", "audio/wav")},
                      data={"model": "qwen3-asr", "response_format": "verbose_json",
                            "timestamp_granularities[]": "segment", **fields})

    def test_openai_verbose_json(self):
        m = FakeModels()
        with ready_client(m) as c:
            r = self.openai(c)
        self.assertEqual(r.status_code, 200, r.text)
        out = r.json()
        self.assertEqual((out["text"], out["language"], out["duration"]), ("Hello there.", "en", 10.0))
        self.assertEqual([(s["start"], s["end"], s["text"]) for s in out["segments"]], [(0.0, 0.2, "Hello there.")])
        self.assertNotIn("speaker", out["segments"][0])
        self.assertFalse(hasattr(m, "diarize_calls"))  # no Pyannote by default
        self.assertEqual(m.align_calls, ["Hello there."])  # segments need word times

    def test_openai_diarize_and_language(self):
        m = FakeModels()
        with ready_client(m) as c:
            r = self.openai(c, diarize="true", language="de")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([s["speaker"] for s in r.json()["segments"]], ["spk_1", "spk_2"])
        self.assertEqual(r.json()["language"], "de")
        self.assertEqual([x[2] for x in m.transcribe_calls], ["German"])

    def test_openai_silence(self):
        with ready_client(FakeModels(texts=("",))) as c:
            r = self.openai(c)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["segments"], r.json()["text"]), ([], ""))

    def test_openai_bad_requests(self):
        with ready_client(FakeModels()) as c:
            r = self.openai(c, language="xx")
            self.assertEqual(r.status_code, 400)
            self.assertEqual(r.json()["error"]["type"], "invalid_request_error")
            self.assertIn("xx", r.json()["error"]["message"])
            self.assertEqual(self.openai(c, response_format="srt").status_code, 400)
            r = c.post("/v1/audio/transcriptions", data={"model": "x"})  # no file
            self.assertEqual((r.status_code, r.json()["error"]["message"]), (400, "file is required"))
            r = c.post("/v1/audio/transcriptions", json={"file": "x"})  # not a form
            self.assertEqual(r.status_code, 400)
        with mock.patch.object(pipeline, "decode", side_effect=pipeline.BadRequest("audio does not decode")), \
                TestClient(main.create_app(lambda: FakeModels(), "B")) as c:
            for _ in range(100):
                if c.get("/health").status_code == 200:
                    break
                time.sleep(0.05)
            r = self.openai(c)
            self.assertEqual((r.status_code, r.json()["error"]["message"]), (400, "audio does not decode"))

    def test_openai_not_ready_503(self):
        gate = threading.Event()
        with TestClient(main.create_app(lambda: gate.wait(5) and FakeModels(), "B")) as c:
            r = self.openai(c)
            self.assertEqual((r.status_code, r.json()["error"]["type"]), (503, "server_error"))
            gate.set()

    @unittest.skipIf(shutil.which("ffmpeg") is None, "ffmpeg is not installed")
    def test_decode_wav(self):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(2), w.setsampwidth(2), w.setframerate(8000)
            w.writeframes(struct.pack("<2h", 1000, 1000) * 8000)
        audio, sr = pipeline.decode(buf.getvalue())
        self.assertEqual(sr, 16000)
        self.assertAlmostEqual(len(audio) / sr, 1.0, delta=0.01)
        audio, sr = pipeline.decode(buf.getvalue(), max_seconds=0.5)  # -t stops the decode early
        self.assertAlmostEqual(len(audio) / sr, 0.5, delta=0.01)
        with self.assertRaises(pipeline.BadRequest):
            pipeline.decode(b"not audio")


if __name__ == "__main__":
    unittest.main()


class PredictAndRunTest(unittest.TestCase):
    def client(self, calls):
        def run(m, job):
            calls.append(job)
            return {"output_text": "hi"}
        return TestClient(main.create_app(lambda: FakeModels(), "B", run=run, languages=frozenset({"pl"})))

    def wait(self, c):
        for _ in range(100):
            if c.get("/health").status_code == 200:
                return
            time.sleep(0.05)

    def test_predict_uses_run(self):
        calls = []
        with self.client(calls) as c:
            self.wait(c)
            r = c.post("/predict", json={"instances": [{"audio_uri": "gs://B/a", "language": "pl"}],
                                         "parameters": {"vad": True}})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["predictions"][0]["output_text"], "hi")
            self.assertEqual((calls[0].uri, calls[0].language, calls[0].vad, calls[0].diarize), ("gs://B/a", "pl", True, True))
            r = c.post("/v1beta/interactions", json=body())  # the same run on the Gemini route
            self.assertEqual(r.status_code, 200)
            self.assertEqual(len(calls), 2)

    def test_predict_bad_requests(self):
        calls = []
        with self.client(calls) as c:
            self.wait(c)
            for b in ({"instances": [{"audio_uri": "gs://other/a"}]},
                      {"instances": [{"audio_uri": "https://evil.io/B/a"}]},
                      {"instances": [{"audio_uri": "gs://B/../x/a"}]}, {"instances": []}):
                self.assertEqual(c.post("/predict", json=b).status_code, 400, b)
            self.assertEqual(calls, [])
