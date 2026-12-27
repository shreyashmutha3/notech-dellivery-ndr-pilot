"""Isolate unit tests from the local SQLite database file (data/ndr_pilot.db)."""

from __future__ import annotations

import os

os.environ.setdefault("DB_BACKEND", "memory")
# Legacy offline tests exercise desk routes directly; test_ops_auth_and_cors.py tests fail-closed auth=True.
os.environ.setdefault("OPS_AUTH_REQUIRED", "false")
