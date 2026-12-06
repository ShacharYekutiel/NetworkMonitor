#!/usr/bin/env python3
"""[infra-S4] S4-Q0 — writes the cluster simulator's reviewable fixtures: ``fixtures/<version>/cluster.json``
(the initial shared state of a 3-node cluster, ``model.build(version, 3)``, with the security descriptor also
rendered as the byte array the nodes send, ``rendered_security_descriptor``).

    python3 tests/sim/winrm/cluster/build_cluster_fixtures.py           # write
    python3 tests/sim/winrm/cluster/build_cluster_fixtures.py --check   # exit 1 when the committed files differ

The launcher builds its state from ``model.py`` directly (any node count); these files are the same data for
review and for tools that want a file. SYNTHETIC, deterministic (no clock, no randomness).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import model  # noqa: E402

FIXTURES = HERE / "fixtures"


def build(version: str) -> dict[str, Any]:
    state = model.build(version, 3)
    state["rendered_security_descriptor"] = list(model.security_descriptor(state["sd"]["aces"]))
    return state


def dump(doc: Any) -> str:
    return json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=FIXTURES)
    ap.add_argument("--check", action="store_true", help="compare with the files on disk, write nothing")
    a = ap.parse_args()
    differ = []
    for v in model.VERSIONS:
        p = a.out / v / "cluster.json"
        text = dump(build(v))
        if a.check:
            if not p.is_file() or p.read_text(encoding="utf-8") != text:
                differ.append(str(p))
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    if differ:
        print("fixtures differ from build_cluster_fixtures.py:\n  " + "\n  ".join(differ), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
