import { useEffect, useRef, useState } from "react";
import { call, curlFor, errorText } from "../api";
import { PcmPlayer, wavFromPcm } from "../audio";
import { Curl, Status, Timings, Waiting, type Timing, type Wait } from "../components";
import type { ModelConfig } from "../config";

// OpenAI-compatible TTS: POST /v1/audio/speech, GET /v1/audio/voices (features.voices).
// Stream mode always asks for "pcm": the browser can play raw PCM chunks at once (Web Audio) in every browser.
// features.clone (TTS-B, vLLM-Omni Base): no fixed voices; each request clones ref_audio (a data URL) with its ref_text.
// features.stream_format: sent with stream (vLLM-Omni: "audio" is raw PCM, without it the server sends SSE).
// features.wake: a GET route that starts a container (Modal). The user clicks it; it is never called on load.

const LONG_TEXT = Array.from({ length: 40 }, (_, i) => `This is sentence number ${i + 1} of a long text to test streaming.`).join(" ");
const MIME: Record<string, string> = { mp3: "audio/mpeg", wav: "audio/wav", opus: "audio/ogg", flac: "audio/flac", aac: "audio/aac" };

/** Kokoro returns voice objects ({id, name, ...}); other servers return plain strings. */
export function voiceIds(voices: unknown): string[] {
  if (!Array.isArray(voices)) return [];
  return voices.map((v) => (typeof v === "string" ? v : (v?.id ?? v?.name))).filter((v): v is string => typeof v === "string");
}

type Features = { stream?: boolean; stream_format?: string; clone?: boolean; wake?: string; voices?: boolean; default_voice?: string; formats?: string[]; sample_rate?: number };
export type Clone = { audio: string; name: string; text: string };

/** The JSON body of POST /v1/audio/speech. A clone model gets ref_audio and ref_text instead of a voice. */
export function speechBody(
  f: Features,
  o: { model: string; input: string; voice: string; speed: number; format: string; stream: boolean; clone?: Clone },
) {
  const fmt = o.stream ? "pcm" : o.format;
  const who = f.clone ? { ref_audio: o.clone?.audio, ref_text: o.clone?.text } : { voice: o.voice };
  const streamFormat = o.stream && f.stream_format ? { stream_format: f.stream_format } : {};
  return { model: o.model, input: o.input, ...who, speed: o.speed, response_format: fmt, stream: o.stream, ...streamFormat };
}

type WakeState = { state: "waking"; wait: Wait } | { state: "awake"; ms: number; at: Date } | { state: "failed"; error: string };

export default function Tts({ model }: { model: ModelConfig }) {
  const f = model.features as Features;
  const sampleRate = f.sample_rate ?? 24000;
  const [text, setText] = useState("Hello from the test UI.");
  const [voices, setVoices] = useState<string[]>(f.default_voice ? [f.default_voice] : []);
  const [voice, setVoice] = useState(f.default_voice ?? "");
  const [speed, setSpeed] = useState(1);
  const [format, setFormat] = useState(f.formats?.[0] ?? "mp3");
  const [stream, setStream] = useState(false);
  const [busy, setBusy] = useState(false);
  const [t, setT] = useState<Timing>({});
  const [error, setError] = useState<string>();
  const [audio, setAudio] = useState<{ url: string; name: string }>();
  const [curl, setCurl] = useState("");
  const abort = useRef<AbortController>(null);
  const player = useRef<PcmPlayer>(null);
  const [clone, setClone] = useState<Clone>({ audio: "", name: "", text: "" });
  const [wake, setWake] = useState<WakeState>();
  const wakeAbort = useRef<AbortController>(null);
  useEffect(() => setWake(undefined), [model.base_url]); // the status belongs to 1 platform

  const pickRef = (file?: File) => {
    if (!file) return setClone((c) => ({ ...c, audio: "", name: "" }));
    const r = new FileReader();
    r.onload = () => setClone((c) => ({ ...c, audio: String(r.result), name: file.name }));
    r.readAsDataURL(file);
  };

  // GET features.wake: 200 at once when a container runs; else the platform starts one first. call() retries the
  // 429 of the proxy (no answer in 280 s) every 30 s.
  const wakeUp = async () => {
    wakeAbort.current?.abort();
    const ctrl = (wakeAbort.current = new AbortController());
    const since = Date.now();
    setWake({ state: "waking", wait: { since } });
    try {
      const res = await call(model, f.wake!, { method: "GET", signal: ctrl.signal }, (attempt, reason) =>
        setWake({ state: "waking", wait: { since, attempt, reason } }),
      );
      if (!res.ok) throw new Error(await errorText(res));
      setWake({ state: "awake", ms: Date.now() - since, at: new Date() });
    } catch (e) {
      setWake(ctrl.signal.aborted ? undefined : { state: "failed", error: String(e) });
    }
  };

  const loadVoices = async () => {
    try {
      const res = await call(model, "/v1/audio/voices", { method: "GET" });
      if (!res.ok) return setError(`Voices: ${await errorText(res)}`);
      const list = voiceIds((await res.json()).voices);
      if (list.length) setVoices(list);
      setError(undefined);
    } catch (e) {
      setError(`Voices: ${e}`);
    }
  };
  // No voice load on mount: every tab stays mounted, so a load on mount starts TTS-A on every UI open.

  const generate = async () => {
    stop();
    // The player is made here, in the click handler: browsers start audio only after a user gesture.
    if (stream) player.current = new PcmPlayer(sampleRate);
    abort.current = new AbortController();
    const fmt = stream ? "pcm" : format;
    const body = speechBody(f, { model: model.model, input: text, voice, speed, format, stream, clone });
    // The data URL can be megabytes: the curl text names the file instead.
    setCurl(curlFor(model, "/v1/audio/speech", f.clone ? { ...body, ref_audio: `<data URL of ${clone.name}>` } : body));
    setError(undefined);
    setAudio(undefined);
    setBusy(true);
    const t0 = performance.now();
    const timing: Timing = {};
    try {
      const res = await call(model, "/v1/audio/speech", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal: abort.current.signal,
      });
      timing.status = res.status;
      if (!res.ok || !res.body) throw new Error(await errorText(res));
      const reader = res.body.getReader();
      const chunks: Uint8Array[] = [];
      timing.bytes = 0;
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        timing.firstMs ??= performance.now() - t0;
        timing.bytes += value.byteLength;
        chunks.push(value);
        player.current?.push(value);
        setT({ ...timing });
      }
      timing.totalMs = performance.now() - t0;
      const blob = fmt === "pcm" ? wavFromPcm(chunks, sampleRate) : new Blob(chunks as BlobPart[], { type: MIME[fmt] ?? "application/octet-stream" });
      setAudio({ url: URL.createObjectURL(blob), name: `${model.id}-${Date.now()}.${fmt === "pcm" ? "wav" : fmt}` });
    } catch (e) {
      if (!abort.current?.signal.aborted) setError(String(e));
    } finally {
      setT({ ...timing });
      setBusy(false);
    }
  };

  const stop = () => {
    abort.current?.abort();
    wakeAbort.current?.abort();
    player.current?.stop();
    player.current = null;
  };

  return (
    <section className="panel">
      <div className="form">
        {f.wake && (
          <div className="row">
            <button disabled={wake?.state === "waking"} onClick={wakeUp}>
              Wake up
            </button>
            <span role="status">
              {!wake && "Not checked. A cold start takes 2.5 to 3.5 minutes; after it, streams play at once."}
              {wake?.state === "awake" &&
                `Awake: HTTP 200 after ${(wake.ms / 1000).toFixed(1)} s, at ${wake.at.toLocaleTimeString()}. It scales to 0 about 5 minutes after the last request.`}
              {wake?.state === "failed" && <span className="error">Wake-up failed: {wake.error}</span>}
            </span>
          </div>
        )}
        {wake?.state === "waking" && <Waiting wait={wake.wait} model={model} />}
        <label>
          Text
          <textarea rows={6} value={text} onChange={(e) => setText(e.target.value)} />
        </label>
        <button className="link" onClick={() => setText(LONG_TEXT)}>
          Fill a long text (about 3 min of audio, to see streaming)
        </button>
        {f.clone && (
          <div className="row">
            <label>
              Voice to clone (a clip of 5 to 10 s)
              <input type="file" accept="audio/*" onChange={(e) => pickRef(e.target.files?.[0])} />
            </label>
            <label style={{ flex: 1 }}>
              What the clip says
              <input value={clone.text} onChange={(e) => setClone((c) => ({ ...c, text: e.target.value }))} />
            </label>
          </div>
        )}
        <div className="row">
          {!f.clone && (
            <label>
              Voice
              <select value={voice} onChange={(e) => setVoice(e.target.value)}>
                {voices.map((v) => (
                  <option key={v}>{v}</option>
                ))}
              </select>
            </label>
          )}
          {f.voices && <button onClick={loadVoices}>Reload voices</button>}
          <label>
            Speed
            <input type="number" step="0.1" min="0.25" max="4" value={speed} onChange={(e) => setSpeed(Number(e.target.value))} />
          </label>
          <label>
            Format
            <select value={stream ? "pcm" : format} disabled={stream} onChange={(e) => setFormat(e.target.value)}>
              {(f.formats ?? ["mp3"]).map((v) => (
                <option key={v}>{v}</option>
              ))}
            </select>
          </label>
        </div>
        <fieldset className="row">
          <label className="inline">
            <input type="radio" checked={!stream} onChange={() => setStream(false)} /> Wait for the full file
          </label>
          <label className="inline">
            <input type="radio" checked={stream} disabled={!f.stream} onChange={() => setStream(true)} /> Stream and play at once (PCM)
          </label>
        </fieldset>
        <div className="row">
          <button className="primary" disabled={busy || !text || (f.clone && !clone.audio)} onClick={generate}>
            Generate
          </button>
          <button onClick={stop}>Stop</button>
        </div>
      </div>
      <div className="result">
        <Status error={error} />
        {busy && <p className="info">{stream ? "Playing while it streams…" : "Waiting for the audio…"}</p>}
        {audio && (
          <>
            {/* After a stream, the audio has already played. The player is for a replay. */}
            <audio controls autoPlay={!stream} src={audio.url} />
            <a className="button" href={audio.url} download={audio.name}>
              Download {audio.name.split(".").pop()}
            </a>
          </>
        )}
        <Timings t={t} firstLabel="First byte" />
        <Curl text={curl} />
      </div>
    </section>
  );
}
