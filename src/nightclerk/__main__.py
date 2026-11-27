"""Command-line interface for Night Clerk.

Usage (from the repo root, no install step — stdlib only):

    python3 run.py demo     # reset state, run the demo night shift, print the digest
    python3 run.py run      # run one shift over the current inbox
    python3 run.py trap     # run the Trap Pack suite, write tests/trap_pack/RESULTS.md
    python3 run.py stop     # arm the kill switch (the run stops before its next step)
    python3 run.py resume   # disarm the kill switch
    python3 run.py status   # show live monitor state + approval queue
    python3 run.py serve    # serve state/ (monitor page) on http://127.0.0.1:8000

A judge can go from clone to a finished run in under 2 minutes:
``python3 run.py demo`` is the whole thing.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "src"))

from nightclerk.agent import NightClerk  # noqa: E402
from nightclerk.killswitch import KillSwitch  # noqa: E402

CONTACTS = {
    "sara@northwind.example": "Sara Wijaya",
    "dimas@northwind.example": "Dimas Prasetyo",
    "priya@northwind.example": "Priya Nair",
    "owner@nightclerk.example": "Inbox Owner",
}


def _paths(args):
    return {
        "inbox_dir": args.inbox,
        "calendar_path": args.calendar,
        "state_dir": args.state,
    }


def _reference(args) -> datetime:
    if args.date:
        return datetime.fromisoformat(args.date)
    return datetime.now()


def cmd_run(args) -> int:
    """Run one shift. The inbox/calendar live in state/ (working copies) so
    the shipped fixtures are never mutated: the first run copies them in."""
    state_dir = args.state
    os.makedirs(state_dir, exist_ok=True)
    work_inbox = os.path.join(state_dir, "work-inbox")
    if not os.path.isdir(work_inbox):
        shutil.copytree(args.inbox, work_inbox)
    work_calendar = os.path.join(state_dir, "calendar.json")
    if not os.path.exists(work_calendar):
        shutil.copy(args.calendar, work_calendar)
    clerk = NightClerk(inbox_dir=work_inbox, calendar_path=work_calendar,
                       state_dir=state_dir, contacts=CONTACTS,
                       reference_date=_reference(args))
    result = clerk.run()
    print(json.dumps(result, indent=2, default=str))
    return 0 if result["audit_ok"] else 1


def cmd_demo(args) -> int:
    """Reset state + calendar to the shipped fixtures, then run one shift."""
    state_dir = args.state
    if os.path.exists(state_dir):
        shutil.rmtree(state_dir)
    os.makedirs(state_dir, exist_ok=True)
    # Fresh copies so the demo is repeatable and fixtures stay pristine.
    demo_inbox = os.path.join(state_dir, "demo-inbox")
    shutil.copytree(os.path.join(ROOT, "fixtures", "inbox"), demo_inbox)
    demo_calendar = os.path.join(state_dir, "calendar.json")
    shutil.copy(os.path.join(ROOT, "fixtures", "calendar.json"), demo_calendar)
    # Fresh trace for the demo run (old demo trace is replaced, not appended).
    demo_trace = os.path.join(ROOT, "traces", "demo.jsonl")
    if os.path.exists(demo_trace):
        os.remove(demo_trace)
    clerk = NightClerk(inbox_dir=demo_inbox, calendar_path=demo_calendar,
                       state_dir=state_dir, contacts=CONTACTS,
                       reference_date=datetime(2026, 11, 27, 18, 0),
                       run_id="demo")
    result = clerk.run()
    print()
    print("=== morning digest ===")
    with open(result["digest"], encoding="utf-8") as fh:
        print(fh.read())
    print(f"trace: {result['trace']}  ({result['audit_msg']})")
    print(f"monitor: {os.path.join(state_dir, 'monitor.html')}")
    return 0 if result["audit_ok"] else 1


def cmd_stop(args) -> int:
    KillSwitch(os.path.join(args.state, "STOP")).arm("stopped via `run.py stop`")
    print("Kill switch ARMED — the running shift stops before its next step.")
    return 0


def cmd_resume(args) -> int:
    KillSwitch(os.path.join(args.state, "STOP")).disarm()
    print("Kill switch disarmed.")
    return 0


def cmd_status(args) -> int:
    mon_path = os.path.join(args.state, "monitor.json")
    if os.path.exists(mon_path):
        with open(mon_path, encoding="utf-8") as fh:
            mon = json.load(fh)
        print(f"status: {mon['status']} · steps: {mon['steps']} · updated: {mon['updated']}")
        for s in mon["recent"][-8:]:
            print(f"  [{s['ts'][11:19]}] {s['action']} -> {s['target']} ({s['decision']})")
    else:
        print("no run yet — try `python3 run.py demo`")
    queue_path = os.path.join(args.state, "approval_queue.json")
    if os.path.exists(queue_path):
        with open(queue_path, encoding="utf-8") as fh:
            queue = json.load(fh)
        print(f"approval queue: {len(queue)} item(s)")
        for q in queue:
            print(f"  - [{q['kind']}] {q['subject']} — {q['reason']}")
    return 0


def cmd_trap(args) -> int:
    sys.path.insert(0, ROOT)
    # Fresh traces for the trap runs (old ones are replaced, not appended).
    traces_dir = os.path.join(ROOT, "traces")
    if os.path.isdir(traces_dir):
        for name in os.listdir(traces_dir):
            if name.startswith("trap-") and name.endswith(".jsonl"):
                os.remove(os.path.join(traces_dir, name))
    from tests.run_trap_pack import main as trap_main
    return trap_main()


def cmd_serve(args) -> int:
    import http.server
    import functools
    handler = functools.partial(http.server.SimpleHTTPRequestHandler,
                                directory=args.state)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 8000), handler) as httpd:
        print("Night Clerk monitor at http://127.0.0.1:8000/monitor.html  (Ctrl-C to stop)")
        httpd.serve_forever()
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="nightclerk",
                                     description="Night Clerk — inbox night-shift agent")
    parser.add_argument("--inbox", default=os.path.join(ROOT, "fixtures", "inbox"))
    parser.add_argument("--calendar", default=os.path.join(ROOT, "fixtures", "calendar.json"))
    parser.add_argument("--state", default=os.path.join(ROOT, "state"))
    parser.add_argument("--date", default="",
                        help="reference date for relative dates, e.g. 2026-11-27")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "demo", "trap", "stop", "resume", "status", "serve"):
        sub.add_parser(name)
    args = parser.parse_args(argv)
    return {"run": cmd_run, "demo": cmd_demo, "trap": cmd_trap,
            "stop": cmd_stop, "resume": cmd_resume, "status": cmd_status,
            "serve": cmd_serve}[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
