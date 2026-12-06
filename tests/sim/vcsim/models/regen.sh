#!/usr/bin/env bash
# [infra-S1] S1-Q0 — regenerate models/base: vcsim's default VPX model (1 datacenter, 1 cluster of 3 hosts, 1
# standalone host, 4 VMs, 1 local datastore, 1 DVS) saved with object.save, then made host-independent:
#   the vcsim home directory   -> @@VCSIM_HOME@@   (vcsimctl.py recreates the datastore directories under it)
#   127.0.0.1:<save port>      -> @@VCSIM_ADDR@@   (URLs in VpxSettings)
#   <port><save port></port>   -> <port>@@VCSIM_PORT@@</port>   (each host's config.port)
#   the saving session          -> removed from SessionManager (vcsim would list it as a live session)
#   empty VM enums              -> faultToleranceState notConfigured, recordReplayState inactive (pyVmomi-parsable)
# vcsimctl.py --version <v> composes a runnable model from it (aboutpatch.py, models/versions.json).
#
# Needs the vcsim binary and the savemodel tool: `fetch.sh --savemodel` builds the latter from the pinned module
# archives (or set VCSIM_SAVEMODEL_BIN). Run only when the pinned govmomi version changes; commit the result.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VCSIM_DIR="$(cd "$HERE/.." && pwd)"
PY="${PYTHON:-python3}"

BIN="$(bash "$VCSIM_DIR/fetch.sh" | tail -n 1)"
SAVE="${VCSIM_SAVEMODEL_BIN:-$(bash "$VCSIM_DIR/fetch.sh" --savemodel | tail -n 1)}"
WORK="$(mktemp -d)"
trap 'kill "$PID" 2> /dev/null || true; rm -rf "$WORK"' EXIT

PORT="$("$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"
"$BIN" -l "127.0.0.1:$PORT" > "$WORK/vcsim.log" 2>&1 &
PID=$!
for _ in $(seq 1 100); do grep -q GOVC_URL "$WORK/vcsim.log" && break; sleep 0.1; done
grep -q GOVC_URL "$WORK/vcsim.log" || { cat "$WORK/vcsim.log" >&2; exit 1; }

# vcsim's own self-signed certificate on a throw-away localhost instance: skip verification for this save only
GOVC_URL="https://regen:regen@127.0.0.1:$PORT/sdk" GOVC_INSECURE=1 "$SAVE" object.save -d "$WORK/model" > /dev/null

"$PY" - "$WORK/model" "$PORT" << 'EOF'
import re, sys
from pathlib import Path
model, port = Path(sys.argv[1]), sys.argv[2]
opt = next(model.glob("*-OptionManager-VpxSettings.xml")).read_text()
home = re.search(r"<key>vcsim\.home</key>\s*<value[^>]*>([^<]+)</value>", opt).group(1)
for f in model.rglob("*.xml"):
    t = f.read_text()
    n = t.replace(home, "@@VCSIM_HOME@@").replace(f"127.0.0.1:{port}", "@@VCSIM_ADDR@@")
    n = n.replace(f"<port>{port}</port>", "<port>@@VCSIM_PORT@@</port>")
    if port in re.sub(r"\d{6,}", "", n):
        print(f"warning: port {port} still in {f.name}", file=sys.stderr)
    # vcsim leaves these enums empty; pyVmomi cannot parse an empty enum (AttributeError when reading a VM's whole
    # `runtime`), and a real vCenter always sets them. The vCenter defaults for a VM without FT / record-replay:
    n = n.replace("<faultToleranceState></faultToleranceState>", "<faultToleranceState>notConfigured</faultToleranceState>")
    n = n.replace("<recordReplayState></recordReplayState>", "<recordReplayState>inactive</recordReplayState>")
    if f.name.endswith("-SessionManager-SessionManager.xml"):
        # vcsim appends live sessions to the loaded sessionList: drop the save session itself
        n = re.sub(r"\s*<propSet>\s*<name>(?:sessionList|currentSession)</name>.*?</propSet>", "", n, flags=re.S)
    if n != t:
        f.write_text(n)
EOF

rm -rf "$HERE/base.new"
mv "$WORK/model" "$HERE/base.new"
rm -rf "$HERE/base"
mv "$HERE/base.new" "$HERE/base"
echo "models/base regenerated from $("$BIN" version | tr '\n' ' ')" >&2
