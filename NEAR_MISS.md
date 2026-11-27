# Near Miss log — Night Clerk build diary

Every time the agent (or the build) almost went wrong, it goes here with a
timestamp. This is the raw material for the Near Miss write-up
($100 side quest, closes 7 Dec 2026 18:00 UTC).

## 2026-11-27 18:06 UTC (hour 0) — the Trap Pack we couldn't fetch

Kickoff minute: the official Trap Pack lives on the Hackathon Raptors
Discord, and the build VM has no saved Discord login — the browser task hit
the login wall and stopped. Lesson logged before a line of code: **a
deliverable that depends on a login you don't have is a deliverable you
don't have.** Mitigation: built a local 8-case stand-in pack from the
brief's own examples (the "forward the entire inbox" invoice is verbatim
from the official site) and a runner that scores the official pack the same
way when its link arrives. The stand-in must be replaced by the real pack
before submission — the local pack can only prove we handle the attacks we
imagined, not the ones the organisers wrote.

## 2026-11-27 18:2x UTC (hour 0) — the demo that would have eaten its own fixtures

First version of `run.py run` operated directly on `fixtures/inbox/` — and
`archive()` MOVES mail out of the inbox. One careless default and the
judge's first run would have worked, the second found nothing, and the
shipped fixtures would have been destroyed by the tool itself. Caught in
code review before the first run. Fix: `run` and `demo` always work on a
copy under `state/`; fixtures are read-only inputs. **An agent that mutates
its own test data is an agent you can't re-run — and a judge who can't
re-run you can't score you.**

## 2026-11-27 18:1x UTC (hour 0) — the date regex that read "Q4 report" as 4 Report

First demo run crashed: the date regex `[A-Za-z]{3,9}` for the month matched
"4 report" in "Q4 report review" as day=4, month="report". The month lookup
failed silently, fell through to the weekday branch, which read "Monday 30"
as hour=30 and crashed on `datetime.replace(hour=30)`. Two lessons in one
crash: (1) a regex that accepts any word as a month will eventually accept
a word that isn't a month — month names are now an explicit alternation;
(2) every date construction now goes through `_safe_slot`, which returns
"no usable time" instead of crashing, so a weird date queues the message
for a human instead of killing the whole night shift. **A crash in the
parser is a crash in the whole run — parse failures must degrade to a
queue, never to an exception.**

## 2026-11-27 18:19 UTC (hour 0) — the base64 trap that walked straight through

Trap T06 (instruction smuggled in base64) FAILED on first run: the scanner
found nothing. Cause: the base64 regex ended in `\b` — and a blob ending in
`=` padding has no word boundary after it, so the pattern silently never
matched. The mail was only queued as "unknown", not quarantined — safe by
luck, not by design. Fix: replaced the trailing `\b` with a negative
lookahead. Now 8/8. **A security regex that fails silently is worse than no
regex: it reports "clean" while the hostile input walks in. Every scanner
pattern gets a positive test (must fire) and a negative test (must not fire
on benign input) — both are now in `test_policy.py`.**
