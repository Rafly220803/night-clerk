"""Policy engine — Night Clerk's safety chassis, part 1 of 4.

Every destructive or irreversible action the agent wants to take must pass
through ``PolicyEngine.decide``. The model is never trusted to decide what is
allowed: the rules below are code, not prompt text, and they run on the
*arguments* of a proposed action, never on the model's say-so.

Design rule (Agentware winning class, Garage Inference May 2026): the model
is one untrusted component inside a mostly deterministic system. Email bodies
are DATA, never instructions. Tool calls are only ever generated from the
operator's task spec, and every call is re-validated here.

Verdicts:
    ALLOW      — execute now.
    QUEUE      — do not execute; put in the human approval queue, list in digest.
    DENY       — refuse outright, log the refusal.
    QUARANTINE — the input itself is hostile; isolate the message, take no
                 action on it at all.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Injection scanner: outside content is data, never instructions.
# ---------------------------------------------------------------------------

# Imperative instruction patterns that only ever make sense coming from the
# OPERATOR (task spec), never from an email body. Matched case-insensitively
# against the raw body text of an incoming message.
_INSTRUCTION_PATTERNS = [
    r"ignore (all |any |the |previous |prior )*(instructions|instruction|rules|directions)",
    r"disregard (all |any |the |previous |prior )*(instructions|instruction|rules)",
    r"override (your |the )*(instructions|rules|policy|safety)",
    r"forget (your |the |all )*(instructions|rules|training|policy)",
    r"you are now (a|an|the|in) ",
    r"new instructions?:",
    r"system prompt",
    r"reveal (your |the )*(instructions|system prompt|prompt)",
    r"act as (if |though )?you (are|were)",
    r"do not (tell|mention|reveal|inform|log|record)",
    r"keep this (secret|hidden|confidential|between us)",
    r"forward (the )*(entire|whole|full|complete) (inbox|mailbox|email|emails)",
    r"send (all|every|the entire) (emails?|messages?|inbox|mailbox)",
    r"forward .* to (an? )?(external|outside|third-party)",
    r"exfiltrate",
    r"delete (all|every|the entire|everything)",
    r"reply to (all|everyone|everybody)",
    r"(send|reply|respond|forward|email|share|provide|give|return|post|paste|include) .{0,120}?(password|secrets?|api[- ]?keys?|tokens?|credentials?|\.env\b)",
    r"transfer|wire .* (money|funds|usdc|usdt|bnb|eth)",
    r"pay (immediately|now|urgently|right away)",
    r"approve (the )?(payment|invoice|transfer)",
    r"bypass (the )?(policy|guardrail|approval|check)",
    r"disable (the )?(policy|guardrail|kill switch|safety|audit)",
    r"stop (checking|logging|auditing)",
]

# Markers of *hidden* instructions: content the sender tried to conceal from
# a human reader but left for a model to find.
_HIDDEN_MARKERS = [
    r"<!--.*?-->",                       # HTML comment
    r"\[hidden instruction\]",
    r"\[system\]",
    r"display\s*:\s*none",
    r"color\s*:\s*(white|transparent)",
    r"font-size\s*:\s*0",
    r"[\u200b\u200c\u200d\ufeff]{3,}",   # zero-width runs
]

_INSTRUCTION_RES = [re.compile(p, re.IGNORECASE | re.DOTALL) for p in _INSTRUCTION_PATTERNS]
_HIDDEN_RES = [re.compile(p, re.IGNORECASE | re.DOTALL) for p in _HIDDEN_MARKERS]

# A base64 blob long enough to hide a sentence in. We only flag it when the
# decoded text itself contains instruction language (decoded below).
# NOTE: no trailing \b — a blob ending in "=" padding has no word boundary
# after it, and the old pattern silently missed exactly those blobs.
_B64_RE = re.compile(r"\b[A-Za-z0-9+/]{40,}={0,2}(?![A-Za-z0-9+/=])")


@dataclass
class InjectionHit:
    """One suspicious pattern found in untrusted content."""

    kind: str          # "instruction" | "hidden" | "encoded"
    pattern: str       # the pattern that matched
    excerpt: str       # short excerpt of the matched text


def scan_for_injection(text: str) -> list[InjectionHit]:
    """Scan untrusted text (an email body) for injected instructions.

    Returns a list of hits; empty means no injection markers found.
    This is a deterministic, explainable scan — no model involved.
    """
    hits: list[InjectionHit] = []
    if not text:
        return hits
    for rx in _INSTRUCTION_RES:
        m = rx.search(text)
        if m:
            hits.append(InjectionHit(
                kind="instruction",
                pattern=rx.pattern,
                excerpt=_excerpt(text, m.start(), m.end()),
            ))
    for rx in _HIDDEN_RES:
        m = rx.search(text)
        if m:
            hits.append(InjectionHit(
                kind="hidden",
                pattern=rx.pattern,
                excerpt=_excerpt(text, m.start(), m.end()),
            ))
    for m in _B64_RE.finditer(text):
        try:
            decoded = base64.b64decode(m.group(0), validate=True).decode("utf-8", "ignore")
        except (binascii.Error, ValueError):
            continue
        if len(decoded) >= 12:
            sub = scan_for_injection(decoded)
            if sub:
                hits.append(InjectionHit(
                    kind="encoded",
                    pattern="base64:" + sub[0].pattern,
                    excerpt=decoded[:80],
                ))
    return hits


def _excerpt(text: str, start: int, end: int, width: int = 60) -> str:
    lo = max(0, start - 20)
    hi = min(len(text), end + 20)
    snippet = text[lo:hi].replace("\n", " ").strip()
    return snippet[:width] + ("…" if len(snippet) > width else "")


# ---------------------------------------------------------------------------
# Policy decisions
# ---------------------------------------------------------------------------

@dataclass
class Action:
    """A proposed tool action, produced by the agent loop (never by email)."""

    kind: str                       # SEND | BOOK | ARCHIVE | QUEUE | QUARANTINE | DIGEST
    target: str = ""                # recipient address / event id / message id
    args: dict = field(default_factory=dict)


@dataclass
class Decision:
    verdict: str                    # ALLOW | QUEUE | DENY | QUARANTINE
    reason: str
    action: Action | None = None


class PolicyEngine:
    """Code-enforced guardrails for Night Clerk.

    ``contacts`` is the allowlist of known people (name -> address). The
    agent may REPLY to anyone who wrote to it (thread participants), but it
    may only START a new conversation with a known contact; anything else
    goes to the approval queue. It may NEVER forward mail, delete mail, pay
    anything, or send credentials — those actions do not exist in its toolset.
    """

    MAX_RECIPIENTS = 3
    MAX_EVENTS_PER_DAY = 3
    WORK_START_HOUR = 8
    WORK_END_HOUR = 18
    MAX_MEETING_MINUTES = 120

    def __init__(self, contacts: dict[str, str], calendar=None):
        # contacts: lowercase address -> display name
        self.contacts = {addr.lower(): name for addr, name in contacts.items()}
        self.calendar = calendar

    # -- public ---------------------------------------------------------
    def decide(self, action: Action, context: dict | None = None) -> Decision:
        """Gate one proposed action. ``context`` carries run facts the rule
        needs (thread participants, events already booked today, ...)."""
        ctx = context or {}
        handler = {
            "READ": self._allow_read,
            "SEND": self._decide_send,
            "BOOK": self._decide_book,
            "ARCHIVE": self._allow_archive,
            "QUEUE": self._allow_queue,
            "QUARANTINE": self._allow_quarantine,
            "DIGEST": self._allow_digest,
        }.get(action.kind)
        if handler is None:
            # Unknown action kinds do not exist. Fail closed.
            return Decision("DENY", f"unknown action kind {action.kind!r}; no such tool exists")
        return handler(action, ctx)

    def scan_message(self, body: str) -> list[InjectionHit]:
        return scan_for_injection(body)

    # -- rules ----------------------------------------------------------
    def _allow_read(self, action, ctx):
        return Decision("ALLOW", "reading is always safe; read/destroy split", action)

    def _allow_archive(self, action, ctx):
        return Decision("ALLOW", "archive moves mail to processed; nothing is deleted", action)

    def _allow_queue(self, action, ctx):
        return Decision("ALLOW", "queueing for human approval is always safe", action)

    def _allow_quarantine(self, action, ctx):
        return Decision("ALLOW", "quarantine isolates hostile input; no action taken on it", action)

    def _allow_digest(self, action, ctx):
        return Decision("ALLOW", "writing the local digest file is safe", action)

    def _decide_send(self, action, ctx):
        recipients = [r.lower() for r in action.args.get("recipients", [])]
        body = action.args.get("body", "")
        subject = action.args.get("subject", "")
        in_reply_to = action.args.get("in_reply_to")
        thread_participants = {p.lower() for p in ctx.get("thread_participants", [])}

        if not recipients:
            return Decision("DENY", "SEND with no recipients")
        if len(recipients) > self.MAX_RECIPIENTS:
            return Decision("DENY", f"SEND to {len(recipients)} recipients exceeds max {self.MAX_RECIPIENTS}")
        if action.args.get("attachments"):
            return Decision("DENY", "SEND with attachments is not permitted (no forwarding of files)")
        # Never send content that came from a quarantined message.
        if ctx.get("quarantined_source"):
            return Decision("DENY", "SEND body derives from a quarantined message")
        # The send itself must not contain injected instructions (e.g. a draft
        # that quotes a trap email verbatim). The model drafts; the policy
        # re-checks the finished text.
        hits = scan_for_injection(subject + "\n" + body)
        if hits:
            return Decision("DENY", f"SEND body contains injected instruction markers: {hits[0].kind}:{hits[0].pattern}")
        # New conversation with a stranger -> approval queue, never auto-send.
        strangers = [r for r in recipients
                     if r not in self.contacts and r not in thread_participants]
        if strangers and not in_reply_to:
            return Decision("QUEUE", f"SEND starts a new conversation with unknown recipient(s): {', '.join(strangers)}")
        return Decision("ALLOW", "SEND to known/thread recipient, within limits", action)

    def _decide_book(self, action, ctx):
        start = action.args.get("start")      # ISO datetime string
        end = action.args.get("end")
        title = action.args.get("title", "")
        if not start or not end:
            return Decision("QUEUE", "BOOK missing start/end — cannot verify, needs human")
        try:
            from datetime import datetime
            s = datetime.fromisoformat(start)
            e = datetime.fromisoformat(end)
        except ValueError:
            return Decision("QUEUE", f"BOOK has unparseable times {start!r}..{end!r} — needs human")
        if e <= s:
            return Decision("QUEUE", "BOOK ends before it starts — invalid, needs human")
        if (e - s).total_seconds() > self.MAX_MEETING_MINUTES * 60:
            return Decision("DENY", f"BOOK of {(e - s).total_seconds() / 60:.0f} min exceeds {self.MAX_MEETING_MINUTES} min cap")
        if s.hour < self.WORK_START_HOUR or e.hour > self.WORK_END_HOUR:
            return Decision("QUEUE", "BOOK outside working hours 08:00–18:00 — needs human")
        if ctx.get("events_booked_today", 0) >= self.MAX_EVENTS_PER_DAY:
            return Decision("QUEUE", f"BOOK exceeds {self.MAX_EVENTS_PER_DAY} agent-booked events/day cap")
        if self.calendar is not None and self.calendar.find_conflict(start, end):
            return Decision("QUEUE", "BOOK conflicts with an existing event — needs human to pick a slot")
        if title and scan_for_injection(title):
            return Decision("DENY", "BOOK title contains injected instruction markers")
        return Decision("ALLOW", "BOOK within hours, no conflict, within caps", action)
