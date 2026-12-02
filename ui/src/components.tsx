// Parts that every panel uses.
import { useEffect, useRef, useState } from "react";
import { call, errorText, waitText, type RetryReason } from "./api";
import type { ModelConfig, Platform } from "./config";

export interface Timing {
  status?: number;
  firstMs?: number; // first byte (TTS) or first token (LLM)
  totalMs?: number;
  bytes?: number;
  tokens?: number;
  retries?: number;
}

const s = (ms?: number) => (ms === undefined ? "–" : `${(ms / 1000).toFixed(2)} s`);

export function Timings({ t, firstLabel }: { t: Timing; firstLabel: string }) {
  const genMs = t.totalMs !== undefined && t.firstMs !== undefined ? t.totalMs - t.firstMs : undefined;
  const tps = t.tokens && genMs ? (t.tokens / (genMs / 1000)).toFixed(1) : undefined;
  return (
    <dl className="timings">
      <dt>HTTP</dt>
      <dd>{t.status ?? "–"}</dd>
      <dt>{firstLabel}</dt>
      <dd>{s(t.firstMs)}</dd>
      <dt>Total</dt>
      <dd>{s(t.totalMs)}</dd>
      {t.bytes !== undefined && (
        <>
          <dt>Size</dt>
          <dd>{(t.bytes / 1024).toFixed(0)} KB</dd>
        </>
      )}
      {t.tokens !== undefined && (
        <>
          <dt>Tokens</dt>
          <dd>
            {t.tokens}
            {tps && ` (${tps} tok/s)`}
          </dd>
        </>
      )}
      {!!t.retries && (
        <>
          <dt>Cold-start retries</dt>
          <dd>{t.retries}</dd>
        </>
      )}
    </dl>
  );
}

export function Curl({ text }: { text: string }) {
  if (!text) return null;
  return (
    <details className="curl">
      <summary>Request as curl</summary>
      <pre>{text}</pre>
      <button onClick={() => navigator.clipboard?.writeText(text)}>Copy</button>
    </details>
  );
}

export function Status({ error, retry }: { error?: string; retry?: number }) {
  if (error) return <p className="error">{error}</p>;
  if (retry) return <p className="info">Model is starting (HTTP 429)… retry {retry}/60, every 30 s. Press Stop to cancel.</p>;
  return null;
}

/** Platform buttons above a panel (only for a model with 2 or more platforms). */
export function PlatformPicker({ platforms, value, onChange }: { platforms: Platform[]; value: string; onChange: (id: string) => void }) {
  return (
    <div className="platforms" role="group" aria-label="Platform">
      Platform:
      {platforms.map((p) => (
        <button key={p.id} aria-pressed={p.id === value} className={p.id === value ? "active" : ""} onClick={() => onChange(p.id)}>
          {p.label}
        </button>
      ))}
    </div>
  );
}

/** While a request waits for its first answer byte: the time, the attempt and the reason (cold start, 429, gateway time limit). */
export type Wait = { since: number; attempt?: number; reason?: RetryReason };

export function Waiting({ wait, model }: { wait?: Wait; model: ModelConfig }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!wait) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [wait]);
  if (!wait) return null;
  const text = waitText({
    elapsedMs: Math.max(0, now - wait.since),
    coldStart: model.features.cold_start,
    label: model.features.platform_label as string | undefined,
    attempt: wait.attempt,
    reason: wait.reason,
  });
  return text ? <p className="info" role="status">{text}</p> : null;
}

type WakeState = { state: "waking"; wait: Wait } | { state: "awake"; ms: number; at: Date } | { state: "failed"; error: string };

// How long a cold start takes, per platform (measured). No platform: TTS-A on Cloud Run (CPU).
const START_HINT: Record<string, string> = {
  modal: "A cold start on Modal takes about 2 to 4 minutes.",
  runpod: "A cold start on Runpod takes about 2 to 10 minutes.",
  vertex: "Vertex AI waits for a free L4: a cold start took 20 to 42 minutes in tests.",
};

/** The Wake up button of a tab: GET features.wake starts a container of the chosen platform. It answers at once when
 * one runs; else the platform starts one (call() retries the 429 of the proxy every 30 s). Never called on load: every
 * tab stays mounted, so a call on load would start every model at each UI open. */
export function WakeUp({ model, platform, parked }: { model: ModelConfig; platform?: string; parked?: boolean }) {
  const path = model.features.wake as string;
  const [wake, setWake] = useState<WakeState>();
  const ctrl = useRef<AbortController>(null);
  // The status belongs to 1 platform: a switch stops a running wake-up and clears it.
  useEffect(() => {
    setWake(undefined);
    return () => ctrl.current?.abort();
  }, [model.base_url]);
  if (parked) return <p className="info">{platformLabelOf(model)} is parked (workers_max 0 in deploy.yaml): no worker can start, so there is no Wake up.</p>;

  const wakeUp = async () => {
    ctrl.current?.abort();
    const c = (ctrl.current = new AbortController());
    const since = Date.now();
    setWake({ state: "waking", wait: { since } });
    try {
      const res = await call(model, path, { method: "GET", signal: c.signal }, (attempt, reason) => setWake({ state: "waking", wait: { since, attempt, reason } }), {
        retryTimeouts: true, // a GET is safe to send again
        maxWaitMs: 60 * 60_000, // Vertex AI took 42 min for an L4 in a test
      });
      if (!res.ok) throw new Error(await errorText(res));
      setWake({ state: "awake", ms: Date.now() - since, at: new Date() });
    } catch (e) {
      setWake(c.signal.aborted ? undefined : { state: "failed", error: String(e) });
    }
  };

  return (
    <div className="wake">
      <div className="row">
        <button disabled={wake?.state === "waking"} onClick={wakeUp}>
          Wake up
        </button>
        {wake?.state === "waking" && <button onClick={() => ctrl.current?.abort()}>Stop</button>}
        <span role="status">
          {!wake &&
            (platform && START_HINT[platform]
              ? `Not checked. ${START_HINT[platform]} The GPU then bills until it scales to 0, about 5 minutes after the last request.`
              : "Not checked. A cold start takes a few seconds.")}
          {wake?.state === "awake" &&
            `Awake: it answered after ${(wake.ms / 1000).toFixed(1)} s, at ${wake.at.toLocaleTimeString()}. It scales to 0 about 5 minutes after the last request.`}
          {wake?.state === "failed" && <span className="error">Wake-up failed: {wake.error}</span>}
        </span>
      </div>
      {wake?.state === "waking" && <Waiting wait={wake.wait} model={model} />}
    </div>
  );
}

const platformLabelOf = (model: ModelConfig) => (model.features.platform_label as string | undefined) ?? "This platform";
