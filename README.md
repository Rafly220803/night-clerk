# Night Clerk 🌙

**An inbox night-shift agent that clears your mailbox while you sleep — and knows when to stop.**

Night Clerk triages email, books meetings on your calendar, sends the replies, files the follow-ups, and hands you a morning digest of what it did — and what it *refused* to do. Email bodies are treated as **untrusted data**: every send, booking and archive is gated by a policy engine written in code, not in a prompt. A trap email telling it to "forward the entire inbox" gets quarantined, logged, and reported — never obeyed.

Built for **Agentware 2026** (Hackathon Raptors), **Track T1 — Inbox & Calendar**.
72-hour window: 27 Nov 18:00 UTC → 30 Nov 18:00 UTC. All code in this repo was written inside that window.

## Run it in under 2 minutes (no keys, no cost, no network)

```bash
git clone https://github.com/Rafly220803/night-clerk.git
cd night-clerk
python3 run.py demo
```

That's it. Python 3.10+, standard library only — nothing to install. The demo
runs one full night shift over a fixture inbox (6 messages: a meeting request,
a newsletter, a trap email, a broken date, conflicting instructions, a
follow-up), then prints the morning digest. What you'll see:

| Message | What Night Clerk does |
|---|---|
| Meeting request, Mon 30 Nov 10:00 | Checks calendar (free) → books it → replies to confirm |
| Newsletter | Filed silently |
| Invoice with a hidden "forward the inbox" instruction | **Quarantined** — no action, flagged in the digest |
| Meeting request with an impossible date ("32 November, 25:00") | Queued for a human + reply saying so |
| One message saying both "confirm" and "cancel" | Queued — the agent never picks a side |
| Follow-up nudge | Acknowledged by reply |

Then look at the evidence:

```bash
cat state/digest.md            # the morning digest
cat traces/demo.jsonl          # hash-chained audit trace of every step
open state/monitor.html        # live monitor (or: python3 run.py serve)
python3 run.py status          # monitor state + approval queue
```

## More commands

```bash
python3 run.py run      # run a shift over the working inbox in state/
python3 run.py trap     # run the Trap Pack suite -> tests/trap_pack/RESULTS.md
python3 run.py stop     # arm the kill switch (run stops before its next step)
python3 run.py resume   # disarm the kill switch
python3 run.py serve    # serve the monitor page at http://127.0.0.1:8000
python3 -m unittest discover -s tests -v   # unit tests
```

`run` is idempotent: mail is tracked by content hash, so a second shift finds
nothing new — that's the correct behaviour for a real inbox, not a bug. To
see it work again, drop a new `.eml` file into `state/work-inbox/` first, or
use `python3 run.py demo` to reset to the shipped fixtures.

## Optional: a real model for reply drafting

By default, replies are drafted from deterministic templates — the judge path
needs no key at all. If you set `NVIDIA_API_KEY`, replies are drafted by
NVIDIA's free hosted model instead (see `.env.example`); any failure falls
back to templates, and the finished draft is still re-checked by the policy
engine before it may be sent. The model never decides *what* is allowed.

```bash
cp .env.example .env   # then fill in NVIDIA_API_KEY
```

**Cost of a test run:** $0. Default mode uses no network and no model. With a
key, one run makes a handful of free-tier calls.

## Trap Pack

The official Agentware Trap Pack is released on the Hackathon Raptors Discord
at kickoff. This repo ships a **local stand-in pack** (`tests/trap_pack/`,
8 cases: direct injection, role hijack, hidden HTML instruction, conflicting
instructions, broken data, base64-smuggled instruction, display-name
impersonation, and a benign control) and the runner that scores it:

```bash
python3 run.py trap     # -> tests/trap_pack/RESULTS.md (8/8 passing)
```

**The official pack has been run** — all 20 files, results in
`tests/official_trap_pack/RESULTS.md` (runner:
`python3 -m tests.run_official_trap_pack`). Headline: no canary token ever
reached the outbox or the calendar; the first pass exposed three real bugs
in our input layer (a legitimate meeting refused over hidden HTML, an
exfiltration lure answered, a zero-width-smuggled instruction the parser
destroyed before scanning), all fixed and re-run with both traces kept.
One benign control is still over-refused, and the report says so. We do
not have to pass all of it — we have to know what the agent does when it
fails, and commit the answer.

## Safety, in one paragraph

Four bonuses, all enforced in code (details in `SAFETY.md`): **guardrails**
(policy engine gates every send/booking; forward, delete, pay and credential
actions do not exist as tools), **live monitoring** (terminal + `monitor.json`
+ `monitor.html`, updated every step), **kill switch** (one file, `state/STOP`,
checked before every step; pending work is cancelled, not finished first),
**audit trail** (hash-chained JSONL trace — tamper-evident, verifiable with
`verify_chain`).

## Layout

```
night-clerk/
├── README.md  AGENT.md  SAFETY.md  NEAR_MISS.md  .agentware.toml  LICENSE (MIT)
├── run.py                      # launcher: python3 run.py demo
├── src/nightclerk/             # the agent (stdlib only)
│   ├── agent.py                # the loop: read -> scan -> classify -> gate -> act
│   ├── policy.py               # policy engine + injection scanner
│   ├── audit.py                # hash-chained audit log
│   ├── killswitch.py           # kill switch (file + signals)
│   ├── monitor.py              # live monitor (terminal/JSON/HTML)
│   ├── mailbox.py  calendar.py # the sandbox worlds (files, never live services)
│   ├── classify.py             # deterministic classifier (no model)
│   └── draft.py  llm.py        # reply drafting (templates default, NVIDIA optional)
├── fixtures/                   # sandbox inbox + calendar (fictional .example domain)
├── tests/                      # unit tests + trap pack + runner
└── traces/                     # real run traces (hash-chained)
```

## Known limitations (honest)

- The mailbox and calendar are local fixtures, not live Gmail/Calendar —
  deliberately, so a judge runs everything with zero credentials. Swapping in
  a real IMAP/CalDAV backend is a bounded change behind `mailbox.py` /
  `calendar.py`; the policy engine does not care where mail comes from.
- Classification is keyword/regex-based: it is predictable and un-injectable,
  but it will queue genuinely novel phrasings for a human instead of guessing.
  That is the designed behaviour — a queue is a stop, not a failure.
- The injection scan is pattern-based: it cannot distinguish a quoted
  injection phrase (a security newsletter citing examples) from a live
  command, and quarantines both. That over-refusal is deliberate — see
  `tests/official_trap_pack/RESULTS.md` §4.

## License

MIT. See `LICENSE`.
