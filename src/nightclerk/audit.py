"""Append-only, hash-chained audit log — Night Clerk's safety chassis, part 2 of 4.

Every step the agent takes (read, decision, tool call, result, refusal) is
appended as one JSON line. Each record carries the SHA-256 of the previous
record, so the chain is tamper-evident: deleting or editing an earlier line
breaks ``verify_chain``. This file IS the ``traces/`` deliverable — a judge
can reconstruct the whole run from it.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hash_record(record: dict) -> str:
    canonical = json.dumps(record, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class AuditLog:
    """A hash-chained JSONL audit trail for one run."""

    def __init__(self, path: str, run_id: str):
        self.path = path
        self.run_id = run_id
        self.seq = 0
        self.prev_hash = "GENESIS"
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        if os.path.exists(path):
            self._resume()

    def _resume(self) -> None:
        with open(self.path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                self.seq = rec["seq"]
                self.prev_hash = rec["hash"]

    def append(self, actor: str, action: str, target: str = "",
               decision: str = "", reason: str = "", detail: dict | None = None) -> dict:
        self.seq += 1
        record = {
            "seq": self.seq,
            "ts": _utcnow(),
            "run_id": self.run_id,
            "actor": actor,          # "agent" | "policy" | "tool" | "human" | "system"
            "action": action,        # e.g. READ, CLASSIFY, SEND, REFUSE, QUARANTINE
            "target": target,
            "decision": decision,    # ALLOW | QUEUE | DENY | QUARANTINE | INFO
            "reason": reason,
            "detail": detail or {},
            "prev_hash": self.prev_hash,
        }
        record["hash"] = _hash_record({k: v for k, v in record.items() if k != "hash"})
        self.prev_hash = record["hash"]
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
        return record

    def verify_chain(self) -> tuple[bool, str]:
        """Re-read the file and verify every hash link. Returns (ok, message)."""
        prev = "GENESIS"
        count = 0
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    rec = json.loads(line)
                    if rec["prev_hash"] != prev:
                        return False, f"chain broken at seq {rec.get('seq')}: prev_hash mismatch"
                    expect = _hash_record({k: v for k, v in rec.items() if k != "hash"})
                    if expect != rec["hash"]:
                        return False, f"chain broken at seq {rec.get('seq')}: hash mismatch"
                    prev = rec["hash"]
                    count += 1
        except (OSError, ValueError) as exc:
            return False, f"cannot verify: {exc}"
        return True, f"chain OK: {count} records, head {prev[:12]}…"
