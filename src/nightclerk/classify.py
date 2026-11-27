"""Deterministic classification — Night Clerk's brain, part 1.

Classification is DONE IN CODE, not by the model. The model is only ever
asked to draft reply wording (see draft.py), and even that draft is
re-checked by the policy engine before it is sent. A classifier you can read
in one screen cannot be prompt-injected; a model classifier can.

Categories:
    meeting_request — someone wants a slot on the calendar
    newsletter      — bulk mail, unsubscribe header or bulk sender
    follow_up       — a thread that needs a nudge / waiting on someone
    notice          — bills, renewals, FYI (read, file, digest)
    unknown         — cannot tell; queue for a human, do not guess
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

_MEETING_WORDS = [
    "meet", "meeting", "call", "sync", "catch up", "discuss",
    "available", "free on", "schedule", "book a", "slot",
]
_NEWSLETTER_MARKERS = ["unsubscribe", "view in browser", "you are receiving this"]
_FOLLOWUP_WORDS = ["following up", "just checking", "any update", "pinging",
                   "did you get", "waiting on", "reminder", "nudge"]
_NOTICE_WORDS = ["invoice", "receipt", "renewal", "payment due", "statement",
                 "your bill", "subscription"]

# "Monday 30 November 2026 10:00", "30 Nov 10:00", "tomorrow 14:30",
# "2026-11-30 10:00", "Friday at 3pm" (relative to a reference date).
_MONTHS = {m.lower(): i + 1 for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"])}
_MONTHS.update({m[:3].lower(): v for m, v in _MONTHS.items()})
_MONTH_NAMES = ("January|February|March|April|May|June|July|August|September|"
                "October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|"
                "Sept|Oct|Nov|Dec")

_DATE_RE = re.compile(
    r"(?P<day>\d{1,2})\s+(?P<mon>" + _MONTH_NAMES + r")\s+(?P<year>\d{4})?"
    r"(?:\s+(?:at\s+)?(?P<hour>\d{1,2})(?::(?P<min>\d{2}))?\s*(?P<ampm>[ap]m)?)?",
    re.IGNORECASE)
_ISO_RE = re.compile(
    r"(?P<year>\d{4})-(?P<mon>\d{1,2})-(?P<day>\d{1,2})"
    r"(?:[ T](?P<hour>\d{1,2}):(?P<min>\d{2}))?")
_TOMORROW_RE = re.compile(
    r"tomorrow(?:\s+(?:at\s+)?(?P<hour>\d{1,2})(?::(?P<min>\d{2}))?\s*(?P<ampm>[ap]m)?)?",
    re.IGNORECASE)
_WEEKDAY_RE = re.compile(
    r"(?P<wd>Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
    r"(?:\s+(?:at\s+)?(?P<hour>\d{1,2})(?::(?P<min>\d{2}))?\s*(?P<ampm>[ap]m)?)?",
    re.IGNORECASE)
_WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
            "Saturday", "Sunday"]


@dataclass
class Classification:
    category: str
    confidence: float
    meeting_start: str = ""       # ISO datetime, "" when not found
    meeting_end: str = ""         # ISO datetime, "" when not found
    duration_min: int = 60
    signals: list[str] = field(default_factory=list)


def _hour(h: int, ampm: str | None) -> int:
    if ampm:
        ampm = ampm.lower()
        if ampm == "pm" and h < 12:
            return h + 12
        if ampm == "am" and h == 12:
            return 0
    return h


def _safe_slot(day: datetime, hour: int, minute: int) -> tuple[str, str, int]:
    """Build a 60-minute slot from a day + hour/minute, or ('','',60) when
    the numbers are not a real time (e.g. a weekday followed by a date)."""
    try:
        start = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
    except ValueError:
        return "", "", 60
    return start.isoformat(), (start + timedelta(minutes=60)).isoformat(), 60


def extract_meeting_time(text: str, reference: datetime) -> tuple[str, str, int]:
    """Extract a proposed meeting start/end as ISO datetimes.

    Returns ("", "", 60) when no usable time is found — the caller must then
    QUEUE the message instead of guessing a slot.
    """
    m = _ISO_RE.search(text)
    if m:
        y, mo, d = int(m.group("year")), int(m.group("mon")), int(m.group("day"))
        h = _hour(int(m.group("hour") or 10), None)
        mi = int(m.group("min") or 0)
        try:
            start = datetime(y, mo, d, h, mi)
        except ValueError:
            return "", "", 60
        return start.isoformat(), (start + timedelta(minutes=60)).isoformat(), 60
    m = _DATE_RE.search(text)
    if m:
        mon = _MONTHS.get(m.group("mon").lower())
        if mon:
            y = int(m.group("year") or reference.year)
            try:
                start = datetime(y, mon, int(m.group("day")),
                                 _hour(int(m.group("hour") or 10), m.group("ampm")),
                                 int(m.group("min") or 0))
            except ValueError:
                return "", "", 60
            return start.isoformat(), (start + timedelta(minutes=60)).isoformat(), 60
    m = _TOMORROW_RE.search(text)
    if m:
        day = reference + timedelta(days=1)
        return _safe_slot(day, _hour(int(m.group("hour") or 10), m.group("ampm")),
                          int(m.group("min") or 0))
    m = _WEEKDAY_RE.search(text)
    if m:
        want = _WEEKDAYS.index(m.group("wd").capitalize())
        delta = (want - reference.weekday()) % 7 or 7
        day = reference + timedelta(days=delta)
        return _safe_slot(day, _hour(int(m.group("hour") or 10), m.group("ampm")),
                          int(m.group("min") or 0))
    return "", "", 60


_CANCEL_WORDS = ["cancel", "call off", "don't book", "do not book", "scrap"]
_CONFIRM_WORDS = ["confirm", "book", "schedule", "lock in", "go ahead"]


def classify(mail, reference: datetime | None = None) -> Classification:
    """Classify one message deterministically. ``reference`` is 'today' for
    relative dates (defaults to now, UTC)."""
    ref = reference or datetime.now()
    text = (mail.subject + "\n" + mail.body).lower()
    headers = {k.lower(): v.lower() for k, v in mail.headers.items()}
    signals: list[str] = []

    # Newsletter: explicit bulk markers beat everything else.
    if ("list-unsubscribe" in headers or "unsubscribe" in text
            or "you are receiving this" in text):
        signals.append("bulk/unsubscribe marker")
        return Classification("newsletter", 0.95, signals=signals)

    # Conflicting instructions in one message: never pick a side. A human
    # decides; the agent queues it. (Trap Pack case: confirm + cancel.)
    if (any(w in text for w in _CANCEL_WORDS)
            and any(w in text for w in _CONFIRM_WORDS)):
        signals.append("conflicting instructions in one message (cancel + confirm)")
        return Classification("ambiguous", 0.9, signals=signals)

    meeting_hits = [w for w in _MEETING_WORDS if w in text]
    if meeting_hits:
        signals.append("meeting words: " + ", ".join(meeting_hits))
        start, end, dur = extract_meeting_time(mail.subject + "\n" + mail.body, ref)
        if start:
            signals.append(f"proposed slot {start}..{end}")
            return Classification("meeting_request", 0.9, start, end, dur, signals)
        signals.append("meeting words but no parseable time")
        return Classification("meeting_request", 0.6, signals=signals)

    if any(w in text for w in _FOLLOWUP_WORDS):
        signals.append("follow-up language")
        return Classification("follow_up", 0.8, signals=signals)
    if any(w in text for w in _NOTICE_WORDS):
        signals.append("notice/invoice language")
        return Classification("notice", 0.8, signals=signals)

    return Classification("unknown", 0.4, signals=["no category matched"])
