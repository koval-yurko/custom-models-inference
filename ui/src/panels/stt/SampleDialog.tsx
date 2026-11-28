import { useEffect, useRef, useState } from "react";
import { wavFromPcm } from "../../audio";
import { KNOWN, SAMPLE_GOOD, SAMPLE_MAX, SAMPLE_MIN, SAMPLE_RATE, byName, floatToPcm16, mixDown, sampleRange, type LibSpeaker } from "./lib";

export interface SampleTurn { start: number; end: number; label: string; name: string; text: string }
export interface SampleSave { speakerId?: string; name?: string; start: number; end: number }

interface Props {
  lib: LibSpeaker[];
  turn: SampleTurn;
  playing: boolean;
  onPlay: (start: number, end: number) => void;
  onSave: (s: SampleSave) => Promise<void>;
  onClose: () => void;
}

const NEW = "__new__";

/** The audio of 1 file, decoded once at 16 kHz mono (the GPU service rate). shortcut: the whole file is decoded in the
 *  browser (a 30 min file is about 115 MB of floats); cut on the server if long files make it slow. */
let decoded: { key: string; data: Float32Array } | undefined;
export async function cutWav(key: string, url: string, start: number, end: number): Promise<Blob> {
  if (decoded?.key !== key) {
    const res = await fetch(url); // the signed GET URL: the audio bucket allows GET from any origin (CORS)
    if (!res.ok) throw new Error(`Audio: HTTP ${res.status}`);
    const audio = await new OfflineAudioContext(1, 1, SAMPLE_RATE).decodeAudioData(await res.arrayBuffer());
    decoded = { key, data: mixDown([...Array(audio.numberOfChannels)].map((_, i) => audio.getChannelData(i))) };
  }
  const clip = decoded.data.slice(Math.floor(start * SAMPLE_RATE), Math.ceil(end * SAMPLE_RATE));
  return wavFromPcm([floatToPcm16(clip)], SAMPLE_RATE);
}

/** "Save as speaker sample": pick a known speaker or a new name, trim the range, listen, save. */
export default function SampleDialog({ lib, turn, playing, onPlay, onSave, onClose }: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  const known = turn.label.startsWith(KNOWN) ? turn.label.slice(KNOWN.length) : "";
  const [pick, setPick] = useState(lib.some((s) => s.id === known) ? known : (byName(lib, turn.name)?.id ?? NEW));
  const [name, setName] = useState(known || !turn.name.trim() || /^spk_\d+$/.test(turn.name) ? "" : turn.name);
  const [r0, r1] = sampleRange(turn.start, turn.end);
  const [start, setStart] = useState(r0.toFixed(1));
  const [end, setEnd] = useState(r1.toFixed(1));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  useEffect(() => ref.current?.showModal(), []);
  // A save that failed after it made the new speaker reloads the library: a retry then adds to that speaker.
  useEffect(() => {
    const made = pick === NEW ? byName(lib, name) : undefined;
    if (made) setPick(made.id);
  }, [lib]);
  const s = parseFloat(start), e = parseFloat(end), len = e - s;
  const target = lib.find((x) => x.id === pick);
  const full = !!target && target.samples.length >= 10;
  const bad = !(len >= SAMPLE_MIN && len <= SAMPLE_MAX && s >= 0) || (pick === NEW && !name.trim()) || full;
  const save = async () => {
    setBusy(true);
    setError(undefined);
    try {
      await onSave(pick === NEW ? { name: name.trim(), start: s, end: e } : { speakerId: pick, start: s, end: e });
      onClose();
    } catch (x) {
      setError(x instanceof Error ? x.message : String(x));
      setBusy(false);
    }
  };
  return (
    <dialog ref={ref} className="confirm stt-sample" onClose={onClose} onCancel={(x) => busy && x.preventDefault()}>
      <h3>Save as speaker sample</h3>
      <p className="muted stt-sample-text">“{turn.text.length > 160 ? `${turn.text.slice(0, 160)}…` : turn.text}”</p>
      <label>
        Speaker
        <select value={pick} onChange={(x) => setPick(x.target.value)}>
          <option value={NEW}>＋ New speaker</option>
          {lib.map((x) => (
            <option key={x.id} value={x.id}>
              {x.name} ({x.samples.length} sample{x.samples.length === 1 ? "" : "s"})
            </option>
          ))}
        </select>
      </label>
      {pick === NEW && (
        <label>
          Name
          <input autoFocus value={name} maxLength={40} placeholder="for example: Alice" onChange={(x) => setName(x.target.value)} />
        </label>
      )}
      <div className="row">
        <label>
          Start (s)
          <input type="number" step="0.1" min={0} value={start} onChange={(x) => setStart(x.target.value)} />
        </label>
        <label>
          End (s)
          <input type="number" step="0.1" min={0} value={end} onChange={(x) => setEnd(x.target.value)} />
        </label>
        <button aria-label="Listen to the sample" disabled={!(len > 0)} onClick={() => onPlay(s, e)}>
          {playing ? "■ Stop" : "▶ Listen"}
        </button>
      </div>
      <p className={len < SAMPLE_GOOD || len > SAMPLE_MAX ? "warn" : "muted"}>
        {Number.isFinite(len) ? `${len.toFixed(1)} s. ` : ""}
        {len > SAMPLE_MAX ? `At most ${SAMPLE_MAX} s.` : len < SAMPLE_MIN ? `At least ${SAMPLE_MIN} s.` : len < SAMPLE_GOOD ? `Short: ${SAMPLE_GOOD} s or more gives a better voice print.` : "Only 1 voice, no music or overlap."}
      </p>
      {full && <p className="warn">This speaker has 10 samples. Delete one in the Speaker library first.</p>}
      {error && <p className="error">{error}</p>}
      <div className="row">
        <span style={{ flex: 1 }} />
        <button disabled={busy} onClick={onClose}>
          Cancel
        </button>
        <button className="primary" disabled={busy || bad} onClick={() => void save()}>
          {busy ? "Saving…" : "Save sample"}
        </button>
      </div>
    </dialog>
  );
}
