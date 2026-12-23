/**
 * Browser speech adapters (Web Speech API).
 *
 * - Recognition (STT): `SpeechRecognition` / `webkitSpeechRecognition`. In Chrome, audio is sent to Google's
 *   speech service; Safari may process on-device. VoiceDesk's server only ever receives the final text.
 * - Synthesis (TTS): `speechSynthesis`, local to the browser/OS.
 *
 * Both are optional browser features; callers must check `speechSupport()` and degrade to typed input.
 */

interface RecognitionAlternative {
  transcript: string;
}
interface RecognitionResult {
  isFinal: boolean;
  0: RecognitionAlternative;
}
interface RecognitionEvent {
  resultIndex: number;
  results: ArrayLike<RecognitionResult>;
}
export interface BrowserRecognition {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  maxAlternatives: number;
  start(): void;
  stop(): void;
  abort(): void;
  onresult: ((event: RecognitionEvent) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onend: (() => void) | null;
}

type RecognitionCtor = new () => BrowserRecognition;

function recognitionCtor(): RecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as { SpeechRecognition?: RecognitionCtor; webkitSpeechRecognition?: RecognitionCtor };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

export function speechSupport(): { recognition: boolean; synthesis: boolean } {
  return {
    recognition: recognitionCtor() !== null,
    synthesis: typeof window !== "undefined" && "speechSynthesis" in window,
  };
}

export interface RecognitionHandlers {
  onInterim: (text: string) => void;
  onFinal: (text: string, finalAt: number) => void;
  onError: (message: string) => void;
  onEnd: () => void;
}

/** Start one push-to-talk recognition. Returns the instance so the caller can stop/abort it. */
export function startRecognition(handlers: RecognitionHandlers): BrowserRecognition | null {
  const Ctor = recognitionCtor();
  if (!Ctor) return null;
  const rec = new Ctor();
  rec.lang = "en-US";
  rec.interimResults = true;
  rec.continuous = true; // keep listening while the button is held; we stop on release
  rec.maxAlternatives = 1;
  let finalText = "";
  rec.onresult = (event) => {
    let interim = "";
    for (let i = event.resultIndex; i < event.results.length; i += 1) {
      const result = event.results[i];
      if (result.isFinal) finalText += `${result[0].transcript} `;
      else interim += result[0].transcript;
    }
    handlers.onInterim((finalText + interim).trim());
  };
  rec.onerror = (event) => {
    const messages: Record<string, string> = {
      "not-allowed": "Microphone permission was denied.",
      "no-speech": "No speech was detected.",
      network: "The browser's speech service could not be reached.",
      "audio-capture": "No microphone was found.",
    };
    if (event.error !== "aborted") handlers.onError(messages[event.error] ?? `Speech recognition error: ${event.error}`);
  };
  rec.onend = () => {
    const text = finalText.trim();
    if (text) handlers.onFinal(text, performance.now());
    handlers.onEnd();
  };
  rec.start();
  return rec;
}

export interface SpeakHandle {
  /** Characters of the utterance spoken so far (from boundary events; approximate). */
  spokenChars: () => number;
  cancel: () => void;
}

export interface SpeakCallbacks {
  onStart: (at: number) => void;
  onEnd: (completed: boolean) => void;
}

/** Speak text with the browser's TTS. `onStart` fires when audio actually begins (used for latency). */
export function speak(text: string, callbacks: SpeakCallbacks): SpeakHandle | null {
  if (typeof window === "undefined" || !("speechSynthesis" in window)) return null;
  const synth = window.speechSynthesis;
  synth.cancel();
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = "en-US";
  utterance.rate = 1.05;
  let spoken = 0;
  let cancelled = false;
  utterance.onstart = () => callbacks.onStart(performance.now());
  utterance.onboundary = (event) => {
    spoken = Math.max(spoken, event.charIndex);
  };
  utterance.onend = () => {
    if (!cancelled) spoken = text.length;
    callbacks.onEnd(!cancelled);
  };
  utterance.onerror = () => callbacks.onEnd(false);
  synth.speak(utterance);
  return {
    spokenChars: () => spoken,
    cancel: () => {
      cancelled = true;
      synth.cancel();
    },
  };
}
