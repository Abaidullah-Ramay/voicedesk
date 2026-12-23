"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { BookingPanel } from "@/components/BookingPanel";
import { CallPanel } from "@/components/CallPanel";
import { InsightsPanel } from "@/components/InsightsPanel";
import { StartScreen } from "@/components/StartScreen";
import { useVoiceSession, type VoiceSessionController } from "@/hooks/useVoiceSession";
import { api, API_BASE_URL, type Catalog, type PublicConfig, type TransportMode } from "@/lib/api";

/** The main demonstration: ask, interrupt the agent with a date correction, then approve the read-back. */
const DEMO_SCRIPT = [
  "Hi, I need a forklift safety inspection on Wednesday morning.",
  "Actually, can we do Thursday instead? Around ten.",
  "Yes, book it.",
];
// Used only if an earlier demo already booked Thursday 10:00 AM in this database and the agent offers alternatives.
const DEMO_FALLBACK_CHOICE = "The first one works.";

export default function Home() {
  const call = useVoiceSession();
  const [config, setConfig] = useState<PublicConfig | null>(null);
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [apiError, setApiError] = useState<string | null>(null);
  const [demoRunning, setDemoRunning] = useState(false);

  const loadServerInfo = useCallback(() => {
    Promise.all([api.config(), api.catalog()])
      .then(([cfg, cat]) => {
        setConfig(cfg);
        setCatalog(cat);
        setApiError(null);
      })
      .catch((err: unknown) => setApiError(err instanceof Error ? err.message : String(err)));
  }, []);

  useEffect(loadServerInfo, [loadServerInfo]);

  useGuidedDemo(call, demoRunning, () => setDemoRunning(false));

  const start = (mode: TransportMode, brain: string, consent: boolean, demo: boolean) => {
    setDemoRunning(demo);
    void call.start(mode, brain, consent);
  };

  const brain = call.view?.session.brain;
  const inCall = call.view !== null;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="brand__mark" aria-hidden="true">
            VD
          </span>
          <div>
            <h1>VoiceDesk</h1>
            <p>Real-time service booking assistant</p>
          </div>
        </div>
        <div className="topbar__badges">
          <span className="badge badge--synthetic" title="All services, technicians, calendars and bookings are fictional.">
            Synthetic data · fictional business
          </span>
          {brain === "claude" ? (
            <span className="badge badge--live" title="Dialogue decisions come from the Claude API (billed).">
              Live · Claude
            </span>
          ) : (
            <span className="badge badge--fixture" title="Deterministic rule-based policy stands in for a language model.">
              Fixture mode · simulated dialogue
            </span>
          )}
          {catalog && <span className="badge badge--muted mono">{catalog.meta.dataset_version}</span>}
        </div>
      </header>

      {apiError && (
        <div className="alert alert--error" role="alert">
          <p>
            <strong>API unavailable.</strong> {apiError}
          </p>
          <p className="small">
            Start it with <code>uv run voicedesk api</code> (expects {API_BASE_URL}).
          </p>
          <button type="button" className="btn btn--small" onClick={loadServerInfo}>
            Retry
          </button>
        </div>
      )}
      {call.error && (
        <div className="alert alert--warn" role="alert">
          <p>{call.error}</p>
          <button type="button" className="btn btn--small" onClick={call.dismissError}>
            Dismiss
          </button>
        </div>
      )}

      <main className={inCall ? "workspace" : "landing"}>
        {!inCall ? (
          <StartScreen config={config} catalog={catalog} connecting={call.status === "connecting"} onStart={start} />
        ) : (
          <>
            <CallPanel call={call} demoRunning={demoRunning} />
            <div className="side">
              <BookingPanel call={call} catalog={catalog} />
              <InsightsPanel call={call} />
            </div>
          </>
        )}
      </main>

      <footer className="page-footer">
        <p>
          Demo only: no real bookings, phone calls, payments or personal data. Audio is never stored by VoiceDesk. Fixture mode results do not
          measure language-model quality.
        </p>
      </footer>
    </div>
  );
}

/**
 * Drives the scripted demo through the real API, including a genuine barge-in: the date correction is sent
 * while the agent is still "speaking" its list of alternatives.
 */
function useGuidedDemo(call: VoiceSessionController, running: boolean, onDone: () => void) {
  const stage = useRef(0);
  // Turn count when the correction was sent: the fallback may only react to the agent's reply to it,
  // never to the stale view that is still on screen while that turn is in flight.
  const turnsAtCorrection = useRef(0);
  const { view, playback, busy, status, sendTurn } = call;

  useEffect(() => {
    if (!running) {
      stage.current = 0;
      return;
    }
    if (status !== "live" || busy || !view) return;
    const s = view.session;
    if (s.booking || s.status !== "active") {
      onDone();
      return;
    }
    if (stage.current === 0 && s.turns.length === 0) {
      stage.current = 1;
      void sendTurn(DEMO_SCRIPT[0]);
    } else if (stage.current === 1 && playback && playback.revealed >= playback.text.length * 0.55) {
      stage.current = 2;
      turnsAtCorrection.current = s.turns.length;
      void sendTurn(DEMO_SCRIPT[1]); // barge-in: interrupts the agent mid-sentence
    } else if (
      stage.current === 2 &&
      !playback &&
      !s.readback &&
      s.phase === "offering" &&
      s.turns.length >= turnsAtCorrection.current + 2 &&
      s.turns[s.turns.length - 1].role === "agent"
    ) {
      stage.current = 2.5;
      void sendTurn(DEMO_FALLBACK_CHOICE);
    } else if ((stage.current === 2 || stage.current === 2.5) && !playback && s.readback?.delivered) {
      stage.current = 3;
      const timer = setTimeout(() => void sendTurn(DEMO_SCRIPT[2]), 700);
      return () => clearTimeout(timer);
    }
  }, [busy, onDone, playback, running, sendTurn, status, view]);
}
