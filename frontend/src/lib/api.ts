/**
 * Typed client for the VoiceDesk API. Types mirror the FastAPI/Pydantic schemas (see /docs on the API).
 * The browser never receives provider secrets: only session state and, for LiveKit, a short-lived room token.
 */

export const API_BASE_URL = (process.env.NEXT_PUBLIC_VOICEDESK_API_URL ?? "http://127.0.0.1:8108").replace(/\/$/, "");

export type TransportMode = "transcript" | "browser_voice" | "livekit";
export type Phase = "collecting" | "offering" | "awaiting_confirmation" | "booked";

export interface SlotOption {
  slot_id: string;
  service_id: string;
  technician_id: string;
  technician_name: string;
  date: string;
  start: string;
}

export interface Draft {
  service_id: string | null;
  date: string | null;
  time_pref: { kind: string; time: string | null } | null;
  slot: SlotOption | null;
  version: number;
}

export interface Booking {
  booking_id: string;
  confirmation_code: string;
  slot_id: string;
  service_id: string;
  technician_id: string;
  date: string;
  start: string;
  draft_version: number;
}

export interface Turn {
  turn_id: string;
  role: "user" | "agent";
  text: string;
  t_ms: number;
  source: string | null;
  interrupted: boolean;
  spoken_chars: number | null;
  readback_span: [number, number] | null;
  processing_ms: number | null;
  superseded: boolean;
}

export interface ToolCall {
  call_id: string;
  turn_id: string;
  name: string;
  args: Record<string, unknown>;
  ok: boolean;
  summary: string;
  error_code: string | null;
  duration_ms: number;
  t_ms: number;
}

export interface LatencyRecord {
  agent_turn_id: string | null;
  source: "server" | "browser_audio" | "livekit_metrics";
  metrics: Record<string, number>;
  t_ms: number;
}

export interface Session {
  session_id: string;
  mode: TransportMode;
  brain: "fixture" | "claude";
  status: "active" | "ended";
  ended_reason: string | null;
  phase: Phase;
  outcome: "none" | "booked" | "cancelled";
  draft: Draft;
  offers: SlotOption[];
  readback: { draft_version: number; agent_turn_id: string; delivered: boolean } | null;
  booking: Booking | null;
  turns: Turn[];
  tool_calls: ToolCall[];
  latency: LatencyRecord[];
  usage: { llm_calls: number; input_tokens: number; output_tokens: number; estimated_cost_usd: number };
  expires_at: string;
}

export interface LiveKitJoin {
  url: string;
  room: string;
  token: string;
  expires_in: number;
}

export interface SessionView {
  session: Session;
  verbal_confirmation_ready: boolean;
  ui_confirmation_ready: boolean;
  livekit: LiveKitJoin | null;
}

export interface TurnResponse {
  user_turn: Turn;
  agent_turn: Turn;
  view: SessionView;
}

export interface Service {
  service_id: string;
  name: string;
  description: string;
}

export interface Catalog {
  fictional: boolean;
  meta: { dataset_version: string; reference_date: string; timezone: string; catalog_sha256: string };
  appointment_windows: string[];
  last_bookable_date: string;
  services: Service[];
  technicians: { technician_id: string; name: string; skills: string[] }[];
}

export interface PublicConfig {
  default_brain: "fixture" | "claude";
  brains: ("fixture" | "claude")[];
  claude: { model: string; effort: string } | null;
  livekit_configured: boolean;
  limits: { max_utterance_chars: number; max_turns_per_session: number; session_ttl_seconds: number };
}

export interface ServerEvent {
  seq: number;
  type: string;
  t_ms: number;
  wall_time: string;
  payload: Record<string, unknown>;
}

/** Error raised for any non-2xx response, carrying the API's stable error code. */
export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    });
  } catch {
    throw new ApiError(0, "network_error", `Cannot reach the VoiceDesk API at ${API_BASE_URL}. Is it running?`);
  }
  if (response.status === 204) return undefined as T;
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const err = body?.error;
    throw new ApiError(response.status, err?.code ?? "http_error", err?.message ?? response.statusText);
  }
  return body as T;
}

export const api = {
  config: () => request<PublicConfig>("/config"),
  catalog: () => request<Catalog>("/catalog"),
  createSession: (mode: TransportMode, brain: string, microphoneConsent: boolean) =>
    request<SessionView>("/voice/sessions", {
      method: "POST",
      body: JSON.stringify({ mode, brain, microphone_consent: microphoneConsent }),
    }),
  getSession: (id: string) => request<SessionView>(`/voice/sessions/${id}`),
  sendTurn: (id: string, text: string, source: "typed" | "speech") =>
    request<TurnResponse>(`/voice/sessions/${id}/turns`, { method: "POST", body: JSON.stringify({ text, source }) }),
  interrupt: (id: string, agentTurnId: string, spokenChars: number) =>
    request<SessionView>(`/voice/sessions/${id}/interrupt`, {
      method: "POST",
      body: JSON.stringify({ agent_turn_id: agentTurnId, spoken_chars: spokenChars }),
    }),
  confirm: (id: string, draftVersion: number) =>
    request<TurnResponse>(`/voice/sessions/${id}/confirm`, {
      method: "POST",
      body: JSON.stringify({ draft_version: draftVersion }),
    }),
  reportLatency: (id: string, agentTurnId: string, metrics: Record<string, number>) =>
    request<void>(`/voice/sessions/${id}/latency`, {
      method: "POST",
      body: JSON.stringify({ agent_turn_id: agentTurnId, source: "browser_audio", metrics }),
    }),
  end: (id: string, reason = "user_ended") =>
    request<SessionView>(`/voice/sessions/${id}/end`, { method: "POST", body: JSON.stringify({ reason }) }),
  eventsUrl: (id: string, after = 0) => `${API_BASE_URL}/voice/sessions/${id}/events?after=${after}`,
};
