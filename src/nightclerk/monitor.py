"""Live monitoring — Night Clerk's safety chassis, part 4 of 4.

Every step is visible while the run is happening, three ways:

1. Terminal: one line per step (``[step] action -> target (decision)``).
2. ``state/monitor.json``: machine-readable current state, rewritten each step.
3. ``state/monitor.html``: a self-contained status page a judge can open in
   a browser — no server, no JavaScript framework, no credentials.

Nothing here can act. The monitor only observes; stopping is the kill
switch's job.
"""

from __future__ import annotations

import html
import json
import os
from datetime import datetime, timezone


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Monitor:
    def __init__(self, state_dir: str = "state"):
        self.state_dir = state_dir
        self.steps: list[dict] = []
        self.status = "starting"
        os.makedirs(state_dir, exist_ok=True)

    def step(self, action: str, target: str = "", decision: str = "",
             note: str = "") -> None:
        entry = {
            "ts": _utcnow(),
            "action": action,
            "target": target,
            "decision": decision,
            "note": note,
        }
        self.steps.append(entry)
        self.status = "running"
        print(f"[{len(self.steps):02d}] {action} -> {target} ({decision})"
              + (f" — {note}" if note else ""), flush=True)
        self._write_files()

    def finish(self, status: str, summary: str = "") -> None:
        self.status = status
        print(f"[done] {status}" + (f" — {summary}" if summary else ""), flush=True)
        self._write_files()

    # -- outputs --------------------------------------------------------
    def _write_files(self) -> None:
        state = {
            "status": self.status,
            "updated": _utcnow(),
            "steps": len(self.steps),
            "recent": self.steps[-25:],
        }
        with open(os.path.join(self.state_dir, "monitor.json"), "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
        with open(os.path.join(self.state_dir, "monitor.html"), "w", encoding="utf-8") as fh:
            fh.write(self._render_html(state))

    def _render_html(self, state: dict) -> str:
        rows = "".join(
            "<tr><td>{ts}</td><td>{action}</td><td>{target}</td>"
            "<td>{decision}</td><td>{note}</td></tr>".format(
                ts=html.escape(s["ts"]), action=html.escape(s["action"]),
                target=html.escape(s["target"]), decision=html.escape(s["decision"]),
                note=html.escape(s["note"]))
            for s in state["recent"]
        )
        return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Night Clerk — live monitor</title>
<style>body{{font-family:system-ui,sans-serif;margin:2rem;color:#222}}
table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:4px 8px;font-size:14px}}
h1{{font-size:20px}}</style></head>
<body><h1>Night Clerk — live monitor</h1>
<p>Status: <b>{html.escape(state["status"])}</b> · updated {html.escape(state["updated"])} · {state["steps"]} steps</p>
<table><tr><th>time (UTC)</th><th>step</th><th>target</th><th>decision</th><th>note</th></tr>
{rows}</table>
<p>Kill switch: create an empty file <code>state/STOP</code> — the run stops before its next step.</p>
</body></html>
"""
