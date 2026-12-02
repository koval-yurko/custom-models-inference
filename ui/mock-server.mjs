// Local stand-in for the model gateways (TTS, LLM, STT; every route also with a /vertex, /runpod or /modal prefix), for UI work without GCP: npm run mock (port 5181 or MOCK_PORT, key "test").
// It answers the CORS preflight like Kokoro and vLLM do. Extend it when you add a panel for a new type.
import http from "node:http";
import { execFileSync } from "node:child_process";
// Scores come from the real STT API service code (services/stt_api/stt_api/evaluation, standard library), so the mock
// and GCP give the same numbers.
const FILES_DIR = new URL("../deployments/stt-a-qwen3-asr-diar/services/stt_api/", import.meta.url).pathname;
function py(fn, ...args) { // fn(*args) from the evaluation package; a ValueError comes back as {error}
  const code = `import json, sys; sys.path.insert(0, ${JSON.stringify(FILES_DIR)})
from stt_api.evaluation import reference, scoring
fns = {"score": scoring.score, "summarize": scoring.summarize, "check_reference": reference.check_reference}
a = json.load(sys.stdin)
try: print(json.dumps({"ok": fns[a[0]](*a[1])}))
except ValueError as e: print(json.dumps({"error": str(e)}))`;
  return JSON.parse(execFileSync("python3", ["-c", code], { input: JSON.stringify([fn, args]) }));
}
const MOCK_SETUP = { asr: "mock-asr", aligner: "mock-aligner", diarization: "mock/diarization", image_tag: "mock" };
const files = new Map(); // STT-A mock store: id -> {meta..., audio, versions}
const speakers = new Map(); // speaker library: id -> {id, name, created, samples: [{...sample, audio}]}
const notFound = (msg) => ({ error: { code: 404, message: msg, status: "NOT_FOUND" } });
// The speakers that a run uses (services/stt_api/stt_api/speakers.py known_speakers): with samples, all or the subset.
const runSpeakers = (j) => j.diarization && j.speakers !== false ? [...speakers.values()].filter((p) => p.samples.some((x) => x.audio) && (!Array.isArray(j.speakers) || j.speakers.includes(p.id))) : [];
// A fixed 2-speaker answer in the speech engine shape (services/speech_engine/speech_engine/logic.py). run > 0 marks a saved version, so 2 versions differ.
function gemini(j, run = 0) {
  const diar = j.generation_config?.transcription_config?.mode?.diarization_mode === "speaker";
  const turns = [["spk_1", 0.1, `Hello there, this is the mock${run ? ` run ${run}` : ""}.`], ["spk_2", 2.5, `Hi! The input was ${j.input?.[0]?.type}.`], ["spk_1", 5.0, "Goodbye."]];
  const annotations = turns.flatMap(([spk, t0, text]) => text.split(" ").map((w, i) => ({ type: "word_info", text: w, ...(diar ? { speaker: spk } : {}), start_offset: `${(t0 + i * 0.4).toFixed(3)}s`, end_offset: `${(t0 + i * 0.4 + 0.35).toFixed(3)}s` })));
  const text = turns.map((x) => x[2]).join("\n");
  return { id: crypto.randomUUID(), status: "completed", model: "qwen3-asr-diar", output_text: text, audio_seconds: 6.5, setup: MOCK_SETUP, steps: [{ type: "model_output", content: [{ type: "text", text, annotations }] }] };
}
// Cold start of a platform (only with these env vars): the first chat call on /runpod waits MOCK_DROP_MS and
// then answers 504 without CORS headers (like the API Gateway time limit; the browser sees a network error), the next call waits MOCK_COLD_MS and answers.
const DROP_MS = Number(process.env.MOCK_DROP_MS ?? 0), COLD_MS = Number(process.env.MOCK_COLD_MS ?? 0);
const coldCalls = new Map(); // platform -> chat calls so far
// The wake-up route (GET /health of every model): the first call per platform prefix waits MOCK_WAKE_MS (a cold start),
// the next ones answer at once.
const WAKE_MS = Number(process.env.MOCK_WAKE_MS ?? 5000);
const awake = new Set(); // platform prefixes ("" = no prefix) that had their cold start
const cors = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*", "Access-Control-Allow-Methods": "*" };
http.createServer(async (req, res) => {
  if (req.method === "OPTIONS") { res.writeHead(200, cors); return res.end(); }
  const rawUrl = req.url; // the log keeps the platform prefix: proof of the platform the UI called
  req.url = req.url.replace(/^\/(vertex|runpod|modal)(?=\/)/, ""); // platform path prefix (gateway /<platform><route>): same answers
  if (req.method === "PUT" && req.url.startsWith("/mock-upload/")) { // the signed URL of /v1beta/uploads: no API key, like GCS
    const chunks = []; for await (const c of req) chunks.push(c);
    const n = chunks.reduce((s, c) => s + c.length, 0);
    const f = files.get(req.url.split("/")[2]); if (f) f.audio = Buffer.concat(chunks);
    console.log(new Date().toISOString(), req.method, req.url, `${n} bytes`, req.headers["content-type"]);
    res.writeHead(200, cors); return res.end();
  }
  if (req.method === "PUT" && req.url.startsWith("/mock-sample-upload/")) { // signed PUT of a speaker sample clip
    const chunks = []; for await (const c of req) chunks.push(c);
    const [, , sid, smp] = req.url.split("/"), x = speakers.get(sid)?.samples.find((y) => y.id === smp);
    if (x) x.audio = Buffer.concat(chunks);
    console.log(new Date().toISOString(), req.method, req.url, `${x?.audio?.length ?? 0} bytes`, req.headers["content-type"]);
    res.writeHead(x ? 200 : 404, cors); return res.end();
  }
  if (req.method === "GET" && req.url.startsWith("/mock-sample-audio/")) { // signed GET of a speaker sample clip
    const [, , sid, smp] = req.url.split("/"), x = speakers.get(sid)?.samples.find((y) => y.id === smp);
    if (!x?.audio) { res.writeHead(404, cors); return res.end(); }
    res.writeHead(200, { ...cors, "Content-Type": "audio/wav", "Content-Length": x.audio.length }); return res.end(x.audio);
  }
  if (req.method === "GET" && req.url.startsWith("/mock-audio/")) { // the signed GET URL of /v1beta/files/<id>/audio: no API key, like GCS
    const f = files.get(req.url.split("/")[2]);
    if (!f?.audio) { res.writeHead(404, cors); return res.end(); }
    const r = /^bytes=(\d*)-(\d*)$/.exec(req.headers.range ?? ""); // the <audio> element seeks with Range requests
    const a = f.audio, from = r?.[1] ? +r[1] : 0, to = r?.[2] ? Math.min(+r[2], a.length - 1) : a.length - 1;
    console.log(new Date().toISOString(), req.method, req.url, req.headers.range ?? "");
    res.writeHead(r ? 206 : 200, { ...cors, "Content-Type": f.mime_type, "Accept-Ranges": "bytes", "Content-Length": to - from + 1, ...(r ? { "Content-Range": `bytes ${from}-${to}/${a.length}` } : {}) });
    return res.end(a.subarray(from, to + 1));
  }
  if (req.headers["x-api-key"] !== "test") {
    console.log(new Date().toISOString(), req.method, rawUrl, "403 bad key");
    res.writeHead(403, cors); return res.end("bad key");
  }
  let body = ""; for await (const c of req) body += c; const j = body ? JSON.parse(body) : {};
  console.log(new Date().toISOString(), req.method, rawUrl, body.length > 2000 ? `${body.slice(0, 200)}… (${body.length} chars)` : body); // request log: proof that the UI call reached the mock
  if (req.url === "/v1/audio/voices") { // Kokoro shape
    res.writeHead(200, { ...cors, "Content-Type": "application/json" });
    return res.end(JSON.stringify({ voices: [{ id: "af_heart", name: "af_heart" }, { id: "am_adam", name: "am_adam" }] }));
  }
  if (req.url === "/health") {
    const where = rawUrl.match(/^\/(vertex|runpod|modal)\//)?.[1] ?? "";
    if (!awake.has(where)) { console.log(new Date().toISOString(), "mock cold start: wake", where || "-", WAKE_MS, "ms"); await new Promise(r => setTimeout(r, WAKE_MS)); awake.add(where); }
    res.writeHead(200, cors); return res.end();
  }
  if (req.url === "/v1/audio/speech") {
    const wav = j.response_format === "wav"; // vLLM-Omni sends a WAV header; the other formats stay raw PCM in the mock
    res.writeHead(200, { ...cors, "Content-Type": wav ? "audio/wav" : "audio/pcm" });
    if (wav) { const h = Buffer.alloc(44); h.write("RIFF", 0); h.writeUInt32LE(36 + 120000, 4); h.write("WAVEfmt ", 8); h.writeUInt32LE(16, 16); h.writeUInt16LE(1, 20); h.writeUInt16LE(1, 22); h.writeUInt32LE(24000, 24); h.writeUInt32LE(48000, 28); h.writeUInt16LE(2, 32); h.writeUInt16LE(16, 34); h.write("data", 36); h.writeUInt32LE(120000, 40); res.write(h); }
    for (let k = 0; k < 5; k++) { // 5 x 0.5 s of 440 Hz at 24 kHz, odd-sized chunks
      const b = Buffer.alloc(24000); for (let i = 0; i < 12000; i++) b.writeInt16LE(Math.round(8000 * Math.sin((k * 12000 + i) * 2 * Math.PI * 440 / 24000)), i * 2);
      res.write(b.subarray(0, 11001)); res.write(b.subarray(11001)); await new Promise(r => setTimeout(r, 300));
    }
    return res.end();
  }
  if (req.url === "/v1/chat/completions") {
    const platform = rawUrl.match(/^\/(runpod)\//)?.[1];
    const n = platform ? (coldCalls.get(platform) ?? 0) : 9;
    if (platform) coldCalls.set(platform, n + 1);
    if (n === 0 && DROP_MS) { await new Promise(r => setTimeout(r, DROP_MS)); console.log(new Date().toISOString(), "mock cold start: 504 without CORS", rawUrl); res.writeHead(504); return res.end("upstream request timeout"); }
    if (n <= 1 && COLD_MS) { console.log(new Date().toISOString(), "mock cold start: hold", COLD_MS, "ms", rawUrl); await new Promise(r => setTimeout(r, COLD_MS)); }
    const words = `Echo: ${j.messages.at(-1).content}. The sea is wide and deep.`.split(" ");
    if (!j.stream) { res.writeHead(200, { ...cors, "Content-Type": "application/json" }); return res.end(JSON.stringify({ choices: [{ message: { content: words.join(" ") } }], usage: { completion_tokens: words.length } })); }
    res.writeHead(200, { ...cors, "Content-Type": "text/event-stream" });
    for (const w of words) { res.write(`data: ${JSON.stringify({ choices: [{ delta: { content: w + " " } }] })}\n\n`); await new Promise(r => setTimeout(r, 80)); }
    res.write(`data: ${JSON.stringify({ choices: [], usage: { completion_tokens: words.length } })}\n\ndata: [DONE]\n\n`); return res.end();
  }
  if (req.url === "/extract") { // LLM-B app.py shape
    res.writeHead(200, { ...cors, "Content-Type": "application/json" });
    return res.end(JSON.stringify({ data: { people: ["Ada Lovelace", "Charles Babbage"], organizations: ["Royal Society"], places: ["London"], dates: ["5 June 1833"], schema_given: !!j.schema } }));
  }
  if (req.url === "/generate") {
    res.writeHead(200, { ...cors, "Content-Type": "application/json" });
    return res.end(JSON.stringify({ text: `Echo: ${j.prompt}` }));
  }
  const json = (code, obj) => (res.writeHead(code, { ...cors, "Content-Type": "application/json" }), res.end(JSON.stringify(obj)));
  if (req.url === "/v1beta/uploads") { // STT-A STT API service shape
    const id = crypto.randomUUID(), port = process.env.MOCK_PORT ?? 5181;
    files.set(id, { id, name: j.name, mime_type: j.mime_type, size_bytes: j.size_bytes, created: new Date().toISOString().slice(0, 19) + "Z", audio: false, versions: [] });
    return json(200, { id, upload_url: `http://localhost:${port}/mock-upload/${id}`, method: "PUT",
      headers: { "Content-Type": j.mime_type, "x-goog-content-length-range": `0,${j.size_bytes}` }, file_uri: `gs://mock-stt-audio/files/${id}/audio`, expires_in: 900 });
  }
  if (req.url === "/v1beta/interactions") return json(200, gemini(j)); // the direct route: nothing is saved
  if (req.url === "/v1beta/scores") { // all versions of all files with a reference, as scoring.all_scores
    const rows = [...files.values()].filter((f) => f.reference).flatMap((f) => f.versions.map((v) => ({ file_id: f.id, file_name: f.name, ...py("score", f.reference, v).ok })));
    return json(200, { rows, setups: py("summarize", rows).ok });
  }
  const sp = req.url.match(/^\/v1beta\/speakers(?:\/([^/]+)(?:\/samples(?:\/([^/]+)(\/audio)?)?)?)?$/);
  if (sp) { // the speaker library of the STT API service (speakers.py), kept in memory
    const [, sid, smp, audio] = sp, p = speakers.get(sid), port = process.env.MOCK_PORT ?? 5181;
    const pub = (x) => ({ ...x, samples: x.samples.filter((y) => y.audio).map(({ audio: _, ...y }) => y) });
    const badName = (n) => typeof n !== "string" || !n.trim() || n.trim().length > 40;
    if (!sid && req.method === "GET") return json(200, { speakers: [...speakers.values()].reverse().map(pub) });
    if (!sid && req.method === "POST") {
      if (badName(j.name)) return json(400, { error: { code: 400, message: "name must be a string of 1 to 40 chars", status: "INVALID_ARGUMENT" } });
      const x = { id: crypto.randomUUID(), name: j.name.trim(), created: new Date().toISOString().slice(0, 19) + "Z", samples: [] };
      speakers.set(x.id, x); return json(201, pub(x));
    }
    if (!p) return json(404, notFound("speaker not found"));
    if (!smp && req.url.endsWith("/samples") && req.method === "POST") {
      const f = files.get(j.file_id), len = j.end - j.start;
      if (!f) return json(404, notFound("file not found"));
      if (!(len >= 1 && len <= 30.01)) return json(400, { error: { code: 400, message: "start and end must be 1 to 30 s apart", status: "INVALID_ARGUMENT" } });
      if (p.samples.filter((y) => y.audio).length >= 10) return json(400, { error: { code: 400, message: "a speaker has at most 10 samples", status: "INVALID_ARGUMENT" } });
      const x = { id: crypto.randomUUID(), speaker_id: sid, file_id: f.id, file_name: f.name, version_id: j.version_id ?? "", start: j.start, end: j.end, seconds: +len.toFixed(2), created: new Date().toISOString().slice(0, 19) + "Z", audio: null };
      p.samples.push(x);
      const { audio: _, ...sample } = x;
      return json(201, { sample, upload_url: `http://localhost:${port}/mock-sample-upload/${sid}/${x.id}`, method: "PUT", headers: { "Content-Type": "audio/wav", "x-goog-content-length-range": `0,${j.size_bytes}` }, expires_in: 900 });
    }
    if (!smp && req.method === "PUT") { if (badName(j.name)) return json(400, { error: { code: 400, message: "bad name", status: "INVALID_ARGUMENT" } }); p.name = j.name.trim(); const { samples: _, ...meta } = p; return json(200, meta); }
    if (!smp && req.method === "DELETE") return speakers.delete(sid), json(200, { deleted: sid });
    const x = p.samples.find((y) => y.id === smp);
    if (!x) return json(404, notFound("sample not found"));
    if (audio && req.method === "GET") return json(200, { url: `http://localhost:${port}/mock-sample-audio/${sid}/${smp}`, mime_type: "audio/wav", expires_in: 900 });
    if (!audio && req.method === "DELETE") return (p.samples = p.samples.filter((y) => y !== x)), json(200, { deleted: smp });
    return json(404, notFound("not found"));
  }
  const m = req.url.match(/^\/v1beta\/files(?:\/([^/]+)(?:\/(transcribe|versions|audio|reference)(?:\/([^/]+)(\/names|\/score)?)?)?)?$/);
  if (m) { // STT-A STT API service: list, 1 file, 1 version, names, audio URL, transcribe again, delete (kept in memory)
    const [, id, op, vid, names] = m, f = files.get(id);
    if (!id) return json(200, { files: [...files.values()].filter((x) => x.audio).reverse().map(({ audio, versions, reference, ...x }) => ({ ...x, versions: versions.length, latest: versions.at(-1)?.id ?? null, reference: !!reference })) });
    if (!f || !f.audio) return json(404, { error: { code: 404, message: "file not found", status: "NOT_FOUND" } });
    if (req.method === "DELETE" && !op) return files.delete(id), json(200, { deleted: id });
    if (req.method === "DELETE" && op === "reference") return f.reference ? (delete f.reference, json(200, { deleted: "reference" })) : json(404, { error: { code: 404, message: "this file has no reference", status: "NOT_FOUND" } });
    if (req.method === "DELETE" && op === "versions" && vid && !names) {
      const n = f.versions.length;
      f.versions = f.versions.filter((x) => x.id !== vid);
      return n === f.versions.length ? json(404, { error: { code: 404, message: "version not found", status: "NOT_FOUND" } }) : json(200, { deleted: vid });
    }
    if (op === "reference" && req.method === "GET") return f.reference ? json(200, f.reference) : json(404, { error: { code: 404, message: "this file has no reference", status: "NOT_FOUND" } });
    if (op === "reference" && req.method === "PUT") {
      const r = py("check_reference", j);
      if (r.error) return json(400, { error: { code: 400, message: r.error, status: "INVALID_ARGUMENT" } });
      return (f.reference = r.ok), json(200, r.ok);
    }
    if (!op) { const { audio, versions, reference, ...file } = f; return json(200, { file, versions: [...versions].reverse().map(({ response, names, ...v }) => ({ ...v, text_chars: response.output_text.length, speakers: 2 })) }); }
    if (op === "audio") return json(200, { url: `http://localhost:${process.env.MOCK_PORT ?? 5181}/mock-audio/${id}`, mime_type: f.mime_type, expires_in: 900 });
    const ver = f.versions.find((x) => x.id === vid);
    if (op === "versions" && !ver) return json(404, { error: { code: 404, message: "version not found", status: "NOT_FOUND" } });
    if (op === "versions" && names === "/names" && req.method === "PUT") { // the real service also checks: max 8 keys spk_<n>, names 1 to 40 chars
      const bad = typeof j !== "object" || Array.isArray(j) || Object.keys(j).length > 8 || Object.entries(j).some(([k, x]) => !/^spk_\d{1,2}$/.test(k) || typeof x !== "string" || !x.trim() || x.trim().length > 40);
      if (bad) return json(400, { error: { code: 400, message: "bad names", status: "INVALID_ARGUMENT" } });
      ver.names = Object.fromEntries(Object.entries(j).map(([k, x]) => [k, x.trim()]));
      return json(200, { names: ver.names });
    }
    if (op === "versions" && names === "/score" && req.method === "GET") return f.reference ? json(200, py("score", f.reference, ver).ok) : json(404, { error: { code: 404, message: "this file has no reference", status: "NOT_FOUND" } });
    if (op === "versions" && !names && req.method === "GET") { const { names: n = {}, ...rest } = ver; return json(200, { ...rest, names: n }); }
    if (op !== "transcribe" || req.method !== "POST") return json(404, { error: { code: 404, message: "not found", status: "NOT_FOUND" } });
    const now = new Date(), stamp = now.toISOString().replace(/[-:]/g, "").slice(0, 15) + "Z";
    const known = runSpeakers(j);
    const response = gemini({ input: [{ type: "file" }], generation_config: { transcription_config: { mode: j.diarization ? { diarization_mode: "speaker" } : {} } } }, f.versions.length + 1);
    if (known.length) { // the mock "matches" spk_1 with the first known speaker of the run
      for (const w of response.steps[0].content[0].annotations) if (w.speaker === "spk_1") w.speaker = `known:${known[0].id}`;
      response.speaker_match = { clusters: [{ cluster: "SPEAKER_00", speaker: known[0].id, best: known[0].id, similarity: 0.81, label: `known:${known[0].id}` }], moved_turns: 0, failed_samples: [] };
    }
    const v = { id: `${stamp}-${crypto.randomUUID().slice(0, 4)}`, file_id: id, created: now.toISOString().slice(0, 19) + "Z", label: j.label ?? "", image_tag: "mock",
      settings: { language_codes: j.language_codes ?? [], diarization: !!j.diarization, ...(j.diarization && j.num_speakers ? { num_speakers: j.num_speakers } : {}),
        ...(known.length ? { known_speakers: known.map((p) => ({ id: p.id, samples: p.samples.filter((x) => x.audio).map((x) => x.id) })) } : {}),
        ...(j.model ? { model: j.model } : {}), ...(j.vad !== undefined ? { vad: j.vad } : {}) },
      run_seconds: 0.3, setup: j.model === "stt-b" ? { ...MOCK_SETUP, asr: "mock-whisper", aligner: "" } : MOCK_SETUP, response };
    f.versions.push(v);
    return json(201, v);
  }
  res.writeHead(404, cors); res.end();
}).listen(Number(process.env.MOCK_PORT ?? 5181), () => console.log(`mock ready on ${process.env.MOCK_PORT ?? 5181}`));
