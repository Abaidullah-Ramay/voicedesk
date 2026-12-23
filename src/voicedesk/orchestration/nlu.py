"""Rule-based language understanding for the deterministic fixture brain.

This is intentionally small and auditable, not a model: it extracts a service, a date, a time preference,
an option choice and a few intents from one utterance, relative to the scenario's fixed reference date.
It is brittle on phrasing it has not seen, which the held-out evaluation split is designed to expose.

Documented heuristics:
* Bare hours 1-7 mean PM (business hours are 08:00-17:00); 8-11 mean AM; 12 means noon.
* "this <weekday>" / "<weekday>" = the next such day on or after today; "next <weekday>" = that day in the
  following calendar week.
* "next week" without a weekday, or two different dates in one utterance, is ambiguous -> clarify.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from voicedesk.domain.models import TimePreference

SERVICE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "svc-forklift": ("forklift", "fork lift", "lift truck"),
    "svc-compressor": ("compressor",),
    "svc-hvac": ("hvac", "rooftop", "air conditioning", "air conditioner", "heating", "a/c", "ac unit", "rtu"),
    "svc-generator": ("generator", "genset", "load test", "backup power"),
    "svc-palletjack": ("pallet jack", "pallet truck", "palletjack", "hand jack"),
}

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ],
        start=1,
    )
    for m in names
}
ORDINAL_WORDS = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2, "last": -1}
NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}

_CANCEL = re.compile(r"\b(cancel|never ?mind|forget it|forget about it|stop the booking|don't book)\b")
_BYE = re.compile(r"\b(bye|goodbye|that's all|that is all|hang up)\b")
_ASK_SERVICES = re.compile(r"\b(what (services|can you|do you)|which services|what are my options|list)\b")
_CORRECTION = re.compile(r"\b(actually|instead|change|rather|make it|move it|switch|scratch that|wait)\b")
_GREETING = re.compile(r"^\s*(hi|hello|hey|good (morning|afternoon))\b")

_MONTH_NAMES = "|".join(sorted(MONTHS, key=len, reverse=True))
_MONTH_DAY = re.compile(rf"\b({_MONTH_NAMES})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b")
_DAY_OF_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)\s+of\s+({_MONTH_NAMES})\b")
_THE_NTH = re.compile(r"\bthe\s+(\d{1,2})(?:st|nd|rd|th)\b")
_NUMERIC_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})\b")
_WEEKDAY = re.compile(r"\b(?:(this|next|on)\s+)?(" + "|".join(WEEKDAYS) + r")\b")
_HOUR_WORDS = "|".join(NUMBER_WORDS)
_CLOCK = re.compile(
    rf"\b(?:(at|around|about|by|for|make it|how about)\s+)?(\d{{1,2}}|{_HOUR_WORDS})(?::(\d{{2}}))?\s*"
    r"(a\.?m\.?|p\.?m\.?|o'?clock)?(?=\W|$)"
)


@dataclass
class Parsed:
    """What one utterance says. ``None`` means "not mentioned"."""

    service_id: str | None = None
    ambiguous_service: bool = False
    date: dt.date | None = None
    ambiguous_date: bool = False
    time_pref: TimePreference | None = None
    option_index: int | None = None
    technician_hint: str | None = None
    intents: set[str] = field(default_factory=set)

    @property
    def has_request_info(self) -> bool:
        return any(v is not None for v in (self.service_id, self.date, self.time_pref))


def parse(text: str, today: dt.date, technician_names: dict[str, str] | None = None) -> Parsed:
    """Parse one utterance relative to ``today`` (the scenario reference date)."""
    t = text.lower().replace("’", "'")
    out = Parsed()
    if _CANCEL.search(t):
        out.intents.add("cancel")
    if _BYE.search(t):
        out.intents.add("bye")
    if _ASK_SERVICES.search(t):
        out.intents.add("ask_services")
    if _CORRECTION.search(t):
        out.intents.add("correction")
    if _GREETING.search(t):
        out.intents.add("greeting")

    services = [
        sid for sid, words in SERVICE_KEYWORDS.items() if any(re.search(rf"\b{re.escape(w)}\b", t) for w in words)
    ]
    if len(services) == 1:
        out.service_id = services[0]
    elif len(services) > 1:
        out.ambiguous_service = True

    out.date, out.ambiguous_date, date_spans = _parse_date(t, today)
    out.time_pref = _parse_time(t, date_spans)
    out.option_index = _parse_option(t)
    for tech_id, name in (technician_names or {}).items():
        if re.search(rf"\b{re.escape(name.lower())}\b", t):
            out.technician_hint = tech_id
    return out


def _parse_date(t: str, today: dt.date) -> tuple[dt.date | None, bool, list[tuple[int, int]]]:
    found: list[dt.date] = []
    spans: list[tuple[int, int]] = []

    def add(day: dt.date | None, span: tuple[int, int]) -> None:
        if day is not None:
            found.append(day)
            spans.append(span)

    if re.search(r"\bday after tomorrow\b", t):
        add(today + dt.timedelta(days=2), (0, 0))
    elif re.search(r"\btomorrow\b", t):
        add(today + dt.timedelta(days=1), (0, 0))
    if re.search(r"\btoday\b", t):
        add(today, (0, 0))
    for m in _MONTH_DAY.finditer(t):
        add(_safe_date(today.year, MONTHS[m.group(1)], int(m.group(2)), today), m.span())
    for m in _DAY_OF_MONTH.finditer(t):
        add(_safe_date(today.year, MONTHS[m.group(2)], int(m.group(1)), today), m.span())
    if not found:
        for m in _THE_NTH.finditer(t):
            day_num = int(m.group(1))
            month = today.month if day_num >= today.day else today.month % 12 + 1
            add(_safe_date(today.year, month, day_num, today), m.span())
        for m in _NUMERIC_DATE.finditer(t):
            add(_safe_date(today.year, int(m.group(1)), int(m.group(2)), today), m.span())
    explicit = list(found)
    for m in _WEEKDAY.finditer(t):
        target = WEEKDAYS.index(m.group(2))
        if any(day.weekday() == target for day in explicit):
            continue  # "Monday January 11": the weekday just agrees with an explicit date
        delta = (target - today.weekday()) % 7
        if m.group(1) == "next":
            # "next Wednesday" = Wednesday of the following calendar week.
            start_of_next_week = today + dt.timedelta(days=7 - today.weekday())
            add(start_of_next_week + dt.timedelta(days=target), m.span())
        else:
            add(today + dt.timedelta(days=delta), m.span())

    unique = sorted(set(found))
    if len(unique) > 1:
        # A correction like "not Wednesday, Thursday" names two days; the last one mentioned wins.
        if re.search(r"\b(not|instead|actually|rather|change|make it|move)\b", t):
            last = max(zip(spans, found, strict=True), key=lambda pair: pair[0][0])[1]
            return last, False, spans
        return None, True, spans
    if unique:
        return unique[0], False, spans
    if re.search(r"\b(next week|sometime|some time|soon|later this week|this week)\b", t):
        return None, True, spans
    return None, False, spans


def _safe_date(year: int, month: int, day: int, today: dt.date) -> dt.date | None:
    try:
        candidate = dt.date(year, month, day)
    except ValueError:
        return None
    if candidate < today:  # "Jan 2" said on Jan 4 means next year; outside the horizon, tools will reject it
        try:
            candidate = dt.date(year + 1, month, day)
        except ValueError:
            return None
    return candidate


def _parse_time(t: str, date_spans: list[tuple[int, int]]) -> TimePreference | None:
    if re.search(r"\b(any ?time|whenever|either|doesn't matter|no preference)\b", t):
        return TimePreference(kind="any")
    if re.search(r"\bnoon\b|\bmidday\b", t):
        return TimePreference(kind="exact", time="12:00")
    for m in _CLOCK.finditer(t):
        if any(start <= m.start(2) < end for start, end in date_spans):
            continue  # the "12" in "January 12" is a date, not a time
        lead, hour_raw, minute_raw, suffix = m.group(1), m.group(2), m.group(3), m.group(4)
        if not (lead or minute_raw or suffix):
            continue  # a bare number ("option 2", "the 12th") is not a time
        hour = int(hour_raw) if hour_raw.isdigit() else NUMBER_WORDS[hour_raw]
        if hour > 23 or (minute_raw and int(minute_raw) > 59):
            continue
        if lead == "for" and not (minute_raw or suffix):
            continue  # "for two" is more likely a quantity than a time
        suffix = (suffix or "").replace(".", "")
        if suffix.startswith("p") and hour < 12:
            hour += 12
        elif suffix.startswith("a") and hour == 12:
            hour = 0
        elif not suffix.startswith(("a", "p")) and 1 <= hour <= 7:
            hour += 12  # business-hours heuristic
        return TimePreference(kind="exact", time=f"{hour:02d}:{int(minute_raw or 0):02d}")
    if re.search(r"\bmorning\b|\bearly\b", t):
        return TimePreference(kind="morning")
    if re.search(r"\bafternoon\b|\bafter lunch\b", t):
        return TimePreference(kind="afternoon")
    return None


def _parse_option(t: str) -> int | None:
    m = re.search(r"\b(first|1st|second|2nd|third|3rd|last)\b(?:\s+(one|option|slot))?", t)
    if m and not re.search(r"\b(first|second|third)\s+(of|week)\b", t):
        return ORDINAL_WORDS[m.group(1)]
    m = re.search(r"\boption\s+(\d|one|two|three)\b", t)
    if m:
        raw = m.group(1)
        return (int(raw) if raw.isdigit() else NUMBER_WORDS[raw]) - 1
    if re.search(r"\b(earliest|earlier one|sooner)\b", t):
        return 0
    if re.search(r"\b(later one|latest)\b", t):
        return -1
    return None
