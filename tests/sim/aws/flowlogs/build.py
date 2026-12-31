"""Fixture builders of the 1.10.0 VPC Flow Logs tests (docs/architecture.md § 15.2.16).

The objects are generated (not stored) because their key times and record times must lie
inside the test's lookback window: default v2 and custom v5 (`flow-direction`) gzip text
objects, plain and Hive keys, daily or hourly partitions, a Parquet magic file, a gzip bomb,
wrong field-count lines and NODATA / SKIPDATA lines."""

from __future__ import annotations

import gzip
import io
import secrets
from datetime import UTC, datetime

DEFAULT_V2 = ("version account-id interface-id srcaddr dstaddr srcport dstport protocol packets "
              "bytes start end action log-status")
CUSTOM_V5 = ("version vpc-id subnet-id instance-id interface-id account-id type srcaddr dstaddr "
             "srcport dstport pkt-srcaddr pkt-dstaddr protocol bytes packets start end action "
             "tcp-flags log-status flow-direction traffic-path")


def gz(text: str) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as f:
        f.write(text.encode())
    return buf.getvalue()


def obj(lines: list[str], header: str = DEFAULT_V2) -> bytes:
    return gz(header + "\n" + "\n".join(lines) + "\n")


def v2(eni: str, src: str, dst: str, sport: int, dport: int, proto: int, packets: int,
       nbytes: int, start: int, end: int, action: str = "ACCEPT", account: str = "123456789010",
       status: str = "OK") -> str:
    return (f"2 {account} {eni} {src} {dst} {sport} {dport} {proto} {packets} {nbytes} {start} {end} "
            f"{action} {status}")


def v5(vpc: str, subnet: str, eni: str, src: str, dst: str, sport: int, dport: int, nbytes: int,
       start: int, end: int, direction: str, action: str = "ACCEPT",
       account: str = "123456789010") -> str:
    return (f"5 {vpc} {subnet} i-0123456789abcdef0 {eni} {account} IPv4 {src} {dst} {sport} {dport} "
            f"{src} {dst} 6 {nbytes} 1 {start} {end} {action} 2 OK {direction} 1")


def nodata(eni: str, start: int) -> str:
    return f"2 123456789010 {eni} - - - - - - - {start} {start + 60} - NODATA"


def skipdata(eni: str, start: int) -> str:
    return f"2 123456789010 {eni} - - - - - - - {start} {start + 60} - SKIPDATA"


def key(prefix: str, account: str, region: str, fl: str, t: datetime, *, hive: bool = False,
        hourly: bool = False, ext: str = ".log.gz") -> str:
    t = t.astimezone(UTC)
    if hive:
        part = (f"{prefix}AWSLogs/aws-account-id={account}/aws-service=vpcflowlogs/aws-region={region}/"
                f"year={t:%Y}/month={t:%m}/day={t:%d}/" + (f"hour={t:%H}/" if hourly else ""))
    else:
        part = f"{prefix}AWSLogs/{account}/vpcflowlogs/{region}/{t:%Y}/{t:%m}/{t:%d}/" + (
            f"{t:%H}/" if hourly else "")
    return f"{part}{account}_vpcflowlogs_{region}_{fl}_{t:%Y%m%dT%H%M}Z_{secrets.token_hex(4)}{ext}"


PARQUET = b"PAR1" + b"\x00" * 64 + b"PAR1"


def bomb(mb: int) -> bytes:
    """A small gzip object that decompresses to `mb` MiB (a header line, then zeros)."""
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as f:
        f.write((DEFAULT_V2 + "\n").encode())
        chunk = b"0" * (1024 * 1024)
        for _ in range(mb):
            f.write(chunk)
    return buf.getvalue()


# ------------------------------------------------- [1.10.0 search] requests vs replies
UDP_PACKET_BYTES = 84  # one heartbeat datagram (the api.md example: 60 packets = 5040 bytes)


def v5x(vpc: str, subnet: str, eni: str, src: str, dst: str, sport: int, dport: int, *,
        start: int, end: int, direction: str, proto: int = 17, packets: int = 1,
        nbytes: int | None = None, action: str = "ACCEPT", tcp_flags: int | None = None,
        instance: str = "i-0123456789abcdef0", account: str = "123456789010") -> str:
    """A CUSTOM_V5 record with every field chosen (v5 above fixes TCP, 1 packet, SYN)."""
    nb = packets * UDP_PACKET_BYTES if nbytes is None else nbytes
    flags = "-" if tcp_flags is None else str(tcp_flags)
    return (f"5 {vpc} {subnet} {instance} {eni} {account} IPv4 {src} {dst} {sport} {dport} "
            f"{src} {dst} {proto} {nb} {packets} {start} {end} {action} {flags} OK {direction} 1")


def status_v5(vpc: str, subnet: str, eni: str, start: int, status: str = "NODATA",
              account: str = "123456789010", seconds: int = 60) -> str:
    """A CUSTOM_V5 NODATA / SKIPDATA line (24 fields; no addresses)."""
    return (f"5 {vpc} {subnet} - {eni} {account} - - - - - - - - - - {start} "
            f"{start + seconds} - - {status} - -")


def heartbeat(eni: str, local: str, remote: str, port: int, proto: int, t0: int, minutes: int,
              req_per_min: int, rep_per_min: list[int], *, vpc: str, subnet: str,
              instance: str = "i-0123456789abcdef0", account: str = "123456789010",
              nodata_at: tuple[int, ...] = (), skipdata_at: tuple[int, ...] = ()) -> list[str]:
    """One minute per record pair at the local ENI: an ingress record `remote:port → local:port`
    (`req_per_min` packets) and an egress reply `local:port → remote:port`
    (`rep_per_min[m]` packets; 0 = no reply record). Minutes in `nodata_at` / `skipdata_at`
    carry a NODATA / SKIPDATA line instead (AWS: no traffic / records skipped)."""
    out: list[str] = []
    for m in range(minutes):
        t = t0 + 60 * m
        if m in nodata_at or m in skipdata_at:
            status = "NODATA" if m in nodata_at else "SKIPDATA"
            out.append(status_v5(vpc, subnet, eni, t, status, account))
            continue
        common = dict(start=t, end=t + 59, proto=proto, instance=instance, account=account)
        out.append(v5x(vpc, subnet, eni, remote, local, port, port, direction="ingress",
                       packets=req_per_min, **common))
        rep = rep_per_min[m]
        if rep:
            out.append(v5x(vpc, subnet, eni, local, remote, port, port, direction="egress",
                           packets=rep, **common))
    return out


def tcp_handshake(eni: str, local: str, client: str, port: int, t0: int, minutes: int, *,
                  vpc: str, subnet: str, unanswered: tuple[int, ...] = (), syn_packets: int = 3,
                  instance: str = "i-0123456789abcdef0",
                  account: str = "123456789010") -> list[str]:
    """One TCP connection attempt per minute from `client:<50000+m>` to `local:port`: an ingress
    SYN record (tcp-flags 2) and, except in the `unanswered` minutes, an egress SYN-ACK record
    (tcp-flags 18)."""
    out: list[str] = []
    for m in range(minutes):
        t = t0 + 60 * m
        cport = 50000 + m
        common = dict(start=t, end=t + 59, proto=6, instance=instance, account=account)
        out.append(v5x(vpc, subnet, eni, client, local, cport, port, direction="ingress",
                       packets=syn_packets, nbytes=60 * syn_packets, tcp_flags=2, **common))
        if m not in unanswered:
            out.append(v5x(vpc, subnet, eni, local, client, port, cport, direction="egress",
                           packets=syn_packets, nbytes=60 * syn_packets, tcp_flags=18, **common))
    return out


SCENARIO_DEFAULTS: dict[str, dict] = {
    # the scope doc's 3343 case: a cluster heartbeat UDP 3343 ↔ 3343, 60 / min both ways, except a
    # 15-minute window with replies [37]*10 + [38]*5 (560 of 900); a NODATA and a SKIPDATA minute
    "heartbeat_3343": {
        "local": "10.0.2.40", "remote": "10.20.0.5", "port": 3343, "proto": 17,
        "minutes": 120, "req_per_min": 60, "rep_per_min": 60, "red_at": 40,
        "red_replies": [37] * 10 + [38] * 5, "nodata_at": [100], "skipdata_at": [101],
    },
    # TCP connection attempts to a local server, a window of SYN without SYN-ACK
    "tcp_syn": {
        "local": "10.0.2.40", "remote": "10.20.0.9", "port": 1433, "minutes": 30,
        "unanswered_at": 10, "unanswered_n": 5, "syn_packets": 3, "nodata_at": [],
        "skipdata_at": [],
    },
    # [1.10.0 search, exposure] public inbound: TCP 3389 (sensitive) from 3 public sources (one
    # accepted, one rejected, one both) plus a private and a CGNAT source that are not public, the
    # accepted attempts answered (egress: not inbound); TCP 443 (not sensitive) from 4 public
    # sources, so the sensitive row comes first although it has fewer sources
    "public_inbound": {
        "local": "10.0.2.40", "port": 3389, "minutes": 10, "packets": 2, "packet_bytes": 60,
        "public": ["203.0.113.10", "198.51.100.20", "192.0.2.30"],
        "rejected": ["198.51.100.20"], "mixed": ["192.0.2.30"],
        "not_public": ["10.20.0.9", "100.64.1.5"],
        "other_port": 443,
        "other_public": ["203.0.113.40", "203.0.113.41", "203.0.113.42", "203.0.113.43"],
        # [1.11 exposure rollup] optional blocked port scan: {"src", "from", "to"} (one REJECT
        # SYN per port in the first minute, the scenario's own ports skipped); None: none
        "scan": None,
    },
}


def public_inbound(eni: str, cfg: dict, t0: int, *, vpc: str, subnet: str,
                   instance: str = "i-0123456789abcdef0",
                   account: str = "123456789010") -> tuple[list[str], list[dict]]:
    """(lines, expected rows) of the `public_inbound` scenario: per minute one ingress TCP SYN
    record from each source to `local:port` (ACCEPT; REJECT for `rejected`; for `mixed`, REJECT in
    odd minutes), an egress SYN-ACK reply to each accepted public one; the `other_port` sources
    ACCEPT. The expected rows are the exposure answer's (sensitive first)."""
    minutes, pk = int(cfg["minutes"]), int(cfg["packets"])
    nb = pk * int(cfg["packet_bytes"])
    local, port, other = cfg["local"], int(cfg["port"]), int(cfg["other_port"])
    out: list[str] = []
    acc = {"packets": 0, "bytes": 0}
    rej = {"packets": 0, "bytes": 0}
    oth = {"packets": 0, "bytes": 0}
    for m in range(minutes):
        t = t0 + 60 * m
        common = dict(start=t, end=t + 59, proto=6, instance=instance, account=account,
                      packets=pk, nbytes=nb)
        for i, src in enumerate([*cfg["public"], *cfg["not_public"]]):
            sport = 40000 + 100 * i + m
            reject = src in cfg["rejected"] or (src in cfg["mixed"] and m % 2 == 1)
            action = "REJECT" if reject else "ACCEPT"
            out.append(v5x(vpc, subnet, eni, src, local, sport, port, direction="ingress",
                           action=action, tcp_flags=2, **common))
            if src in cfg["public"]:
                (rej if reject else acc)["packets"] += pk
                (rej if reject else acc)["bytes"] += nb
            if not reject:
                out.append(v5x(vpc, subnet, eni, local, src, port, sport, direction="egress",
                               tcp_flags=18, **common))
        for i, src in enumerate(cfg["other_public"]):
            out.append(v5x(vpc, subnet, eni, src, local, 41000 + 100 * i + m, other,
                           direction="ingress", tcp_flags=2, **common))
            oth["packets"] += pk
            oth["bytes"] += nb
    scan = cfg.get("scan")
    if scan:
        for p in range(int(scan["from"]), int(scan["to"]) + 1):
            if p in (port, other):
                continue
            out.append(v5x(vpc, subnet, eni, scan["src"], local, 61000, p, direction="ingress",
                           action="REJECT", tcp_flags=2, start=t0, end=t0 + 59, proto=6,
                           instance=instance, account=account, packets=1, nbytes=44))
    n_pub = len(cfg["public"])
    rows = [
        {"eni": eni, "protocol": 6, "port": port, "sensitive": True, "public_sources": n_pub,
         "records": minutes * n_pub, "accept": acc, "reject": rej,
         "not_public": list(cfg["not_public"])},
        {"eni": eni, "protocol": 6, "port": other, "sensitive": False,
         "public_sources": len(cfg["other_public"]),
         "records": minutes * len(cfg["other_public"]), "accept": oth,
         "reject": {"packets": 0, "bytes": 0}, "not_public": []},
    ]
    return out, rows


def scenario(name: str, *, vpc: str, subnet: str, eni: str, end: int,
             instance: str = "i-0123456789abcdef0", account: str = "123456789010",
             **overrides: object) -> tuple[list[str], dict]:
    """(lines, expect): the records of a named scenario ending at `end` (epoch s; minutes start at
    `end − minutes × 60`, floored to the minute) and what the requests-vs-replies chart must show
    (the red / unanswered window and its sums)."""
    cfg = {**SCENARIO_DEFAULTS[name], **overrides}
    minutes = int(cfg["minutes"])
    t0 = (int(end) - minutes * 60) // 60 * 60
    if name == "heartbeat_3343":
        reps = [int(cfg["rep_per_min"])] * minutes
        red = list(cfg["red_replies"])
        at = int(cfg["red_at"])
        for i, v in enumerate(red):
            if at + i < minutes:
                reps[at + i] = int(v)
        lines = heartbeat(eni, cfg["local"], cfg["remote"], int(cfg["port"]), int(cfg["proto"]),
                          t0, minutes, int(cfg["req_per_min"]), reps, vpc=vpc, subnet=subnet,
                          instance=instance, account=account,
                          nodata_at=tuple(cfg["nodata_at"]), skipdata_at=tuple(cfg["skipdata_at"]))
        req = int(cfg["req_per_min"]) * len(red)
        rep = sum(red)
        expect = {"t0": t0, "red": {"start": t0 + 60 * at, "end": t0 + 60 * (at + len(red)),
                                    "req_packets": req, "rep_packets": rep,
                                    "pct": rep * 100 // req if req else 0},
                  "nodata": [t0 + 60 * m for m in cfg["nodata_at"]],
                  "skipdata": [t0 + 60 * m for m in cfg["skipdata_at"]]}
        return lines, expect
    if name == "tcp_syn":
        at, n = int(cfg["unanswered_at"]), int(cfg["unanswered_n"])
        lines = tcp_handshake(eni, cfg["local"], cfg["remote"], int(cfg["port"]), t0, minutes,
                              vpc=vpc, subnet=subnet, unanswered=tuple(range(at, at + n)),
                              syn_packets=int(cfg["syn_packets"]), instance=instance,
                              account=account)
        for m in cfg["nodata_at"]:
            lines.append(status_v5(vpc, subnet, eni, t0 + 60 * int(m), "NODATA", account))
        expect = {"t0": t0, "unanswered": {"start": t0 + 60 * at, "end": t0 + 60 * (at + n),
                                           "syn_unanswered_per_bucket": 1}}
        return lines, expect
    if name == "public_inbound":
        lines, rows = public_inbound(eni, cfg, t0, vpc=vpc, subnet=subnet, instance=instance,
                                     account=account)
        return lines, {"t0": t0, "end": t0 + 60 * minutes, "rows": rows}
    raise ValueError(f"unknown scenario {name}")
