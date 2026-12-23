# Product brief — VoiceDesk — Real-Time Service Booking Assistant

## Why
A voice assistant needs more than text chat with speech output: users interrupt, correct details and expect conversational state to remain accurate.

## Who
Fictional customer and service center operator.

## Outcome
Demonstrate a low-latency voice assistant for booking fictional equipment-service appointments, with turn-taking, interruptions, validated availability checks and explicit confirmations.

## Required v1 capabilities
- Browser microphone permission is explicit; push-to-talk or bidirectional streaming mode with mute/end-session controls, transcript and visible connection status.
- Use current stable LiveKit Agents or another justified streaming stack, with provider adapters for STT/LLM/TTS (or supported integrated realtime model). Document actual pipeline.
- Agent uses narrow tools for service options, availability, booking draft and confirmation; stores booking state per session.
- Handle interruptions/corrections and tool failures; confirm date/time/service before recording any simulated appointment.
- Show latency breakdown from end-of-turn to response start where measurable, turn timestamps and redacted tool history; offer transcript-only offline demo.

## Non-goals
No real phone numbers, healthcare, real bookings, payment, outbound calls, recordings without explicit consent, or production telephony. No claim of audio real-time functionality in text-only mode.

## Experience
Design around the intended work surface, not a generic blank chat screen. Start the user on a useful fictional scenario or sample dataset; show data provenance, progress, outcomes and errors. Provide keyboard-accessible controls and sensible loading/empty/error states. Public-facing demo must make the synthetic/fixture mode visible. Use domain-appropriate layout, a clean visual hierarchy and a clear action/result relationship.

## Main demonstration
A user asks to book a service, corrects the date mid-dialogue, gets an alternative, approves final details and observes a simulated reservation, transcript and measured timing.
