"use client";

/**
 * Client-side call controller. Owns the session lifecycle and the three transports:
 *
 * - transcript:    typed turns; agent replies are "played" by revealing text at speaking pace (simulated).
 * - browser_voice: push-to-talk Web Speech recognition + speechSynthesis output, with real barge-in.
 * - livekit:       WebRTC audio through a LiveKit room; the server-side worker drives turns, which arrive
 *                  here via the session's SSE stream.
 *
 * Barge-in rule (all modes): if the caller starts a new turn while the agent is still "speaking", we stop
 * playback and report how many characters were heard. The server uses that to invalidate a read-back
 * that was cut off, so a following "yes" cannot confirm details the caller never heard.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import type { Room } from "livekit-client";

import { api, ApiError, type ServerEvent, type SessionView, type TransportMode, type Turn } from "@/lib/api";
import { speak, startRecognition, type BrowserRecognition, type SpeakHandle } from "@/lib/speech";

export type ConnectionStatus = "idle" | "connecting" | "live" | "ended" | "error";

/** Characters per second for simulated playback in transcript mode (roughly conversational speech). */
const SIMULATED_CHARS_PER_SECOND = 18;

export interface Playback {
  turnId: string;
  text: string;
  revealed: number;
  simulated: boolean;
}

export interface ClientLatency {
  turnId: string;
  releaseToFinalMs: number;
  finalToReplyMs: number;
  replyToAudioMs: number;
  endOfTurnToFirstAudioMs: number;
}

interface PendingTiming {
  releaseAt: number;
  finalAt: number;
  replyAt?: number;
  turnId?: string;
}

export function useVoiceSession() {
  const [view, setView] = useState<SessionView | null>(null);
  const [events, setEvents] = useState<ServerEvent[]>([]);
  const [status, setStatus] = useState<ConnectionStatus>("idle");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [playback, setPlayback] = useState<Playback | null>(null);
  const [listening, setListening] = useState(false);
  const [interim, setInterim] = useState("");
  const [micMuted, setMicMuted] = useState(false);
  const [voiceOutput, setVoiceOutput] = useState(true);
  const [micLevel, setMicLevel] = useState(0);
  const [clientLatency, setClientLatency] = useState<ClientLatency[]>([]);

  const sessionId = view?.session.session_id ?? null;
  const mode: TransportMode | null = view?.session.mode ?? null;

  const playbackRef = useRef<Playback | null>(null);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const speechRef = useRef<SpeakHandle | null>(null);
  const recognitionRef = useRef<BrowserRecognition | null>(null);
  const micStreamRef = useRef<MediaStream | null>(null);
  const meterRef = useRef<{ ctx: AudioContext; raf: number } | null>(null);
  const eventSourceRef = useRef<EventSource | null>(null);
  const roomRef = useRef<Room | null>(null);
  const timingRef = useRef<PendingTiming | null>(null);
  const voiceOutputRef = useRef(voiceOutput);
  const sessionRef = useRef<string | null>(null);

  useEffect(() => {
    voiceOutputRef.current = voiceOutput;
  }, [voiceOutput]);

  const fail = useCallback((err: unknown) => {
    setError(err instanceof ApiError || err instanceof Error ? err.message : String(err));
  }, []);

  // ------------------------------------------------------------------ playback
  const stopPlaybackTimer = () => {
    if (timerRef.current) clearInterval(timerRef.current);
    timerRef.current = null;
  };

  const finishPlayback = useCallback(() => {
    stopPlaybackTimer();
    playbackRef.current = null;
    setPlayback(null);
  }, []);

  /** Stop the agent mid-sentence and tell the server how much was heard. */
  const bargeIn = useCallback(async () => {
    const current = playbackRef.current;
    const sid = sessionRef.current;
    if (!current || !sid) return;
    const heard = current.simulated ? current.revealed : (speechRef.current?.spokenChars() ?? 0);
    speechRef.current?.cancel();
    speechRef.current = null;
    finishPlayback();
    try {
      const updated = await api.interrupt(sid, current.turnId, heard);
      setView(updated);
    } catch (err) {
      fail(err);
    }
  }, [fail, finishPlayback]);

  const playAgentTurn = useCallback(
    (turn: Turn, transport: TransportMode) => {
      stopPlaybackTimer();
      const useVoice = transport === "browser_voice" && voiceOutputRef.current;
      const pb: Playback = { turnId: turn.turn_id, text: turn.text, revealed: 0, simulated: !useVoice };
      playbackRef.current = pb;
      setPlayback(pb);
      if (useVoice) {
        speechRef.current = speak(turn.text, {
          onStart: (at) => {
            const t = timingRef.current;
            const sid = sessionRef.current;
            if (t && t.turnId === turn.turn_id && t.replyAt !== undefined && sid) {
              const sample: ClientLatency = {
                turnId: turn.turn_id,
                releaseToFinalMs: t.finalAt - t.releaseAt,
                finalToReplyMs: t.replyAt - t.finalAt,
                replyToAudioMs: at - t.replyAt,
                endOfTurnToFirstAudioMs: at - t.releaseAt,
              };
              timingRef.current = null;
              setClientLatency((prev) => [...prev, sample]);
              api
                .reportLatency(sid, turn.turn_id, {
                  release_to_final_transcript_ms: sample.releaseToFinalMs,
                  final_transcript_to_reply_ms: sample.finalToReplyMs,
                  reply_to_first_audio_ms: sample.replyToAudioMs,
                  end_of_turn_to_first_audio_ms: sample.endOfTurnToFirstAudioMs,
                })
                .catch(() => undefined); // display-only metric; never block the call on it
            }
          },
          onEnd: () => {
            if (playbackRef.current?.turnId === turn.turn_id) finishPlayback();
          },
        });
        if (!speechRef.current) finishPlayback();
        return;
      }
      timerRef.current = setInterval(() => {
        const cur = playbackRef.current;
        if (!cur) return stopPlaybackTimer();
        const next = Math.min(cur.text.length, cur.revealed + Math.ceil(SIMULATED_CHARS_PER_SECOND / 10));
        const updated = { ...cur, revealed: next };
        playbackRef.current = updated;
        setPlayback(updated);
        if (next >= cur.text.length) finishPlayback();
      }, 100);
    },
    [finishPlayback],
  );

  // ---------------------------------------------------------------------- SSE
  const refreshView = useCallback(async () => {
    const sid = sessionRef.current;
    if (!sid) return;
    try {
      setView(await api.getSession(sid));
    } catch (err) {
      fail(err);
    }
  }, [fail]);

  const openEvents = useCallback(
    (sid: string, transport: TransportMode) => {
      eventSourceRef.current?.close();
      const source = new EventSource(api.eventsUrl(sid));
      source.onmessage = (message) => {
        const event = JSON.parse(message.data) as ServerEvent;
        setEvents((prev) => (prev.some((e) => e.seq === event.seq) ? prev : [...prev, event]));
        // In LiveKit mode the worker submits turns, so the UI learns about them only from events.
        if (transport === "livekit" && ["agent.reply", "booking.committed", "agent.interrupted"].includes(event.type)) {
          void refreshView();
        }
        if (event.type === "session.ended") {
          source.close();
          setStatus("ended");
          void refreshView();
        }
      };
      source.onerror = () => {
        // EventSource reconnects on its own; surface a hint only if the session is still meant to be live.
        if (sessionRef.current && source.readyState === EventSource.CLOSED) setError("Lost the live event stream.");
      };
      eventSourceRef.current = source;
    },
    [refreshView],
  );

  // -------------------------------------------------------------- microphone
  const releaseMicrophone = useCallback(() => {
    micStreamRef.current?.getTracks().forEach((track) => track.stop());
    micStreamRef.current = null;
    if (meterRef.current) {
      cancelAnimationFrame(meterRef.current.raf);
      void meterRef.current.ctx.close();
      meterRef.current = null;
    }
    setMicLevel(0);
  }, []);

  const startMeter = useCallback(async () => {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    micStreamRef.current = stream;
    const ctx = new AudioContext();
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 256;
    ctx.createMediaStreamSource(stream).connect(analyser);
    const data = new Uint8Array(analyser.frequencyBinCount);
    const tick = () => {
      analyser.getByteTimeDomainData(data);
      let peak = 0;
      for (const v of data) peak = Math.max(peak, Math.abs(v - 128));
      setMicLevel(Math.min(1, peak / 64));
      if (meterRef.current) meterRef.current.raf = requestAnimationFrame(tick);
    };
    meterRef.current = { ctx, raf: requestAnimationFrame(tick) };
  }, []);

  // ---------------------------------------------------------------- actions
  const sendTurn = useCallback(
    async (text: string, source: "typed" | "speech" = "typed") => {
      const sid = sessionRef.current;
      const transport = view?.session.mode;
      if (!sid || !transport || !text.trim()) return;
      if (playbackRef.current) await bargeIn();
      setBusy(true);
      setError(null);
      try {
        const response = await api.sendTurn(sid, text, source);
        if (timingRef.current && source === "speech") {
          timingRef.current = { ...timingRef.current, replyAt: performance.now(), turnId: response.agent_turn.turn_id };
        }
        setView(response.view);
        playAgentTurn(response.agent_turn, transport);
      } catch (err) {
        // A superseded turn is expected when the caller speaks again before the reply is ready.
        if (!(err instanceof ApiError && err.code === "superseded")) fail(err);
      } finally {
        setBusy(false);
      }
    },
    [bargeIn, fail, playAgentTurn, view?.session.mode],
  );

  const startTalking = useCallback(async () => {
    if (listening || micMuted || !sessionRef.current) return;
    if (playbackRef.current) await bargeIn();
    setInterim("");
    setError(null);
    try {
      await startMeter();
    } catch {
      setError("Microphone access was blocked. Allow it in the browser, or type instead.");
      return;
    }
    const rec = startRecognition({
      onInterim: setInterim,
      onFinal: (finalText, finalAt) => {
        if (timingRef.current) timingRef.current.finalAt = finalAt;
        void sendTurn(finalText, "speech");
      },
      onError: (message) => setError(message),
      onEnd: () => {
        setListening(false);
        setInterim("");
        releaseMicrophone();
      },
    });
    if (!rec) {
      releaseMicrophone();
      setError("Speech recognition is not supported in this browser. Use Chrome, Edge or Safari, or type.");
      return;
    }
    recognitionRef.current = rec;
    setListening(true);
  }, [bargeIn, listening, micMuted, releaseMicrophone, sendTurn, startMeter]);

  const stopTalking = useCallback(() => {
    if (!recognitionRef.current) return;
    // Push-to-talk release is the explicit end of the caller's turn: latency is measured from here.
    const now = performance.now();
    timingRef.current = { releaseAt: now, finalAt: now };
    recognitionRef.current.stop();
    recognitionRef.current = null;
    // The recognizer keeps its own capture until it delivers the final result; the level-meter stream is ours
    // and is released now rather than waiting for an `end` event some engines deliver late or never.
    setListening(false);
    releaseMicrophone();
  }, [releaseMicrophone]);

  const connectLiveKit = useCallback(async (join: NonNullable<SessionView["livekit"]>) => {
    const { Room, RoomEvent, Track } = await import("livekit-client");
    const room = new Room({ adaptiveStream: true, dynacast: true });
    room.on(RoomEvent.TrackSubscribed, (track) => {
      if (track.kind === Track.Kind.Audio) document.body.appendChild(track.attach());
    });
    room.on(RoomEvent.Disconnected, () => setStatus((s) => (s === "live" ? "ended" : s)));
    await room.connect(join.url, join.token);
    await room.localParticipant.setMicrophoneEnabled(true);
    roomRef.current = room;
  }, []);

  const start = useCallback(
    async (transport: TransportMode, brain: string, microphoneConsent: boolean) => {
      setStatus("connecting");
      setError(null);
      setEvents([]);
      setClientLatency([]);
      try {
        const created = await api.createSession(transport, brain, microphoneConsent);
        sessionRef.current = created.session.session_id;
        setView(created);
        openEvents(created.session.session_id, transport);
        if (transport === "livekit" && created.livekit) await connectLiveKit(created.livekit);
        setStatus("live");
      } catch (err) {
        setStatus("error");
        fail(err);
      }
    },
    [connectLiveKit, fail, openEvents],
  );

  const confirm = useCallback(async () => {
    const sid = sessionRef.current;
    if (!sid || !view) return;
    if (playbackRef.current) await bargeIn();
    setBusy(true);
    try {
      const response = await api.confirm(sid, view.session.draft.version);
      setView(response.view);
      playAgentTurn(response.agent_turn, response.view.session.mode);
    } catch (err) {
      fail(err);
      await refreshView();
    } finally {
      setBusy(false);
    }
  }, [bargeIn, fail, playAgentTurn, refreshView, view]);

  /** Release every resource: playback, recognition, microphone, LiveKit room, event stream, server session. */
  const teardown = useCallback(() => {
    speechRef.current?.cancel();
    speechRef.current = null;
    finishPlayback();
    recognitionRef.current?.abort();
    recognitionRef.current = null;
    setListening(false);
    releaseMicrophone();
    void roomRef.current?.disconnect();
    roomRef.current = null;
  }, [finishPlayback, releaseMicrophone]);

  const end = useCallback(async () => {
    const sid = sessionRef.current;
    teardown();
    if (!sid) return;
    try {
      setView(await api.end(sid));
    } catch (err) {
      fail(err);
    } finally {
      eventSourceRef.current?.close();
      setStatus("ended");
    }
  }, [fail, teardown]);

  const reset = useCallback(() => {
    teardown();
    eventSourceRef.current?.close();
    sessionRef.current = null;
    setView(null);
    setEvents([]);
    setStatus("idle");
    setError(null);
  }, [teardown]);

  const toggleMute = useCallback(async () => {
    const next = !micMuted;
    setMicMuted(next);
    if (next) {
      recognitionRef.current?.abort();
      recognitionRef.current = null;
      setListening(false);
      setInterim("");
      releaseMicrophone();
    }
    await roomRef.current?.localParticipant.setMicrophoneEnabled(!next);
  }, [micMuted, releaseMicrophone]);

  useEffect(() => () => teardown(), [teardown]);

  return {
    view,
    events,
    status,
    busy,
    error,
    playback,
    listening,
    interim,
    micMuted,
    micLevel,
    voiceOutput,
    clientLatency,
    sessionId,
    mode,
    start,
    sendTurn,
    bargeIn,
    startTalking,
    stopTalking,
    confirm,
    end,
    reset,
    toggleMute,
    setVoiceOutput,
    dismissError: () => setError(null),
  };
}

export type VoiceSessionController = ReturnType<typeof useVoiceSession>;
