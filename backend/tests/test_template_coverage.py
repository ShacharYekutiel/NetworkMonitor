"""[infra-F0] IT.3.13 vendor-lifecycle register, extended by [infra-S1] S1-16: every shipped
schema-2 template has a `coverage_date` within 400 days of today, and every supported range
carries its vendor support phases (S1 decision 6). Both are **warnings**, never failures, so an
old release still builds; the release checklist turns them into tasks."""

from __future__ import annotations

import warnings
from collections.abc import Mapping
from datetime import date
from typing import Any

from netmon.templates import registry
from tests.schema2_cases import load, mut

COVERAGE_MAX_AGE_DAYS = 400  # architecture § IT.3.13 (a contract value)


class CoverageWarning(UserWarning):
    pass


def coverage_warnings(t: Mapping[str, Any], today: date) -> list[str]:
    out: list[str] = []
    cov = t.get("coverage_date")
    if cov is None:
        out.append(f"{t['id']}: no coverage_date")
    elif (today - date.fromisoformat(cov)).days > COVERAGE_MAX_AGE_DAYS:
        out.append(f"{t['id']}: coverage_date {cov} is older than {COVERAGE_MAX_AGE_DAYS} days")
    with_phases = {p["range"] for p in t.get("support_phases") or []}
    missing = [r for r in t.get("supported_versions") or [] if r not in with_phases]
    if missing:
        out.append(f"{t['id']}: ranges without support phases: {', '.join(missing)}")
    return out


def test_shipped_templates_coverage() -> None:
    reg = registry.build(registry.BUILTIN_DIR, None)
    found = [w for t in reg.service_templates for w in coverage_warnings(t, date.today())]
    for w in found:
        warnings.warn(w, CoverageWarning, stacklevel=1)


def test_coverage_warnings_rules() -> None:
    t = load(
        mut(
            {
                "coverage_date": "2026-12-03",
                "supported_versions": [
                    {"range": ">=7.0,<8.0", "phases": [{"phase": "general", "ends": None}]},
                    ">=8.0,<9.0",
                ],
            }
        )
    )
    assert coverage_warnings(t, date(2027, 1, 1)) == [
        "t_svc: ranges without support phases: >=8.0,<9.0"
    ]
    assert coverage_warnings(t, date(2028, 2, 1)) == [
        "t_svc: coverage_date 2026-12-03 is older than 400 days",
        "t_svc: ranges without support phases: >=8.0,<9.0",
    ]
    bare = load(mut({}))
    assert coverage_warnings(bare, date(2027, 1, 1)) == ["t_svc: no coverage_date"]
