"""[infra-S6] S6-02 the `dns` probe (architecture § IT.11.3).

One query (dnspython) **to the device's own host as the DNS server**: the host's addresses are
egress-checked (request time and again right before the query); UDP first, TCP when the answer
is truncated; on no answer from one address (timeout, refused) the next checked address is
asked. Rows: `rcode` (text), `answers` (≤ 32 record texts as a JSON array text), `ms`.
Collector code: no database."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from netmon.infra.probe import tcp
from netmon.infra.probe.tcp import ProbeError

PORT = 53
RTYPES = ("A", "AAAA", "MX", "SRV", "TXT", "CNAME")
ANSWERS_MAX = 32
NAME_RE = re.compile(
    r"^(?=.{1,253}$)(?:_?[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*"
    r"_?[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.?$"
)


def valid_name(name: Any) -> bool:
    return isinstance(name, str) and bool(NAME_RE.match(name))


async def probe(host: str, name: str, rtype: str, timeout: float, max_bytes: int) -> dict[str, Any]:
    import dns.asyncquery
    import dns.exception
    import dns.flags
    import dns.message
    import dns.rcode
    import dns.rdatatype

    if not valid_name(name) or rtype not in RTYPES:
        raise ProbeError("protocol", "refused", "invalid DNS question")
    addrs = await tcp.addresses(host, PORT, timeout=timeout)  # connect time: checked again
    q = dns.message.make_query(name, dns.rdatatype.from_text(rtype))
    last: ProbeError | None = None
    for addr in addrs:
        where = addr.split("%", 1)[0]
        started = time.monotonic()
        try:
            resp = await dns.asyncquery.udp(
                q, where, timeout=timeout, port=PORT, ignore_trailing=True
            )
            if resp.flags & dns.flags.TC:
                resp = await dns.asyncquery.tcp(q, where, timeout=timeout, port=PORT)
        except dns.exception.Timeout:
            last = ProbeError("connect", "timeout", "the DNS server did not answer")
            continue
        except ConnectionRefusedError:
            last = ProbeError("connect", "refused", "the DNS server refused the query")
            continue
        except (OSError, dns.exception.DNSException) as exc:
            last = ProbeError(
                "protocol", "protocol", f"the DNS answer cannot be read ({type(exc).__name__})"
            )
            continue
        ms = int((time.monotonic() - started) * 1000)
        answers: list[str] = []
        size = 0
        for rrset in resp.answer:
            for rd in rrset:
                text = rd.to_text()
                size += len(text)
                if len(answers) < ANSWERS_MAX and size <= max_bytes:
                    answers.append(text)
        return {
            "rcode": dns.rcode.to_text(resp.rcode()),
            "answers": json.dumps(answers, ensure_ascii=False),
            "ms": ms,
        }
    raise last or ProbeError("connect", "refused", "no address to ask")
