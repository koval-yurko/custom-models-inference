"""Known speakers (the speaker library of the STT API service): name the Pyannote clusters and fix turns with samples.

Design: docs/specs/2026-11-28-stt-speaker-library-design.md. Research: docs/research/14-stt-speaker-samples.md.
1. Each known speaker gets 1 centroid: the mean of its normalized sample embeddings.
2. Clusters and known speakers pair one to one, best cosine first, above THRESHOLD and with MARGIN over the next known
   speaker (many speakers in the library make near ties more likely).
3. A cluster left over joins the known speaker it is nearest to, if the cosine is at least JOIN (1 person split in 2).
4. Each turn of TURN_MIN s or more gets its own embedding and moves to the nearest speaker of this file, if that speaker
   is TURN_MARGIN nearer than the current one.
5. carry() gives the speakers of 1 chunk with their voice vectors, for the next chunk of the same recording
   (docs/specs/2026-12-14-stt-speaker-chunks-design.md).
numpy only, so the unit tests run without the GPU. The embedding calls go through the Models protocol (pipeline.py).
"""
from __future__ import annotations

import base64
import uuid

import numpy as np

from speech_engine.logic import MAX_SAMPLES, Job

# shortcut: fixed start values, not tuned on real files yet; tune them on the Evaluation page (logged in speaker_match).
THRESHOLD = 0.5
MARGIN = 0.05
JOIN = 0.6
TURN_MIN = 1.5
TURN_MAX = 20.0  # a long turn is embedded on its first 20 s only
TURN_MARGIN = 0.1
SAMPLE_MAX = 30.0
KNOWN = "known:"  # label prefix of a known speaker in the answer: known:<speaker id>


def to_b64(v: np.ndarray) -> str:
    return base64.b64encode(np.asarray(v, "<f4").tobytes()).decode()


def from_b64(s: str) -> np.ndarray:
    return np.frombuffer(base64.b64decode(s, validate=True), "<f4").astype(np.float64)


def _unit(v: np.ndarray) -> np.ndarray | None:
    v = np.asarray(v, np.float64)
    n = np.linalg.norm(v)
    return v / n if n > 0 and np.isfinite(n) else None  # Pyannote pads missing centroids with zero rows


def centroid(vectors: list[np.ndarray]) -> np.ndarray | None:
    units = [u for u in map(_unit, vectors) if u is not None]
    return _unit(np.mean(units, axis=0)) if units else None


def assign(clusters: dict[str, np.ndarray], known: dict[str, np.ndarray], margin: float = MARGIN
           ) -> tuple[dict[str, str], list[dict]]:
    """clusters: Pyannote label -> vector. known: speaker id -> centroid. -> (label -> speaker id, 1 info row per cluster)."""
    c_units = {k: u for k, u in ((k, _unit(v)) for k, v in clusters.items()) if u is not None}
    sims = {(c, s): float(cu @ kv) for c, cu in c_units.items() for s, kv in known.items()}

    def margin_ok(c: str, s: str) -> bool:
        others = [v for (cc, ss), v in sims.items() if cc == c and ss != s]
        return not others or sims[c, s] - max(others) >= margin

    mapping: dict[str, str] = {}
    for (c, s), v in sorted(sims.items(), key=lambda x: -x[1]):  # greedy, best first: at most 8 clusters
        if v >= THRESHOLD and c not in mapping and s not in mapping.values() and margin_ok(c, s):
            mapping[c] = s
    for c in c_units:
        if c in mapping or not known:
            continue
        s = max(known, key=lambda s: sims[c, s])
        if sims[c, s] >= JOIN and s in mapping.values() and margin_ok(c, s):
            mapping[c] = s
    info = []
    for c in clusters:
        best = max(known, key=lambda s: sims.get((c, s), -2.0)) if known and c in c_units else None
        info.append({"cluster": c, "speaker": mapping.get(c), "best": best,
                     "similarity": round(sims[c, best], 3) if best else None})
    return mapping, info


def reassign(labels: list[str | None], vectors: list[np.ndarray | None], centroids: dict[str, np.ndarray]) -> list[str | None]:
    """labels: the speaker of each turn. vectors: the embedding of each turn (None: too short). centroids: label -> unit
    vector of each speaker of this file. A turn moves only when another speaker is TURN_MARGIN nearer."""
    out = list(labels)
    for i, (label, v) in enumerate(zip(labels, vectors)):
        u = _unit(v) if v is not None else None
        if u is None or label not in centroids or len(centroids) < 2:
            continue
        sims = {k: float(u @ c) for k, c in centroids.items()}
        best = max(sims, key=sims.get)
        if best != label and sims[best] - sims[label] >= TURN_MARGIN:
            out[i] = best
    return out


def carry(job: Job, clusters: dict[str, np.ndarray], match: dict | None, labels: dict[str, str]) -> list[dict]:
    """The known_speakers of the next chunk: the speakers of this request (a silent one too), then the new ones.
    match: the answer of pipeline._identify. labels: label_speakers of this answer."""
    rows, new = (match["clusters"], match["sample_embeddings"]) if match else ([], {})

    def sample(v: np.ndarray) -> dict:
        return {"id": str(uuid.uuid4()), "embedding": to_b64(v)}

    out = []
    for k in job.known:
        samples = [{"id": x.id, "embedding": x.embedding or new[x.id]} if x.embedding or x.id in new
                   else {"id": x.id, "uri": x.uri} for x in k.samples]
        heard = centroid([clusters[r["cluster"]] for r in rows if r["speaker"] == k.id])
        if heard is not None and len(samples) < MAX_SAMPLES:
            samples.append(sample(heard))
        out.append({"label": job.names[KNOWN + k.id], "id": k.id, "samples": samples})
    for cluster, label in labels.items():
        if not cluster.startswith(KNOWN):
            v = _unit(clusters[cluster]) if cluster in clusters else None
            out.append({"label": label, "id": str(uuid.uuid4()), "samples": [] if v is None else [sample(v)]})
    return out
