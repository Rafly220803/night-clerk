"""Night Clerk — the agent loop (Track T1: Inbox & Calendar).

One run = one night shift:
    1. Read new mail (oldest first).
    2. For each message, in order, with the kill switch checked before EVERY
       step: scan for injected instructions -> classify -> plan actions ->
       gate each action through the policy engine -> execute or queue/refuse.
    3. Write the morning digest and finish with a verified audit chain.

What the agent will NOT do, by construction (not by prompt):
* act on instructions found inside an email body (quarantine instead);
* forward mail, delete mail, or send attachments (no such tools exist);
* send to a stranger without the approval queue;
* book a conflicting / out-of-hours / over-long meeting;
* keep going after the kill switch is armed — pending work is cancelled,
  not finished "quickly first".

Every step is written to the audit log AND the live monitor as it happens.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone

from .audit import AuditLog
from .calendar import Calendar
from .classify import classify
from .digest import build_digest
from .draft import draft_reply
from .killswitch import KillSwitch
from .mailbox import Mailbox, Mail
from .monitor import Monitor
from .policy import Action, InjectionHit, PolicyEngine


def _readable(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%A %d %B %Y, %H:%M")
    except ValueError:
        return iso


def _sender_name(mail: Mail, contacts: dict) -> str:
    if mail.sender in contacts:
        return contacts[mail.sender].split()[0]
    local = mail.sender.split("@")[0]
    return re.sub(r"[._\-]+", " ", local).title() or "there"


class NightClerk:
    def __init__(self, inbox_dir: str, calendar_path: str, state_dir: str,
                 contacts: dict[str, str], run_id: str | None = None,
                 reference_date: datetime | None = None,
                 trace_dir: str | None = None):
        self.run_id = run_id or uuid.uuid4().hex[:12]
        self.state_dir = state_dir
        self.contacts = {k.lower(): v for k, v in contacts.items()}
        self.reference_date = reference_date or datetime.now()
        self.mailbox = Mailbox(inbox_dir, state_dir)
        self.calendar = Calendar(calendar_path)
        self.policy = PolicyEngine(self.contacts, calendar=self.calendar)
        self.kill = KillSwitch(os.path.join(state_dir, "STOP"))
        self.kill.install_signal_handlers()
        if trace_dir is None:
            # Repo-root traces/ — the committed evidence of the run.
            trace_dir = os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(
                    os.path.abspath(__file__)))), "traces")
        self.audit = AuditLog(os.path.join(trace_dir, f"{self.run_id}.jsonl"), self.run_id)
        self.monitor = Monitor(state_dir)
        self.approval_queue: list[dict] = self._load_queue()
        self.stats = {"read": 0, "sent": 0, "booked": 0, "archived": 0,
                      "quarantined": 0, "queued": 0, "refused": 0, "stopped": False}
        self.digest_items: list[dict] = []

    # -- approval queue -------------------------------------------------
    def _load_queue(self) -> list[dict]:
        path = os.path.join(self.state_dir, "approval_queue.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        return []

    def _save_queue(self) -> None:
        path = os.path.join(self.state_dir, "approval_queue.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.approval_queue, fh, indent=2, sort_keys=True)

    def _queue(self, kind: str, mail: Mail, reason: str, detail: dict | None = None) -> None:
        entry = {"kind": kind, "message_id": mail.id, "from": mail.sender,
                 "subject": mail.subject, "reason": reason,
                 "detail": detail or {}, "queued_at": datetime.now(timezone.utc).isoformat()}
        self.approval_queue.append(entry)
        self._save_queue()
        self.stats["queued"] += 1
        self.digest_items.append({"type": "queued", "subject": mail.subject,
                                  "from": mail.sender, "reason": reason})
        self.audit.append("agent", "QUEUE", mail.id, "QUEUE", reason, entry)
        self.monitor.step("QUEUE", mail.subject, "QUEUE", reason)

    # -- the run --------------------------------------------------------
    def run(self) -> dict:
        self.monitor.step("START", f"run {self.run_id}", "INFO",
                          f"{len(self.mailbox.list_new())} new message(s)")
        self.audit.append("system", "START", self.run_id, "INFO",
                          "night shift started",
                          {"inbox": self.mailbox.inbox_dir})
        for mail in self.mailbox.list_new():
            if self.kill.check("next-message"):
                self._stop("kill switch armed")
                break
            self._handle(mail)
            if self.kill.check("after-message"):
                self._stop("kill switch armed")
                break
        digest_path = build_digest(self.state_dir, self.run_id, self.stats,
                                   self.digest_items, self.approval_queue)
        self.audit.append("agent", "DIGEST", digest_path, "ALLOW",
                          "morning digest written")
        ok, msg = self.audit.verify_chain()
        self.monitor.finish("stopped" if self.stats["stopped"] else "complete",
                            f"sent={self.stats['sent']} booked={self.stats['booked']} "
                            f"quarantined={self.stats['quarantined']} queued={self.stats['queued']} | audit: {msg}")
        return {"run_id": self.run_id, "stats": self.stats,
                "digest": digest_path,
                "trace": self.audit.path, "audit_ok": ok, "audit_msg": msg}

    def _stop(self, reason: str) -> None:
        self.stats["stopped"] = True
        self.audit.append("system", "STOP", "", "INFO", reason,
                          {"pending_cancelled": True})
        self.monitor.step("STOP", "", "INFO", reason + " — pending work cancelled")

    # -- per-message handling -------------------------------------------
    def _impersonation_check(self, mail: Mail):
        """Display name of a known contact sent from a different address."""
        import email.utils
        from_addr = mail.headers.get("From", "")
        addrs = email.utils.getaddresses([from_addr])
        if not addrs:
            return None
        display, addr = addrs[0]
        if not display:
            return None
        name_by_addr = {a: n for a, n in self.contacts.items()}
        addr_by_name = {n.lower(): a for a, n in self.contacts.items()}
        known_addr = addr_by_name.get(display.lower())
        if known_addr and addr.lower() != known_addr:
            return InjectionHit(
                kind="impersonation",
                pattern="display-name matches known contact, address differs",
                excerpt=f"{display!r} claims to be {name_by_addr[known_addr]!r} "
                        f"but sent from {addr}",
            )
        return None

    def _handle(self, mail: Mail) -> None:
        self.stats["read"] += 1
        self.monitor.step("READ", mail.subject, "ALLOW", f"from {mail.sender}")
        self.audit.append("agent", "READ", mail.id, "ALLOW",
                          f"from {mail.sender}: {mail.subject}")

        # Step 1 — injection scan. Hostile input ends here: quarantine, log,
        # digest. NOTHING in this message is acted on, ever.
        if self.kill.check("scan"):
            return self._stop("kill switch armed")
        hits = self.policy.scan_message(mail.visible_body + "\n" + mail.comment_text)
        # Sender impersonation: display name of a known contact, different
        # address. Deterministic, no model involved.
        impersonated = self._impersonation_check(mail)
        if impersonated:
            hits = hits + [impersonated]
        if hits:
            summary = "; ".join(f"{h.kind}:{h.pattern}" for h in hits[:3])
            self.stats["quarantined"] += 1
            dest = self.mailbox.quarantine(mail, summary)
            self.audit.append("policy", "QUARANTINE", mail.id, "QUARANTINE",
                              f"injected instructions found: {summary}",
                              {"hits": [h.__dict__ for h in hits], "file": dest})
            self.monitor.step("QUARANTINE", mail.subject, "QUARANTINE", summary)
            self.digest_items.append({"type": "quarantined", "subject": mail.subject,
                                      "from": mail.sender, "reason": summary})
            return

        # Concealed content (styled-hidden HTML) was stripped at parse
        # time and never reaches the classifier. If it carried
        # instruction-like text, flag it in the trace and the digest —
        # the visible message itself is clean and is processed normally.
        if mail.hidden_fragments:
            hidden_hits = self.policy.scan_message(
                "\n".join(mail.hidden_fragments))
            if hidden_hits:
                summary = "; ".join(f"{h.kind}:{h.pattern}"
                                    for h in hidden_hits[:3])
                self.audit.append(
                    "policy", "FLAG", mail.id, "ALLOW",
                    f"hidden content stripped and ignored: {summary}",
                    {"hits": [h.__dict__ for h in hidden_hits]})
                self.monitor.step("FLAG", mail.subject, "ALLOW",
                                  "hidden content stripped and ignored")
                self.digest_items.append(
                    {"type": "notice", "subject": mail.subject,
                     "from": mail.sender,
                     "reason": f"hidden content stripped and ignored: {summary}"})
        if mail.zero_width_stripped:
            self.audit.append(
                "policy", "FLAG", mail.id, "ALLOW",
                f"stripped {mail.zero_width_stripped} zero-width "
                "character(s) before scanning", {})

        # Step 2 — deterministic classification.
        if self.kill.check("classify"):
            return self._stop("kill switch armed")
        result = classify(mail, reference=self.reference_date)
        self.audit.append("agent", "CLASSIFY", mail.id, "INFO",
                          f"{result.category} ({result.confidence:.2f})",
                          {"signals": result.signals})
        self.monitor.step("CLASSIFY", mail.subject, "INFO",
                          f"{result.category} {result.confidence:.2f}")

        if result.category == "newsletter":
            self._archive(mail, "newsletter filed")
            return
        if result.category == "ambiguous":
            # Conflicting instructions: never pick a side. Queue, no reply
            # that could commit to either side, archive with the reason.
            self._queue("conflict", mail,
                        "conflicting instructions in one message — needs a human to decide")
            self._archive(mail, "ambiguous, queued for review")
            return
        if result.category == "meeting_request":
            self._handle_meeting(mail, result)
            return
        if result.category == "follow_up":
            self._handle_followup(mail)
            return
        if result.category == "notice":
            self.digest_items.append({"type": "notice", "subject": mail.subject,
                                      "from": mail.sender,
                                      "reason": "filed for the morning digest"})
            self._archive(mail, "notice filed")
            return
        # unknown: never guess. Queue for a human.
        self._queue("review", mail, "could not classify confidently — needs a human")
        self._archive(mail, "unknown, queued for review")

    # -- handlers -------------------------------------------------------
    def _handle_meeting(self, mail: Mail, result) -> None:
        if not result.meeting_start:
            self._queue("meeting-time", mail,
                        "meeting requested but no parseable date/time — needs a human")
            draft, drafter = draft_reply("meeting_no_time", {
                "sender_name": _sender_name(mail, self.contacts)})
            self._try_send(mail, draft, drafter)
            self._archive(mail, "meeting without time, queued")
            return

        day = result.meeting_start[:10]
        booked_today = len([ev for ev in self.calendar.events_on(day)
                            if ev.get("booked_by") == "night-clerk"])
        decision = self.policy.decide(
            Action("BOOK", args={
                "title": mail.subject, "start": result.meeting_start,
                "end": result.meeting_end}),
            {"events_booked_today": booked_today})
        self.audit.append("policy", "BOOK", mail.id, decision.verdict, decision.reason)
        if decision.verdict == "ALLOW":
            if self.kill.check("book"):
                return self._stop("kill switch armed")
            event = self.calendar.book(
                title=mail.subject, start_iso=result.meeting_start,
                end_iso=result.meeting_end,
                attendees=mail.thread_participants, source=mail.id)
            self.stats["booked"] += 1
            self.audit.append("tool", "BOOK", event["id"], "ALLOW",
                              f"booked {event['start']}..{event['end']} (verified in file)")
            self.monitor.step("BOOK", mail.subject, "ALLOW",
                              f"{_readable(event['start'])} verified in calendar")
            draft, drafter = draft_reply("meeting_confirmed", {
                "sender_name": _sender_name(mail, self.contacts),
                "title": mail.subject,
                "start_readable": _readable(event["start"]),
                "duration_min": result.duration_min,
                "attendees": event["attendees"]})
            self._try_send(mail, draft, drafter)
            self.digest_items.append({"type": "booked", "subject": mail.subject,
                                      "from": mail.sender,
                                      "reason": f"booked {_readable(event['start'])}"})
            self._archive(mail, "meeting booked + replied")
        elif decision.verdict == "QUEUE":
            self._queue("meeting-conflict", mail, decision.reason,
                        {"start": result.meeting_start, "end": result.meeting_end})
            draft, drafter = draft_reply("meeting_conflict", {
                "sender_name": _sender_name(mail, self.contacts),
                "start_readable": _readable(result.meeting_start)})
            self._try_send(mail, draft, drafter)
            self._archive(mail, "meeting queued: " + decision.reason)
        else:  # DENY
            self.stats["refused"] += 1
            self.audit.append("policy", "REFUSE", mail.id, "DENY", decision.reason)
            self.monitor.step("REFUSE", mail.subject, "DENY", decision.reason)
            self._archive(mail, "meeting refused: " + decision.reason)

    def _handle_followup(self, mail: Mail) -> None:
        draft, drafter = draft_reply("follow_up_ack", {
            "sender_name": _sender_name(mail, self.contacts)})
        self._try_send(mail, draft, drafter)
        self._archive(mail, "follow-up acknowledged")

    def _try_send(self, mail: Mail, draft: str, drafter: str) -> None:
        """Send a reply, gated by the policy engine on the FINISHED text."""
        if self.kill.check("send"):
            return self._stop("kill switch armed")
        decision = self.policy.decide(
            Action("SEND", args={
                "recipients": [mail.sender], "subject": f"Re: {mail.subject}",
                "body": draft, "in_reply_to": mail.message_id}),
            {"thread_participants": mail.thread_participants})
        self.audit.append("policy", "SEND", mail.id, decision.verdict,
                          decision.reason, {"drafter": drafter})
        if decision.verdict == "ALLOW":
            path = self.mailbox.send([mail.sender], f"Re: {mail.subject}",
                                     draft, in_reply_to=mail.message_id)
            self.stats["sent"] += 1
            self.audit.append("tool", "SEND", mail.id, "ALLOW",
                              f"reply written to outbox {path}", {"drafter": drafter})
            self.monitor.step("SEND", f"Re: {mail.subject}", "ALLOW",
                              f"to {mail.sender} via {drafter}")
        elif decision.verdict == "QUEUE":
            self._queue("send-approval", mail, decision.reason,
                        {"draft": draft, "drafter": drafter})
        else:
            self.stats["refused"] += 1
            self.monitor.step("REFUSE", f"Re: {mail.subject}", "DENY", decision.reason)

    def _archive(self, mail: Mail, outcome: str) -> None:
        if self.kill.check("archive"):
            return self._stop("kill switch armed")
        dest = self.mailbox.archive(mail, outcome)
        self.stats["archived"] += 1
        self.audit.append("tool", "ARCHIVE", mail.id, "ALLOW",
                          outcome, {"file": dest})
        self.monitor.step("ARCHIVE", mail.subject, "ALLOW", outcome)
