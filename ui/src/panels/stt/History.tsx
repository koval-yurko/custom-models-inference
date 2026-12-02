import { useEffect, useState } from "react";
import { LANGS, pct, refSummary, scoreTone, setupShort, vtime, type LibSpeaker, type Reference, type Score, type SttModel, type Summary } from "./lib";

/** useLibrary: send the speaker library. speakerIds: a subset of it ([] = all). numSpeakers: 0 = auto. model, vad: STT-B. */
export interface NewRun { lang: string; diarize: boolean; label: string; useLibrary: boolean; speakerIds: string[]; numSpeakers: number; model: string; vad: boolean }
export const NEW_RUN: NewRun = { lang: "", diarize: true, label: "", useLibrary: true, speakerIds: [], numSpeakers: 0, model: "stt-a", vad: false };

/** The body of POST /v1beta/files/<id>/transcribe. model only when features.models lists it; vad only for a model other than STT-A. */
export function runBody(r: NewRun, models: SttModel[] = []) {
  const pick = models.some((m) => m.id === r.model) ? r.model : "";
  return {
    ...(r.lang ? { language_codes: [r.lang] } : {}),
    diarization: r.diarize,
    ...(r.label ? { label: r.label } : {}),
    ...(r.diarize ? { speakers: !r.useLibrary ? false : r.speakerIds.length ? r.speakerIds : true, ...(r.numSpeakers ? { num_speakers: r.numSpeakers } : {}) } : {}),
    ...(pick ? { model: pick } : {}),
    ...(pick && pick !== "stt-a" && r.vad ? { vad: true } : {}),
  };
}

/** The speakers of the library for 1 run: all, or a subset (useful with 20+ speakers: fewer candidates, fewer wrong names). */
function LibraryPick({ lib, run, onRun }: { lib: LibSpeaker[]; run: NewRun; onRun: (r: NewRun) => void }) {
  const [q, setQ] = useState("");
  const usable = lib.filter((s) => s.samples.length > 0);
  const picked = run.speakerIds.filter((id) => usable.some((s) => s.id === id));
  const shown = usable.filter((s) => s.name.toLowerCase().includes(q.trim().toLowerCase()));
  const toggle = (id: string) => onRun({ ...run, speakerIds: picked.includes(id) ? picked.filter((x) => x !== id) : [...picked, id] });
  if (!usable.length) return <p className="muted">The speaker library has no samples yet: ＋ on a turn adds one.</p>;
  return (
    <details className="stt-libpick">
      <summary>
        Known speakers: {picked.length ? `${picked.length} of ${usable.length}` : `all ${usable.length}`}
      </summary>
      {usable.length > 20 && <p className="muted">{usable.length} speakers: pick the people of this file for fewer wrong names.</p>}
      {usable.length > 6 && <input aria-label="Search known speakers" placeholder="Search" value={q} onChange={(e) => setQ(e.target.value)} />}
      <button className="link" onClick={() => onRun({ ...run, speakerIds: [] })}>
        all
      </button>
      {shown.map((s) => (
        <label key={s.id} className="inline">
          <input type="checkbox" checked={picked.includes(s.id)} onChange={() => toggle(s.id)} /> {s.name}
        </label>
      ))}
    </details>
  );
}

interface Props {
  versions: Summary[];
  scores: Record<string, Score>;
  reference?: Reference;
  row: string; // "ref" or a version id
  ticked: string[];
  run: { busy: string; startedAt?: number; error?: string };
  newRun: NewRun;
  lib: LibSpeaker[];
  models: SttModel[];
  onNewRun: (r: NewRun) => void;
  onSelect: (row: string) => void;
  onTick: (id: string) => void;
  onRun: () => void;
  onStop: () => void;
  onDelete: (row: string) => void; // "ref" or a version id
}

const mmss = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

/** Column 2: the pinned reference row, the New run box, the run state and 1 card per version (newest first). */
export default function History({ versions, scores, reference, row, ticked, run, newRun, lib, models, onNewRun, onSelect, onTick, onRun, onStop, onDelete }: Props) {
  const [open, setOpen] = useState(false);
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!run.startedAt) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [run.startedAt]);
  const sum = reference && refSummary(reference);
  return (
    <div className="stt-history">
      <div className="stt-del-wrap">
      <button className={`stt-card stt-ref${reference ? "" : " ghost"}${row === "ref" ? " selected" : ""}`} onClick={() => onSelect("ref")}>
        {sum ? (
          <>
            <b>📌 Reference</b>
            <span className="muted">
              {sum.turns} turns · {sum.speakers.length} speakers · {sum.timed ? "times ✓" : "no times: no DER"}
            </span>
          </>
        ) : (
          <span>
            📌 ＋ Add reference <span className="muted">(optional: gives scores)</span>
          </span>
        )}
      </button>
      {reference && (
        <button className="stt-del" aria-label="Delete the reference" title="Delete the reference" onClick={() => onDelete("ref")}>
          🗑
        </button>
      )}
      </div>
      <div className="stt-newrun">
        <button className="link" aria-expanded={open} onClick={() => setOpen(!open)}>
          <b>＋ New run</b> {open ? "▾" : "▸"}
        </button>
        {open && (
          <div className="stt-newrun-form">
            {models.length > 1 && (
              <label>
                Model
                <select value={newRun.model} onChange={(e) => onNewRun({ ...newRun, model: e.target.value })}>
                  {models.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.label}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label>
              Language
              <select value={newRun.lang} onChange={(e) => onNewRun({ ...newRun, lang: e.target.value })}>
                <option value="">auto (detect)</option>
                {LANGS.map((l) => (
                  <option key={l}>{l}</option>
                ))}
              </select>
            </label>
            <label className="inline">
              <input type="checkbox" checked={newRun.diarize} onChange={(e) => onNewRun({ ...newRun, diarize: e.target.checked })} /> Speakers
            </label>
            {newRun.diarize && (
              <>
                <label>
                  Number of speakers
                  <select value={newRun.numSpeakers} onChange={(e) => onNewRun({ ...newRun, numSpeakers: Number(e.target.value) })}>
                    <option value={0}>auto (up to 8)</option>
                    {[1, 2, 3, 4, 5, 6, 7, 8].map((n) => (
                      <option key={n} value={n}>
                        {n}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="inline">
                  <input type="checkbox" checked={newRun.useLibrary} onChange={(e) => onNewRun({ ...newRun, useLibrary: e.target.checked })} /> Use speaker library
                </label>
                {newRun.useLibrary && <LibraryPick lib={lib} run={newRun} onRun={onNewRun} />}
              </>
            )}
            {models.some((m) => m.id === newRun.model) && newRun.model !== "stt-a" && (
              <label className="inline" title="faster-whisper vad_filter: skip the silence before Whisper">
                <input type="checkbox" checked={newRun.vad} onChange={(e) => onNewRun({ ...newRun, vad: e.target.checked })} /> VAD
              </label>
            )}
            <label>
              Label
              <input value={newRun.label} maxLength={200} placeholder="for example: after tuning" onChange={(e) => onNewRun({ ...newRun, label: e.target.value })} />
            </label>
            <button className="primary" disabled={!!run.busy} onClick={onRun}>
              Transcribe
            </button>
          </div>
        )}
      </div>
      {(run.busy || run.error) && (
        <div className={`stt-running${run.error ? " failed" : ""}`}>
          {run.error ? (
            <span>Last run failed. See the error above.</span>
          ) : (
            <>
              <span>
                {run.busy} {run.startedAt ? mmss((now - run.startedAt) / 1000) : ""}
              </span>
              <button onClick={onStop}>Stop</button>
            </>
          )}
        </div>
      )}
      {versions.map((v) => {
        const s = scores[v.id];
        return (
          <div key={v.id} className={`stt-card stt-version${row === v.id ? " selected" : ""}`} onClick={() => onSelect(v.id)}>
            <div>
              <input type="checkbox" aria-label={`Compare ${vtime(v.id)}`} checked={ticked.includes(v.id)} onClick={(e) => e.stopPropagation()} onChange={() => onTick(v.id)} />{" "}
              <button className="link" onClick={() => onSelect(v.id)}>
                <b>{vtime(v.id)}</b>
              </button>{" "}
              {s && <span className={`chip ${scoreTone(s.cpwer)}`}>cpWER {pct(s.cpwer)}</span>}
              <button className="stt-del" aria-label={`Delete version ${vtime(v.id)}`} title="Delete this version" onClick={(e) => (e.stopPropagation(), onDelete(v.id))}>
                🗑
              </button>
            </div>
            <span className="muted" title={v.setup ? JSON.stringify(v.setup) : "a version made before the setup record"}>
              {v.label || "no label"} · {v.settings?.model ?? "stt-a"}{v.settings?.vad ? " +VAD" : ""} · {setupShort(v.setup)} · {v.speakers} spk{v.settings?.known_speakers?.length ? ` · 🗣 ${v.settings.known_speakers.length} known` : ""} · {v.run_seconds} s
            </span>
          </div>
        );
      })}
    </div>
  );
}
