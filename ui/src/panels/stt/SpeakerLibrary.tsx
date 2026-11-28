import { useEffect, useState } from "react";
import { rangeLabel, when, type LibSample, type LibSpeaker } from "./lib";

interface Props {
  lib: LibSpeaker[];
  playing?: string; // the sample id that plays now
  onRename: (s: LibSpeaker, name: string) => Promise<void>;
  onDeleteSpeaker: (s: LibSpeaker) => void;
  onDeleteSample: (s: LibSpeaker, x: LibSample) => void;
  onPlay: (s: LibSpeaker, x: LibSample) => void;
  onOpenFile: (fileId: string) => void;
}

/** The global Speaker library page: every known speaker with its samples. New samples come from a transcript turn
 *  ("Save as speaker sample"). Each run with speakers uses the library unless the New run box turns it off. */
export default function SpeakerLibrary({ lib, playing, onRename, onDeleteSpeaker, onDeleteSample, onPlay, onOpenFile }: Props) {
  const [q, setQ] = useState("");
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState("");
  const [error, setError] = useState<string>();
  useEffect(() => setDraft(Object.fromEntries(lib.map((s) => [s.id, s.name]))), [lib]);
  const shown = lib.filter((s) => s.name.toLowerCase().includes(q.trim().toLowerCase()));
  const rename = (s: LibSpeaker) => {
    setBusy(s.id);
    setError(undefined);
    onRename(s, (draft[s.id] ?? "").trim())
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setBusy(""));
  };
  return (
    <div className="stt-library">
      <h2>Speaker library</h2>
      <p className="muted">
        Voice samples of known speakers. A run with speakers compares each speaker of the file with these samples and uses the name of a match.
        To add a sample, open a transcript and click ＋ on a turn. Use 3 to 30 s of 1 voice; samples from different files work best.
      </p>
      {error && <p className="error">{error}</p>}
      {lib.length > 6 && <input className="stt-search" aria-label="Search speakers" placeholder="Search speakers" value={q} onChange={(e) => setQ(e.target.value)} />}
      {lib.length === 0 && <p className="muted">No speakers yet.</p>}
      {shown.map((s) => {
        const total = s.samples.reduce((n, x) => n + x.seconds, 0);
        const changed = (draft[s.id] ?? "").trim() !== s.name;
        return (
          <div key={s.id} className="stt-card stt-libspeaker">
            <div className="row">
              <input aria-label={`Name of ${s.name}`} value={draft[s.id] ?? ""} maxLength={40} onChange={(e) => setDraft({ ...draft, [s.id]: e.target.value })} />
              <button disabled={!changed || !draft[s.id]?.trim() || busy === s.id} onClick={() => rename(s)}>
                Rename
              </button>
              <span className="muted">
                {s.samples.length} sample{s.samples.length === 1 ? "" : "s"} · {total.toFixed(0)} s{s.samples.length === 0 ? " · not used in runs" : ""}
              </span>
              <span style={{ flex: 1 }} />
              <button className="stt-del" aria-label={`Delete speaker ${s.name}`} title="Delete this speaker and its samples" onClick={() => onDeleteSpeaker(s)}>
                🗑
              </button>
            </div>
            {s.samples.length > 0 && (
              <table className="versions">
                <thead>
                  <tr><th></th><th>From file</th><th>Range</th><th>Length</th><th>Added</th><th></th></tr>
                </thead>
                <tbody>
                  {s.samples.map((x) => (
                    <tr key={x.id}>
                      <td>
                        <button className="play" aria-label={`${playing === x.id ? "Stop" : "Play"} sample of ${s.name} from ${x.file_name}`} onClick={() => onPlay(s, x)}>
                          {playing === x.id ? "■" : "▶"}
                        </button>
                      </td>
                      <td>
                        <button className="link" title="Open the file" onClick={() => onOpenFile(x.file_id)}>
                          {x.file_name || x.file_id}
                        </button>
                      </td>
                      <td>{rangeLabel(x.start, x.end)}</td>
                      <td>{x.seconds.toFixed(1)} s</td>
                      <td>{when(x.created)}</td>
                      <td>
                        <button className="stt-del" aria-label={`Delete sample of ${s.name} from ${x.file_name}`} title="Delete this sample" onClick={() => onDeleteSample(s, x)}>
                          🗑
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        );
      })}
    </div>
  );
}
