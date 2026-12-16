import base64
import json
import time
import unittest
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient

from speech_engine import main as app_main
from speech_engine import speakers
from speech_engine.logic import BadRequest, Job, KnownSpeaker, Sample, _known, parse_request
from whisper_engine import pipeline
from whisper_engine.logic import MAX_SECONDS, WHISPER_LANGS

SR = 16000
B64 = base64.b64encode(b"audio").decode()


class FakeModels:
    vectors = {"A": np.array([1.0, 0, 0]), "B": np.array([0, 1.0, 0])}  # cluster -> voice

    def __init__(self, seconds=10.0):
        self.seconds, self.asr_calls, self.diarize_calls = seconds, [], 0
        self.gpu = "L4"

    def asr(self, audio, sr, language, vad):
        self.asr_calls.append((language, vad))
        return [(" Hello", 0.0, 0.5, 0), (" there.", 0.6, 1.0, 0), (" Hi.", 6.0, 6.4, 1)], language or "en"

    def diarize(self, audio, sr, num_speakers=None):
        self.diarize_calls += 1
        self.num_speakers = num_speakers
        return [(0.0, 4.0, "A"), (5.0, 9.0, "B")], self.vectors

    def embed(self, clips, sr):  # the 2 turns, each as its cluster
        return list(self.vectors.values())[:len(clips)]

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
        r = self.run_job(FakeModels(), job())
        self.assertNotIn("speaker_match", r)
        self.assertNotIn("speakers", r)  # voice vectors only on request

    def chunk(self, m, carried=()):
        """1 chunk as a client sends it: the speakers list of the last answer goes back as known_speakers."""
        body = {"input": [{"data": B64}], "generation_config": {"transcription_config": {
            "mode": {"diarization_mode": "speaker", "timestamp_granularities": ["word"]}, "speaker_vectors": True,
            "known_speakers": list(carried), "embedding_model": "m"}}}
        r = self.run_job(m, parse_request(json.loads(json.dumps(body)), "B", own_model="m"))
        return r, [a["speaker"] for a in r["steps"][0]["content"][0].get("annotations", [])]

    def test_chunks_keep_the_speaker_labels(self):
        m = FakeModels()
        r1, spk = self.chunk(m)
        self.assertEqual(spk, ["spk_1", "spk_1", "spk_2"])
        self.assertEqual([s["label"] for s in r1["speakers"]], ["spk_1", "spk_2"])
        # Chunk 2: Pyannote names its clusters again. A is the voice of spk_2, B is a new voice, spk_1 is silent.
        m.vectors = {"A": np.array([0.1, 1.0, 0]), "B": np.array([0, 0, 1.0])}
        r2, spk = self.chunk(m, r1["speakers"])
        self.assertEqual(spk, ["spk_2", "spk_2", "spk_3"])
        self.assertEqual({x["cluster"]: x["label"] for x in r2["speaker_match"]["clusters"]}, {"A": "spk_2", "B": "spk_3"})
        self.assertEqual([(s["label"], len(s["samples"])) for s in r2["speakers"]], [("spk_1", 1), ("spk_2", 2), ("spk_3", 1)])
        self.assertEqual([s["id"] for s in r2["speakers"][:2]], [s["id"] for s in r1["speakers"]])
        # Chunk 3: spk_1 comes back after a chunk of silence.
        m.vectors = {"A": np.array([0, 0.1, 1.0]), "B": np.array([1.0, 0, 0.1])}
        self.assertEqual(self.chunk(m, r2["speakers"])[1], ["spk_3", "spk_3", "spk_1"])

    def test_speaker_without_a_vector_keeps_its_number(self):
        m = FakeModels()
        m.vectors = {"A": np.array([1.0, 0, 0]), "B": np.zeros(3)}  # Pyannote pads a missing centroid with zeros
        r1, _ = self.chunk(m)
        self.assertEqual([(s["label"], len(s["samples"])) for s in r1["speakers"]], [("spk_1", 1), ("spk_2", 0)])
        m.vectors = {"A": np.array([1.0, 0, 0]), "B": np.array([0, 1.0, 0])}
        self.assertEqual(self.chunk(m, r1["speakers"])[1], ["spk_1", "spk_1", "spk_3"])

    def test_samples_stop_at_the_request_limit(self):
        m, carried = FakeModels(), []
        for _ in range(12):
            carried = self.chunk(m, carried)[0]["speakers"]
        self.assertEqual([len(s["samples"]) for s in carried], [10, 10])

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
        self.assertEqual(self.run_job(FakeModels(seconds=7200), job())["audio_seconds"], 7200.0)
        with self.assertRaises(BadRequest):
            self.run_job(FakeModels(seconds=7201), job())

    def test_decode_reads_past_the_limit(self):  # else ffmpeg cuts a long file and the limit never sees it
        with mock.patch.object(pipeline, "decode", return_value=(np.zeros(SR, np.float32), SR)) as d:
            pipeline.transcribe(FakeModels(), job())
        self.assertGreater(d.call_args.args[1], MAX_SECONDS)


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


class FakeLiveModels(FakeModels):
    """live_asr: 1 word per full second (the FakeAsr rule of test_live)."""

    def __init__(self, delay=0.0, period=1, read_delay=0.0):
        super().__init__()
        self.delay, self.live_calls = delay, []
        self.period, self.read_delay, self.voice = period, read_delay, np.array([1.0, 0, 0])
        from whisper_engine.priority import LiveFirst
        self.gate, self.reads, self.embed_live = LiveFirst(), 0, []

    def live_asr(self, audio, language):
        self.live_calls.append(language)
        time.sleep(self.delay)
        return [(f" w{k}", float(k), k + 0.8, 0) for k in range(int(len(audio) / SR))], language or "uk"

    def diar_session(self):
        from tests.test_speakers_live import FakeDiar
        return FakeDiar(self.period)

    def embed(self, clips, sr):
        self.embed_live.append(self.gate._live > 0)
        return [self.voice for _ in clips]

    def read_audio(self, uri):  # no test needs a real download: decode() needs ffmpeg
        self.reads += 1
        time.sleep(self.read_delay)
        raise KeyError(uri)


def pcm(seconds):
    return np.zeros(int(seconds * SR), np.int16).tobytes()


class ListenTest(unittest.TestCase):
    def client(self, m):
        from whisper_engine.main import create_live_app
        with mock.patch.dict(app_main.SETUP, {"diarization": "pyannote/x"}):
            c = TestClient(create_live_app(lambda: m, "B"))
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        for _ in range(100):
            if c.get("/health").status_code == 200:
                break
            time.sleep(0.05)
        return c

    def drop(self, ws):
        """Client close, then time for the route to return. TestClient cancels a route that still runs at exit
        (CancelledError), so this also proves the route ended."""
        ws.close()
        time.sleep(0.3)

    def closed_code(self, ws):
        from starlette.websockets import WebSocketDisconnect
        with self.assertRaises(WebSocketDisconnect) as e:
            ws.receive_json()
        return e.exception.code

    def test_parse_params(self):
        from whisper_engine.listen import parse_params
        self.assertEqual(parse_params({}), (None, True))
        self.assertEqual(parse_params({"language": "pl"}), ("pl", True))
        self.assertEqual(parse_params({"language": "multi", "interim_results": "false"}), (None, False))
        self.assertEqual(parse_params({"encoding": "linear16", "sample_rate": "16000", "channels": "1",
                                       "model": "nova-3"}), (None, True))

    def test_parse_params_rejects(self):
        from whisper_engine.listen import BadParams, parse_params
        for q in ({"encoding": "opus"}, {"sample_rate": "8000"}, {"channels": "2"}, {"language": "xx"}):
            with self.assertRaises(BadParams, msg=q):
                parse_params(q)

    def test_listen_ready_partial_final_close(self):
        from whisper_engine import listen
        with mock.patch.object(listen, "PARTIAL_SECONDS", 0.05):
            c = self.client(FakeLiveModels())
            with c.websocket_connect("/v1/listen?language=en") as ws:
                self.assertEqual(ws.receive_json(), {"type": "Status", "state": "ready"})
                ws.send_bytes(pcm(2.0))
                p = ws.receive_json()
                self.assertEqual((p["type"], p["is_final"]), ("Results", False))
                ws.send_json({"type": "Finalize"})
                while (r := ws.receive_json())["is_final"] is False:
                    pass
                self.assertEqual(r["channel"]["alternatives"][0]["transcript"], "w0 w1")
                ws.send_json({"type": "CloseStream"})
                while (r := ws.receive_json())["type"] == "Results":
                    pass
                self.assertEqual((r["type"], r["duration"]), ("Metadata", 2.0))
                self.assertEqual(self.closed_code(ws), 1000)

    def test_listen_bad_params_close_4400(self):
        with self.client(FakeLiveModels()).websocket_connect("/v1/listen?language=xx") as ws:
            self.assertEqual(self.closed_code(ws), 4400)

    def test_listen_models_loading_close_1013(self):
        from fastapi import FastAPI
        from whisper_engine.listen import add_listen_route
        app = FastAPI()
        add_listen_route(app, lambda: None)
        with TestClient(app).websocket_connect("/v1/listen") as ws:
            self.assertEqual(self.closed_code(ws), 1013)

    def test_listen_reconnect_message(self):
        from whisper_engine import listen
        with mock.patch.object(listen, "RECONNECT_AFTER", 0.3):
            with self.client(FakeLiveModels()).websocket_connect("/v1/listen?interim_results=false") as ws:
                ws.receive_json()
                ws.send_bytes(pcm(2.0))
                f = ws.receive_json()
                self.assertEqual((f["type"], f["is_final"]), ("Results", True))
                self.assertEqual(f["channel"]["alternatives"][0]["transcript"], "w0 w1")
                self.assertEqual(ws.receive_json(), {"type": "Reconnect"})
                self.drop(ws)

    def test_listen_ignores_bad_text_frames(self):
        with self.client(FakeLiveModels()).websocket_connect("/v1/listen?interim_results=false") as ws:
            ws.receive_json()
            ws.send_text("not json")
            ws.send_json({"type": "Nope"})
            ws.send_json(["a list"])
            ws.send_bytes(pcm(2.0))
            ws.send_json({"type": "KeepAlive"})
            ws.send_json({"type": "Finalize"})
            self.assertIs(ws.receive_json()["is_final"], True)
            self.drop(ws)

    def test_listen_close_with_no_audio(self):
        with self.client(FakeLiveModels()).websocket_connect("/v1/listen") as ws:
            ws.receive_json()
            ws.send_json({"type": "CloseStream"})
            m = ws.receive_json()
            self.assertEqual((m["type"], m["duration"]), ("Metadata", 0.0))
            self.assertEqual(self.closed_code(ws), 1000)

    def test_listen_client_drop_stops_session(self):
        from whisper_engine import listen
        m = FakeLiveModels(delay=0.1)
        with mock.patch.object(listen, "PARTIAL_SECONDS", 0.05):
            c = self.client(m)
            with self.assertLogs("whisper_engine.listen", level="INFO") as logs:
                with c.websocket_connect("/v1/listen") as ws:
                    ws.receive_json()
                    ws.send_bytes(pcm(2.0))
                    ws.receive_json()
                    ws.send_bytes(pcm(1.0))  # the next partial decode runs while the client closes
                    self.drop(ws)
            self.assertEqual([r.levelname for r in logs.records], ["INFO"])  # no traceback for a drop
            self.assertIn("ended", logs.output[0])  # the route returned
            calls = len(m.live_calls)
            time.sleep(0.3)
            self.assertEqual(len(m.live_calls), calls)  # the partial timer stopped

    def test_listen_long_buffer_commits_without_interim(self):
        from whisper_engine import listen
        with mock.patch.object(listen, "PARTIAL_SECONDS", 0.05):
            with self.client(FakeLiveModels()).websocket_connect("/v1/listen?interim_results=false") as ws:
                ws.receive_json()
                ws.send_bytes(pcm(13.0))
                time.sleep(0.2)
                ws.send_bytes(pcm(0.1))
                f = ws.receive_json()  # no partial is sent, but the 12 s rule still makes a final
                self.assertEqual((f["is_final"], f["start"]), (True, 0.0))
                self.drop(ws)

    def test_speakers_route_labels_words_and_resumes(self):
        c = self.client(FakeLiveModels())
        q = "/v1/listen/speakers?language=en&interim_results=false"
        with c.websocket_connect(q) as ws:
            st = ws.receive_json()
            self.assertEqual((st["state"], st["resumed"]), ("ready", False))
            ws.send_bytes(pcm(3.0))
            ws.send_json({"type": "Finalize"})
            f = ws.receive_json()
            self.assertEqual([w["speaker"] for w in f["channel"]["alternatives"][0]["words"]], [0, 1, 0])
            self.drop(ws)
        with c.websocket_connect(f"{q}&session={st['session']}") as ws:
            st2 = ws.receive_json()
            self.assertEqual((st2["session"], st2["resumed"]), (st["session"], True))
            ws.send_bytes(pcm(2.0))
            ws.send_json({"type": "Finalize"})
            f = ws.receive_json()  # stream seconds 3 and 4: the numbers go on
            self.assertEqual([w["speaker"] for w in f["channel"]["alternatives"][0]["words"]], [1, 0])
            ws.send_json({"type": "CloseStream"})
            ws.receive_json()
        with c.websocket_connect(f"{q}&session={st['session']}") as ws:
            self.assertIs(ws.receive_json()["resumed"], False)  # CloseStream ends the session for good
            self.drop(ws)

    SQ = "/v1/listen/speakers?language=en&interim_results=false"
    GONE = "https://storage.googleapis.com/B/speakers/gone.wav?X-Goog-Signature=1"

    def configure(self, samples=None, model="pyannote/x"):
        samples = samples or [{"id": SMP1, "embedding": speakers.to_b64(np.array([1.0, 0, 0], np.float32))}]
        return {"type": "Configure", "known_speakers": [{"id": SPK1, "samples": samples}], "embedding_model": model}

    def until(self, ws, kind, n=10):
        """The messages up to and with the first one of type kind."""
        got = []
        for _ in range(n):
            got.append(ws.receive_json())
            if got[-1].get("type") == kind:
                return got
        self.fail(f"no {kind} in {got}")

    def test_configure_then_match(self):
        with self.client(FakeLiveModels(period=20)).websocket_connect(self.SQ) as ws:
            ws.receive_json()
            ws.send_json(self.configure())
            ws.send_bytes(pcm(12.0))
            ws.send_json({"type": "Finalize"})
            got = self.until(ws, "SpeakerMatch")
            self.assertEqual(got[-1], {"type": "SpeakerMatch", "speaker": 0, "known": SPK1, "similarity": 1.0})
            self.drop(ws)

    def test_bad_configure_sends_error(self):
        with self.client(FakeLiveModels()).websocket_connect(self.SQ) as ws:
            ws.receive_json()
            ws.send_json(self.configure(model="other"))
            self.assertEqual(ws.receive_json()["type"], "Error")
            ws.send_bytes(pcm(2.0))
            ws.send_json({"type": "Finalize"})
            self.assertTrue(ws.receive_json()["is_final"])
            self.drop(ws)

    def test_configure_skips_failed_sample(self):
        samples = [{"id": SMP1, "embedding": speakers.to_b64(np.array([1.0, 0, 0], np.float32))},
                   {"id": "33333333-3333-4333-8333-333333333333", "uri": self.GONE}]
        with self.client(FakeLiveModels(period=20)).websocket_connect(self.SQ) as ws:
            ws.receive_json()
            ws.send_json(self.configure(samples))
            ws.send_bytes(pcm(12.0))
            ws.send_json({"type": "Finalize"})
            self.assertEqual(self.until(ws, "SpeakerMatch")[-1]["known"], SPK1)
            self.drop(ws)

    def test_configure_does_not_block_finals(self):
        with self.client(FakeLiveModels(read_delay=2.0)).websocket_connect(self.SQ) as ws:
            ws.receive_json()
            t = time.monotonic()
            ws.send_json(self.configure([{"id": SMP1, "uri": self.GONE}]))
            ws.send_bytes(pcm(3.0))
            ws.send_json({"type": "Finalize"})
            self.assertTrue(ws.receive_json()["is_final"])
            self.assertLess(time.monotonic() - t, 1.5)
            self.drop(ws)

    def test_resume_resends_matches(self):
        c = self.client(FakeLiveModels(period=20))
        with c.websocket_connect(self.SQ) as ws:
            st = ws.receive_json()
            ws.send_json(self.configure())
            ws.send_bytes(pcm(12.0))
            ws.send_json({"type": "Finalize"})
            match = self.until(ws, "SpeakerMatch")[-1]
            self.drop(ws)
        with c.websocket_connect(f"{self.SQ}&session={st['session']}") as ws:
            self.assertIs(ws.receive_json()["resumed"], True)
            self.assertEqual(ws.receive_json(), match)
            self.drop(ws)

    def test_configure_max_size(self):
        import uuid
        vec = speakers.to_b64(np.ones(256, np.float32))
        known = [{"id": str(uuid.uuid4()), "samples": [{"id": str(uuid.uuid4()), "embedding": vec} for _ in range(10)]}
                 for _ in range(100)]
        msg = {"type": "Configure", "known_speakers": known, "embedding_model": "pyannote/x"}
        self.assertGreater(len(json.dumps(msg)), 1_300_000)
        with self.client(FakeLiveModels()).websocket_connect(self.SQ) as ws:
            ws.receive_json()
            ws.send_json(msg)
            ws.send_bytes(pcm(2.0))
            ws.send_json({"type": "Finalize"})
            self.assertTrue(ws.receive_json()["is_final"])  # no Error first
            self.drop(ws)

    def test_bad_vector_size_keeps_session(self):
        two = speakers.to_b64(np.array([1.0, 0], np.float32))  # 2 floats; the voices of the fake have 3
        with self.client(FakeLiveModels(period=20)).websocket_connect(self.SQ) as ws:
            ws.receive_json()
            ws.send_json(self.configure([{"id": SMP1, "embedding": two}]))
            ws.send_bytes(pcm(12.0))
            ws.send_json({"type": "Finalize"})
            self.assertEqual(self.until(ws, "Error")[-1]["type"], "Error")
            ws.send_bytes(pcm(2.0))
            ws.send_json({"type": "Finalize"})
            self.assertTrue(ws.receive_json()["is_final"])  # the session goes on
            self.drop(ws)

    def test_drop_during_download_keeps_library(self):
        samples = [{"id": SMP1, "embedding": speakers.to_b64(np.array([1.0, 0, 0], np.float32))},
                   {"id": "33333333-3333-4333-8333-333333333333", "uri": self.GONE}]
        c = self.client(FakeLiveModels(period=20, read_delay=1.0))
        with c.websocket_connect(self.SQ) as ws:
            st = ws.receive_json()
            ws.send_json(self.configure(samples))
            self.drop(ws)  # before the download ends
        with c.websocket_connect(f"{self.SQ}&session={st['session']}") as ws:
            self.assertIs(ws.receive_json()["resumed"], True)
            ws.send_bytes(pcm(12.0))
            ws.send_json({"type": "Finalize"})
            self.assertEqual(self.until(ws, "SpeakerMatch")[-1]["known"], SPK1)
            self.drop(ws)

    def test_second_configure_replaces_first(self):
        samples = [{"id": SMP1, "embedding": speakers.to_b64(np.array([1.0, 0, 0], np.float32))},
                   {"id": "33333333-3333-4333-8333-333333333333", "uri": self.GONE}]
        with self.client(FakeLiveModels(period=20, read_delay=1.0)).websocket_connect(self.SQ) as ws:
            ws.receive_json()
            ws.send_json(self.configure(samples))  # slow
            ws.send_json({"type": "Configure", "known_speakers": [], "embedding_model": "pyannote/x"})  # fast
            ws.send_bytes(pcm(12.0))
            ws.send_json({"type": "Finalize"})
            time.sleep(1.5)  # the slow one is done by now
            ws.send_json({"type": "CloseStream"})
            got = self.until(ws, "Metadata")
            self.assertEqual([m for m in got if m.get("type") == "SpeakerMatch"], [])

    def test_configure_failure_sends_error(self):
        with mock.patch("whisper_engine.listen._sample_vectors", side_effect=RuntimeError("CUDA")):
            with self.client(FakeLiveModels()).websocket_connect(self.SQ) as ws:
                ws.receive_json()
                ws.send_json(self.configure())
                self.assertEqual(ws.receive_json()["type"], "Error")
                ws.send_bytes(pcm(2.0))
                ws.send_json({"type": "Finalize"})
                self.assertTrue(ws.receive_json()["is_final"])
                self.drop(ws)

    def test_failed_samples_reported(self):
        samples = [{"id": SMP1, "embedding": speakers.to_b64(np.array([1.0, 0, 0], np.float32))},
                   {"id": "33333333-3333-4333-8333-333333333333", "uri": self.GONE}]
        with self.client(FakeLiveModels()).websocket_connect(self.SQ) as ws:
            ws.receive_json()
            ws.send_json(self.configure(samples))
            err = ws.receive_json()
            self.assertEqual((err["type"], err["samples"]), ("Error", ["33333333-3333-4333-8333-333333333333"]))
            self.drop(ws)

    def test_close_stops_sample_downloads(self):
        uri = [{"id": f"3333333{k}-3333-4333-8333-333333333333", "uri": self.GONE} for k in range(3)]
        m = FakeLiveModels(read_delay=0.5)
        with self.client(m).websocket_connect(self.SQ) as ws:
            ws.receive_json()
            ws.send_json(self.configure(uri))
            time.sleep(0.2)
            ws.send_json({"type": "CloseStream"})
            self.assertEqual(self.until(ws, "Metadata")[-1]["type"], "Metadata")
            self.assertEqual(self.closed_code(ws), 1000)  # no SpeakerMatch or Error after Metadata
        time.sleep(1.5)
        self.assertEqual(m.reads, 1)  # the load stopped after the sample in flight

    def test_live_embed_runs_live_first(self):
        m = FakeLiveModels(period=20)
        with self.client(m).websocket_connect(self.SQ) as ws:
            ws.receive_json()
            ws.send_json(self.configure())
            ws.send_bytes(pcm(12.0))
            ws.send_json({"type": "Finalize"})
            self.until(ws, "SpeakerMatch")
            self.drop(ws)
        self.assertEqual(m.embed_live, [True])  # a file job waits for the live embed

    def test_send_failure_keeps_turns(self):
        from starlette.websockets import WebSocket, WebSocketDisconnect
        real, failed = WebSocket.send_json, []

        async def send_json(self_, data, mode="text"):
            if data.get("is_final") and not failed:
                failed.append(1)
                raise WebSocketDisconnect(1006)  # the client is gone just as the final goes out
            return await real(self_, data, mode)

        c = self.client(FakeLiveModels(period=20))
        with mock.patch.object(WebSocket, "send_json", send_json):
            with c.websocket_connect(self.SQ) as ws:
                st = ws.receive_json()
                ws.send_json(self.configure())
                ws.send_bytes(pcm(12.0))
                ws.send_json({"type": "Finalize"})
                time.sleep(0.5)
                self.drop(ws)
            with c.websocket_connect(f"{self.SQ}&session={st['session']}") as ws:
                self.assertIs(ws.receive_json()["resumed"], True)
                ws.send_json({"type": "CloseStream"})
                got = self.until(ws, "Metadata")
        self.assertIn(SPK1, [g.get("known") for g in got if g.get("type") == "SpeakerMatch"])

    def test_plain_listen_ignores_configure(self):
        with self.client(FakeLiveModels(period=20)).websocket_connect("/v1/listen?interim_results=false") as ws:
            ws.receive_json()
            ws.send_json(self.configure(model="other"))
            ws.send_bytes(pcm(12.0))
            ws.send_json({"type": "Finalize"})
            self.assertTrue(ws.receive_json()["is_final"])  # no Error, no SpeakerMatch first
            ws.send_json({"type": "CloseStream"})
            self.assertEqual(ws.receive_json()["type"], "Metadata")

    def test_plain_listen_has_no_speakers(self):
        with self.client(FakeLiveModels()).websocket_connect("/v1/listen?interim_results=false") as ws:
            self.assertEqual(ws.receive_json(), {"type": "Status", "state": "ready"})
            ws.send_bytes(pcm(2.0))
            ws.send_json({"type": "Finalize"})
            self.assertNotIn("speaker", ws.receive_json()["channel"]["alternatives"][0]["words"][0])
            self.drop(ws)

    def test_listen_decode_error_logs_and_closes_1011(self):
        m = FakeLiveModels()
        m.live_asr = mock.Mock(side_effect=RuntimeError("CUDA failed with error out of memory"))
        with self.assertLogs("whisper_engine.listen", level="ERROR"):
            with self.client(m).websocket_connect("/v1/listen?interim_results=false") as ws:
                ws.receive_json()
                ws.send_bytes(pcm(2.0))
                ws.send_json({"type": "Finalize"})
                self.assertEqual(self.closed_code(ws), 1011)


KEY = "k" * 32


class AccessTest(unittest.TestCase):
    def setUp(self):
        from whisper_engine.main import create_live_app
        self.m = FakeLiveModels()
        self.c = TestClient(create_live_app(lambda: self.m, "B", api_key=KEY))
        self.c.__enter__()
        self.addCleanup(self.c.__exit__, None, None, None)
        for _ in range(100):
            if self.c.get("/health").status_code == 200:
                break
            time.sleep(0.05)

    def test_no_key_401_with_cors(self):
        r = self.c.post("/v1/audio/transcriptions")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json(), {"error": "unauthorized"})
        self.assertEqual(r.headers["access-control-allow-origin"], "*")

    def test_wrong_key_401(self):
        self.assertEqual(self.c.post("/v1/audio/transcriptions", headers={"x-api-key": "x" * 32}).status_code, 401)

    def test_three_key_forms_pass_the_check(self):
        for h in ({"x-api-key": KEY}, {"authorization": f"Bearer {KEY}"}, {"authorization": f"Token {KEY}"}):
            self.assertNotEqual(self.c.post("/v1/audio/transcriptions", headers=h).status_code, 401)

    def test_health_and_ping_need_no_key(self):
        self.assertNotEqual(self.c.get("/health").status_code, 401)
        self.assertNotEqual(self.c.get("/ping").status_code, 401)

    def test_options_preflight_needs_no_key(self):
        r = self.c.options("/v1/listen")
        self.assertEqual(r.status_code, 204)
        self.assertEqual(r.headers["access-control-allow-headers"], "content-type, x-api-key, authorization")

    def test_websocket_without_key_is_closed_before_accept(self):
        from starlette.websockets import WebSocketDisconnect
        for path in ("/v1/listen", "/v1/listen/speakers"):
            with self.subTest(path=path), self.assertRaises(WebSocketDisconnect) as e:
                with self.c.websocket_connect(path):
                    pass
            self.assertEqual(e.exception.code, 1008)

    def test_websocket_with_token_key_gets_ready(self):
        with self.c.websocket_connect("/v1/listen", headers={"authorization": f"Token {KEY}"}) as ws:
            self.assertEqual(ws.receive_json(), {"type": "Status", "state": "ready"})
            ws.close()
            time.sleep(0.3)  # the route must end before TestClient exits (as ListenTest.drop)

    def test_no_api_key_no_middleware(self):
        from whisper_engine.main import create_live_app
        with TestClient(create_live_app(lambda: self.m, "B")) as c:
            self.assertNotEqual(c.post("/v1/audio/transcriptions").status_code, 401)


class LocalLibraryTest(unittest.TestCase):
    """The speaker library of the Mac run (whisper_engine/local_library.py)."""

    def setUp(self):
        import tempfile
        from whisper_engine.main import create_live_app
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.m = FakeLiveModels()
        self.c = TestClient(create_live_app(lambda: self.m, "B", api_key=KEY, speakers_dir=self.dir.name),
                            headers={"x-api-key": KEY})
        self.c.__enter__()
        self.addCleanup(self.c.__exit__, None, None, None)
        for _ in range(100):
            if self.c.get("/health").status_code == 200:
                break
            time.sleep(0.05)

    def upload(self, sid, seconds=3.0):
        with mock.patch("speech_engine.pipeline.decode", return_value=(np.full(int(seconds * SR), 0.1, np.float32), SR)):
            return self.c.post(f"/v1beta/speakers/{sid}/samples", content=b"RIFF....", headers={"content-type": "audio/wav"})

    def test_empty_at_start(self):
        self.assertEqual(self.c.get("/v1beta/speakers").json(), {"speakers": []})
        self.assertEqual(self.c.post("/v1beta/speakers/known").json(), {"known_speakers": [], "embedding_model": ""})

    def test_full_flow(self):
        p = self.c.post("/v1beta/speakers", json={"name": " Anna "})
        self.assertEqual(p.status_code, 201)
        sid = p.json()["id"]
        self.assertEqual(self.c.put(f"/v1beta/speakers/{sid}", json={"name": "Ann"}).json()["name"], "Ann")
        r = self.upload(sid)
        self.assertEqual(r.status_code, 201)
        smp = r.json()["sample"]
        self.assertEqual((smp["speaker_id"], smp["seconds"]), (sid, 3.0))
        self.assertNotIn("emb", smp)
        self.assertEqual(self.m.embed_live, [True])  # embedded at upload, live first
        lib = self.c.get("/v1beta/speakers").json()["speakers"]
        self.assertEqual([(x["name"], len(x["samples"])) for x in lib], [("Ann", 1)])
        k = self.c.post("/v1beta/speakers/known", json={"speakers": [sid]}).json()
        self.assertEqual(k["known_speakers"][0]["samples"][0]["id"], smp["id"])
        np.testing.assert_allclose(speakers.from_b64(k["known_speakers"][0]["samples"][0]["embedding"]), [1, 0, 0])
        a = self.c.get(f"/v1beta/speakers/{sid}/samples/{smp['id']}/audio")
        self.assertEqual((a.status_code, a.headers["content-type"], a.content[:4]), (200, "audio/wav", b"RIFF"))
        self.assertEqual(self.c.delete(f"/v1beta/speakers/{sid}/samples/{smp['id']}").status_code, 200)
        self.assertEqual(self.c.post("/v1beta/speakers/known").json()["known_speakers"], [])
        self.assertEqual(self.c.delete(f"/v1beta/speakers/{sid}").json(), {"deleted": sid})
        self.assertEqual(self.c.get("/v1beta/speakers").json(), {"speakers": []})

    def test_known_feeds_configure(self):
        sid = self.c.post("/v1beta/speakers", json={"name": "A"}).json()["id"]
        self.upload(sid)
        known = self.c.post("/v1beta/speakers/known").json()
        _known(known["known_speakers"], "B", known["embedding_model"], app_main.SETUP["diarization"])  # no BadRequest

    def test_bad_requests(self):
        self.assertEqual(self.c.post("/v1beta/speakers", json={"name": ""}).status_code, 400)
        missing = "00000000-0000-4000-8000-000000000000"
        self.assertEqual(self.c.put(f"/v1beta/speakers/{missing}", json={"name": "x"}).status_code, 404)
        self.assertEqual(self.upload(missing).status_code, 404)
        self.assertEqual(self.c.delete("/v1beta/speakers/..").status_code, 404)
        sid = self.c.post("/v1beta/speakers", json={"name": "A"}).json()["id"]
        self.assertEqual(self.upload(sid, seconds=0.5).status_code, 400)
        self.assertEqual(self.upload(sid, seconds=31).status_code, 400)
        self.assertEqual(self.c.post("/v1beta/speakers/known", json={"speakers": [missing]}).status_code, 400)
        for _ in range(10):
            self.upload(sid)
        self.assertEqual(self.upload(sid).status_code, 400)  # 10 samples at most

    def test_needs_the_local_key(self):
        self.assertEqual(self.c.get("/v1beta/speakers", headers={"x-api-key": "x" * 32}).status_code, 401)

    def test_not_in_the_cloud_app(self):
        from whisper_engine.main import create_live_app
        with TestClient(create_live_app(lambda: self.m, "B")) as c:
            self.assertEqual(c.get("/v1beta/speakers").status_code, 404)
