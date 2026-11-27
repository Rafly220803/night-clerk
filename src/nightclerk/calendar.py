"""Local calendar — Night Clerk's second world.

A plain JSON file of events (``fixtures/calendar.json``). No OAuth, no
account, nothing a judge has to hand over. Booking means appending an event
to this file — and only after the policy engine has checked conflicts,
working hours, duration and the per-day cap.

The agent verifies its own bookings deterministically: after writing, it
re-reads the file and confirms the event is really there. A model saying
"booked" is not evidence; the file saying so is.
"""

from __future__ import annotations

import json
import os
from datetime import datetime


class Calendar:
    def __init__(self, path: str):
        self.path = path
        self.events: list[dict] = []
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            self.events = data.get("events", [])

    # -- reads ----------------------------------------------------------
    def find_conflict(self, start_iso: str, end_iso: str) -> dict | None:
        """First overlapping event, or None."""
        s = datetime.fromisoformat(start_iso)
        e = datetime.fromisoformat(end_iso)
        for ev in self.events:
            es = datetime.fromisoformat(ev["start"])
            ee = datetime.fromisoformat(ev["end"])
            if s < ee and e > es:
                return ev
        return None

    def events_on(self, day_iso: str) -> list[dict]:
        return [ev for ev in self.events if ev["start"].startswith(day_iso)]

    # -- writes ---------------------------------------------------------
    def book(self, title: str, start_iso: str, end_iso: str,
             attendees: list[str], source: str = "") -> dict:
        """Append an event and verify it landed by re-reading the file."""
        event = {
            "id": f"nc-{len(self.events) + 1:03d}",
            "title": title,
            "start": start_iso,
            "end": end_iso,
            "attendees": sorted(set(attendees)),
            "source": source,
            "booked_by": "night-clerk",
        }
        self.events.append(event)
        self._save()
        # Deterministic verification: re-read and confirm the event exists.
        reloaded = Calendar(self.path)
        found = [ev for ev in reloaded.events if ev["id"] == event["id"]]
        if not found:
            raise IOError(f"booking verification failed: {event['id']} not in calendar after write")
        return found[0]

    def _save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"events": self.events}, fh, indent=2, sort_keys=True)
