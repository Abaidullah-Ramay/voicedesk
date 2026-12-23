"""Contract tests for the live Claude adapter against a scripted fake client (no network, no key)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import anthropic
import httpx
import pytest

from tests.conftest import new_state, tool_ctx
from voicedesk.adapters.claude_brain import SAFE_REFUSAL_REPLY, ClaudeBrain
from voicedesk.config import Settings
from voicedesk.container import Container
from voicedesk.domain.errors import BudgetExceeded, ProviderUnavailable


@dataclass
class Block:
    type: str
    text: str = ""
    id: str = ""
    name: str = ""
    input: dict[str, Any] = field(default_factory=dict)

    def model_dump(self, exclude_none: bool = False) -> dict[str, Any]:
        if self.type == "text":
            return {"type": "text", "text": self.text}
        return {"type": "tool_use", "id": self.id, "name": self.name, "input": self.input}


@dataclass
class Usage:
    input_tokens: int = 100
    output_tokens: int = 20


@dataclass
class Response:
    content: list[Block]
    stop_reason: str
    usage: Usage = field(default_factory=Usage)


class FakeMessages:
    def __init__(self, script: list[Response | Exception]) -> None:
        self.script = script
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Response:
        self.calls.append(kwargs)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeClient:
    def __init__(self, script: list[Response | Exception]) -> None:
        self.messages = FakeMessages(script)
        self.beta = type("Beta", (), {"messages": self.messages})()


def tool(name: str, call_id: str, **args: Any) -> Block:
    return Block(type="tool_use", id=call_id, name=name, input=args)


def text(value: str) -> Block:
    return Block(type="text", text=value)


def _brain(settings: Settings, script: list[Response | Exception]) -> tuple[ClaudeBrain, FakeClient]:
    fake = FakeClient(script)
    return ClaudeBrain(settings, client=fake), fake  # type: ignore[arg-type]


def test_tool_loop_runs_real_tools_and_requests_readback(settings: Settings, container: Container) -> None:
    state = new_state(container)
    ctx = tool_ctx(state)
    brain, fake = _brain(
        settings,
        [
            Response(
                [
                    tool(
                        "check_availability",
                        "t1",
                        service_id="svc-compressor",
                        date="2027-01-12",
                        time_preference="08:00",
                    )
                ],
                "tool_use",
            ),
            Response([tool("select_slot", "t2", slot_id="slot-20270112-0800-ken")], "tool_use"),
            Response([tool("request_confirmation", "t3")], "tool_use"),
            Response([text("Great.")], "end_turn"),
        ],
    )
    reply = asyncio.run(brain.respond(ctx, "compressor on Jan 12 at 8", container.tools))
    assert reply.text == "Great." and reply.llm_calls == 4 and reply.input_tokens == 400
    assert ctx.readback_requested and state.draft.slot is not None
    first = fake.messages.calls[0]
    # Untrusted speech is wrapped; server state is separate; refusal fallbacks and bounded effort are sent.
    content = first["messages"][-1]["content"]
    assert content[0]["text"].startswith("<server_state>") and content[1]["text"].startswith("<caller>")
    assert first["fallbacks"] == "default" and first["output_config"] == {"effort": "low"}
    assert first["tool_choice"] == {"type": "auto"} and all(t["strict"] for t in first["tools"])
    # Tool results go back in one user message per assistant message.
    second = fake.messages.calls[1]["messages"]
    assert second[-1]["role"] == "user" and second[-1]["content"][0]["type"] == "tool_result"


def test_model_cannot_book_without_a_spoken_yes(settings: Settings, container: Container) -> None:
    state = new_state(container)
    ctx = tool_ctx(state)
    brain, _ = _brain(
        settings,
        [
            Response(
                [
                    tool(
                        "check_availability",
                        "t1",
                        service_id="svc-compressor",
                        date="2027-01-12",
                        time_preference="08:00",
                    )
                ],
                "tool_use",
            ),
            Response([tool("select_slot", "t2", slot_id="slot-20270112-0800-ken")], "tool_use"),
            Response([tool("confirm_booking", "t3")], "tool_use"),  # premature: no read-back, no yes
            Response([text("Booked!")], "end_turn"),
        ],
    )
    asyncio.run(brain.respond(ctx, "book compressor jan 12 8am", container.tools))
    assert container.store.bookings(state.session_id) == []
    assert [c.error_code for c in ctx.calls if c.name == "confirm_booking"] == ["no_readback"]


def test_tool_round_cap_forces_a_final_text_answer(settings: Settings, container: Container) -> None:
    capped = settings.model_copy(update={"claude_max_tool_rounds": 2})
    looping = [Response([tool("list_services", f"t{i}")], "tool_use") for i in range(2)]
    brain, fake = _brain(capped, [*looping, Response([text("Which service?")], "end_turn")])
    reply = asyncio.run(brain.respond(tool_ctx(new_state(container)), "hi", container.tools))
    assert reply.text == "Which service?" and len(fake.messages.calls) == 3
    assert fake.messages.calls[-1]["tool_choice"] == {"type": "none"}


def test_refusal_and_max_tokens_are_handled(settings: Settings, container: Container) -> None:
    brain, _ = _brain(settings, [Response([], "refusal")])
    assert asyncio.run(brain.respond(tool_ctx(new_state(container)), "x", container.tools)).text == SAFE_REFUSAL_REPLY
    brain, _ = _brain(settings, [Response([text("Sorry, I")], "max_tokens")])
    reply = asyncio.run(brain.respond(tool_ctx(new_state(container)), "x", container.tools))
    assert reply.error_code == "max_tokens" and "say it again" in reply.text


def test_budget_and_provider_errors(settings: Settings, container: Container) -> None:
    state = new_state(container)
    state.usage.input_tokens = settings.claude_session_token_budget
    brain, _ = _brain(settings, [])
    with pytest.raises(BudgetExceeded):
        asyncio.run(brain.respond(tool_ctx(state), "x", container.tools))

    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    for exc in (
        anthropic.APITimeoutError(request=request),
        anthropic.APIConnectionError(request=request),
        anthropic.RateLimitError("slow down", response=httpx.Response(429, request=request), body=None),
    ):
        brain, _ = _brain(settings, [exc])
        with pytest.raises(ProviderUnavailable):
            asyncio.run(brain.respond(tool_ctx(new_state(container)), "x", container.tools))


def test_superseded_turn_text_is_carried_into_the_next_request(settings: Settings, container: Container) -> None:
    state = new_state(container)
    brain, fake = _brain(settings, [RuntimeError("cancelled mid-flight"), Response([text("Sure.")], "end_turn")])
    with pytest.raises(RuntimeError):
        asyncio.run(brain.respond(tool_ctx(state), "forklift on", container.tools))
    asyncio.run(brain.respond(tool_ctx(state), "Thursday", container.tools))
    caller = fake.messages.calls[-1]["messages"][-1]["content"][1]["text"]
    assert caller == "<caller>forklift on / Thursday</caller>"
