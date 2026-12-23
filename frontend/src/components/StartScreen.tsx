"use client";

import { useState, useSyncExternalStore } from "react";

import type { Catalog, PublicConfig, TransportMode } from "@/lib/api";
import { speechSupport } from "@/lib/speech";

interface Props {
  config: PublicConfig | null;
  catalog: Catalog | null;
  connecting: boolean;
  onStart: (mode: TransportMode, brain: string, consent: boolean, demo: boolean) => void;
}

interface ModeCard {
  mode: TransportMode;
  title: string;
  body: string;
  badge: string;
}

const MODES: ModeCard[] = [
  {
    mode: "transcript",
    title: "Transcript demo",
    body: "Type as the caller. Agent replies are played back at speaking pace so you can barge in. No microphone, no keys.",
    badge: "Offline · no audio",
  },
  {
    mode: "browser_voice",
    title: "Talk in the browser",
    body: "Push-to-talk with your microphone. Speech recognition and synthesis run in your browser; the server only receives text.",
    badge: "Real audio · browser speech",
  },
  {
    mode: "livekit",
    title: "LiveKit streaming",
    body: "WebRTC audio to a LiveKit room. A server-side worker runs STT/TTS and hands each turn to the same booking engine.",
    badge: "Real audio · server streaming",
  },
];

const SERVER_SUPPORT = { recognition: true, synthesis: true };
let cachedSupport: { recognition: boolean; synthesis: boolean } | null = null;
const noopSubscribe = () => () => undefined;
const serverSpeechSupport = () => SERVER_SUPPORT;
const clientSpeechSupport = () => (cachedSupport ??= speechSupport());

export function StartScreen({ config, catalog, connecting, onStart }: Props) {
  const [mode, setMode] = useState<TransportMode>("transcript");
  const [brainChoice, setBrain] = useState<string | null>(null);
  const brain = brainChoice ?? config?.default_brain ?? "fixture";
  const [consent, setConsent] = useState(false);
  // Feature detection only exists in the browser; the server snapshot assumes support to avoid a flash.
  const support = useSyncExternalStore(noopSubscribe, clientSpeechSupport, serverSpeechSupport);

  const unavailable = (m: TransportMode): string | null => {
    if (m === "livekit" && !config?.livekit_configured) return "Not configured on this server (needs LiveKit credentials).";
    if (m === "browser_voice" && !support.recognition) return "This browser has no speech recognition. Try Chrome, Edge or Safari.";
    return null;
  };
  const needsConsent = mode !== "transcript";
  const canStart = !connecting && !unavailable(mode) && (!needsConsent || consent);

  return (
    <section className="start" aria-labelledby="start-title">
      <div className="start__intro">
        <h2 id="start-title">Book a fictional equipment-service appointment by voice</h2>
        <p>
          Call the assistant of a fictional service center, ask for a service, change your mind mid-sentence, interrupt it,
          and watch every availability check, draft change and confirmation decision in real time. Nothing is booked until
          the full details have been read back and you say yes.
        </p>
        {catalog && (
          <p className="muted small">
            Scenario &ldquo;today&rdquo; is <strong>{catalog.meta.reference_date}</strong> ({catalog.meta.timezone}); bookable until{" "}
            {catalog.last_bookable_date}. Services: {catalog.services.map((s) => s.name).join(" · ")}.
          </p>
        )}
      </div>

      <fieldset className="start__modes">
        <legend className="sr-only">Choose how to talk to the assistant</legend>
        {MODES.map((card) => {
          const reason = unavailable(card.mode);
          return (
            <label key={card.mode} className={`mode-card${mode === card.mode ? " is-selected" : ""}${reason ? " is-disabled" : ""}`}>
              <input
                type="radio"
                name="mode"
                value={card.mode}
                checked={mode === card.mode}
                disabled={Boolean(reason)}
                onChange={() => setMode(card.mode)}
              />
              <span className="mode-card__badge">{card.badge}</span>
              <span className="mode-card__title">{card.title}</span>
              <span className="mode-card__body">{card.body}</span>
              {reason && <span className="mode-card__reason">{reason}</span>}
            </label>
          );
        })}
      </fieldset>

      <div className="start__options">
        <label className="field">
          <span>Dialogue brain</span>
          <select value={brain} onChange={(e) => setBrain(e.target.value)}>
            <option value="fixture">Fixture policy (deterministic, simulated, no network)</option>
            <option value="claude" disabled={!config?.brains.includes("claude")}>
              Claude {config?.claude ? `(${config.claude.model}, live, billed)` : "(not configured)"}
            </option>
          </select>
        </label>

        {needsConsent && (
          <div className="consent" role="group" aria-labelledby="consent-title">
            <h3 id="consent-title">Microphone consent</h3>
            <ul>
              <li>Your browser will ask for microphone access. Audio is only captured while you hold the talk button.</li>
              {mode === "browser_voice" ? (
                <li>
                  Speech is transcribed by your browser&rsquo;s speech service (in Chrome this is processed by Google). VoiceDesk
                  receives text only and stores no audio.
                </li>
              ) : (
                <li>Audio streams to the configured LiveKit server and STT/TTS providers. VoiceDesk stores text only.</li>
              )}
              <li>Do not say real personal information; this is a demo with fictional data.</li>
            </ul>
            <label className="checkbox">
              <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
              <span>I agree to use my microphone for this demo call.</span>
            </label>
          </div>
        )}
      </div>

      <div className="start__actions">
        <button type="button" className="btn btn--primary" disabled={!canStart} onClick={() => onStart(mode, brain, consent, false)}>
          {connecting ? "Connecting…" : "Start call"}
        </button>
        {mode === "transcript" && (
          <button type="button" className="btn" disabled={connecting} onClick={() => onStart("transcript", brain, false, true)}>
            Play the guided demo
          </button>
        )}
      </div>
    </section>
  );
}
