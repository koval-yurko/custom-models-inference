"""Rules of STT-B (spec: docs/specs/2026-11-28-stt-b-design.md). Standard library only.

Whisper gives words with times. Pyannote gives the exclusive speaker turns. join() gives each word the speaker of the
turn with the most overlap and makes 1 turn per run of words of 1 speaker, in the STT-A types (Turn, Word), so the
STT-A build_response makes the answer.
"""
from __future__ import annotations

from typing import Mapping

from speech_engine.logic import Turn, Word

MODEL = "whisper-turbo-diar"
MAX_SECONDS = 7200  # 2 hours of audio per request. The proxy and gateway times in main.tf must fit it.

# The language codes of Whisper large-v3 (faster_whisper.tokenizer._LANGUAGE_CODES).
WHISPER_LANGS = frozenset(
    "af am ar as az ba be bg bn bo br bs ca cs cy da de el en es et eu fa fi fo fr gl gu ha haw he hi hr ht hu hy id "
    "is it ja jw ka kk km kn ko la lb ln lo lt lv mg mi mk ml mn mr ms mt my ne nl nn no oc pa pl ps pt ro ru sa sd si "
    "sk sl sn so sq sr su sv sw ta te tg th tk tl tr tt uk ur uz vi yi yo zh yue".split())


def device_of(environ: Mapping[str, str]) -> tuple[str, str]:
    """-> (device, Whisper compute type); the defaults are the cloud (CUDA, float16)."""
    return environ.get("STT_DEVICE", "cuda"), environ.get("WHISPER_COMPUTE", "float16")


# Whisper word: (text with its leading space, start, end, segment index).
AsrWord = tuple[str, float, float, int]


def _speaker(start: float, end: float, turns: list[tuple[float, float, str]]) -> str:
    """The turn with the most overlap; with no overlap, the nearest turn."""
    def overlap(t):
        return min(end, t[1]) - max(start, t[0])

    def gap(t):
        return max(t[0] - end, start - t[1])

    best = max(turns, key=overlap)
    return best[2] if overlap(best) > 0 else min(turns, key=gap)[2]


def join(words: list[AsrWord], turns: list[tuple[float, float, str]]) -> tuple[list[Turn], list[str], list[list[Word]]]:
    """-> (turns, texts, words per turn) for build_response. Without speaker turns, 1 turn per Whisper segment."""
    out_turns: list[Turn] = []
    out_words: list[list[Word]] = []
    last_key = object()
    for text, start, end, seg in words:
        text = text.strip()
        if not text:
            continue
        spk = _speaker(start, end, turns) if turns else None
        key = spk if turns else seg
        if key != last_key:
            out_turns.append(Turn(start, end, spk))
            out_words.append([])
            last_key = key
        out_turns[-1].end = end
        out_words[-1].append(Word(text, start, end))
    return out_turns, [" ".join(w.text for w in ws) for ws in out_words], out_words


NO_SPEECH_MAX = 0.6  # the Whisper no_speech_threshold; a segment above it is a guess on silence ("Thank you.")


def speech_words(segments) -> list[AsrWord]:
    """Words of the faster-whisper segments that Whisper does not mark as no speech.
    A second guard after the VAD of live_asr."""
    return [(w.word, float(w.start), float(w.end), i) for i, s in enumerate(segments)
            if s.no_speech_prob <= NO_SPEECH_MAX for w in (s.words or [])]
