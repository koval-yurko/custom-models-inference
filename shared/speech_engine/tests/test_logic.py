import base64
import unittest
from pathlib import Path

from speech_engine.logic import (
    ALIGNER_LANGS, LANGS, WEIGHTS_COPY_ROOT, BadRequest, Job, Turn, Word, build_response, check_duration,
    error_body, estimate_words, fmt_offset, label_speakers, longest_clip, make_segments, make_turns, openai_error,
    openai_job, parse_request, predict_to_interactions, to_verbose_json,
    weights_root,
)

B64 = base64.b64encode(b"RIFF....").decode()


def body(item=None, tc=None):
    b = {"input": [item or {"type": "audio", "data": B64, "mime_type": "audio/wav"}]}
    if tc is not None:
        b["generation_config"] = {"transcription_config": tc}
    return b


def lang(codes):
    return parse_request(body(tc={"language_codes": codes}), "B").language


def job(diarize=True, words=True):
    return Job(data=b"x", uri=None, language=None, diarize=diarize, words=words)


class LogicTest(unittest.TestCase):
    def test_language_codes(self):
        self.assertEqual(len(set(LANGS.values())), 30)
        self.assertEqual(lang(["pt-BR"]), "Portuguese")
        self.assertEqual(lang(["zh-HK"]), "Cantonese")
        self.assertEqual(lang(["EN"]), "English")
        self.assertEqual(lang(["fil"]), "Filipino")
        self.assertEqual(lang(["tl"]), "Filipino")
        with self.assertRaises(BadRequest):
            lang(["xx"])
        self.assertIsNone(lang(["en", "de"]))
        self.assertIsNone(lang([]))
        self.assertEqual(len(ALIGNER_LANGS), 11)
        self.assertLessEqual(ALIGNER_LANGS, set(LANGS.values()))

    def test_request_forms(self):
        self.assertEqual(parse_request(body(), "B").data, b"RIFF....")
        for item in ({"type": "audio", "uri": "gs://B/x.wav"}, {"type": "file", "file_uri": "gs://B/x.wav"}):
            j = parse_request(body(item), "B")
            self.assertEqual(j.uri, "gs://B/x.wav")
            self.assertIsNone(j.data)
        signed = "https://storage.googleapis.com/B/files/1/audio?X-Goog-Signature=ab"
        self.assertEqual(parse_request(body({"type": "audio", "uri": signed}), "B").uri, signed)
        bad = [
            body({"type": "file", "file_uri": "gs://other/x.wav"}),
            body({"type": "file", "file_uri": "gs://B/"}),
            body({"type": "file", "file_uri": "https://a/b.wav"}),
            body({"type": "file", "file_uri": "http://storage.googleapis.com/B/x.wav"}),
            body({"type": "file", "file_uri": "https://storage.googleapis.com/other/x.wav"}),
            body({"type": "file", "file_uri": "https://storage.googleapis.com/B/"}),
            body({"type": "file", "file_uri": "https://storage.googleapis.com/B/../other/x.wav"}),
            body({"type": "file", "file_uri": "https://storage.googleapis.com/B/%2e%2e/other/x.wav"}),
            body({"type": "file", "file_uri": "https://storage.googleapis.com:8443/B/x.wav"}),
            body({"type": "file", "file_uri": "https://u@storage.googleapis.com/B/x.wav"}),
            body({"type": "file", "file_uri": "https://storage.googleapis.com.evil.io/B/x.wav"}),
            {"input": []},
            {"input": [{"type": "audio", "data": B64}, {"type": "audio", "data": B64}]},
            body({"type": "audio", "data": "not base64!!"}),
        ]
        for b in bad:
            with self.assertRaises(BadRequest, msg=b):
                parse_request(b, "B")
        with self.assertRaises(BadRequest):
            parse_request(body(), "B", max_bytes=4)

    def test_weights_root(self):
        vol = "/runpod-volume/stt-a-qwen3-asr-diar"
        self.assertEqual(weights_root({"MODEL": vol, "AIP_STORAGE_URI": "gs://m/x"}), (Path(vol), None))
        self.assertEqual(weights_root({"AIP_STORAGE_URI": "gs://m/x"}), (WEIGHTS_COPY_ROOT, "gs://m/x"))
        self.assertEqual(weights_root({"MODEL": "gs://m/y"}), (WEIGHTS_COPY_ROOT, "gs://m/y"))
        self.assertEqual(weights_root({}), (WEIGHTS_COPY_ROOT, None))

    def test_modes(self):
        j = parse_request(body(), "B")
        self.assertEqual((j.diarize, j.words), (False, False))
        with self.assertRaises(BadRequest):
            parse_request(body(tc={"mode": {"type": "smart", "diarization_mode": "speaker"}}), "B")
        parse_request(body(tc={"mode": {"type": "smart"}}), "B")
        j = parse_request(body(tc={"mode": {"type": "verbatim", "diarization_mode": "speaker",
                                             "timestamp_granularities": ["word"]}}), "B")
        self.assertEqual((j.diarize, j.words), (True, True))
        with self.assertRaises(BadRequest):
            parse_request(body(tc={"custom_vocabulary": ["x"]}), "B")

    def test_wrong_types_are_bad_requests(self):
        bad = [
            {**body(), "generation_config": "x"},
            {**body(), "generation_config": ["x"]},
            body(tc={"mode": 5}),
            body(tc={"mode": ["verbatim"]}),
            body(tc={"mode": {"type": "verbatim", "timestamp_granularities": 5}}),
            body(tc={"language_codes": "en"}),
        ]
        for b in bad:
            with self.assertRaises(BadRequest, msg=b):
                parse_request(b, "B")

    def test_duration_limit(self):
        check_duration(1800.0)
        with self.assertRaises(BadRequest):
            check_duration(1800.1)

    def test_make_turns(self):
        segs = [(0, 2, "A"), (2.5, 4, "A"), (6, 7, "B"), (7.05, 7.2, "A")]
        self.assertEqual(make_turns(segs, 8, True), [Turn(0, 4, "A"), Turn(6, 7, "B")])
        # 180 s split (aligner limit of qwen-asr, plan Task 1 ruling)
        self.assertEqual(make_turns([(0, 700, "A")], 700, True),
                         [Turn(0, 175, "A"), Turn(175, 350, "A"), Turn(350, 525, "A"), Turn(525, 700, "A")])
        self.assertEqual(make_turns([], 650, False),
                         [Turn(0, 162.5, None), Turn(162.5, 325, None), Turn(325, 487.5, None), Turn(487.5, 650, None)])

    def test_no_turns(self):
        self.assertEqual(make_turns([], 5.0, True), [])
        r = build_response([], [], [], {}, job())
        self.assertEqual(r["output_text"], "")
        self.assertNotIn("annotations", r["steps"][0]["content"][0])

    def test_longest_clip(self):
        self.assertEqual(longest_clip([Turn(0, 10, "A"), Turn(20, 70, "B")]), (20, 50))

    def test_estimate_words(self):
        self.assertEqual(estimate_words("ab abcd", 1.0, 2.2), [Word("ab", 1.0, 1.4), Word("abcd", 1.4, 2.2)])
        self.assertEqual(estimate_words("   ", 0, 1), [])

    def test_empty_turn_text(self):
        turns = [Turn(0, 1, "A"), Turn(1, 2, "B")]
        r = build_response(turns, ["", "Hi."], [[], [Word("Hi.", 1.0, 1.5)]], {"A": "spk_1", "B": "spk_2"}, job())
        self.assertEqual(r["output_text"], "Hi.")
        self.assertEqual(len(r["steps"][0]["content"][0]["annotations"]), 1)

    def test_labels(self):
        turns = [Turn(0, 1, "B"), Turn(1, 2, "A"), Turn(2, 3, "B")]
        self.assertEqual(label_speakers(turns), {"B": "spk_1", "A": "spk_2"})

    def test_known_labels_stay(self):
        turns = [Turn(0, 1, "known:x"), Turn(1, 2, "A"), Turn(2, 3, "B")]
        self.assertEqual(label_speakers(turns), {"known:x": "known:x", "A": "spk_1", "B": "spk_2"})

    def test_carried_labels_stay_and_new_ones_continue(self):
        turns = [Turn(0, 1, "A"), Turn(1, 2, "known:x"), Turn(2, 3, "B")]
        names = {"known:x": "spk_2", "known:y": "spk_3", "known:z": "known:z"}  # y and z are silent in this chunk
        self.assertEqual(label_speakers(turns, names), {"A": "spk_4", "known:x": "spk_2", "B": "spk_5"})

    def test_speaker_vectors_request(self):
        ids = ["0b8e3f6a-1c2d-4e5f-8a9b-0c1d2e3f4a5b", "1c9f4a7b-2d3e-4f60-9bac-1d2e3f4a5b6c"]

        def tc(**kw):
            return {"input": [{"type": "audio", "data": "eA=="}], "generation_config": {"transcription_config": {
                "mode": {"type": "verbatim", "diarization_mode": "speaker"}, **kw}}}

        j = parse_request(tc(speaker_vectors=True, known_speakers=[
            {"id": ids[0], "label": "spk_1", "samples": []},
            {"id": ids[1], "label": f"known:{ids[1]}", "samples": []}]), "B")
        self.assertTrue(j.vectors)
        self.assertEqual(j.names, {f"known:{ids[0]}": "spk_1", f"known:{ids[1]}": f"known:{ids[1]}"})
        self.assertFalse(parse_request(tc(), "B").vectors)
        same = [{"id": i, "label": "spk_1", "samples": []} for i in ids]
        bad = [{"speaker_vectors": "yes"}, {"speaker_vectors": True, "mode": "verbatim"}, {"known_speakers": same},
               {"known_speakers": [{"id": ids[0], "label": "Bob", "samples": []}]},
               {"known_speakers": [{"id": ids[0], "label": f"known:{ids[1]}", "samples": []}]},
               {"known_speakers": [{"id": ids[0], "label": 1, "samples": []}]}]
        for kw in bad:
            with self.subTest(kw=kw), self.assertRaises(BadRequest):
                parse_request(tc(**kw), "B")

    def test_known_speakers_request(self):
        sid, smp = "0b8e3f6a-1c2d-4e5f-8a9b-0c1d2e3f4a5b", "1c9f4a7b-2d3e-4f60-9bac-1d2e3f4a5b6c"
        url = "https://storage.googleapis.com/B/speakers/s.wav?X-Goog-Signature=1"

        def tc(**kw):
            return {"input": [{"type": "audio", "data": "eA=="}],
                    "generation_config": {"transcription_config": {"mode": {"type": "verbatim"}, **kw}}}

        j = parse_request(tc(known_speakers=[{"id": sid, "samples": [{"id": smp, "uri": url}]}], num_speakers=3), "B")
        self.assertEqual((j.known[0].id, j.known[0].samples[0].uri, j.num_speakers), (sid, url, 3))
        j = parse_request(tc(known_speakers=[{"id": sid, "samples": [{"id": smp, "embedding": "AAAA"}]}],
                             embedding_model="m"), "B", own_model="m")
        self.assertEqual(j.known[0].samples[0].embedding, "AAAA")
        bad = [{"known_speakers": "x"}, {"known_speakers": [{"id": "x", "samples": [{"id": smp, "uri": url}]}]},
               {"known_speakers": [{"id": sid, "samples": []}]},
               {"known_speakers": [{"id": sid, "samples": [{"id": smp, "uri": "https://evil.example/s.wav"}]}]},
               {"known_speakers": [{"id": sid, "samples": [{"id": smp, "embedding": "AAAA"}]}], "embedding_model": "z"},
               {"num_speakers": 0}, {"num_speakers": 9}, {"num_speakers": "2"}]
        for kw in bad:
            with self.subTest(kw=kw), self.assertRaises(BadRequest):
                parse_request(tc(**kw), "B", own_model="m")

    def test_response_shape(self):
        turns = [Turn(0, 1, "A"), Turn(1, 2, "B")]
        words = [[Word("Hello", 0.1, 0.4), Word("there.", 0.4, 0.8)], [Word("Hi.", 1.0, 1.2)]]
        labels = {"A": "spk_1", "B": "spk_2"}
        r = build_response(turns, ["Hello there.", "Hi."], words, labels, job())
        self.assertEqual(r["output_text"], "Hello there.\nHi.")
        self.assertEqual(r["status"], "completed")
        self.assertEqual(r["steps"][0]["type"], "model_output")
        c = r["steps"][0]["content"][0]
        self.assertEqual(c["type"], "text")
        self.assertEqual(c["text"], "Hello there.\nHi.")
        self.assertEqual(c["annotations"][0], {"type": "word_info", "text": "Hello", "speaker": "spk_1",
                                               "start_offset": "0.100s", "end_offset": "0.400s"})
        self.assertEqual(c["annotations"][2]["speaker"], "spk_2")
        r = build_response(turns, ["Hello there.", "Hi."], words, {}, job(diarize=False))
        self.assertNotIn("speaker", r["steps"][0]["content"][0]["annotations"][0])
        r = build_response(turns, ["Hello there.", "Hi."], words, labels, job(False, False))
        self.assertNotIn("annotations", r["steps"][0]["content"][0])
        self.assertEqual(fmt_offset(1.5), "1.500s")

    def test_error_body(self):
        self.assertEqual(error_body("x"), {"error": {"code": 400, "message": "x", "status": "INVALID_ARGUMENT"}})
        self.assertEqual(error_body("x", 500)["error"]["status"], "INTERNAL")
        self.assertEqual(error_body("x", 503)["error"]["status"], "UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()


class VadLanguagesPredictTest(unittest.TestCase):
    def test_vad_option(self):
        self.assertFalse(parse_request(body(), "B").vad)
        self.assertTrue(parse_request(body(tc={"vad": True}), "B").vad)
        with self.assertRaises(BadRequest):
            parse_request(body(tc={"vad": "yes"}), "B")

    def test_own_language_list(self):
        whisper = frozenset({"en", "pl", "pt"})
        self.assertEqual(parse_request(body(tc={"language_codes": ["pl"]}), "B", languages=whisper).language, "pl")
        self.assertEqual(parse_request(body(tc={"language_codes": ["PT-br"]}), "B", languages=whisper).language, "pt")
        with self.assertRaises(BadRequest):
            parse_request(body(tc={"language_codes": ["xx"]}), "B", languages=whisper)
        self.assertEqual(lang(["en"]), "English")  # the default keeps the STT-A names

    def test_predict_to_interactions(self):
        b = predict_to_interactions({"instances": [{"audio_uri": "gs://B/x", "language": "en"}],
                                     "parameters": {"diarization": True, "vad": True}})
        j = parse_request(b, "B")
        self.assertEqual((j.uri, j.language, j.diarize, j.words, j.vad), ("gs://B/x", "English", True, True, True))
        j = parse_request(predict_to_interactions({"instances": [{"audio_uri": "gs://B/x"}]}), "B")
        self.assertEqual((j.diarize, j.words, j.vad, j.language), (True, True, False, None))
        j = parse_request(predict_to_interactions({"instances": [{"audio_uri": "gs://B/x"}],
                                                   "parameters": {"diarization": False, "word_timestamps": False}}), "B")
        self.assertEqual((j.diarize, j.words), (False, False))
        bad = [None, {}, {"instances": []}, {"instances": [{"audio_uri": "gs://B/x"}] * 2}, {"instances": [{}]},
               {"instances": ["gs://B/x"]}, {"instances": [{"audio_uri": "gs://B/x"}], "parameters": []},
               {"instances": [{"audio_uri": "gs://B/x"}], "parameters": {"vad": "yes"}}]
        for b in bad:
            with self.assertRaises(BadRequest, msg=b):
                predict_to_interactions(b)
        with self.assertRaises(BadRequest):  # the allow-list still applies
            parse_request(predict_to_interactions({"instances": [{"audio_uri": "gs://other/x"}]}), "B")


def gemini(words, language="en", seconds=10.0):
    """A Gemini answer with word_info annotations: words are (text, start, end) or (text, start, end, speaker)."""
    notes = [{"type": "word_info", "text": w[0], **({"speaker": w[3]} if len(w) > 3 else {}),
              "start_offset": fmt_offset(w[1]), "end_offset": fmt_offset(w[2])} for w in words]
    content = {"type": "text", "text": " ".join(w[0] for w in words), **({"annotations": notes} if notes else {})}
    return {"steps": [{"type": "model_output", "content": [content]}], "language": language, "audio_seconds": seconds}


class OpenAITranscriptionsTest(unittest.TestCase):
    def test_job_defaults(self):
        job, opts = openai_job({"model": "x"}, [], b"RIFF")
        self.assertEqual((job.data, job.uri, job.language, job.diarize, job.words), (b"RIFF", None, None, False, True))
        self.assertEqual(opts, {"verbose": False, "words": False})

    def test_job_fields(self):
        job, opts = openai_job({"language": "de", "response_format": "verbose_json", "diarize": "True",
                                "temperature": "0", "prompt": "x"}, ["segment", "word"], b"RIFF")
        self.assertEqual((job.language, job.diarize), ("German", True))
        self.assertEqual(opts, {"verbose": True, "words": True})
        job, _ = openai_job({"language": "pl"}, [], b"RIFF", languages=frozenset({"pl"}))  # STT-B: the base code
        self.assertEqual(job.language, "pl")

    def test_job_bad_requests(self):
        for fields, grans, data in (({}, [], None), ({}, [], b""), ({"language": "xx"}, [], b"a"),
                                    ({"response_format": "srt"}, [], b"a"), ({}, ["char"], b"a"),
                                    ({"diarize": "yes"}, [], b"a"), ({}, [], b"a" * (25 * 1024 * 1024 + 1))):
            with self.assertRaises(BadRequest, msg=(fields, grans)):
                openai_job(fields, grans, data)

    def test_segments_cut_at_pause_sentence_speaker_and_length(self):
        segs = make_segments([("Hi", 0.0, 0.3, None), ("all", 0.4, 0.6, None),  # pause of 1 s next
                              ("One", 1.6, 1.9, None), ("two.", 2.0, 3.8, None),  # sentence end after 2.2 s
                              ("Three", 3.9, 4.2, None)])
        self.assertEqual([(s["start"], s["end"], s["text"]) for s in segs],
                         [(0.0, 0.6, "Hi all"), (1.6, 3.8, "One two."), (3.9, 4.2, "Three")])
        self.assertEqual([s["id"] for s in segs], [0, 1, 2])
        self.assertNotIn("speaker", segs[0])
        short = make_segments([("Yes.", 0.0, 0.5, None), ("And", 0.6, 0.9, None)])  # a short sentence stays joined
        self.assertEqual(len(short), 1)
        spk = make_segments([("a", 0.0, 0.2, "spk_1"), ("b", 0.3, 0.5, "spk_2")])
        self.assertEqual([s["speaker"] for s in spk], ["spk_1", "spk_2"])
        long = make_segments([(f"w{i}", i * 0.5, i * 0.5 + 0.4, None) for i in range(100)])  # 50 s, no pause
        self.assertEqual([s["start"] for s in long], [0.0, 30.0])
        self.assertTrue(all(s["end"] - s["start"] <= 30 for s in long))

    def test_verbose_json(self):
        out = to_verbose_json(gemini([("Hello", 0.0, 0.4), ("there.", 0.5, 0.9), ("Bye", 3.0, 3.2)]),
                              {"verbose": True, "words": True})
        self.assertEqual(out["text"], "Hello there. Bye")
        self.assertEqual((out["task"], out["language"], out["duration"]), ("transcribe", "en", 10.0))
        self.assertEqual([(s["start"], s["end"], s["text"]) for s in out["segments"]],
                         [(0.0, 0.9, "Hello there."), (3.0, 3.2, "Bye")])
        self.assertEqual(out["words"][1], {"word": "there.", "start": 0.5, "end": 0.9})
        self.assertNotIn("words", to_verbose_json(gemini([("a", 0, 1)]), {"verbose": True, "words": False}))

    def test_punctuation_from_output_text(self):
        # The STT-A aligner words have no punctuation; output_text has it (turns joined with a new line).
        answer = {**gemini([("Hello", 0.0, 0.4), ("there", 0.5, 2.5), ("Bye", 2.6, 3.0)]), "output_text": "Hello there.\nBye!"}
        out = to_verbose_json(answer, {"verbose": True, "words": False})
        self.assertEqual([s["text"] for s in out["segments"]], ["Hello there.", "Bye!"])  # cut at the sentence end
        answer["output_text"] = "Hello there, dear Bob."  # another word count: keep the aligner words
        self.assertEqual(to_verbose_json(answer, {"verbose": False, "words": False})["text"], "Hello there Bye")

    def test_json_silence_and_no_space_languages(self):
        self.assertEqual(to_verbose_json(gemini([("a", 0, 1)]), {"verbose": False, "words": False}), {"text": "a"})
        out = to_verbose_json(gemini([]), {"verbose": True, "words": False})  # "Test connection": 1 s of silence
        self.assertEqual((out["segments"], out["text"]), ([], ""))
        out = to_verbose_json(gemini([("你", 0, 0.2), ("好", 0.2, 0.4)], language="zh"), {"verbose": True, "words": False})
        self.assertEqual(out["text"], "你好")

    def test_openai_error(self):
        self.assertEqual(openai_error("bad")["error"], {"message": "bad", "type": "invalid_request_error", "param": None,
                                                        "code": None})
        self.assertEqual(openai_error("x", 503)["error"]["type"], "server_error")

