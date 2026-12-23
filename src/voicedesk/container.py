"""Composition root: builds the store, tools, brains and session service from settings.

Kept separate from the API so the CLI, evaluation runner and tests can assemble the same object graph with
different settings or injected fakes.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from voicedesk.adapters.store import BookingStore
from voicedesk.catalog.generator import HORIZON_DAYS
from voicedesk.catalog.seed import seed
from voicedesk.config import BrainKind, Settings
from voicedesk.orchestration.brain import DialogueBrain
from voicedesk.orchestration.fixture_brain import FixtureBrain
from voicedesk.orchestration.tools import BookingTools
from voicedesk.services.sessions import SessionService


@dataclass
class Container:
    settings: Settings
    store: BookingStore
    tools: BookingTools
    sessions: SessionService
    brains: dict[BrainKind, DialogueBrain]

    @property
    def available_brains(self) -> list[str]:
        return [b.value for b in self.brains]


def build_container(
    settings: Settings,
    *,
    extra_brains: dict[BrainKind, DialogueBrain] | None = None,
    auto_seed: bool = True,
) -> Container:
    """Assemble the app. Seeds the runtime DB from committed fixtures if it does not exist yet."""
    store = BookingStore(settings.db_path)
    if not settings.db_path.exists():
        if not auto_seed:
            raise RuntimeError("database not seeded; run `voicedesk seed`")
        seed(settings)
    store.mark_orphaned_sessions()
    meta = store.meta()
    reference_date = dt.date.fromisoformat(meta["reference_date"])
    tools = BookingTools(store, reference_date, HORIZON_DAYS)

    brains: dict[BrainKind, DialogueBrain] = {
        BrainKind.FIXTURE: FixtureBrain(
            reference_date,
            technician_names={t.technician_id: t.name for t in store.technicians()},
            service_names={s.service_id: s.name for s in store.services()},
        )
    }
    if settings.anthropic_api_key is not None:
        from voicedesk.adapters.claude_brain import ClaudeBrain

        brains[BrainKind.CLAUDE] = ClaudeBrain(settings)
    brains.update(extra_brains or {})
    sessions = SessionService(settings, store, tools, brains)
    return Container(settings=settings, store=store, tools=tools, sessions=sessions, brains=brains)
