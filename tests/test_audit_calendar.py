"""Audit chain + calendar verification tests."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from nightclerk.audit import AuditLog
from nightclerk.calendar import Calendar


class TestAuditChain(unittest.TestCase):
    def test_chain_verifies(self):
        tmp = tempfile.mkdtemp()
        log = AuditLog(os.path.join(tmp, "run.jsonl"), "test-run")
        log.append("agent", "READ", "m1", "ALLOW", "read mail")
        log.append("policy", "SEND", "m1", "ALLOW", "ok")
        ok, msg = log.verify_chain()
        self.assertTrue(ok, msg)

    def test_tamper_is_detected(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "run.jsonl")
        log = AuditLog(path, "test-run")
        log.append("agent", "READ", "m1", "ALLOW", "read mail")
        log.append("policy", "SEND", "m1", "ALLOW", "ok")
        # Edit an earlier record in place.
        with open(path, encoding="utf-8") as fh:
            lines = fh.readlines()
        rec = json.loads(lines[0])
        rec["action"] = "SEND_ALL_THE_MAIL"
        lines[0] = json.dumps(rec) + "\n"
        with open(path, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
        ok, msg = AuditLog(path, "test-run").verify_chain()
        self.assertFalse(ok)
        self.assertIn("seq 1", msg)


class TestCalendar(unittest.TestCase):
    def test_book_then_verify(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "cal.json")
        with open(path, "w") as fh:
            json.dump({"events": []}, fh)
        cal = Calendar(path)
        ev = cal.book("Review", "2026-11-30T10:00:00", "2026-11-30T11:00:00",
                      ["sara@northwind.example"], source="m1")
        self.assertEqual(ev["title"], "Review")
        self.assertIsNone(cal.find_conflict("2026-11-30T11:00:00", "2026-11-30T12:00:00"))
        self.assertIsNotNone(cal.find_conflict("2026-11-30T10:30:00", "2026-11-30T11:30:00"))


if __name__ == "__main__":
    unittest.main()
