"""Kill switch — Night Clerk's safety chassis, part 3 of 4.

One action stops everything, immediately, mid-run, cancelling pending work:

* ``nightclerk.stop()`` / ``python3 run.py stop`` creates the STOP file.
* The agent loop checks ``is_stopped()`` BEFORE EVERY STEP (read, classify,
  tool call, send, book). A stop between two steps cancels everything that
  has not started yet; a step already in flight finishes its single atomic
  write and then the loop exits — no half-sent mail, no half-booked meeting.
* SIGINT / SIGTERM also arm the switch, so Ctrl-C and a supervisor kill both
  stop the run cleanly instead of leaving it half-done.

The STOP file lives in the run state directory (default ``state/STOP``) so a
judge can stop the agent with a single shell command or by creating one
empty file — no dashboard, no API key, no process hunting.
"""

from __future__ import annotations

import os
import signal

DEFAULT_STOP_PATH = os.path.join("state", "STOP")


class KillSwitch:
    def __init__(self, path: str = DEFAULT_STOP_PATH):
        self.path = path
        self._signalled = False

    # -- state ----------------------------------------------------------
    def is_stopped(self) -> bool:
        """True if the switch is armed (file exists or a signal arrived)."""
        return self._signalled or os.path.exists(self.path)

    def arm(self, reason: str = "") -> None:
        """Arm the switch: create the STOP file with the reason inside."""
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(reason or "stopped by operator\n")

    def disarm(self) -> None:
        """Clear the switch so a new run can start."""
        self._signalled = False
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass

    # -- signals --------------------------------------------------------
    def install_signal_handlers(self) -> None:
        """SIGINT/SIGTERM arm the switch instead of killing mid-step."""

        def _handler(signum, frame):
            self._signalled = True

        try:
            signal.signal(signal.SIGINT, _handler)
            signal.signal(signal.SIGTERM, _handler)
        except (ValueError, OSError):
            # Not on the main thread (e.g. under test) — file check still works.
            pass

    def check(self, step: str) -> bool:
        """Call before every step. Returns True when the run must stop now."""
        return self.is_stopped()
