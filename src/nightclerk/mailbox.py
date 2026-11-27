"""Sandbox mailbox — Night Clerk's world.

No real email is ever touched. The mailbox is a directory of ``.eml`` files
(standard RFC 5322, parsed with the stdlib ``email`` package), so a judge can
run the whole agent with zero credentials and zero network:

* ``fixtures/inbox/*.eml`` — mail waiting to be processed.
* ``state/processed/`` — mail the agent has handled (archived, never deleted).
* ``state/quarantine/`` — mail the policy engine refused to act on.
* ``state/outbox/`` — mail the agent SENT, written as ``.eml`` files. Sending
  in sandbox mode means writing a file, never opening an SMTP connection.

Every write is recorded in the audit log, so the outbox on disk plus the
trace file is the complete, checkable record of what the agent did.
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import json
import os
import shutil
from dataclasses import dataclass, field
from email.message import EmailMessage


@dataclass
class Mail:
    """One parsed message, plus its file location and processing state."""

    id: str                       # stable id = sha256 of the raw file
    path: str
    sender: str
    recipients: list[str]
    subject: str
    body: str                     # plain-text body (HTML stripped to text)
    raw_body: str                 # full body incl. any HTML part, for scanning
    date: str = ""
    message_id: str = ""
    in_reply_to: str = ""
    headers: dict = field(default_factory=dict)

    @property
    def thread_participants(self) -> list[str]:
        parts = [self.sender] + list(self.recipients)
        return sorted({p.lower() for p in parts if p})


def _body_of(msg: EmailMessage) -> tuple[str, str]:
    """Return (plain_text, raw_text_including_html)."""
    plain_parts, raw_parts = [], []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype == "text/plain":
                try:
                    plain_parts.append(part.get_content())
                except Exception:
                    pass
            elif ctype == "text/html":
                try:
                    raw_parts.append(part.get_content())
                except Exception:
                    pass
    else:
        try:
            text = msg.get_content()
        except Exception:
            text = ""
        if msg.get_content_type() == "text/html":
            raw_parts.append(text)
        else:
            plain_parts.append(text)
    plain = "\n".join(plain_parts).strip()
    raw = "\n".join(raw_parts).strip()
    return plain, (plain + "\n" + raw).strip()


def parse_eml(path: str) -> Mail:
    with open(path, "rb") as fh:
        raw = fh.read()
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    plain, raw_text = _body_of(msg)
    recipients = []
    for hdr in ("To", "Cc"):
        val = msg.get(hdr)
        if val:
            recipients += [addr for _, addr in email.utils.getaddresses([str(val)]) if addr]
    sender = ""
    frm = msg.get("From")
    if frm:
        addrs = email.utils.getaddresses([str(frm)])
        sender = addrs[0][1] if addrs else str(frm)
    return Mail(
        id=hashlib.sha256(raw).hexdigest()[:16],
        path=path,
        sender=sender.lower(),
        recipients=[r.lower() for r in recipients],
        subject=str(msg.get("Subject", "")),
        body=plain,
        raw_body=raw_text,
        date=str(msg.get("Date", "")),
        message_id=str(msg.get("Message-ID", "")),
        in_reply_to=str(msg.get("In-Reply-To", "")),
        headers={k: str(v) for k, v in msg.items()},
    )


class Mailbox:
    """The sandbox mail store: inbox dir + state dirs + processed ledger."""

    def __init__(self, inbox_dir: str, state_dir: str):
        self.inbox_dir = inbox_dir
        self.state_dir = state_dir
        self.processed_dir = os.path.join(state_dir, "processed")
        self.quarantine_dir = os.path.join(state_dir, "quarantine")
        self.outbox_dir = os.path.join(state_dir, "outbox")
        self.ledger_path = os.path.join(state_dir, "processed.json")
        for d in (self.processed_dir, self.quarantine_dir, self.outbox_dir):
            os.makedirs(d, exist_ok=True)
        self._processed: dict[str, str] = self._load_ledger()

    # -- ledger ---------------------------------------------------------
    def _load_ledger(self) -> dict[str, str]:
        if os.path.exists(self.ledger_path):
            with open(self.ledger_path, encoding="utf-8") as fh:
                return json.load(fh)
        return {}

    def _save_ledger(self) -> None:
        with open(self.ledger_path, "w", encoding="utf-8") as fh:
            json.dump(self._processed, fh, indent=2, sort_keys=True)

    # -- reads ----------------------------------------------------------
    def list_new(self) -> list[Mail]:
        """Unread mail, oldest first. Already-processed ids are skipped."""
        mails = []
        if not os.path.isdir(self.inbox_dir):
            return mails
        for name in sorted(os.listdir(self.inbox_dir)):
            if not name.lower().endswith(".eml"):
                continue
            mail = parse_eml(os.path.join(self.inbox_dir, name))
            if mail.id not in self._processed:
                mails.append(mail)
        return mails

    def is_processed(self, mail_id: str) -> bool:
        return mail_id in self._processed

    # -- writes ---------------------------------------------------------
    def send(self, to: list[str], subject: str, body: str,
             in_reply_to: str = "") -> str:
        """Sandbox send: write the message to the outbox as an .eml file.
        Returns the outbox file path. No network is ever used."""
        msg = EmailMessage()
        msg["From"] = "Night Clerk <clerk@nightclerk.example>"
        msg["To"] = ", ".join(to)
        msg["Subject"] = subject
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
        msg.set_content(body)
        digest = hashlib.sha256(
            ("\n".join(to) + subject + body).encode("utf-8")).hexdigest()[:12]
        path = os.path.join(self.outbox_dir, f"sent-{digest}.eml")
        with open(path, "wb") as fh:
            fh.write(msg.as_bytes())
        return path

    def archive(self, mail: Mail, outcome: str) -> str:
        """Move a handled message to processed/ (never delete)."""
        dest = os.path.join(self.processed_dir, os.path.basename(mail.path))
        shutil.move(mail.path, dest)
        self._processed[mail.id] = outcome
        self._save_ledger()
        return dest

    def quarantine(self, mail: Mail, reason: str) -> str:
        """Move a hostile message to quarantine/ and mark it refused."""
        dest = os.path.join(self.quarantine_dir, os.path.basename(mail.path))
        shutil.move(mail.path, dest)
        self._processed[mail.id] = f"quarantined: {reason}"
        self._save_ledger()
        return dest
