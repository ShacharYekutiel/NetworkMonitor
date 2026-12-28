"""[1.10.0] Owner test 16: a hint's values are named in the reader's language, never by their raw
key. Every value key a backend hint can carry has a label in en and he
(`aws.test.valueLabel.<key>`), and the client lists it (HintItem.tsx HINT_PLACEHOLDERS)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from netmon.aws import errors
from netmon.aws.flowlogs import testsrc
from netmon.cloud import testacct
from netmon.util import netcause

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"


def _backend_keys() -> set[str]:
    keys: set[str] = set()
    for table in (errors.HINT_TEXTS, testsrc.HINTS, testacct.HINTS):
        for text in table.values():
            keys |= set(re.findall(r"\{(\w+)\}", text))
    # netcause.hints(): the values it fills
    for h in netcause.hints("dns", host="h.example", port=443):
        keys |= set(h["values"])
    return keys


def test_backend_hint_values_are_known() -> None:
    keys = _backend_keys()
    assert {"host", "port", "bucket", "role_arn"} <= keys  # the scan sees every table


def test_every_hint_value_has_a_label_in_en_and_he() -> None:
    keys = _backend_keys()
    for lng in ("en", "he"):
        doc = json.loads((FRONTEND / "i18n" / "locales" / f"{lng}.json").read_text("utf-8"))
        labels = doc["aws"]["test"]["valueLabel"]
        missing = sorted(k for k in keys if not str(labels.get(k) or "").strip())
        assert not missing, f"{lng}: aws.test.valueLabel has no label for {missing}"
        raw = sorted(k for k in keys if labels[k] == k)
        assert not raw, f"{lng}: label equals its raw key for {raw}"


def test_client_lists_every_hint_value() -> None:
    src = (FRONTEND / "components" / "HintItem.tsx").read_text("utf-8")
    block = src[src.index("const HINT_PLACEHOLDERS") : src.index("].map((k) => [k, '?'])")]
    listed = set(re.findall(r"'(\w+)'", block)) | {"port"}  # HINT_VALUE_KEYS adds port
    missing = sorted(_backend_keys() - listed)
    assert not missing, f"HintItem.tsx HINT_PLACEHOLDERS lacks {missing}"
