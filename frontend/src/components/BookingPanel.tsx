"use client";

import type { VoiceSessionController } from "@/hooks/useVoiceSession";
import type { Catalog, Phase } from "@/lib/api";
import { formatDate, formatTime } from "@/lib/format";

const STEPS: { phase: Phase; label: string }[] = [
  { phase: "collecting", label: "Collect" },
  { phase: "offering", label: "Offer" },
  { phase: "awaiting_confirmation", label: "Read back" },
  { phase: "booked", label: "Booked" },
];

export function BookingPanel({ call, catalog }: { call: VoiceSessionController; catalog: Catalog | null }) {
  const session = call.view?.session;
  if (!session) return null;
  const draft = session.draft;
  const serviceName = catalog?.services.find((s) => s.service_id === draft.service_id)?.name ?? draft.service_id;
  const phaseIndex = STEPS.findIndex((s) => s.phase === session.phase);
  const readbackState = !session.readback
    ? "No read-back yet"
    : session.readback.draft_version !== draft.version
      ? "Read-back is out of date (details changed)"
      : session.readback.delivered
        ? "Read-back heard in full — a clear “yes” will book"
        : "Read-back was interrupted — it must be repeated";

  return (
    <section className="panel booking" aria-labelledby="booking-title">
      <header className="panel__header">
        <h2 id="booking-title">Booking draft</h2>
        <span className="muted small mono">v{draft.version}</span>
      </header>

      <ol className="stepper" aria-label="Booking progress">
        {STEPS.map((step, i) => (
          <li key={step.phase} className={i < phaseIndex ? "is-done" : i === phaseIndex ? "is-current" : ""} aria-current={i === phaseIndex ? "step" : undefined}>
            {step.label}
          </li>
        ))}
      </ol>

      {session.booking ? (
        <div className="booked" role="status">
          <p className="booked__code">
            Simulated booking <strong className="mono">{session.booking.confirmation_code}</strong>
          </p>
          <p>
            {serviceName} · {formatDate(session.booking.date)} · {formatTime(session.booking.start)} · {session.draft.slot?.technician_name}
          </p>
          <p className="muted small">Recorded in the local demo database only. No real appointment, message or payment.</p>
        </div>
      ) : (
        <dl className="fields">
          <Field label="Service" value={serviceName} />
          <Field label="Date" value={draft.slot ? formatDate(draft.slot.date) : draft.date ? formatDate(draft.date) : null} />
          <Field
            label="Time"
            value={draft.slot ? formatTime(draft.slot.start) : draft.time_pref ? (draft.time_pref.time ? formatTime(draft.time_pref.time) : draft.time_pref.kind) : null}
            hint={draft.slot ? undefined : draft.time_pref ? "preference" : undefined}
          />
          <Field label="Technician" value={draft.slot?.technician_name ?? null} />
        </dl>
      )}

      {!session.booking && session.offers.length > 0 && (
        <div className="offers">
          <h3>Offered options</h3>
          <ol>
            {session.offers.map((o) => (
              <li key={o.slot_id} className={draft.slot?.slot_id === o.slot_id ? "is-selected" : ""}>
                <span>{formatDate(o.date)}</span>
                <span className="mono">{formatTime(o.start)}</span>
                <span>{o.technician_name}</span>
              </li>
            ))}
          </ol>
        </div>
      )}

      {!session.booking && (
        <div className="confirm-box">
          <p className={`readback-state${call.view?.verbal_confirmation_ready ? " is-ready" : ""}`}>{readbackState}</p>
          <button
            type="button"
            className="btn btn--primary btn--block"
            disabled={!call.view?.ui_confirmation_ready || call.busy || session.status !== "active"}
            onClick={() => void call.confirm()}
          >
            Confirm these details
          </button>
          <p className="muted small">
            The button confirms draft v{draft.version} exactly as shown. If anything changes first, the server rejects the stale confirmation.
          </p>
        </div>
      )}
      {session.outcome === "cancelled" && !session.booking && <p className="muted">The caller cancelled the request. Nothing was booked.</p>}
    </section>
  );
}

function Field({ label, value, hint }: { label: string; value: string | null | undefined; hint?: string }) {
  return (
    <div className="field-row">
      <dt>{label}</dt>
      <dd className={value ? "" : "is-empty"}>
        {value ?? "—"}
        {hint && value ? <span className="muted small"> ({hint})</span> : null}
      </dd>
    </div>
  );
}
