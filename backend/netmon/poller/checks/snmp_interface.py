"""IF-MIB interface traffic with counter delta / wrap handling."""

from __future__ import annotations

import logging
import time
from typing import Any

from netmon.poller.snmp_client import SnmpError, as_text, snmp_get, snmp_walk, walk_to_index
from netmon.poller.types import CheckContext, CheckResult
from netmon.services.if_identity import matches, resolve, stored_name

IF_SPEED = "1.3.6.1.2.1.2.2.1.5"
IF_OPER = "1.3.6.1.2.1.2.2.1.8"
IF_IN_OCTETS = "1.3.6.1.2.1.2.2.1.10"
IF_IN_ERRORS = "1.3.6.1.2.1.2.2.1.14"
IF_OUT_OCTETS = "1.3.6.1.2.1.2.2.1.16"
IF_OUT_ERRORS = "1.3.6.1.2.1.2.2.1.20"
IF_HC_IN = "1.3.6.1.2.1.31.1.1.1.6"
IF_HC_OUT = "1.3.6.1.2.1.31.1.1.1.10"
IF_HIGH_SPEED = "1.3.6.1.2.1.31.1.1.1.15"

WRAP32 = 2**32
# [1.10 fix] the status message of a 32-bit poll whose rate may hide more than one wrap
WRAP_MESSAGE = (
    "32-bit counters wrap faster than the poll interval at this speed, so no traffic rate is "
    "shown; use SNMP v2c/v3 (64-bit counters) or a shorter interval"
)


def wrap_unsafe(speed_bps: float | None, dt: float) -> bool:
    """[1.10 fix] A 32-bit octet counter can wrap more than once in `dt` seconds at this speed
    (line rate x dt > 2^32 octets): a delta then cannot tell how often it wrapped. Unknown
    speed: False (today's behaviour)."""
    return bool(speed_bps) and dt > 0 and float(speed_bps) / 8.0 * dt > WRAP32  # type: ignore[arg-type]


def counter_delta(prev: int, cur: int, hc: bool) -> int | None:
    """Delta between two counter readings. None = counter reset (skip this rate)."""
    d = cur - prev
    if d >= 0:
        return d
    if not hc:
        return d + WRAP32
    return None


def compute_rates(
    state: dict[str, Any],
    now: float,
    counters: dict[str, int],
    hc: bool,
    speed_bps: float | None,
) -> tuple[dict[str, float | None], dict[str, Any]]:
    """counters: in_octets, out_octets, in_errors, out_errors. Returns (values, new_state)."""
    # [1.10 fix] counter_bits: the counter width in use, visible in the state (64 = ifHC*)
    new_state = {"t": now, "hc": hc, "counter_bits": 64 if hc else 32, **counters}
    values: dict[str, float | None] = {}
    if not state or "t" not in state or state.get("hc") != hc:
        return values, new_state
    dt = now - float(state["t"])
    if dt <= 0:
        return values, new_state
    for key, chan, mult in (
        ("in_octets", "in_bps", 8.0),
        ("out_octets", "out_bps", 8.0),
        ("in_errors", "in_errors_ps", 1.0),
        ("out_errors", "out_errors_ps", 1.0),
    ):
        prev, cur = state.get(key), counters.get(key)
        if prev is None or cur is None:
            continue
        # error counters are always Counter32
        d = counter_delta(int(prev), int(cur), hc if key.endswith("octets") else False)
        if d is None:
            continue
        values[chan] = d * mult / dt
    if speed_bps:
        for src, dst in (("in_bps", "in_util_pct"), ("out_bps", "out_util_pct")):
            if values.get(src) is not None:
                values[dst] = round(values[src] / speed_bps * 100.0, 3)  # type: ignore[operator]
    for k in ("in_bps", "out_bps", "in_errors_ps", "out_errors_ps"):
        if values.get(k) is not None:
            values[k] = round(values[k], 3)  # type: ignore[arg-type]
    return values, new_state


IF_DESCR = "1.3.6.1.2.1.2.2.1.2"
IF_NAME = "1.3.6.1.2.1.31.1.1.1.1"
# [1.10 fix] poller state: "<ifIndex>|<name answered there>" when the stored name was not found
# uniquely, so the name columns are walked again only when the device changes
MISS_KEY = "if_name_miss"
# [1.11] poller state: the ifIndex the stored name moved to when the re-point was refused
# (another sensor of the template link holds that interface's item key; poller.processor).
# Informational: the names are walked again at every poll until the re-point is possible.
BLOCKED_KEY = "if_repoint_blocked"


def blocked_message(name: object, new_index: object, old_index: object) -> str:
    """[1.11] The status message of a sensor whose re-point was refused (see BLOCKED_KEY)."""
    return (
        f"Interface {name} is now ifIndex {new_index} on the device, but another sensor of the "
        f"template link holds that ifIndex: this sensor stays on ifIndex {old_index} (no "
        f"value until the other sensor moves or interface discovery re-points them)"
    )


log = logging.getLogger("netmon.poller.snmp_interface")


async def _read(
    ctx: CheckContext, idx: int
) -> tuple[dict[str, Any], dict[str, Any], SnmpError | None]:
    """(ifTable values incl. ifDescr, ifXTable values incl. ifName ({} on v1 / no ifXTable),
    the error of the ifXTable request when it failed twice)."""
    vals = await snmp_get(
        ctx.host,
        ctx.snmp,
        [
            f"{IF_OPER}.{idx}",
            f"{IF_IN_ERRORS}.{idx}",
            f"{IF_OUT_ERRORS}.{idx}",
            f"{IF_SPEED}.{idx}",
            f"{IF_DESCR}.{idx}",
        ],
    )
    hc_vals: dict[str, Any] = {}
    hc_error: SnmpError | None = None
    if vals.get(f"{IF_OPER}.{idx}") is not None and ctx.snmp.get("version") != "v1":
        oids = [f"{IF_HC_IN}.{idx}", f"{IF_HC_OUT}.{idx}", f"{IF_HIGH_SPEED}.{idx}"]
        for _ in range(2):  # [1.10 fix] one retry: a lost answer must not mean "32-bit"
            try:
                hc_vals = await snmp_get(ctx.host, ctx.snmp, [*oids, f"{IF_NAME}.{idx}"])
                hc_error = None
                break
            except SnmpError as exc:
                hc_vals, hc_error = {}, exc
    return vals, hc_vals, hc_error


async def _names(ctx: CheckContext) -> dict[int, tuple[str, str]]:
    """ifIndex -> (ifName, ifDescr) of every interface (two walks; only on a name mismatch)."""

    async def col(oid: str) -> dict[str, Any]:
        return walk_to_index(await snmp_walk(ctx.host, ctx.snmp, oid), oid)

    descr = await col(IF_DESCR)
    names: dict[str, Any] = {}
    if ctx.snmp.get("version") != "v1":
        try:
            names = await col(IF_NAME)
        except SnmpError:
            names = {}
    out: dict[int, tuple[str, str]] = {}
    for k in set(descr) | set(names):
        if k.isdigit():
            out[int(k)] = (as_text(names.get(k)), as_text(descr.get(k)))
    return out


async def run(ctx: CheckContext) -> CheckResult:
    idx = int(ctx.config["if_index"])
    wanted = stored_name(ctx.config)
    state = ctx.state or {}
    new_index: int | None = None
    walked: dict[int, tuple[str, str]] | None = None
    try:
        vals, hc_vals, hc_error = await _read(ctx, idx)
        present = vals.get(f"{IF_OPER}.{idx}") is not None
        here = (as_text(hc_vals.get(f"{IF_NAME}.{idx}")), as_text(vals.get(f"{IF_DESCR}.{idx}")))
        # [1.10 fix] the port at the stored ifIndex is not the sensor's port any more (renumbered
        # by the device): find the stored name; one interface answers it -> re-point
        # (a port answering neither ifName nor ifDescr cannot be told apart: kept as it is)
        known = not present or any(here)
        moved = bool(wanted) and known and not (present and matches(wanted, *here))
        if not moved:
            state = {k: v for k, v in state.items() if k not in (MISS_KEY, BLOCKED_KEY)}
        else:
            seen = f"{idx}|{here[0] or here[1]}" if present else f"{idx}|"
            if state.get(MISS_KEY) != seen:
                walked = await _names(ctx)
                found = resolve(wanted, walked)
                if found is not None and found != idx:
                    log.info(
                        "sensor %s: interface %r renumbered by the device, ifIndex %s -> %s",
                        ctx.sensor_id,
                        wanted,
                        idx,
                        found,
                    )
                    new_index, idx = found, found
                    state = {}  # another counter: a new baseline (no bogus rate)
                    vals, hc_vals, hc_error = await _read(ctx, idx)
                else:
                    state = {k: v for k, v in state.items() if k != BLOCKED_KEY}
                    state = {**state, MISS_KEY: seen}
        if vals.get(f"{IF_OPER}.{idx}") is None:
            return CheckResult(False, f"Interface {idx} not found")
        if hc_error is not None and state.get("hc") is True:
            # [1.10 fix] a sensor on 64-bit counters stays on them: a failed ifHC* request is a
            # failed poll (the baseline is kept), never a silent switch to 32-bit counters
            return CheckResult(False, f"SNMP: 64-bit counters (ifHC*) not answered: {hc_error}")
        hc_in, hc_out = hc_vals.get(f"{IF_HC_IN}.{idx}"), hc_vals.get(f"{IF_HC_OUT}.{idx}")
        hc = False
        if isinstance(hc_in, int) and isinstance(hc_out, int):
            hc = True
            in_oct, out_oct = hc_in, hc_out
        else:
            lo = await snmp_get(
                ctx.host, ctx.snmp, [f"{IF_IN_OCTETS}.{idx}", f"{IF_OUT_OCTETS}.{idx}"]
            )
            in_oct, out_oct = lo.get(f"{IF_IN_OCTETS}.{idx}"), lo.get(f"{IF_OUT_OCTETS}.{idx}")
    except SnmpError as exc:
        return CheckResult(False, f"SNMP: {exc}")
    now = ctx.now if ctx.now is not None else time.time()
    oper = vals.get(f"{IF_OPER}.{idx}")
    override = ctx.config.get("speed_bps_override")
    if override:
        speed: float | None = float(override)
    else:
        high = hc_vals.get(f"{IF_HIGH_SPEED}.{idx}")
        low = vals.get(f"{IF_SPEED}.{idx}")
        speed = (
            float(high) * 1e6
            if isinstance(high, int) and high > 0
            else (float(low) if isinstance(low, int) and low > 0 else None)
        )
    counters: dict[str, int] = {}
    for key, v in (
        ("in_octets", in_oct),
        ("out_octets", out_oct),
        ("in_errors", vals.get(f"{IF_IN_ERRORS}.{idx}")),
        ("out_errors", vals.get(f"{IF_OUT_ERRORS}.{idx}")),
    ):
        if isinstance(v, int):
            counters[key] = v
    values, new_state = compute_rates(state, now, counters, hc, speed)
    message = ""
    if not hc and state.get("hc") is False and "t" in state:
        if wrap_unsafe(speed, now - float(state["t"])):
            # [1.10 fix] the delta may hide several wraps: no rate rather than a wrong one
            for k in ("in_bps", "out_bps", "in_util_pct", "out_util_pct"):
                values.pop(k, None)
            message = WRAP_MESSAGE
    if MISS_KEY in state:
        new_state[MISS_KEY] = state[MISS_KEY]
    if isinstance(oper, int):
        values["oper_status"] = float(oper)
    if new_index is not None:
        return CheckResult(
            True,
            f"Interface {wanted} renumbered by the device: now ifIndex {new_index}",
            values,
            new_state=new_state,
            config_update={"if_index": new_index},
            if_names=walked,  # [1.11] a swap / cycle is re-pointed device-wide (if_repoint)
        )
    return CheckResult(True, message, values, new_state=new_state)
