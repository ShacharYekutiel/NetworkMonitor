"""[1.11 stage E] Connection test of an `ipmi` credential (api.md `POST
/api/connection-profiles[/{id}]/test`, kind `ipmi`): one `mc info` (a read command of the
allow-list; `ipmitool` or the built-in client, `infra_ipmi_backend`) at the target, reported as the
step `auth` (RMCP+ session and the read).
Nothing is stored. `502 ipmi_error` names the step; `message` carries no credential material."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from netmon.api.errors import ApiError
from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx
from netmon.infra.ipmi import parse
from netmon.infra.ipmi.runner import IpmiFailed, IpmiSession


def _step(ok: bool, detail: str, ms: int) -> dict[str, Any]:
    return {"step": "auth", "ok": ok, "detail": detail[:300], "ms": ms, "detail_l10n": None}


async def run(host: str, secret: Mapping[str, Any], ctx: ExecCtx) -> dict[str, Any]:
    t0 = time.monotonic()
    sess = IpmiSession()
    sess.apply_ctx(ctx)
    try:
        await sess.open(DeviceRef(0, host, host, "bmc"), secret)
        text = await sess.run("mc")
    except (CollectFailure, IpmiFailed) as exc:
        steps = [_step(False, str(exc), int((time.monotonic() - t0) * 1000))]
        raise ApiError(
            502, "ipmi_error", f"auth: {exc}"[:500], [{"step": "auth", "steps": steps}]
        ) from None
    finally:
        await sess.close()
    info = {k: v for k, v in parse.mc(text)[0].items() if k != "key"}
    ms = int((time.monotonic() - t0) * 1000)
    detail = f"IPMI {info.get('ipmi_version') or '?'}, firmware {info.get('firmware') or '?'}"
    return {
        "ok": True,
        "kind": "ipmi",
        "host": host,
        "port": int(secret.get("port") or 623),
        "ms": ms,
        "steps": [_step(True, detail, ms)],
        "bmc": info,
    }
