#!/usr/bin/env python3
"""[infra-S2] S2-Q0 — the mock's scale profile: the small cluster of a release with 5 000 volumes and 2 000 LUNs.

    python3 tests/sim/ontap/gen_scale.py --release 9.12.1 --out DIR [--volumes 5000] [--luns 2000]

Writes the same files as ``build_fixtures.py`` into DIR (not committed: generated at mock start with
``server.py --scale``). Synthetic and deterministic, as the fixtures.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_fixtures as bf


def scale(release: str, n_volumes: int = 5000, n_luns: int = 2000) -> dict[str, Any]:
    files = bf.build(release)
    aggrs = [a[0] for a in bf.AGGREGATES]
    svms = [s for s, sub in bf.SVMS if sub == "default"]
    vols = [bf.volume(release, 0, s, aggrs[k], root=True, used=0.05) for k, (s, _) in enumerate(bf.SVMS)]
    for i in range(1, n_volumes - len(vols) + 1):
        svm = svms[i % len(svms)]
        v = bf.volume(release, i, svm, aggrs[i % 4], used=0.05 + (i % 19) * 0.05, size_gib=50 + i % 400)
        v["name"] = f"vol_{svm}_{i:05d}"
        v["uuid"] = bf.uid("volume", svm, v["name"])
        v["nas"]["path"] = f"/{v['name']}"
        vols.append(v)
    files[bf.ENDPOINTS["/api/storage/volumes"]] = {"records": vols}
    luns = []
    for i in range(1, n_luns + 1):
        svm = svms[i % len(svms)]
        vol = f"vol_{svm}_{(i % 400) + 1:05d}"
        size = 100 * bf.GIB
        luns.append(
            {
                "name": f"/vol/{vol}/lun{i:05d}",
                "uuid": bf.uid("lun", svm, f"scale-{i}"),
                "svm": {"name": svm, "uuid": bf.uid("svm", svm)},
                "location": {"volume": {"name": vol, "uuid": bf.uid("volume", svm, vol)}, "logical_unit": f"lun{i:05d}"},
                "space": {"size": size, "used": int(size * ((i % 10) / 10))},
                "status": {"state": "online", "mapped": i % 3 != 0, "read_only": False},
                "os_type": "vmware",
                "serial_number": f"QAlun{i:07d}",
            }
        )
    files[bf.ENDPOINTS["/api/storage/luns"]] = {"records": luns}
    return files


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--release", required=True, choices=bf.RELEASES)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--volumes", type=int, default=5000)
    ap.add_argument("--luns", type=int, default=2000)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    for name, doc in scale(a.release, a.volumes, a.luns).items():
        (a.out / name).write_text(bf.dump(doc), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
