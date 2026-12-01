// Types and pure functions of the STT panel (no React). Tested in ui/src/lib.test.ts.
export interface WordInfo {
  type: string;
  text: string;
  speaker?: string;
  start_offset: string;
  end_offset: string;
}
export interface FileRow { id: string; name: string; mime_type: string; size_bytes: number; created: string; versions: number; latest: string | null; reference?: boolean }
export interface Setup { asr: string; aligner: string; diarization: string; image_tag: string }
export interface Summary { id: string; created: string; label: string; image_tag: string; run_seconds: number; settings: { language_codes: string[]; diarization: boolean; num_speakers?: number; known_speakers?: { id: string; samples: string[] }[]; model?: string; vad?: boolean }; setup?: Setup | null; text_chars: number; speakers: number }
export interface RefTurn { speaker: string; text: string; start?: string | number; end?: string | number }
export interface Reference { language: string; turns: RefTurn[] }
export interface Score { setup: string; wer: number; cpwer: number; der: { der: number; missed: number; false_alarm: number; confusion: number } | null; mapping: Record<string, string>; ref_speakers: number; hyp_speakers: number; speed: number | null }
export interface SetupRow { setup: string; versions: number; files: number; wer: number | null; cpwer: number | null; der: number | null }
export type Names = Record<string, string>; // per version: {"spk_1": "Alice"} (PUT .../versions/<id>/names)
export interface Version extends Omit<Summary, "text_chars" | "speakers"> { names?: Names; response: { output_text?: string; steps?: { content?: { annotations?: WordInfo[] }[] }[] } }

// "＋ New run" form. model and vad: STT-B (docs/specs/2026-11-28-stt-b-design.md); the model choice shows with 2+ models.
export interface SttModel { id: string; label: string }

/** features.models of the ui output (deployments/stt-a-qwen3-asr-diar/outputs.tf): [{id, label}]. */
export function sttModels(features: Record<string, unknown>): SttModel[] {
  const m = features.models;
  return Array.isArray(m) ? m.filter((x): x is SttModel => typeof x?.id === "string" && typeof x?.label === "string") : [];
}

export const LANGS = ["zh", "en", "yue", "ar", "de", "fr", "es", "pt", "id", "it", "ko", "ru", "th", "vi", "ja", "tr", "hi", "ms", "nl", "sv", "da", "fi", "pl", "cs", "fil", "fa", "el", "hu", "mk", "ro"];
// The files service accepts only these types. Browsers give other names (audio/x-m4a) or none.
export const MIME: Record<string, string> = { mp3: "audio/mpeg", wav: "audio/wav", m4a: "audio/m4a", ogg: "audio/ogg", flac: "audio/flac", webm: "audio/webm", aac: "audio/aac", opus: "audio/opus", aiff: "audio/aiff", aif: "audio/aiff" };
export const COLORS = ["#2563eb", "#d97706", "#059669", "#dc2626", "#7c3aed", "#db2777", "#0891b2", "#65a30d"];
export const JSON_HDR = { "Content-Type": "application/json" };

/** Consecutive words of 1 speaker -> 1 line, with the start of its first word and the end of its last word. */
export function groupTurns(annotations: WordInfo[]): { speaker: string; text: string; start: string; end: string }[] {
  const out: { speaker: string; text: string; start: string; end: string }[] = [];
  for (const w of annotations) {
    const speaker = w.speaker ?? "";
    const last = out.at(-1);
    if (last && last.speaker === speaker) (last.text += ` ${w.text}`), (last.end = w.end_offset);
    else out.push({ speaker, text: w.text, start: w.start_offset, end: w.end_offset });
  }
  return out;
}

/** API Gateway sends its 504 without CORS headers, so the browser hides it: fetch fails with no status. */
export const gatewayTimedOut = (status: number | undefined, elapsedMs: number) => status === 504 || (status === undefined && elapsedMs >= 290_000);
export const TIMEOUT_MSG = "The gateway stopped waiting after 300 s. The run can still finish. Press Refresh in a few minutes.";

/** "8.958s" (Gemini offset) -> "00:00:08". */
export function clock(offset: string): string {
  const t = Math.floor(parseFloat(offset));
  return [t / 3600, (t / 60) % 60, t % 60].map((n) => String(Math.floor(n)).padStart(2, "0")).join(":");
}

/** A sample range for the Speaker library: the start as clock() shows it, the end rounded (0 to 4.9 s -> "00:00:00 – 00:00:05"). */
export const rangeLabel = (start: number, end: number) => `${clock(String(start))} – ${clock(String(Math.round(end)))}`;

/** The given name of a speaker label, else the label. Words without a speaker show as "text". */
export const speakerName = (names: Names | undefined, speaker: string) => names?.[speaker] || speaker || "text";

/** Draft names -> the PUT body: trimmed, empty names left out (the label shows again). Only spk_<n> labels: a known
 *  speaker (known:<id>) has its name in the speaker library. */
export const namesBody = (draft: Names): Names => Object.fromEntries(Object.entries(draft).map(([k, v]) => [k, v.trim()]).filter(([k, v]) => v && /^spk_\d{1,2}$/.test(k)));

/** Seconds -> "00:01:02.5", the time format of a reference. */
export function refTime(sec: number): string {
  const t = Math.round(sec * 10) / 10;
  return `${String(Math.floor(t / 3600)).padStart(2, "0")}:${String(Math.floor(t / 60) % 60).padStart(2, "0")}:${(t % 60).toFixed(1).padStart(4, "0")}`;
}

/** Reference editor text -> PUT body. JSON as it is, or 1 turn per line: "[00:00:00.0 - 00:00:04.9] Alice: Hello" (times optional). */
export function parseReference(text: string, language: string): Reference {
  if (text.trim().startsWith("{")) return JSON.parse(text);
  const turns = text.split("\n").flatMap((line, i) => {
    if (!line.trim()) return [];
    const m = /^\s*(?:\[\s*(\S+)\s+-\s+(\S+)\s*\]\s*)?([^:]{1,40}):\s*(.*)$/.exec(line);
    if (!m) throw new Error(`Line ${i + 1}: write "Name: text" or "[00:00:00.0 - 00:00:04.9] Name: text"`);
    return [{ speaker: m[3].trim(), text: m[4].trim(), ...(m[1] ? { start: m[1], end: m[2] } : {}) }];
  });
  return { language, turns };
}

/** Reference -> editor text (the line form of parseReference). */
export const formatReference = (r: Reference) =>
  r.turns.map((t) => `${t.start !== undefined ? `[${t.start} - ${t.end}] ` : ""}${t.speaker}: ${t.text}`).join("\n");

/** A version as a reference draft: its turns with times and the given speaker names. The user corrects the text and the
 * speakers, then saves it as the reference. So a reviewed transcript becomes test data. */
export function draftFromVersion(annotations: WordInfo[], outputText: string, names: Names | undefined): string {
  if (!annotations.length) return outputText ? `Speaker: ${outputText.replace(/\s+/g, " ").trim()}` : "";
  return groupTurns(annotations)
    .map((g) => `[${refTime(parseFloat(g.start))} - ${refTime(parseFloat(g.end))}] ${g.speaker ? speakerName(names, g.speaker) : "Speaker"}: ${g.text}`)
    .join("\n");
}

export const pct = (x: number | null | undefined) => (x == null ? "-" : `${(x * 100).toFixed(1)} %`);
export const setupShort = (s: Setup | null | undefined) => (s ? `${s.asr} + ${s.diarization.split("/").pop()} @ ${s.image_tag}` : "unknown");
/** cpWER mapping -> names for PUT .../names (only spk_<n> labels). */
export const mappingNames = (m: Record<string, string>): Names => Object.fromEntries(Object.entries(m).filter(([k]) => /^spk_\d{1,2}$/.test(k)));

export const speakerCount = (annotations: WordInfo[]) => new Set(annotations.map((w) => w.speaker).filter(Boolean)).size;

export const mimeOf = (f: File) => MIME[f.name.split(".").pop()?.toLowerCase() ?? ""] ?? (f.type || "audio/wav");
export const words = (v: Version) => v.response.steps?.[0]?.content?.[0]?.annotations ?? [];
export const when = (iso: string) => iso.replace("T", " ").replace(/:\d\dZ$/, "");
export const vtime = (id: string) => `${id.slice(0, 4)}-${id.slice(4, 6)}-${id.slice(6, 8)} ${id.slice(9, 11)}:${id.slice(11, 13)}`;

/** A reference time -> seconds. The twin of seconds() in stt_api/evaluation/reference.py: 12.5, "12.5", "12.5s",
 * "01:02.5" or "00:01:02.5". */
export function refSeconds(value: string | number): number {
  if (typeof value === "number") return value;
  const parts = value.trim().replace(/s$/, "").split(":");
  if (parts.length > 3 || parts.some((p) => !/^\d+(\.\d+)?$/.test(p))) throw new Error(`bad time ${JSON.stringify(value)}`);
  return parts.reduce((t, p) => t * 60 + parseFloat(p), 0);
}

interface SmItem { type?: string; start_time?: number; end_time?: number; attaches_to?: string; alternatives?: { content?: string; speaker?: string }[] }

/** A Speechmatics JSON transcript -> a reference: consecutive items of 1 speaker make 1 turn, punctuation joins the
 * word before it, an entity keeps its written form (content). */
export function speechmaticsToReference(doc: unknown): Reference {
  const d = doc as { results?: unknown; metadata?: { transcription_config?: { language?: string } } };
  if (!d || !Array.isArray(d.results)) throw new Error("not a Speechmatics transcript");
  const turns: { speaker: string; text: string; start: number; end: number }[] = [];
  for (const x of d.results as SmItem[]) {
    const a = x.alternatives?.[0] ?? {};
    const speaker = a.speaker || "unknown";
    const text = a.content ?? "";
    const [start, end] = [x.start_time ?? 0, x.end_time ?? 0];
    const last = turns.at(-1);
    if (last && last.speaker === speaker) {
      last.text += x.attaches_to === "previous" ? text : ` ${text}`;
      last.end = Math.max(last.end, end);
    } else turns.push({ speaker, start, end, text });
  }
  return { language: d.metadata?.transcription_config?.language ?? "", turns };
}

/** Text of an imported file -> a reference: Speechmatics JSON, else the editor formats (parseReference). */
export function importReference(text: string, language: string): Reference {
  let doc: unknown;
  try {
    doc = JSON.parse(text);
  } catch {
    return parseReference(text, language);
  }
  if (doc && typeof doc === "object" && "results" in doc) {
    const r = speechmaticsToReference(doc);
    return { ...r, language: r.language || language };
  }
  return parseReference(text, language);
}

export const renameRefSpeaker = (r: Reference, from: string, to: string): Reference => ({ ...r, turns: r.turns.map((t) => (t.speaker === from ? { ...t, speaker: to } : t)) });

export function refSummary(r: Reference): { turns: number; speakers: string[]; timed: boolean } {
  return { turns: r.turns.length, speakers: [...new Set(r.turns.map((t) => t.speaker))], timed: r.turns.length > 0 && r.turns.every((t) => t.start !== undefined && t.end !== undefined) };
}

/** Seconds of speech per reference speaker; null for each speaker when the reference has no times. */
export function speechTime(r: Reference): Record<string, number | null> {
  const timed = refSummary(r).timed;
  const out: Record<string, number | null> = {};
  for (const t of r.turns) out[t.speaker] = timed ? (out[t.speaker] ?? 0)! + refSeconds(t.end!) - refSeconds(t.start!) : null;
  return out;
}

export const scoreTone = (cpwer: number): "ok" | "warn" | "bad" => (cpwer < 0.2 ? "ok" : cpwer <= 0.4 ? "warn" : "bad");

export function bestCpwer(rows: { file_id: string; cpwer: number }[]): Record<string, number> {
  const out: Record<string, number> = {};
  for (const r of rows) if (!(r.file_id in out) || r.cpwer < out[r.file_id]) out[r.file_id] = r.cpwer;
  return out;
}

/** The score of the next older version that has one (versions are newest first). */
export function previousScore(versions: Summary[], scores: Record<string, Score>, id: string): Score | undefined {
  const i = versions.findIndex((v) => v.id === id);
  return i < 0 ? undefined : versions.slice(i + 1).map((v) => scores[v.id]).find(Boolean);
}

/** Index of the last start at or before t (0 when t is before the first start, -1 for no starts). */
export function nearestTurn(starts: number[], t: number): number {
  if (!starts.length) return -1;
  let i = 0;
  while (i + 1 < starts.length && starts[i + 1] <= t) i++;
  return i;
}

export type View = "transcript" | "edit" | "evaluation" | "speakers";
const REF_VIEWS_ALL: View[] = ["evaluation", "speakers"];

/** URL parts -> the selected row, the working version and the view, with the fallbacks of the spec ("URL"). */
export function resolveView(versions: { id: string }[], h: { row?: string; view?: string; v?: string }, hasRef: boolean): { row: string; working?: string; view: View; noVersions: boolean } {
  const has = (id?: string) => !!id && versions.some((v) => v.id === id);
  const row = h.row === "ref" || has(h.row) ? h.row! : (versions[0]?.id ?? "ref");
  const working = row !== "ref" ? row : has(h.v) ? h.v : versions[0]?.id;
  // The reference row: the edit page on request (or without a reference), else Evaluation or Speakers.
  const view: View = row !== "ref" ? "transcript" : h.view === "edit" || !hasRef ? "edit" : REF_VIEWS_ALL.includes(h.view as View) ? (h.view as View) : "evaluation";
  return { row, working, view, noVersions: versions.length === 0 };
}

/** The editor text is not the saved reference (typed or imported): a reload must not replace it. */
export const hasUnsavedEdits = (text: string, saved?: Reference) => text.trim() !== (saved ? formatReference(saved) : "").trim();

/** Turn i and turn i+1 -> 1 turn: the speaker and start of i, the end of i+1 (or of i). The last turn: no change. */
export function mergeTurns(turns: RefTurn[], i: number): RefTurn[] {
  if (i < 0 || i >= turns.length - 1) return turns;
  const [x, y] = [turns[i], turns[i + 1]];
  const end = y.end ?? x.end;
  const merged: RefTurn = { speaker: x.speaker, text: [x.text, y.text].filter((t) => t.trim()).join(" "), ...(x.start !== undefined && end !== undefined ? { start: x.start, end } : {}) };
  return [...turns.slice(0, i), merged, ...turns.slice(i + 2)];
}

/** An empty turn after turn i (i = -1: at the top), with the speaker of turn i and its end as the times. */
export function insertTurn(turns: RefTurn[], i: number): RefTurn[] {
  const x = turns[i];
  const t: RefTurn = { speaker: x?.speaker ?? turns[0]?.speaker ?? "Speaker 1", text: "", ...(x?.end !== undefined ? { start: x.end, end: x.end } : {}) };
  return [...turns.slice(0, i + 1), t, ...turns.slice(i + 1)];
}

// --- speaker library (GET /v1beta/speakers; design: docs/specs/2026-11-28-stt-speaker-library-design.md) ---
export interface LibSample { id: string; file_id: string; file_name: string; version_id: string; start: number; end: number; seconds: number; created: string }
export interface LibSpeaker { id: string; name: string; created: string; samples: LibSample[] }
export const KNOWN = "known:"; // the GPU service labels a known speaker known:<speaker id>
export const SAMPLE_MIN = 1, SAMPLE_GOOD = 3, SAMPLE_MAX = 30, SAMPLE_RATE = 16000;

/** The library as names for the version labels: {"known:<id>": "Alice"}. A deleted speaker shows as "deleted speaker". */
export const libNames = (lib: LibSpeaker[], labels: string[] = []): Names => ({
  ...Object.fromEntries(labels.filter((l) => l.startsWith(KNOWN)).map((l) => [l, "deleted speaker"])),
  ...Object.fromEntries(lib.map((s) => [KNOWN + s.id, s.name])),
});

/** A version with the library names added (its own spk_<n> names win), so every view shows the known names. */
export function withLibNames<T extends { names?: Names; response: Version["response"] }>(v: T, lib: LibSpeaker[]): T {
  const labels = [...new Set(words(v as unknown as Version).map((w) => w.speaker ?? ""))];
  return labels.some((l) => l.startsWith(KNOWN)) ? { ...v, names: { ...libNames(lib, labels), ...v.names } } : v;
}

/** The sample range of a turn: the turn, cut to SAMPLE_MAX seconds. */
export const sampleRange = (start: number, end: number): [number, number] => [start, Math.min(end, start + SAMPLE_MAX)];

/** Float samples (-1..1) -> 16-bit PCM bytes, for wavFromPcm. */
export function floatToPcm16(x: Float32Array): Uint8Array {
  const out = new DataView(new ArrayBuffer(x.length * 2));
  x.forEach((v, i) => out.setInt16(i * 2, Math.round(Math.max(-1, Math.min(1, v)) * 32767), true));
  return new Uint8Array(out.buffer);
}

/** Channels of a decoded buffer -> 1 mono channel (the mean). */
export function mixDown(channels: Float32Array[]): Float32Array {
  if (channels.length === 1) return channels[0];
  const out = new Float32Array(channels[0].length);
  for (const c of channels) c.forEach((v, i) => (out[i] += v / channels.length));
  return out;
}

/** The library speaker with this name (case and outer spaces ignored), if any. */
export const byName = (lib: LibSpeaker[], name: string) => {
  const n = name.trim().toLowerCase();
  return n ? lib.find((s) => s.name.toLowerCase() === n) : undefined;
};
