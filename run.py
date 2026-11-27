#!/usr/bin/env python3
"""Launcher: `python3 run.py demo` — no install step, stdlib only."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from nightclerk.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
