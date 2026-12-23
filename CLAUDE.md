# VoiceDesk — Real-Time Service Booking Assistant

This is the root of one independent portfolio repo: `08-realtime-voice-assistant`. Category: Streaming voice agent.

Read `docs/PRODUCT.md`, `docs/ARCHITECTURE.md`, `docs/DATA_AND_EVAL.md`, `docs/BUILD_AND_RELEASE.md` and both `.claude/rules/` files explicitly before coding. If present, also read `docs/BUILD_STATUS.md`; update it during every milestone. Other workspace folders are read-only. Work in THIS project only. Do not assume the current shell working directory is this repo.

**Project goal:** Demonstrate a low-latency voice assistant for booking fictional equipment-service appointments, with turn-taking, interruptions, validated availability checks and explicit confirmations.

**Reserved local ports:** API 8108, UI 3108. Make configurable, use loopback for local development. No unattended real spending, public deployment or GitHub push.

Implement mandatory seed/demo mode and the real adapter(s) as documented, with honest evidence and limitations. Use current stable documented APIs; if you deviate, record a concise ADR/decision and preserve requirements. Do not substitute a generic chatbot for the intended project.
