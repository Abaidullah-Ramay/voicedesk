"use client";

import { useState } from "react";

import type { VoiceSessionController } from "@/hooks/useVoiceSession";
import { formatClock, formatMs, percentile } from "@/lib/format";

type Tab = "latency" | "tools" | "events";

export function InsightsPanel({ call }: { call: VoiceSessionController }) {
  const [tab, setTab] = useState<Tab>("latency");
  const session = call.view?.session;
  if (!session) return null;
  const tabs: { id: Tab; label: string; count?: number }[] = [
    { id: "latency", label: "Latency" },
    { id: "tools", label: "Tool calls", count: session.tool_calls.length },
    { id: "events", label: "Events", count: call.events.length },
  ];

  return (
    <section className="panel insights" aria-labelledby="insights-title">
      <header className="panel__header">
        <h2 id="insights-title" className="sr-only">
          Run insights
        </h2>
        <div className="tabs" role="tablist" aria-label="Run insights">
          {tabs.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              id={`tab-${t.id}`}
              aria-selected={tab === t.id}
              aria-controls={`tabpanel-${t.id}`}
              className={tab === t.id ? "is-active" : ""}
              onClick={() => setTab(t.id)}
            >
              {t.label}
              {t.count !== undefined && <span className="count">{t.count}</span>}
            </button>
          ))}
        </div>
      </header>
      <div role="tabpanel" id={`tabpanel-${tab}`} aria-labelledby={`tab-${tab}`} className="insights__body">
        {tab === "latency" && <LatencyView call={call} />}
        {tab === "tools" && <ToolsView call={call} />}
        {tab === "events" && <EventsView call={call} />}
      </div>
    </section>
  );
}

function LatencyView({ call }: { call: VoiceSessionController }) {
  const session = call.view!.session;
  const server = session.latency.filter((l) => l.source === "server").map((l) => l.metrics.server_processing_ms);
  const audio = call.clientLatency;
  const livekit = session.latency.filter((l) => l.source === "livekit_metrics");
  const e2e = audio.map((a) => a.endOfTurnToFirstAudioMs);

  return (
    <div className="latency">
      <div className="stats">
        <Stat label="Server turn p50" value={formatMs(percentile(server, 0.5))} note={`${server.length} turns`} />
        <Stat label="Server turn p95" value={formatMs(percentile(server, 0.95))} note="brain + tools" />
        <Stat
          label="End of turn → first audio p50"
          value={audio.length ? formatMs(percentile(e2e, 0.5)) : "—"}
          note={audio.length ? `${audio.length} spoken replies` : "needs browser voice"}
        />
      </div>
      {session.mode === "transcript" && (
        <p className="note">
          Transcript mode has no audio, so only server processing time is real here. Voice latency (release of the talk button → first
          synthesized audio) is measured in browser voice mode.
        </p>
      )}
      {audio.length > 0 && (
        <table className="table">
          <caption className="sr-only">Measured voice latency per reply</caption>
          <thead>
            <tr>
              <th scope="col">Reply</th>
              <th scope="col">STT finalize</th>
              <th scope="col">Network + server</th>
              <th scope="col">TTS start</th>
              <th scope="col">Total</th>
            </tr>
          </thead>
          <tbody>
            {audio.map((a) => (
              <tr key={a.turnId}>
                <td className="mono">{a.turnId}</td>
                <td>{formatMs(a.releaseToFinalMs)}</td>
                <td>{formatMs(a.finalToReplyMs)}</td>
                <td>{formatMs(a.replyToAudioMs)}</td>
                <td>
                  <strong>{formatMs(a.endOfTurnToFirstAudioMs)}</strong>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {livekit.length > 0 && (
        <table className="table">
          <caption>LiveKit worker metrics</caption>
          <tbody>
            {livekit.slice(-8).map((l, i) => (
              <tr key={i}>
                <td>{formatClock(l.t_ms)}</td>
                <td className="mono small">
                  {Object.entries(l.metrics)
                    .map(([k, v]) => `${k.replace(/_ms$/, "")}=${formatMs(v)}`)
                    .join(" · ")}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {session.usage.llm_calls > 0 && (
        <p className="note">
          Claude usage: {session.usage.llm_calls} calls · {session.usage.input_tokens.toLocaleString()} in /{" "}
          {session.usage.output_tokens.toLocaleString()} out tokens · est. ${session.usage.estimated_cost_usd.toFixed(4)}
        </p>
      )}
    </div>
  );
}

function ToolsView({ call }: { call: VoiceSessionController }) {
  const calls = call.view!.session.tool_calls;
  if (calls.length === 0) return <p className="muted">No tool calls yet. Availability checks and draft changes appear here.</p>;
  return (
    <ol className="tool-list">
      {[...calls].reverse().map((c) => (
        <li key={c.call_id} className={c.ok ? "" : "is-error"}>
          <div className="tool-list__head">
            <span className="mono">{c.name}</span>
            <span className={`tag ${c.ok ? "tag--ok" : "tag--warn"}`}>{c.ok ? "ok" : c.error_code}</span>
            <span className="muted small">
              {formatClock(c.t_ms)} · {formatMs(c.duration_ms)}
            </span>
          </div>
          <p>{c.summary}</p>
          {Object.keys(c.args).length > 0 && <code className="small">{JSON.stringify(c.args)}</code>}
        </li>
      ))}
    </ol>
  );
}

function EventsView({ call }: { call: VoiceSessionController }) {
  if (call.events.length === 0) return <p className="muted">Waiting for events…</p>;
  return (
    <ol className="event-list">
      {[...call.events].reverse().map((e) => (
        <li key={e.seq}>
          <span className="mono muted">{formatClock(e.t_ms)}</span>
          <span className={`event-type event-type--${e.type.split(".")[0]}`}>{e.type}</span>
          <span className="small muted event-detail">{describe(e.type, e.payload)}</span>
        </li>
      ))}
    </ol>
  );
}

function describe(type: string, payload: Record<string, unknown>): string {
  if (type === "booking.rejected") return `reason: ${String(payload.reason)}`;
  if (type === "agent.interrupted") return `heard ${String(payload.spoken_chars)}/${String(payload.total_chars)} chars`;
  if (type === "draft.updated") return String(payload.reason ?? "");
  if (type === "agent.tool_call") return `${String(payload.name)} → ${String(payload.summary)}`;
  if (type === "latency.measured") return String(payload.source ?? "");
  if (type === "session.ended") return `${String(payload.reason)} · outcome ${String(payload.outcome)}`;
  return "";
}

function Stat({ label, value, note }: { label: string; value: string; note: string }) {
  return (
    <div className="stat">
      <span className="stat__label">{label}</span>
      <span className="stat__value">{value}</span>
      <span className="stat__note">{note}</span>
    </div>
  );
}
