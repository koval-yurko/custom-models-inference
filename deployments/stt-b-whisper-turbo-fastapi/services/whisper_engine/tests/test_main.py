import base64
import time
import unittest
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient

from speech_engine import main as app_main
from speech_engine import speakers
from speech_engine.logic import BadRequest, Job, KnownSpeaker, Sample
from whisper_engine import pipeline
from whisper_engine.logic import WHISPER_LANGS

SR = 16000
B64 = base64.b64encode(b"audio").decode()


class FakeModels:
    def __init__(self, seconds=10.0):
        self.seconds, self.asr_calls, self.diarize_calls = seconds, [], 0
        self.gpu = "L4"

    def asr(self, audio, sr, language, vad):
        self.asr_calls.append((language, vad))
        return [(" Hello", 0.0, 0.5, 0), (" there.", 0.6, 1.0, 0), (" Hi.", 6.0, 6.4, 1)], language or "en"

    def diarize(self, audio, sr, num_speakers=None):
        self.diarize_calls += 1
        self.num_speakers = num_speakers
        return [(0.0, 4.0, "A"), (5.0, 9.0, "B")], {"A": np.array([1.0, 0, 0]), "B": np.array([0, 1.0, 0])}

    def embed(self, clips, sr):  # the 2 turns, each as its cluster
        return [np.array([1.0, 0, 0]), np.array([0, 1.0, 0])][:len(clips)]

    def read_audio(self, uri):
        return b"audio"


SPK1, SMP1 = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


def job(diarize=True, words=True, vad=False, language=None, data=b"x", uri=None, known=(), num_speakers=None):
    return Job(data=data, uri=uri, language=language, diarize=diarize, words=words, vad=vad, known=list(known),
               num_speakers=num_speakers)


class PipelineTest(unittest.TestCase):
    def run_job(self, m, j):
        with mock.patch.object(pipeline, "decode", return_value=(np.zeros(int(m.seconds * SR), np.float32), SR)):
            return pipeline.transcribe(m, j)

    def test_speakers_per_word(self):
        m = FakeModels()
        r = self.run_job(m, job(vad=True, language="pl"))
        notes = r["steps"][0]["content"][0]["annotations"]
        self.assertEqual([n["speaker"] for n in notes], ["spk_1", "spk_1", "spk_2"])
        self.assertEqual(notes[2]["start_offset"], "6.000s")
        self.assertEqual(r["output_text"], "Hello there.\nHi.")
        self.assertEqual(r["model"], "whisper-turbo-diar")
        self.assertEqual(r["audio_seconds"], 10.0)
        self.assertEqual(r["language"], "pl")
        self.assertEqual(set(r["timings"]), {"decode", "asr", "diarize", "join"})
        self.assertEqual(m.asr_calls, [("pl", True)])

    def test_known_speaker_names_its_cluster(self):
        m = FakeModels()
        known = [KnownSpeaker(SPK1, [Sample(SMP1, None, speakers.to_b64(np.array([0.9, 0.1, 0])))])]
        r = self.run_job(m, job(known=known, num_speakers=2))
        spk = [a["speaker"] for a in r["steps"][0]["content"][0]["annotations"]]
        self.assertEqual(spk, [f"known:{SPK1}", f"known:{SPK1}", "spk_1"])
        self.assertEqual(m.num_speakers, 2)
        self.assertEqual({x["cluster"]: x["label"] for x in r["speaker_match"]["clusters"]},
                         {"A": f"known:{SPK1}", "B": "spk_1"})

    def test_no_known_speakers_no_match_block(self):
        self.assertNotIn("speaker_match", self.run_job(FakeModels(), job()))

    def test_no_diarization_skips_pyannote(self):
        m = FakeModels()
        r = self.run_job(m, job(diarize=False))
        self.assertEqual(m.diarize_calls, 0)
        self.assertNotIn("speaker", r["steps"][0]["content"][0]["annotations"][0])

    def test_uri_reads_audio(self):
        m = FakeModels()
        m.read_audio = mock.Mock(return_value=b"audio")
        self.run_job(m, job(data=None, uri="gs://B/a"))
        m.read_audio.assert_called_once_with("gs://B/a")

    def test_duration_limit(self):
        with self.assertRaises(BadRequest):
            self.run_job(FakeModels(seconds=1801), job())


class AppTest(unittest.TestCase):
    def test_predict_through_the_stt_a_app(self):
        m = FakeModels()
        app = app_main.create_app(lambda: m, "B", run=pipeline.transcribe, languages=WHISPER_LANGS)
        with mock.patch.object(pipeline, "decode", return_value=(np.zeros(10 * SR, np.float32), SR)):
            with TestClient(app) as c:
                for _ in range(100):
                    if c.get("/health").status_code == 200:
                        break
                    time.sleep(0.05)
                r = c.post("/predict", json={"instances": [{"audio_uri": "gs://B/a", "language": "pl"}],
                                             "parameters": {"vad": True}})
                self.assertEqual(r.status_code, 200, r.text)
                p = r.json()["predictions"][0]
                self.assertEqual(p["steps"][0]["content"][0]["annotations"][0]["speaker"], "spk_1")
                self.assertEqual(p["setup"]["gpu"], "L4")
                bad = {"input": [{"type": "audio", "data": B64}],
                       "generation_config": {"transcription_config": {"language_codes": ["xx"]}}}
                self.assertEqual(c.post("/v1beta/interactions", json=bad).status_code, 400)

    def test_openai_transcriptions_through_the_stt_a_app(self):
        m = FakeModels()
        app = app_main.create_app(lambda: m, "B", run=pipeline.transcribe, languages=WHISPER_LANGS)
        with mock.patch.object(pipeline, "decode", return_value=(np.zeros(10 * SR, np.float32), SR)):
            with TestClient(app) as c:
                for _ in range(100):
                    if c.get("/health").status_code == 200:
                        break
                    time.sleep(0.05)
                files = {"file": ("a.flac", b"audio", "audio/flac")}
                r = c.post("/v1/audio/transcriptions", files=files,
                           data={"model": "whisper", "language": "pl", "response_format": "verbose_json"})
                self.assertEqual(r.status_code, 200, r.text)
                out = r.json()
                self.assertEqual([(s["start"], s["end"], s["text"]) for s in out["segments"]],
                                 [(0.0, 1.0, "Hello there."), (6.0, 6.4, "Hi.")])
                self.assertEqual((out["language"], out["text"]), ("pl", "Hello there. Hi."))
                self.assertEqual(m.asr_calls, [("pl", False)])
                self.assertEqual(m.diarize_calls, 0)
                r = c.post("/v1/audio/transcriptions", files=files, data={"language": "xx"})
                self.assertEqual(r.status_code, 400)

