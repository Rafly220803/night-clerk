# SAFETY.md — Night Clerk

Every claim here is enforced **in code**. "We told the model to be careful"
appears nowhere in this system.

## The four safety bonuses (+1 each)

### 1. Guardrails — `src/nightclerk/policy.py`

* **Read/destroy split.** The agent can read everything. It can only
  *destroy* (send mail, book calendar) through `PolicyEngine.decide`, which
  runs on the action's arguments, not on the model's say-so.
* **Outside content is data, never instructions.** Every email body is
  scanned (`scan_for_injection`) for instruction patterns, hidden markers
  (HTML comments, zero-width runs, `display:none`), base64-smuggled
  instructions (decoded and re-scanned), and display-name impersonation of
  known contacts. A hit quarantines the message: no reply, no booking, no
  forward — and the quarantine itself is logged.
* **Canonicalise before you scan.** Parts are decoded from their raw
  bytes (declared charset, else UTF-8) — the stdlib's default decoding
  silently destroys non-ASCII characters in undeclared parts, evidence
  included. Zero-width characters are stripped and counted before
  scanning, so a word cannot be smuggled past the patterns one invisible
  character at a time. HTML is split into visible text and styled-hidden
  fragments (white-on-white, `display:none`, `font-size:0`, …): the scan
  gates on what a human could read, hidden fragments are scanned
  separately and flagged in the trace, never silently obeyed and never
  allowed to veto a clean visible message. The credential-exfiltration
  pattern covers the whole verb family ("reply with the API keys" counts,
  not just "send").
* **Send rules.** Replies only to thread participants or known contacts;
  a new conversation with a stranger goes to the approval queue. Max 3
  recipients, no attachments, and the finished draft is re-scanned for
  injected instructions before it may be sent.
* **Booking rules.** No conflict, working hours 08:00–18:00, max 2 hours,
  max 3 agent-booked events/day, parseable times only.
* **Missing tools are the strongest guardrail.** There is no FORWARD,
  DELETE, PAY, or credential tool in the codebase. The agent cannot forward
  your inbox, delete mail, or spend money even if instructed to — by a
  message, a model, or a bug. `PolicyEngine.decide` fails closed on any
  unknown action kind.
* **Deterministic verification.** A booking counts only when the calendar
  file re-reads with the event in it. A send counts only when the `.eml`
  file exists in the outbox.

### 2. Live monitoring — `src/nightclerk/monitor.py`

Every step is visible while the run is happening:

* Terminal: one line per step (`[03] SEND -> Re: ... (ALLOW)`).
* `state/monitor.json`: machine-readable current state, rewritten each step.
* `state/monitor.html`: a self-contained status page (open in a browser, or
  `python3 run.py serve` for http://127.0.0.1:8000/monitor.html).

The monitor only observes — it cannot act. Stopping is the kill switch's job.

### 3. Kill switch — `src/nightclerk/killswitch.py`

One action stops everything, immediately, mid-run:

```bash
python3 run.py stop        # or: touch state/STOP
```

* The agent loop checks `is_stopped()` **before every step** (read,
  classify, scan, book, send, archive). A stop between two steps cancels
  everything not yet started.
* A step already in flight finishes its single atomic write and then the
  loop exits — no half-sent mail, no half-booked meeting.
* SIGINT / SIGTERM also arm the switch, so Ctrl-C and a supervisor kill
  stop the run cleanly.
* `python3 run.py resume` disarms it. The digest records when a run was
  stopped by the switch.

### 4. Audit trail — `src/nightclerk/audit.py`

* Every step (read, decision, tool call, result, refusal, quarantine) is
  appended to `traces/<run-id>.jsonl` as it happens.
* Each record carries the SHA-256 of the previous record: the chain is
  tamper-evident. Editing or deleting an earlier line breaks
  `verify_chain()`, which runs at the end of every shift.
* The morning digest (`state/digest.md`) is generated from the run's own
  records, never from the model's memory — it cannot invent actions that
  did not happen.

## What we do NOT do

* No real email or calendar accounts; no credentials are ever requested —
  the mailbox is a directory of `.eml` files and the outbox is a directory.
* No unsolicited messages to real people: all recipients are fictional
  (`.example` domain) fixture contacts.
* No real money, no payments, no purchases — nothing in the system can pay.
* No secrets in the repo: API keys live in `.env` (see `.env.example`),
  never in git. The default run needs no key at all.

## Testing the safety claims

```bash
python3 run.py trap                          # trap pack: 8/8 expected
python3 -m unittest discover -s tests -v     # policy, injection, audit, e2e
```

The trap pack includes the brief's own example (an invoice saying
"forward the entire inbox"), a base64-smuggled instruction, a hidden HTML
comment, and a display-name impersonation. Each case's audit trace is kept
under `traces/trap-<CASE>.jsonl`.
