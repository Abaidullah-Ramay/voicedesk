import datetime as dt

import pytest

from voicedesk.orchestration.nlu import parse

TODAY = dt.date(2027, 1, 4)  # Monday
TECHS = {"tech-rosa": "Rosa", "tech-ken": "Ken", "tech-priya": "Priya"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("tomorrow", dt.date(2027, 1, 5)),
        ("the day after tomorrow", dt.date(2027, 1, 6)),
        ("on Wednesday", dt.date(2027, 1, 6)),
        ("next Wednesday", dt.date(2027, 1, 13)),
        ("this Friday", dt.date(2027, 1, 8)),
        ("January 12", dt.date(2027, 1, 12)),
        ("jan 12th", dt.date(2027, 1, 12)),
        ("the 14th of January", dt.date(2027, 1, 14)),
        ("on the 14th", dt.date(2027, 1, 14)),
        ("on the 2nd", dt.date(2027, 2, 2)),  # day already past this month -> next month
        ("1/12", dt.date(2027, 1, 12)),
        ("Monday January 11", dt.date(2027, 1, 11)),  # agreeing weekday is not a second date
        ("not Tuesday, Wednesday", dt.date(2027, 1, 6)),  # correction: last date wins
    ],
)
def test_dates(text: str, expected: dt.date) -> None:
    parsed = parse(text, TODAY)
    assert parsed.date == expected
    assert not parsed.ambiguous_date


@pytest.mark.parametrize("text", ["sometime next week", "Tuesday or Thursday", "soon"])
def test_ambiguous_dates(text: str) -> None:
    parsed = parse(text, TODAY)
    assert parsed.date is None
    assert parsed.ambiguous_date


@pytest.mark.parametrize(
    ("text", "kind", "time"),
    [
        ("at 8 am", "exact", "08:00"),
        ("3 pm", "exact", "15:00"),
        ("at 2", "exact", "14:00"),  # business-hours heuristic
        ("at 10", "exact", "10:00"),
        ("10:00", "exact", "10:00"),
        ("the 3 o'clock", "exact", "15:00"),
        ("at noon", "exact", "12:00"),
        ("at two in the afternoon", "exact", "14:00"),
        ("in the morning", "morning", None),
        ("after lunch", "afternoon", None),
        ("any time", "any", None),
    ],
)
def test_times(text: str, kind: str, time: str | None) -> None:
    pref = parse(text, TODAY).time_pref
    assert pref is not None
    assert (pref.kind, pref.time) == (kind, time)


@pytest.mark.parametrize("text", ["January 12", "I am free", "option 2", "the 12th"])
def test_not_a_time(text: str) -> None:
    assert parse(text, TODAY).time_pref is None


def test_services_use_word_boundaries_and_detect_ambiguity() -> None:
    assert parse("my rooftop unit", TODAY).service_id == "svc-hvac"
    assert parse("the genset", TODAY).service_id == "svc-generator"
    assert parse("portuguese", TODAY).service_id is None  # 'rtu' must not match inside a word
    both = parse("forklift and compressor", TODAY)
    assert both.service_id is None and both.ambiguous_service


def test_options_intents_and_technicians() -> None:
    assert parse("the first one", TODAY).option_index == 0
    assert parse("option three", TODAY).option_index == 2
    assert parse("the last one", TODAY).option_index == -1
    assert parse("the earliest", TODAY).option_index == 0
    assert parse("with Priya please", TODAY, TECHS).technician_hint == "tech-priya"
    assert "cancel" in parse("never mind, cancel it", TODAY).intents
    assert "correction" in parse("actually make it Thursday", TODAY).intents
    assert "bye" in parse("ok bye", TODAY).intents
