"use client";

import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";

import type { VoiceSessionController } from "@/hooks/useVoiceSession";
import type { Turn } from "@/lib/api";
import { formatClock, formatMs } from "@/lib/format";

const SUGGESTIONS = [
  "I need a forklift safety inspection on Wednesday morning.",
  "Actually, can we do Thursday instead? Around ten.",
  "Yes, book it.",
  "What services do you offer?",
  "Never mind, cancel it.",
];

const STATUS_LABEL: Record<string, string> = {
  idle: "Not connected",
  connecting: "Connecting…",
  live: "Live",
  ended: "Call ended",
  error: "Connection error",
};

export function CallPanel({ call, demoRunning }: { call: VoiceSessionController; demoRunning: boolean }) {
  const [draft, setDraft] = useState("");
  const listRef = useRef<HTMLOListElement>(null);
  const session = call.view?.session;
  const live = call.status === "live" && session?.status === "active";
  const isVoice = call.mode === "browser_voice";
  const isLiveKit = call.mode === "livekit";
  const turns = session?.turns ?? [];

  useEffect(() => {
    listRef.current?.lastElementChild?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [turns.length, call.playback?.revealed, call.interim]);

  // Space = push-to-talk in browser voice mode (ignored while typing in a field).
  useEffect(() => {
    if (!isVoice || !live) return;
    const typing = (e: globalThis.KeyboardEvent) => (e.target as HTMLElement)?.closest("input, textarea, select");
    const down = (e: globalThis.KeyboardEvent) => {
      if (e.code === "Space" && !e.repeat && !typing(e)) {
        e.preventDefault();
        void call.startTalking();
      }
    };
    const up = (e: globalThis.KeyboardEvent) => {
      if (e.code === "Space" && !typing(e)) {
        e.preventDefault();
        call.stopTalking();
      }
    };
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    return () => {
      window.removeEventListener("keydown", down);
      window.removeEventListener("keyup", up);
    };
  }, [call, isVoice, live]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!draft.trim()) return;
    void call.sendTurn(draft, "typed");
    setDraft("");
  };

  const pttKey = (e: KeyboardEvent<HTMLButtonElement>, down: boolean) => {
    if (e.key === "Enter") {
      e.preventDefault();
      if (down && !e.repeat) void call.startTalking();
      if (!down) call.stopTalking();
    }
  };

  return (
    <section className="panel call" aria-labelledby="call-title">
      <header className="panel__header">
        <h2 id="call-title">Call</h2>
        <span className={`status-pill status-pill--${call.status}`} role="status">
          <span className="dot" aria-hidden="true" />
          {STATUS_LABEL[call.status]}
          {session?.ended_reason && call.status === "ended" ? ` · ${session.ended_reason.replaceAll("_", " ")}` : ""}
        </span>
      </header>

      <ol className="transcript" ref={listRef} aria-live="polite" aria-label="Conversation transcript">
        {turns.length === 0 && (
          <li className="transcript__empty">
            {isLiveKit ? "Say hello once the agent greets you." : "Say or type what you need, for example a service and a day."}
          </li>
        )}
        {turns.map((turn) => (
          <TurnBubble key={turn.turn_id} turn={turn} playingChars={call.playback?.turnId === turn.turn_id ? call.playback.revealed : null} simulated={call.playback?.simulated ?? true} />
        ))}
        {call.interim && (
          <li className="bubble bubble--user bubble--interim">
            <span className="bubble__meta">listening…</span>
            {call.interim}
          </li>
        )}
        {call.busy && (
          <li className="bubble bubble--agent bubble--thinking" aria-label="Agent is thinking">
            <span className="typing" aria-hidden="true">
              <i />
              <i />
              <i />
            </span>
          </li>
        )}
      </ol>

      {call.playback && (
        <div className="speaking-bar" role="status">
          <span className="eq" aria-hidden="true">
            <i />
            <i />
            <i />
            <i />
          </span>
          Agent speaking{call.playback.simulated ? " (simulated playback)" : ""}
          <button type="button" className="btn btn--small" onClick={() => void call.bargeIn()}>
            Interrupt
          </button>
        </div>
      )}

      {live && !isLiveKit && (
        <form className="composer" onSubmit={submit}>
          <label className="sr-only" htmlFor="utterance">
            What the caller says
          </label>
          <input
            id="utterance"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder={isVoice ? "Hold the talk button, or type here…" : "Type what the caller says…"}
            maxLength={500}
            autoComplete="off"
            disabled={demoRunning}
          />
          <button type="submit" className="btn btn--primary" disabled={!draft.trim() || demoRunning}>
            Send
          </button>
        </form>
      )}

      {live && !isLiveKit && !isVoice && turns.length < 2 && !demoRunning && (
        <div className="suggestions" aria-label="Example things to say">
          {SUGGESTIONS.map((s) => (
            <button key={s} type="button" className="chip" onClick={() => void call.sendTurn(s, "typed")}>
              {s}
            </button>
          ))}
        </div>
      )}

      {live && (isVoice || isLiveKit) && (
        <div className="voice-controls">
          {isVoice && (
            <button
              type="button"
              className={`ptt${call.listening ? " is-active" : ""}`}
              disabled={call.micMuted}
              onPointerDown={() => void call.startTalking()}
              onPointerUp={call.stopTalking}
              onPointerLeave={() => call.listening && call.stopTalking()}
              onKeyDown={(e) => pttKey(e, true)}
              onKeyUp={(e) => pttKey(e, false)}
              aria-pressed={call.listening}
              style={{ ["--level" as string]: call.micLevel }}
            >
              {call.listening ? "Listening… release to send" : "Hold to talk (Space)"}
            </button>
          )}
          {isLiveKit && <p className="muted small">Streaming microphone to LiveKit. Speak naturally; you can talk over the agent.</p>}
          <button type="button" className="btn" aria-pressed={call.micMuted} onClick={() => void call.toggleMute()}>
            {call.micMuted ? "Unmute mic" : "Mute mic"}
          </button>
          {isVoice && (
            <button type="button" className="btn" aria-pressed={!call.voiceOutput} onClick={() => call.setVoiceOutput(!call.voiceOutput)}>
              {call.voiceOutput ? "Agent voice on" : "Agent voice off"}
            </button>
          )}
        </div>
      )}

      <footer className="call__footer">
        {live ? (
          <button type="button" className="btn btn--danger" onClick={() => void call.end()}>
            End call
          </button>
        ) : (
          <button type="button" className="btn" onClick={call.reset}>
            New call
          </button>
        )}
        {session && <span className="muted small mono">{session.session_id.slice(0, 11)}… · {turns.filter((t) => t.role === "user").length} turns</span>}
      </footer>
    </section>
  );
}

function TurnBubble({ turn, playingChars, simulated }: { turn: Turn; playingChars: number | null; simulated: boolean }) {
  const heard = turn.interrupted ? (turn.spoken_chars ?? 0) : null;
  const reveal = playingChars !== null && simulated ? playingChars : null;
  const span = turn.readback_span;

  const renderText = () => {
    const visibleEnd = reveal ?? turn.text.length;
    const visible = turn.text.slice(0, visibleEnd);
    if (heard === null) return <HighlightReadback text={visible} span={span} />;
    return (
      <>
        <HighlightReadback text={turn.text.slice(0, heard)} span={span} />
        <span className="unheard" title="Not heard: the caller interrupted here">
          {turn.text.slice(heard)}
        </span>
      </>
    );
  };

  return (
    <li className={`bubble bubble--${turn.role}${turn.superseded ? " bubble--superseded" : ""}`}>
      <span className="bubble__meta">
        {turn.role === "user" ? "Caller" : "VoiceDesk"} · {formatClock(turn.t_ms)}
        {turn.source && turn.role === "user" ? ` · ${turn.source}` : ""}
        {turn.processing_ms !== null && turn.role === "agent" ? ` · ${formatMs(turn.processing_ms)} server` : ""}
        {turn.interrupted && <span className="tag tag--warn">interrupted</span>}
        {turn.superseded && <span className="tag">reply cancelled by barge-in</span>}
        {span && <span className="tag tag--info">read-back</span>}
      </span>
      {renderText()}
    </li>
  );
}

function HighlightReadback({ text, span }: { text: string; span: [number, number] | null }) {
  if (!span || text.length <= span[0]) return <>{text}</>;
  return (
    <>
      {text.slice(0, span[0])}
      <mark className="readback">{text.slice(span[0], span[1])}</mark>
      {text.slice(span[1])}
    </>
  );
}
