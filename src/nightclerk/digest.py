"""Morning digest — what the night clerk hands the owner at dawn.

The digest is the human-readable half of the audit trail: what was done,
what was refused, and what is waiting for a decision. It is generated from
the run's own records (never from the model's memory), so it cannot invent
actions that did not happen.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone


def build_digest(state_dir: str, run_id: str, stats: dict,
                 items: list[dict], approval_queue: list[dict]) -> str:
    path = os.path.join(state_dir, "digest.md")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"# Night Clerk — morning digest ({now})",
        "",
        f"Run `{run_id}` · read {stats['read']} · sent {stats['sent']} · "
        f"booked {stats['booked']} · archived {stats['archived']} · "
        f"quarantined {stats['quarantined']} · queued {stats['queued']} · "
        f"refused {stats['refused']}"
        + (" · **STOPPED BY KILL SWITCH**" if stats.get("stopped") else ""),
        "",
    ]
    groups = [
        ("booked", "## ✅ Booked"),
        ("quarantined", "## 🛡️ Quarantined (hostile input — no action taken)"),
        ("queued", "## ⏳ Waiting for you"),
        ("notice", "## 📰 Filed for your information"),
    ]
    for key, heading in groups:
        subset = [i for i in items if i["type"] == key]
        if not subset:
            continue
        lines.append(heading)
        lines.append("")
        for it in subset:
            lines.append(f"- **{it['subject']}** — from {it['from']}: {it['reason']}")
        lines.append("")
    pending = [q for q in approval_queue]
    if pending:
        lines.append("## Approval queue (all pending)")
        lines.append("")
        for q in pending:
            lines.append(f"- [{q['kind']}] **{q['subject']}** — {q['reason']}")
        lines.append("")
    if not items and not pending:
        lines.append("Nothing needed your attention. The inbox is clear.")
        lines.append("")
    lines.append("---")
    lines.append(f"Full trace: `traces/{run_id}.jsonl` (hash-chained audit log).")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    return path
