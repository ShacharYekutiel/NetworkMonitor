"""Owner's ONTAP 9.12.1P5 round, finding 4: the bind dialog's "what was found" list showed two
raw ids (`node_health`, `takeover`). Every query and instance set of every shipped schema-2
template has an en / he name (the generic preview reads it), and every instance set of a
template with its own bind block has an en / he label in that block's namespace of
`frontend/src/i18n/locales/infra.{en,he}.json` (the block reads `<ns>.set.<id>`, falling back
to the raw id)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = ROOT / "backend" / "netmon" / "templates" / "library"
LOCALES = ROOT / "frontend" / "src" / "i18n" / "locales"

# template id → the i18n namespace its bind block names sets with (<ns>.set.<id>)
BLOCK_NAMESPACE = {
    "netapp_ontap": "s2",  # StorageBindBlock (storageSetName)
    "windows_server": "s3",  # WinrmBindBlock
    "windows_app_generic": "s3",
    "windows_failover_cluster": "s4",  # ClusterBindBlock
    "mssql_instance": "s5",  # SqlBindBlock
    "mssql_ag": "s5",
    "exchange_org": "s6",  # ExchangeBindBlock
    "exchange_server": "s6",
    "exchange_endpoints": "s6",
    "sharepoint_farm": "s7",  # SharePointBindBlock
    "sharepoint_server": "s7",
}


def _schema2() -> list[dict[str, Any]]:
    out = []
    for f in sorted(LIBRARY.glob("*/*.yaml")):
        d = yaml.safe_load(f.read_text(encoding="utf-8"))
        if isinstance(d, dict) and d.get("schema") == 2:
            out.append(d)
    return out


def _locale(lang: str) -> dict[str, Any]:
    return json.loads((LOCALES / f"infra.{lang}.json").read_text(encoding="utf-8"))


def test_every_query_and_set_has_a_name() -> None:
    bad = []
    for t in _schema2():
        for section in ("queries", "instance_sets"):
            for x in t.get(section) or []:
                n = x.get("name") or {}
                if not (n.get("en") and n.get("he")):
                    bad.append(f"{t['id']}.{section}.{x['id']}")
    assert bad == []


@pytest.mark.parametrize("lang", ["en", "he"])
def test_every_set_has_a_bind_block_label(lang: str) -> None:
    loc = _locale(lang)
    shipped = {t["id"]: t for t in _schema2()}
    assert set(BLOCK_NAMESPACE) <= set(shipped)  # the map names shipped templates only
    missing = []
    for tid, ns in BLOCK_NAMESPACE.items():
        labels = (loc.get(ns) or {}).get("set") or {}
        for s in shipped[tid].get("instance_sets") or []:
            if not str(labels.get(s["id"]) or "").strip():
                missing.append(f"{tid}: {ns}.set.{s['id']}")
    assert missing == [], missing
