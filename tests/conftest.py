"""Isolate unit tests from the local SQLite database file (data/ndr_pilot.db)."""

from __future__ import annotations

import os

os.environ.setdefault("DB_BACKEND", "memory")
