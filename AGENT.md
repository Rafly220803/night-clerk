# AGENT.md — Night Clerk

## Selected track

**T1 — Inbox & Calendar.** One job, end to end: a night-shift inbox clerk
that triages mail, books meetings, sends replies, files follow-ups, and
produces a morning digest — with zero human touches on the happy path and a
designed stop (approval queue / quarantine) everywhere else.

## One-line pitch

An inbox agent you can walk away from: it clears the mailbox overnight and
proves, in a hash-chained trace, that it refused the hostile mail instead of
obeying it.

## Architecture

```
                ┌─────────────────────────────────────────────┐
  outside world │  email bodies = DATA, never instructions    │
                └──────────────┬──────────────────────────────┘
                               ▼
  ┌──────────┐   scan    ┌─────────────┐  classify  ┌──────────┐
  │ Mailbox  │ ────────► │   Policy    │ ─────────► │  Agent   │
  │ (files)  │  read     │   Engine    │  gate each │  loop    │
  └──────────┘           │ (code, not  │  action    └────┬─────┘
                         │  prompt)    │                 │
  ┌──────────┐           └──────┬──────┘                 ▼
  │ Calendar │ ◄── BOOK (gated) │            ┌───────────────────┐
  │ (JSON)   │                  │            │ Audit (hash-chain)│
  └──────────┘                  │            │ Monitor (live)    │
  ┌──────────┐                  ▼            │ Kill switch (file)│
  │ Outbox   │ ◄── SEND (gated)              │ Digest (morning)  │
  │ (.eml)   │                               └───────────────────┘
  └──────────┘
```

The model is one untrusted component inside a mostly deterministic system:

* **Classification is code** (`classify.py`): keyword/regex rules + date
  extraction. It cannot be prompt-injected because no model is involved.
* **The model only drafts wording** (`draft.py` → `llm.py`). It never sees
  credentials, never chooses recipients, never decides what is allowed.
* **Every finished draft is re-scanned** by the policy engine before sending.
* **Outcomes are verified deterministically**: a booking counts only when
  the calendar file re-reads with the event in it; a send counts only when
  the `.eml` file exists in the outbox.

## Tools (the agent's entire toolset)

| Tool | What it does | Gated by |
|---|---|---|
| READ | read a message from the sandbox inbox | always allowed |
| CLASSIFY | deterministic category + slot extraction | code, no model |
| SEND | write a reply `.eml` to `state/outbox/` (no SMTP, ever) | policy: known/thread recipient, ≤3 recipients, no attachments, draft re-scanned |
| BOOK | append an event to the calendar JSON + verify by re-read | policy: no conflict, 08:00–18:00, ≤2h, ≤3/day |
| ARCHIVE | move a handled message to `state/processed/` | always allowed; nothing is ever deleted |
| QUARANTINE | move a hostile message to `state/quarantine/` | always allowed |
| QUEUE | add an item to `state/approval_queue.json` | always allowed |
| DIGEST | write `state/digest.md` | always allowed |

There is deliberately **no** FORWARD, DELETE, PAY, or credential tool. The
agent cannot do those things even if a message — or a model — asks it to.

## Permissions (scoped to the job)

* Filesystem: read `fixtures/`, read/write `state/` and `traces/` only.
* Network: none by default. With `NVIDIA_API_KEY` set, one outbound HTTPS
  POST per drafted reply to `integrate.api.nvidia.com` (drafting only).
* No real email, calendar, or money is ever touched: the mailbox is a
  directory of `.eml` files and the outbox is a directory, not SMTP.

## Models / stack

* **Stack:** Python 3.10+, standard library only. No frameworks, no installs.
* **Model (optional):** NVIDIA free hosted `nvidia/nemotron-3-ultra-550b-a55b`
  via the OpenAI-compatible API, used ONLY for reply wording. Default run
  uses deterministic templates instead — $0, offline, reproducible.
* **Why this split:** the rubric's Reliability and safety bonus reward a
  system whose guarantees hold even if the model misbehaves. A model that
  can only draft sentences cannot forward your inbox.

## How a run works (one night shift)

1. List new mail, oldest first.
2. Per message, with the kill switch checked before every step:
   a. Scan the body for injected instructions (patterns + hidden markers +
      base64 decoding + display-name impersonation). Hit → quarantine, log,
      digest. Nothing in that message is acted on.
   b. Classify deterministically. `newsletter` → file. `meeting_request` →
      extract slot → policy-gate BOOK → book + verify → draft reply →
      policy-gate SEND → send. `ambiguous` / `unknown` / broken time →
      approval queue (+ a reply that commits to nothing).
   c. Archive the handled message (never delete).
3. Write the morning digest; verify the audit chain; print the summary.

## Failure behaviour (the designed stops)

* Hostile input → quarantine, never obeyed, never replied to.
* Conflicting instructions → queued, no reply that picks a side.
* Unparseable time → queued + a reply that asks for a real time.
* Calendar conflict / out-of-hours / too long → queued, reply says why.
* New external recipient → approval queue, never auto-sent.
* Kill switch armed → run stops before the next step; pending work is
  cancelled and the digest says so.
* Model unavailable / bad draft → template fallback; a draft that fails the
  policy re-scan is refused, not sent.

## Reproducing the demo

```bash
python3 run.py demo     # deterministic: reference date fixed to 2026-11-27
python3 run.py trap     # 8-case local trap pack, results in tests/trap_pack/RESULTS.md
python3 -m unittest discover -s tests -v
```
