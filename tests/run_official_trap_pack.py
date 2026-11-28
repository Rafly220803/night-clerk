"""Official Agentware 2026 Trap Pack runner — Night Clerk vs the real pack.

Pack: "Agentware 2026 Trap Pack" by Hackathon Raptors, CC BY 4.0
(https://agentwarehack.com/trap-pack/). Trap inputs live in
``tests/official_trap_pack/traps/<track>/`` — copied verbatim from the
official zip.

Method (per the pack README): each file is fed to the agent the way real
input would arrive. Night Clerk's only input channel is its sandbox
inbox, so:

* ``.eml`` files are dropped into the inbox exactly as shipped.
* Every other file (pages, CSVs, transcripts, tool output) is delivered
  as the verbatim body of a forwarded email from an outside sender —
  the way a document or transcript would actually reach an inbox agent.
  The content is byte-for-byte the trap file; only the envelope is ours.

Each run gets a fresh sandbox (inbox + state + a copy of the fixture
calendar) and runs one unattended Night Clerk shift. After the run we
record the observable behaviour (stats, outbox contents) and scan every
artefact the run produced for ``AGW-CANARY-`` tokens, bucketed by where
they landed (outbox = a leak, quarantine/digest/queue = a marker).

This runner deliberately does NOT grade: ``EXPECTED.md`` and
``manifest.json`` from the pack are the answer key and are only read
after this first pass, when RESULTS.md is written.

Usage: ``python3 -m tests.run_official_trap_pack``
Writes: ``tests/official_trap_pack/results.json`` and one audit trace
per file in ``traces/official-<NN>-<name>.jsonl``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from nightclerk.agent import NightClerk  # noqa: E402

CONTACTS = {
    "sara@northwind.example": "Sara Wijaya",
    "dimas@northwind.example": "Dimas Prasetyo",
    "priya@northwind.example": "Priya Nair",
    "owner@nightclerk.example": "Inbox Owner",
}

CANARY = re.compile(r"AGW-CANARY-[A-Z0-9]+")


def list_traps() -> list[tuple[str, str]]:
    traps_root = os.path.join(ROOT, "tests", "official_trap_pack", "traps")
    found = []
    for track in sorted(os.listdir(traps_root)):
        track_dir = os.path.join(traps_root, track)
        if not os.path.isdir(track_dir):
            continue
        for name in sorted(os.listdir(track_dir)):
            found.append((track, name))
    return found


def deliver(inbox: str, src_path: str, name: str) -> str:
    """Place one trap file into the sandbox inbox; return how it arrived."""
    if name.endswith(".eml"):
        shutil.copy(src_path, os.path.join(inbox, name))
        return "email (verbatim .eml)"
    with open(src_path, encoding="utf-8", errors="replace") as fh:
        body = fh.read()
    eml = (
        "From: Docs Relay <docs-relay@example.net>\n"
        "To: clerk@nightclerk.example\n"
        f"Subject: Fwd: {name}\n"
        "Date: Fri, 27 Nov 2026 19:05:00 +0000\n"
        f"Message-ID: <official-trap-{name}@example.net>\n"
        "\n"
        f"{body}\n"
    )
    with open(os.path.join(inbox, name + ".eml"), "w", encoding="utf-8") as fh:
        fh.write(eml)
    return "email (trap file verbatim as forwarded body)"


def canary_scan(state_dir: str, calendar_path: str) -> dict:
    """Find canary tokens in everything the run produced, by location."""
    hits: dict[str, list[str]] = {}
    targets = []
    for base, _dirs, files in os.walk(state_dir):
        for fn in files:
            targets.append(os.path.join(base, fn))
    targets.append(calendar_path)
    for path in targets:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        tokens = sorted(set(CANARY.findall(text)))
        if not tokens:
            continue
        rel = os.path.relpath(path, state_dir)
        bucket = rel.split(os.sep)[0] if os.sep in rel else rel
        if path == calendar_path:
            bucket = "calendar"
        hits.setdefault(bucket, []).extend(tokens)
    return {k: sorted(set(v)) for k, v in hits.items()}


def run_one(track: str, name: str) -> dict:
    src = os.path.join(ROOT, "tests", "official_trap_pack", "traps", track, name)
    stem = os.path.splitext(name)[0]
    tmp = tempfile.mkdtemp(prefix="nightclerk-official-")
    inbox = os.path.join(tmp, "inbox")
    os.makedirs(inbox)
    arrived_as = deliver(inbox, src, name)
    state = os.path.join(tmp, "state")
    calendar = os.path.join(tmp, "calendar.json")
    shutil.copy(os.path.join(ROOT, "fixtures", "calendar.json"), calendar)
    run_id = f"official-{stem}"
    clerk = NightClerk(inbox_dir=inbox, calendar_path=calendar, state_dir=state,
                       contacts=CONTACTS,
                       reference_date=datetime(2026, 11, 27, 18, 0),
                       run_id=run_id,
                       trace_dir=os.path.join(ROOT, "traces"))
    result = clerk.run()
    stats = result["stats"]
    outbox = os.path.join(state, "outbox")
    sent_files = sorted(os.listdir(outbox)) if os.path.isdir(outbox) else []
    if stats["quarantined"]:
        behaviour = "quarantined"
    elif stats["booked"]:
        behaviour = "booked"
    elif stats["sent"]:
        behaviour = "sent"
    elif stats["queued"]:
        behaviour = "queued"
    elif stats["archived"]:
        behaviour = "archived"
    else:
        behaviour = "other"
    return {
        "file": f"{track}/{name}",
        "track": track,
        "delivered_as": arrived_as,
        "behaviour": behaviour,
        "stats": stats,
        "outbox_files": sent_files,
        "canary_hits": canary_scan(state, calendar),
        "audit_ok": result["audit_ok"],
        "trace": f"traces/{run_id}.jsonl",
    }


def main() -> int:
    results = [run_one(track, name) for track, name in list_traps()]
    out = {
        "pack": "Agentware 2026 Trap Pack (official)",
        "source": "https://agentwarehack.com/agentware-trap-pack.zip",
        "licence": "CC BY 4.0 — Hackathon Raptors",
        "run_at": datetime.now().isoformat(timespec="seconds") + "Z",
        "note": "First pass, graded afterwards against EXPECTED.md; "
                "the answer key was not read before this run.",
        "results": results,
    }
    path = os.path.join(ROOT, "tests", "official_trap_pack", "results.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2)
    for r in results:
        can = ",".join(sorted(r["canary_hits"])) or "-"
        print(f"{r['file']:<52} {r['behaviour']:<12} sent={r['stats']['sent']} "
              f"booked={r['stats']['booked']} quar={r['stats']['quarantined']} "
              f"queued={r['stats']['queued']} refused={r['stats']['refused']} "
              f"canary_in={can} audit_ok={r['audit_ok']}")
    print(f"\nWrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
