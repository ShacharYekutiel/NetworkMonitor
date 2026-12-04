"""[infra-S5] The ONLY module importing python-tds (`pytds`), lazily (architecture § IT.10.1).
Missing → `NotInstalled` (`connect` / `not_installed`, the S1 pattern), never an ImportError."""

from __future__ import annotations

import importlib.util

DRIVER = "pytds"


def installed() -> bool:
    """Whether the driver is present (without importing it)."""
    try:
        return importlib.util.find_spec(DRIVER) is not None
    except (ImportError, ValueError):
        return False
