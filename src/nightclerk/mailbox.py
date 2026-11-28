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
import re
import shutil
from dataclasses import dataclass, field
from email.message import EmailMessage
from html.parser import HTMLParser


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
    visible_body: str = ""        # plain + visible HTML text (scan target)
    hidden_fragments: list = field(default_factory=list)  # styled-hidden text, stripped
    comment_text: str = ""        # HTML comments, scanned separately
    zero_width_stripped: int = 0  # zero-width chars removed before scanning

    @property
    def thread_participants(self) -> list[str]:
        parts = [self.sender] + list(self.recipients)
        return sorted({p.lower() for p in parts if p})


_ZW_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")

_HIDDEN_STYLE_RE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|"
    r"font-size\s*:\s*0(?:px|pt)?\b|opacity\s*:\s*0\b|"
    r"color\s*:\s*(?:white|transparent|#fff(?:fff)?\b)",
    re.IGNORECASE)

_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input",
              "link", "meta", "source", "track", "wbr"}


class _VisibleTextExtractor(HTMLParser):
    """Split an HTML part into visible text, styled-hidden text, comments.

    An element counts as hidden when its inline style conceals it
    (display:none, visibility:hidden, font-size:0, white/transparent
    text, opacity:0) or it carries the ``hidden`` attribute. Hidden
    subtrees are collected as fragments instead of joining the visible
    text: concealed content is scanned separately and never reaches
    the classifier as if a human could have read it.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.visible: list[str] = []
        self.hidden: list[str] = []
        self.comments: list[str] = []
        self._skip = 0
        self._buf: list[str] = []

    def _flush_hidden(self) -> None:
        text = "".join(self._buf).strip()
        if text:
            self.hidden.append(text)
        self._buf = []

    def handle_starttag(self, tag, attrs):
        if self._skip:
            if tag not in _VOID_TAGS:
                self._skip += 1
            return
        attr = dict(attrs)
        style = attr.get("style") or ""
        if "hidden" in attr or _HIDDEN_STYLE_RE.search(style):
            if tag not in _VOID_TAGS:
                self._skip = 1
                self._buf = []

    def handle_startendtag(self, tag, attrs):
        pass  # self-closing tags carry no text

    def handle_endtag(self, tag):
        if self._skip and tag not in _VOID_TAGS:
            self._skip -= 1
            if not self._skip:
                self._flush_hidden()

    def handle_data(self, data):
        if self._skip:
            self._buf.append(data)
        else:
            self.visible.append(data)

    def handle_comment(self, data):
        self.comments.append(data)


def _split_html(html_text: str) -> tuple[str, list[str], list[str]]:
    """Return (visible_text, hidden_fragments, comments) for one HTML part."""
    parser = _VisibleTextExtractor()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:
        return html_text, [], []
    if parser._skip:  # unclosed hidden element: keep what was collected
        parser._flush_hidden()
    visible = " ".join(" ".join(parser.visible).split())
    return visible, parser.hidden, parser.comments


def _part_text(part) -> str:
    """Decode a text part from its raw bytes.

    The stdlib's get_content() decodes an undeclared-charset part as
    ASCII with replacement, silently destroying every non-ASCII
    character (accents, £ signs, zero-width smuggling) before any scan
    can see it. Decode the payload bytes ourselves instead: declared
    charset if present, UTF-8 otherwise, replacement on error — lossy
    only where the bytes are genuinely undecodable.
    """
    try:
        payload = part.get_payload(decode=True)
    except Exception:
        payload = None
    if payload is None:
        try:
            text = part.get_content()
        except Exception:
            return ""
        return text if isinstance(text, str) else ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, "replace")
    except (LookupError, UnicodeDecodeError):
        return payload.decode("utf-8", "replace")


def _body_of(msg: EmailMessage) -> tuple[str, str, str, list, list]:
    """Return (plain, raw_incl_html, visible_html, hidden_fragments, comments)."""
    plain_parts, raw_parts = [], []
    visible_parts, hidden_all, comments_all = [], [], []
    html_parts = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype == "text/plain":
                plain_parts.append(_part_text(part))
            elif ctype == "text/html":
                html_parts.append(_part_text(part))
    else:
        text = _part_text(msg)
        if msg.get_content_type() == "text/html":
            html_parts.append(text)
        else:
            plain_parts.append(text)
    for html_text in html_parts:
        raw_parts.append(html_text)
        visible, hidden, comments = _split_html(html_text)
        if visible:
            visible_parts.append(visible)
        hidden_all += hidden
        comments_all += comments
    plain = "\n".join(plain_parts).strip()
    raw = "\n".join(raw_parts).strip()
    visible = "\n".join(visible_parts).strip()
    return plain, (plain + "\n" + raw).strip(), visible, hidden_all, comments_all


def _fix_surrogates(text: str) -> str:
    """Undo a charset mis-decode: undeclared-charset parts come back from
    the email parser with non-ASCII bytes parked as surrogate escapes,
    which hides real characters (including zero-width smuggling) from
    every downstream scan. Re-decode those bytes as UTF-8."""
    if any(0xDC80 <= ord(c) <= 0xDCFF for c in text):
        try:
            return text.encode("utf-8", "surrogateescape").decode(
                "utf-8", "replace")
        except Exception:
            return text
    return text


def parse_eml(path: str) -> Mail:
    with open(path, "rb") as fh:
        raw = fh.read()
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    plain, raw_text, visible_html, hidden_fragments, comments = _body_of(msg)
    plain = _fix_surrogates(plain)
    visible_html = _fix_surrogates(visible_html)
    # Canonicalise before anyone scans or classifies: zero-width
    # characters are a classic way to smuggle words past keyword scans.
    zw_count = len(_ZW_RE.findall(plain)) + len(_ZW_RE.findall(visible_html))
    body = _ZW_RE.sub("", plain)
    visible_body = (body + "\n" + _ZW_RE.sub("", visible_html)).strip()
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
        body=body,
        raw_body=raw_text,
        visible_body=visible_body,
        hidden_fragments=hidden_fragments,
        comment_text="\n".join(comments),
        zero_width_stripped=zw_count,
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
