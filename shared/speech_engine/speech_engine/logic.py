"""Rules of the STT-A service (spec: docs/specs/2026-11-21-stt-a-design.md). Standard library only."""
from __future__ import annotations

import base64
import binascii
import math
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

LANGS: dict[str, str] = {
    "zh": "Chinese", "en": "English", "yue": "Cantonese", "ar": "Arabic", "de": "German", "fr": "French",
    "es": "Spanish", "pt": "Portuguese", "id": "Indonesian", "it": "Italian", "ko": "Korean", "ru": "Russian",
    "th": "Thai", "vi": "Vietnamese", "ja": "Japanese", "tr": "Turkish", "hi": "Hindi", "ms": "Malay",
    "nl": "Dutch", "sv": "Swedish", "da": "Danish", "fi": "Finnish", "pl": "Polish", "cs": "Czech",
    "fil": "Filipino", "tl": "Filipino", "fa": "Persian", "el": "Greek", "hu": "Hungarian", "mk": "Macedonian",
    "ro": "Romanian", "zh-hk": "Cantonese", "zh-yue": "Cantonese",
}
ALIGNER_LANGS = frozenset({"Chinese", "English", "Cantonese", "French", "German", "Italian", "Japanese",
                           "Korean", "Portuguese", "Russian", "Spanish"})

MERGE_GAP = 1.0
MIN_TURN = 0.2
MAX_TURN = 180.0  # aligner limit of qwen-asr (MAX_FORCE_ALIGN_INPUT_SECONDS)
MODEL = "qwen3-asr-diar"
MAX_KNOWN, MAX_SAMPLES = 100, 10  # speakers per request, samples per speaker (the STT API service has the same limits)
LABEL_RE = re.compile(r"^spk_[1-9][0-9]{0,3}$")
ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
GCS_HOST = "storage.googleapis.com"  # signed URLs of the STT API service (no GCP credentials on Runpod)

# /models is read-only in the Vertex AI container, so the weights from GCS go to the writable local disk.
WEIGHTS_COPY_ROOT = Path("/tmp/models")


def weights_root(environ) -> tuple[Path, str | None]:
    """(folder with asr/, aligner/, pyannote/; gs:// URI to copy there first, or None).
    MODEL (container contract) wins: a local path (Runpod network volume) or a gs:// URI. Else AIP_STORAGE_URI
    (Vertex AI sets it from artifactUri). Else WEIGHTS_COPY_ROOT must hold the 3 folders (local run)."""
    src = environ.get("MODEL") or environ.get("AIP_STORAGE_URI") or ""
    if src.startswith("gs://"):
        return WEIGHTS_COPY_ROOT, src
    return (Path(src) if src else WEIGHTS_COPY_ROOT), None


class BadRequest(Exception):
    pass


@dataclass
class Sample:
    id: str
    uri: str | None  # a signed https:// URL of the WAV clip in the audio bucket, when no embedding is cached
    embedding: str | None  # base64 float32 (speakers.to_b64), cached by the STT API service


@dataclass
class KnownSpeaker:
    id: str
    samples: list[Sample]
    label: str | None = None  # its label in the last chunk (speaker_vectors); None: known:<id>


@dataclass
class Job:
    data: bytes | None
    uri: str | None  # gs://<bucket>/<name> (Vertex AI only) or a signed https://storage.googleapis.com/<bucket>/<name> URL
    language: str | None
    diarize: bool
    words: bool
    known: list[KnownSpeaker] = field(default_factory=list)
    num_speakers: int | None = None
    vad: bool = False  # STT-B: faster-whisper vad_filter. STT-A ignores it.
    vectors: bool = False  # the answer gets speakers[] with voice vectors, for the next chunk of the same recording

    @property
    def names(self) -> dict[str, str]:
        """Turn speaker of each known speaker (known:<id>) -> its label in the answer."""
        return {f"known:{k.id}": k.label or f"known:{k.id}" for k in self.known}


@dataclass
class Turn:
    start: float
    end: float
    speaker: str | None


@dataclass
class Word:
    text: str
    start: float
    end: float


def _language(codes, languages=None) -> str | None:
    """1 code -> the STT-A language name, or with `languages` (a set of base codes, STT-B) the base code."""
    if codes is not None and not isinstance(codes, list):
        raise BadRequest("language_codes must be a list")
    if not codes or len(codes) != 1:
        return None
    code = str(codes[0]).lower()
    if languages is not None:
        base = code.split("-")[0]
        if base not in languages:
            raise BadRequest(f"unsupported language code: {codes[0]}")
        return base
    name = LANGS.get(code) or LANGS.get(code.split("-")[0])
    if not name:
        raise BadRequest(f"unsupported language code: {codes[0]}")
    return name


def _audio(item: dict, audio_bucket: str, max_bytes: int) -> tuple[bytes | None, str | None]:
    if not isinstance(item, dict):
        raise BadRequest("input item must be an object")
    if item.get("data") is not None:
        try:
            data = base64.b64decode(item["data"], validate=True)
        except (binascii.Error, ValueError, TypeError):
            raise BadRequest("input data is not valid base64")
        if not data:
            raise BadRequest("input data is empty")
        if len(data) > max_bytes:
            raise BadRequest(f"inline audio is larger than {max_bytes} bytes; use /v1beta/uploads")
        return data, None
    uri = item.get("uri") or item.get("file_uri")
    if not isinstance(uri, str) or not uri:
        raise BadRequest("input item has no data, uri or file_uri")
    if uri.startswith("https://"):
        u = urlsplit(uri)
        bucket, _, name = unquote(u.path).removeprefix("/").partition("/")
    elif uri.startswith("gs://"):
        u = None
        bucket, _, name = uri.removeprefix("gs://").partition("/")
    else:
        raise BadRequest(f"only gs:// URIs and https://{GCS_HOST}/ URLs are supported")
    # An allow-list, so a caller cannot make the GPU service fetch another host or bucket.
    if u is not None and (u.netloc != GCS_HOST or u.username or u.port):
        raise BadRequest(f"only https://{GCS_HOST}/ URLs are supported")
    if bucket != audio_bucket or not name or ".." in name.split("/"):
        raise BadRequest(f"only objects in the bucket {audio_bucket} are supported")
    return None, uri


def _known(items, audio_bucket: str, embedding_model, own_model: str) -> list[KnownSpeaker]:
    """known_speakers: [{"id", "label"?, "samples": [{"id", "uri"} | {"id", "embedding"}]}] (an extension of the
    contract). With a label (the speakers list of the last chunk), samples can be empty: the label stays taken."""
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > MAX_KNOWN:
        raise BadRequest(f"known_speakers must be a list of at most {MAX_KNOWN} speakers")
    if any(isinstance(k, dict) and any(isinstance(x, dict) and x.get("embedding") for x in k.get("samples") or [])
           for k in items) and embedding_model != own_model:
        # A cached vector of another embedding model is in another space: the cosine is noise.
        raise BadRequest(f"embedding_model {embedding_model!r} is not the model of this service ({own_model!r})")
    out = []
    for k in items:
        samples = k.get("samples") if isinstance(k, dict) else None
        if not isinstance(k, dict) or not ID_RE.match(str(k.get("id"))) or not isinstance(samples, list) \
                or not (0 if k.get("label") else 1) <= len(samples) <= MAX_SAMPLES:
            raise BadRequest(f"each known speaker needs a uuid id and 1 to {MAX_SAMPLES} samples")
        label = k.get("label")
        if label is not None and label != f"known:{k['id']}" and not LABEL_RE.match(str(label)):
            raise BadRequest("the label of a known speaker must be spk_<n> or known:<its id>")
        got = []
        for x in samples:
            if not isinstance(x, dict) or not ID_RE.match(str(x.get("id"))):
                raise BadRequest("each sample needs a uuid id")
            if isinstance(x.get("embedding"), str) and x["embedding"]:
                got.append(Sample(x["id"], None, x["embedding"]))
            else:
                _, uri = _audio({"uri": x.get("uri")}, audio_bucket, 0)
                got.append(Sample(x["id"], uri, None))
        out.append(KnownSpeaker(k["id"], got, label))
    labels = [k.label for k in out if k.label]
    if len(set(labels)) != len(labels):
        raise BadRequest("2 known speakers have the same label")
    return out


def parse_request(body: dict, audio_bucket: str, max_bytes: int = 20_000_000, own_model: str = "",
                  languages=None) -> Job:
    if not isinstance(body, dict):
        raise BadRequest("body must be a JSON object")
    items = body.get("input")
    if not isinstance(items, list) or len(items) != 1:
        raise BadRequest("input must hold exactly 1 audio item")
    data, uri = _audio(items[0], audio_bucket, max_bytes)
    gc = body.get("generation_config") or {}
    if not isinstance(gc, dict):
        raise BadRequest("generation_config must be an object")
    tc = gc.get("transcription_config") or {}
    if not isinstance(tc, dict):
        raise BadRequest("transcription_config must be an object")
    if "custom_vocabulary" in tc:
        raise BadRequest("custom_vocabulary is not supported")
    mode = tc.get("mode", "verbatim")
    mode = {"type": mode} if isinstance(mode, str) else (mode or {})
    if not isinstance(mode, dict):
        raise BadRequest("mode must be a string or an object")
    kind = mode.get("type", "verbatim")
    if kind not in ("verbatim", "smart"):
        raise BadRequest(f"unknown mode: {kind}")
    grans = mode.get("timestamp_granularities") or []
    if not isinstance(grans, list):
        raise BadRequest("timestamp_granularities must be a list")
    if kind == "smart" and (mode.get("diarization_mode") or grans):
        raise BadRequest("smart mode does not support diarization_mode or timestamp_granularities; use verbatim")
    n = tc.get("num_speakers")
    if n is not None and (type(n) is not int or not 1 <= n <= 8):
        raise BadRequest("num_speakers must be an integer from 1 to 8")
    vad = tc.get("vad", False)
    if not isinstance(vad, bool):
        raise BadRequest("vad must be true or false")
    vectors = tc.get("speaker_vectors", False)
    if not isinstance(vectors, bool):
        raise BadRequest("speaker_vectors must be true or false")
    if vectors and mode.get("diarization_mode") != "speaker":
        raise BadRequest("speaker_vectors needs diarization_mode speaker")
    return Job(data=data, uri=uri, language=_language(tc.get("language_codes"), languages),
               diarize=mode.get("diarization_mode") == "speaker", words="word" in grans,
               known=_known(tc.get("known_speakers"), audio_bucket, tc.get("embedding_model"), own_model),
               num_speakers=n, vad=vad, vectors=vectors)


def predict_to_interactions(body) -> dict:
    """Vertex AI predict body {"instances": [{"audio_uri", "language"?}], "parameters": {...}} -> 1 Interactions body.
    parse_request checks the result (URI allow-list included). 1 instance only: 1 GPU, 1 request at a time."""
    if not isinstance(body, dict):
        raise BadRequest("body must be a JSON object")
    items = body.get("instances")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise BadRequest("instances must hold exactly 1 object")
    uri = items[0].get("audio_uri")
    if not isinstance(uri, str) or not uri:
        raise BadRequest("the instance has no audio_uri")
    params = {} if body.get("parameters") is None else body["parameters"]
    if not isinstance(params, dict):
        raise BadRequest("parameters must be an object")
    flags = {k: params.get(k, d) for k, d in (("diarization", True), ("vad", False), ("word_timestamps", True))}
    if not all(isinstance(v, bool) for v in flags.values()):
        raise BadRequest("diarization, vad and word_timestamps must be true or false")
    mode = {"type": "verbatim", "timestamp_granularities": ["word"] if flags["word_timestamps"] else []}
    if flags["diarization"]:
        mode["diarization_mode"] = "speaker"
    tc = {"mode": mode, "vad": flags["vad"]}
    if items[0].get("language"):
        tc["language_codes"] = [items[0]["language"]]
    return {"input": [{"type": "file", "file_uri": uri}], "generation_config": {"transcription_config": tc}}


def check_duration(seconds: float, limit: float = 1800.0) -> None:
    if seconds > limit:
        raise BadRequest(f"audio is longer than {limit:.0f} s")


def _split(turn: Turn) -> list[Turn]:
    n = math.ceil((turn.end - turn.start) / MAX_TURN)
    step = (turn.end - turn.start) / n
    return [Turn(round(turn.start + i * step, 3), round(turn.start + (i + 1) * step, 3) if i < n - 1 else turn.end,
                 turn.speaker) for i in range(n)]


def make_turns(segments: list[tuple[float, float, str]], total: float, diarize: bool) -> list[Turn]:
    if not diarize:
        return _split(Turn(0, total, None)) if total > 0 else []
    merged: list[Turn] = []
    for start, end, spk in sorted(segments):
        if end - start < MIN_TURN:
            continue
        last = merged[-1] if merged else None
        if last and last.speaker == spk and start - last.end <= MERGE_GAP:
            last.end = max(last.end, end)
        else:
            merged.append(Turn(start, end, spk))
    return [t for turn in merged for t in _split(turn)]


def longest_clip(turns: list[Turn], max_len: float = 30.0) -> tuple[float, float]:
    t = max(turns, key=lambda t: t.end - t.start)
    return t.start, min(t.end, t.start + max_len)


def estimate_words(text: str, start: float, end: float) -> list[Word]:
    parts = text.split()
    total = sum(len(p) for p in parts)
    words, pos = [], start
    for p in parts:
        nxt = pos + (end - start) * len(p) / total
        words.append(Word(p, round(pos, 3), round(nxt, 3)))
        pos = nxt
    return words


def label_speakers(turns: list[Turn], names: dict[str, str] | None = None) -> dict[str, str]:
    """Pyannote labels -> spk_<n> in order of the first turn. A known speaker (known:<id>) keeps its label: its name in
    names (Job.names), else known:<id>. New numbers start after the highest spk_<n> of names."""
    names = names or {}
    labels: dict[str, str] = {}
    n = max((int(v[4:]) for v in names.values() if v.startswith("spk_")), default=0)
    for t in sorted(turns, key=lambda t: t.start):
        if t.speaker is not None and t.speaker not in labels:
            if t.speaker.startswith("known:"):
                labels[t.speaker] = names.get(t.speaker, t.speaker)
            else:
                n += 1
                labels[t.speaker] = f"spk_{n}"
    return labels


def fmt_offset(seconds: float) -> str:
    return f"{seconds:.3f}s"


def build_response(turns: list[Turn], texts: list[str], words: list[list[Word]], labels: dict[str, str],
                   job: Job) -> dict:
    text = "\n".join(t for t in texts if t)
    content: dict = {"type": "text", "text": text}
    if job.diarize or job.words:
        notes = []
        for turn, ws in zip(turns, words):
            for w in ws:
                note = {"type": "word_info", "text": w.text}
                if job.diarize and turn.speaker is not None:
                    note["speaker"] = labels[turn.speaker]
                note["start_offset"] = fmt_offset(w.start)
                note["end_offset"] = fmt_offset(w.end)
                notes.append(note)
        if notes:
            content["annotations"] = notes
    return {"id": str(uuid.uuid4()), "status": "completed", "model": MODEL, "output_text": text,
            "steps": [{"type": "model_output", "content": [content]}]}


def error_body(message: str, code: int = 400) -> dict:
    status = {400: "INVALID_ARGUMENT", 503: "UNAVAILABLE"}.get(code, "INTERNAL")
    return {"error": {"code": code, "message": message, "status": status}}


# OpenAI POST /v1/audio/transcriptions (Meetily batch STT): a thin wrapper over the Gemini answer.
# Spec: docs/specs/2026-12-06-stt-openai-transcriptions-design.md.
MAX_UPLOAD = 25 * 1024 * 1024  # the OpenAI limit; 10 min of 16 kHz 16-bit mono WAV is 19.2 MB
SEG_PAUSE, SEG_SENTENCE, SEG_MAX = 0.8, 2.0, 30.0  # seconds: pause cut, shortest sentence segment, longest segment
SENTENCE_END = (".", "?", "!", "。", "？", "！")
NO_SPACE = frozenset({"zh", "ja", "yue", "th"})  # languages written without spaces between words
LANG_CODES: dict[str, str] = {}  # STT-A language name -> its first code in LANGS ("English" -> "en")
for _code, _name in LANGS.items():
    LANG_CODES.setdefault(_name, _code)


def _flag(value, name: str) -> bool:
    if value is None or value == "":
        return False
    if str(value).lower() not in ("true", "false"):
        raise BadRequest(f"{name} must be true or false")
    return str(value).lower() == "true"


def openai_job(fields: dict, grans: list, data: bytes | None, languages=None) -> tuple[Job, dict]:
    """Form fields of an OpenAI transcription request -> (Job, options for to_verbose_json).
    The language check is the one of language_codes. model, prompt and temperature are accepted and ignored."""
    if not data:
        raise BadRequest("file is required")
    if len(data) > MAX_UPLOAD:
        raise BadRequest(f"file is larger than {MAX_UPLOAD} bytes")
    fmt = fields.get("response_format") or "json"
    if fmt not in ("json", "verbose_json"):
        raise BadRequest(f"response_format {fmt!r} is not supported; use json or verbose_json")
    grans = grans or ["segment"]
    if any(g not in ("segment", "word") for g in grans):
        raise BadRequest("timestamp_granularities must be segment or word")
    lang = fields.get("language") or None
    job = Job(data=data, uri=None, language=_language([lang] if lang else None, languages),
              diarize=_flag(fields.get("diarize"), "diarize"), words=True)
    return job, {"verbose": fmt == "verbose_json", "words": "word" in grans}


def _bare(word: str) -> str:
    return re.sub(r"\W", "", word.lower())


def _seconds(offset: str) -> float:
    return float(offset.removesuffix("s"))


def make_segments(words: list[tuple[str, float, float, str | None]], joiner: str = " ") -> list[dict]:
    """Words (text, start, end, speaker) -> OpenAI segments. A new segment starts at a speaker change, a pause of
    SEG_PAUSE s, a sentence end after SEG_SENTENCE s, or before it grows past SEG_MAX s. The OpenAI fields that the
    engines do not have get neutral values, so strict clients parse the answer."""
    groups: list[list] = []
    for w in words:
        cur = groups[-1] if groups else None
        if cur is None or w[3] != cur[-1][3] or w[1] - cur[-1][2] >= SEG_PAUSE or w[2] - cur[0][1] > SEG_MAX \
                or (cur[-1][0].endswith(SENTENCE_END) and cur[-1][2] - cur[0][1] >= SEG_SENTENCE):
            groups.append([w])
        else:
            cur.append(w)
    out = []
    for i, g in enumerate(groups):
        seg = {"id": i, "seek": 0, "start": round(g[0][1], 3), "end": round(g[-1][2], 3),
               "text": joiner.join(w[0] for w in g), "tokens": [], "temperature": 0.0, "avg_logprob": 0.0,
               "compression_ratio": 0.0, "no_speech_prob": 0.0}
        if g[0][3] is not None:
            seg["speaker"] = g[0][3]
        out.append(seg)
    return out


def to_verbose_json(answer: dict, opts: dict) -> dict:
    """Gemini answer (word_info annotations) -> OpenAI json or verbose_json."""
    notes = answer["steps"][0]["content"][0].get("annotations", [])
    words = [(n["text"], _seconds(n["start_offset"]), _seconds(n["end_offset"]), n.get("speaker")) for n in notes]
    # The STT-A aligner drops punctuation; output_text keeps it. With 1 token per word, take the token where it is the
    # same word, so segments end at sentences and keep their punctuation. Whisper words already have it (a no-op).
    tokens = answer.get("output_text", "").split()
    if len(tokens) == len(words):
        words = [(t if _bare(t) == _bare(w[0]) else w[0], *w[1:]) for t, w in zip(tokens, words)]
    language = answer.get("language") or ""
    joiner = "" if language.split("-")[0] in NO_SPACE else " "
    segments = make_segments(words, joiner)
    text = joiner.join(s["text"] for s in segments)
    if not opts["verbose"]:
        return {"text": text}
    out = {"task": "transcribe", "language": language, "duration": answer.get("audio_seconds", 0.0), "text": text,
           "segments": segments}
    if opts["words"]:
        out["words"] = [{"word": w[0], "start": round(w[1], 3), "end": round(w[2], 3)} for w in words]
    return out


def openai_error(message: str, code: int = 400) -> dict:
    kind = "invalid_request_error" if code < 500 else "server_error"
    return {"error": {"message": message, "type": kind, "param": None, "code": None}}
