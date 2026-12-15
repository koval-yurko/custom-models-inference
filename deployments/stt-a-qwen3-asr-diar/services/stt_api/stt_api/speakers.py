"""The speaker library: known speakers and their voice samples (design: docs/specs/2026-11-28-stt-speaker-library-design.md).

  GET    /v1beta/speakers                                      all speakers and the samples that have audio
  POST   /v1beta/speakers                                      {"name"} -> 201, a new speaker
  PUT    /v1beta/speakers/<id>                                 {"name"}: rename
  DELETE /v1beta/speakers/<id>                                 the speaker and all its samples
  POST   /v1beta/speakers/<id>/samples                         {"file_id", "version_id"?, "start", "end", "size_bytes"}
                                                               -> 201, the sample and a signed PUT URL for its WAV clip
  GET    /v1beta/speakers/<id>/samples/<sample_id>/audio       signed GET URL of the clip (playback)
  DELETE /v1beta/speakers/<id>/samples/<sample_id>             1 sample
  POST   /v1beta/speakers/known                                {"speakers"?: [id]} -> known_speakers and embedding_model
                                                               for a live client (Configure of /v1/listen/speakers, STT-B)

Bucket layout, gs://<project_id>-stt-audio/speakers/<id>/ (the browser cuts the clip, so the service decodes no audio):
  meta.json                     {"id", "name", "created"}; the name and created also as object metadata
  samples/<sample_id>.wav       16 kHz mono WAV clip, 1 to 30 s
  samples/<sample_id>.json      file, version, start, end, created; the same fields as object metadata, plus the cached
                                embedding of the GPU service (emb, emb_model) once a run used the sample
The list reads only object metadata (1 list call for the whole library), also with 20+ speakers.
"""
import json
import uuid

from stt_api.bucket import ID_RE
from stt_api.files import error as _error, iso as _iso
from stt_api.gcp import EXPIRES, signed_get, signed_put

PREFIX = "speakers/"
MAX_NAME = 40
MAX_SAMPLES = 10  # per speaker; the GPU service has the same limit
MAX_KNOWN = 100  # speakers per transcription; the GPU service has the same limit
MIN_SECONDS, MAX_SECONDS = 1.0, 30.0
MAX_WAV = 44 + int(MAX_SECONDS * 16000 * 2) + 1000  # 16 kHz, 16 bit, mono


def check_name(body):
    name = body.get("name") if isinstance(body, dict) else None
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_NAME:
        raise ValueError(f"name must be a string of 1 to {MAX_NAME} chars")
    return name.strip()


def check_sample(body):
    if not isinstance(body, dict):
        raise ValueError("body must be a JSON object")
    fid, vid, start, end, size = (body.get(k) for k in ("file_id", "version_id", "start", "end", "size_bytes"))
    if not isinstance(fid, str) or not ID_RE.match(fid):
        raise ValueError("file_id must be a file id")
    if vid is not None and (not isinstance(vid, str) or len(vid) > 40):
        raise ValueError("version_id must be a string")
    if not all(type(x) in (int, float) for x in (start, end)) or start < 0 or \
            not MIN_SECONDS <= end - start <= MAX_SECONDS + 0.01:
        raise ValueError(f"start and end must be seconds, {MIN_SECONDS:.0f} to {MAX_SECONDS:.0f} s apart")
    if type(size) is not int or not 45 <= size <= MAX_WAV:
        raise ValueError(f"size_bytes must be an integer from 45 to {MAX_WAV}")
    return fid, vid, float(start), float(end), size


def library(objects):
    """GCS list items under speakers/ -> [speaker], newest first. Only samples whose WAV clip is there."""
    people, samples, wavs = {}, {}, set()
    for o in objects:
        parts = o["name"].split("/")
        if len(parts) < 3 or not ID_RE.match(parts[1]):
            continue
        sid, md = parts[1], o.get("metadata") or {}
        if parts[2:] == ["meta.json"]:
            people[sid] = {"id": sid, "name": md.get("name", ""), "created": md.get("created", ""), "samples": []}
        elif len(parts) == 4 and parts[2] == "samples" and parts[3].endswith(".wav"):
            wavs.add((sid, parts[3][:-4]))
        elif len(parts) == 4 and parts[2] == "samples" and parts[3].endswith(".json"):
            samples[(sid, parts[3][:-5])] = md
    for (sid, smp), md in sorted(samples.items(), key=lambda x: x[1].get("created", "")):
        if sid in people and (sid, smp) in wavs:
            start, end = float(md.get("start", 0)), float(md.get("end", 0))
            people[sid]["samples"].append({
                "id": smp, "file_id": md.get("file_id", ""), "file_name": md.get("file_name", ""),
                "version_id": md.get("version_id", ""), "start": start, "end": end,
                "seconds": round(end - start, 2), "created": md.get("created", ""),
                "_emb": md.get("emb", ""), "_emb_model": md.get("emb_model", "")})
    return sorted(people.values(), key=lambda p: p["created"], reverse=True)


def public(speakers):
    """Leave out the cached embeddings (internal, about 1.4 kB per sample)."""
    return [{**p, "samples": [{k: v for k, v in s.items() if not k.startswith("_")} for s in p["samples"]]}
            for p in speakers]


def known_speakers(store, cfg, now, ids):
    """The known_speakers of the GPU request. ids: None for the whole library, else a list of speaker ids.
    A sample with a cached embedding of the current model sends the vector; the others send a signed GET URL."""
    people = [p for p in library(store.list(PREFIX)) if p["samples"] and (ids is None or p["id"] in ids)]
    if len(people) > MAX_KNOWN:
        raise ValueError(f"the library has {len(people)} speakers with samples; pick at most {MAX_KNOWN} in speakers")
    out = []
    for p in people:
        samples = []
        for s in p["samples"][-MAX_SAMPLES:]:
            if s["_emb"] and s["_emb_model"] == cfg["diarization"]:
                samples.append({"id": s["id"], "embedding": s["_emb"]})
            else:
                url = signed_get(cfg["bucket"], f"{PREFIX}{p['id']}/samples/{s['id']}.wav", cfg["sa_email"], now,
                                 cfg["sign"])
                samples.append({"id": s["id"], "uri": url})
        out.append({"id": p["id"], "samples": samples})
    return out


def cache_embeddings(store, known, new, model):
    """new: sample id -> base64 embedding, from speaker_match of the GPU answer. Writes them into the sample metadata.
    model: the diarization model in the setup of the GPU answer (not our env: a deploy can lag behind an apply)."""
    if not model:
        return
    owner = {s["id"]: k["id"] for k in known for s in k["samples"]}
    for smp, emb in new.items():
        sid = owner.get(smp)
        if not sid or not isinstance(emb, str):
            continue
        name = f"{PREFIX}{sid}/samples/{smp}.json"
        try:
            data = json.loads(store.read(name))
        except KeyError:  # the sample was deleted during the run
            continue
        md = {k: str(v) for k, v in data.items()}
        store.write(name, json.dumps(data).encode(), "application/json", {**md, "emb": emb, "emb_model": model},
                    replace=True)


def _known_route(method, rest, body, store, cfg, now):
    """The known_speakers list for a live client. It holds voice vectors (biometric data): the client must not store it."""
    if body is not None and not isinstance(body, dict):
        return 400, _error("the body must be a JSON object")
    ids = (body or {}).get("speakers")
    if ids is not None:
        have = {p["id"] for p in library(store.list(PREFIX))}
        if not isinstance(ids, list) or not all(isinstance(i, str) and i in have for i in ids):
            return 400, _error("speakers must be a list of speaker ids of the library")
    try:
        known = known_speakers(store, cfg, now(), ids)
    except ValueError as e:
        return 400, _error(str(e))
    return 200, {"known_speakers": known, "embedding_model": cfg["diarization"]}


def route(method, rest, body, store, cfg, now):
    """rest: the path parts after v1beta/speakers. Returns (HTTP status, JSON answer)."""
    if not rest and method == "GET":
        return 200, {"speakers": public(library(store.list(PREFIX)))}
    if not rest and method == "POST":
        try:
            name = check_name(body)
        except ValueError as e:
            return 400, _error(str(e))
        p = {"id": str(uuid.uuid4()), "name": name, "created": _iso(now())}
        store.write(f"{PREFIX}{p['id']}/meta.json", json.dumps(p).encode(), "application/json",
                    {"name": name, "created": p["created"]})
        return 201, {**p, "samples": []}
    if rest and rest[0] == "known":
        return _known_route(method, rest, body, store, cfg, now) if (method, len(rest)) == ("POST", 1) \
            else (404, _error("not found", 404))
    if not rest or not ID_RE.match(rest[0]) or (len(rest) > 2 and not ID_RE.match(rest[2])):
        return (400, _error("bad speaker id or sample id")) if rest else (404, _error("not found", 404))
    shape = (method, len(rest), rest[1] if len(rest) > 1 else None, rest[3] if len(rest) > 3 else None)
    if shape not in {("PUT", 1, None, None), ("DELETE", 1, None, None), ("POST", 2, "samples", None),
                     ("DELETE", 3, "samples", None), ("GET", 4, "samples", "audio")}:
        return 404, _error("not found", 404)
    base = f"{PREFIX}{rest[0]}/"
    try:
        meta = json.loads(store.read(base + "meta.json"))
    except KeyError:
        return 404, _error("speaker not found", 404)
    if len(rest) == 1 and method == "DELETE":
        # The clips first: a sample without its clip is not in the list, so a stop half way shows no broken sample.
        for name in sorted((o["name"] for o in store.list(base)), key=lambda n: (not n.endswith(".wav"), n)):
            store.delete(name)
        return 200, {"deleted": rest[0]}
    if len(rest) == 1:
        try:
            meta["name"] = check_name(body)
        except ValueError as e:
            return 400, _error(str(e))
        store.write(base + "meta.json", json.dumps(meta).encode(), "application/json",
                    {"name": meta["name"], "created": meta["created"]}, replace=True)
        return 200, meta
    if len(rest) == 2:
        try:
            fid, vid, start, end, size = check_sample(body)
        except ValueError as e:
            return 400, _error(str(e))
        have = {o["name"] for o in store.list(base + "samples/")}
        if sum(n.endswith(".wav") for n in have) >= MAX_SAMPLES:
            return 400, _error(f"a speaker has at most {MAX_SAMPLES} samples; delete one first")
        try:
            file_name = json.loads(store.read(f"files/{fid}/meta.json"))["name"]
        except KeyError:
            return 404, _error("file not found", 404)
        smp = str(uuid.uuid4())
        s = {"id": smp, "speaker_id": rest[0], "file_id": fid, "file_name": file_name, "version_id": vid or "",
             "start": round(start, 3), "end": round(end, 3), "created": _iso(now())}
        store.write(f"{base}samples/{smp}.json", json.dumps(s).encode(), "application/json",
                    {k: str(v) for k, v in s.items()})
        url = signed_put(cfg["bucket"], f"{base}samples/{smp}.wav", "audio/wav", size, cfg["sa_email"], now(),
                         cfg["sign"])
        return 201, {"sample": {**s, "seconds": round(end - start, 2)}, "upload_url": url, "method": "PUT",
                     "headers": {"Content-Type": "audio/wav", "x-goog-content-length-range": f"0,{size}"},
                     "expires_in": EXPIRES}
    name = f"{base}samples/{rest[2]}"
    if not store.list(name + ".json"):
        return 404, _error("sample not found", 404)
    if method == "DELETE":
        store.delete(name + ".wav")
        store.delete(name + ".json")
        return 200, {"deleted": rest[2]}
    return 200, {"url": signed_get(cfg["bucket"], name + ".wav", cfg["sa_email"], now(), cfg["sign"]),
                 "mime_type": "audio/wav", "expires_in": EXPIRES}
