"""[1.10] EC2 query-protocol reader for the inventory: request parameters, guarded XML parsing,
pagination with a configurable page cap, and error mapping. Read-only: the only actions it sends
are the registry's Describe* calls and DescribeRegions (`project.required_actions`).

Transport and signing are NOT here. The caller passes `send(action, params) -> (status, body)`
bound to one (account, region); in the product that is the shared AWS connection (SigV4 through
`netmon.aws`), in tests a stub. This keeps the reader pure enough to test without a network.

XML rules (same as `netmon.aws.awsxml`): no DTD / entity declarations (refused before parsing),
a size cap, namespaces stripped. Error messages from AWS are never stored or logged: only the
error code (an UnauthorizedOperation message can carry an encoded policy document)."""

from __future__ import annotations

import asyncio
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from netmon.cloud.project import TypeSpec

API_VERSION = "2016-11-15"
DEFAULT_MAX_BYTES = (
    64 * 1024 * 1024
)  # per page; the setting `cloud_inventory_max_page_mb` overrides

Send = Callable[[str, dict[str, str]], Awaitable[tuple[int, bytes]]]

ACCESS_CODES = frozenset(
    {"UnauthorizedOperation", "AccessDenied", "AccessDeniedException", "AuthFailure"}
)
THROTTLE_CODES = frozenset(
    {"RequestLimitExceeded", "Throttling", "ThrottlingException", "TooManyRequestsException"}
)
OPTIN_CODES = frozenset({"OptInRequired"})

# containers whose children are list items but whose tag does not end in "Set"
_LIST_TAGS = frozenset({"transitGatewayAttachments", "securityGroupInfo"})


class XmlError(ValueError):
    pass


class Ec2Error(Exception):
    """An AWS error answer. `code` is AWS's code; `kind` is access / throttle / optin / other."""

    def __init__(self, action: str, status: int, code: str):
        super().__init__(f"{action}: {code} (HTTP {status})")
        self.action, self.status, self.code = action, status, code
        if code in ACCESS_CODES:
            self.kind = "access"
        elif code in THROTTLE_CODES or status == 503:
            self.kind = "throttle"
        elif code in OPTIN_CODES:
            self.kind = "optin"
        else:
            self.kind = "other"


def parse(raw: bytes | str | None, *, max_bytes: int = DEFAULT_MAX_BYTES) -> ET.Element:
    if raw is None:
        raise XmlError("empty response")
    data = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
    if max_bytes > 0 and len(data) > max_bytes:
        raise XmlError("response too large")
    text = data.decode("utf-8", "replace")
    upper = text.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise XmlError("DTD / entity declarations are not accepted")
    try:
        root = ET.fromstring(text)  # noqa: S314 - guarded above (no DTD / entities)
    except ET.ParseError as exc:
        raise XmlError(f"malformed XML ({exc})") from None
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def xml_to_obj(el: ET.Element) -> Any:
    """Element → str (leaf), list (a `...Set` or an `<item>` list) or dict (lowerCamel keys)."""
    children = list(el)
    is_list = (
        el.tag.endswith("Set")
        or el.tag in _LIST_TAGS
        or (children and all(c.tag == "item" for c in children))
    )
    if is_list:
        return [xml_to_obj(c) for c in children]
    if not children:
        return (el.text or "").strip()
    return {c.tag: xml_to_obj(c) for c in children}


def items_at(obj: Any, path: tuple[str, ...]) -> list[dict[str, Any]]:
    """Follow `path` from a response; "*" flattens a list (DescribeInstances reservations)."""
    cur: list[Any] = [obj]
    for p in path:
        nxt: list[Any] = []
        for c in cur:
            if p == "*":
                nxt.extend(c if isinstance(c, list) else [])
            elif isinstance(c, dict) and c.get(p) is not None:
                nxt.append(c[p])
        cur = nxt
    out: list[Any] = []
    for c in cur:
        out.extend(c if isinstance(c, list) else [c])
    return [x for x in out if isinstance(x, dict)]


def error_code(root: ET.Element) -> str | None:
    el = root.find("./Errors/Error/Code")
    if el is None:
        el = root.find("./Error/Code")
    if el is None:
        return None
    return (el.text or "").strip() or None


def params_for(
    action: str,
    *,
    max_results: int | None = None,
    next_token: str | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    p = {"Action": action, "Version": API_VERSION}
    if max_results:
        p["MaxResults"] = str(max_results)
    if next_token:
        p["NextToken"] = next_token
    if extra:
        p.update(extra)
    return p


async def call(
    send: Send,
    action: str,
    params: dict[str, str],
    *,
    retries: int = 3,
    backoff_s: float = 1.0,
    max_bytes: int = DEFAULT_MAX_BYTES,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> Any:
    """One request, retried on throttling with exponential backoff; returns the parsed root."""
    attempt = 0
    while True:
        status, body = await send(action, params)
        root = parse(body, max_bytes=max_bytes)
        if 200 <= status < 300:
            return xml_to_obj(root)
        err = Ec2Error(action, status, error_code(root) or f"HTTP{status}")
        if err.kind == "throttle" and attempt < retries:
            await sleep(backoff_s * (2**attempt))
            attempt += 1
            continue
        raise err


@dataclass
class PageResult:
    items: list[dict[str, Any]] = field(default_factory=list)
    pages: int = 0
    truncated: bool = False


async def describe_all(
    send: Send, spec: TypeSpec, *, max_pages: int = 200, **kw: Any
) -> PageResult:
    """Every page of one Describe call. `max_pages` is the setting `cloud_inventory_max_pages`
    (0 = no limit); when it stops early the result is `truncated` (never treated as deletions).
    A call that is not paginated (`spec.paginated` False, e.g. DescribeVpnConnections) is sent
    once without MaxResults / NextToken: AWS refuses parameters a call does not define."""
    res = PageResult()
    token: str | None = None
    action = spec.action.split(":", 1)[1]
    size = spec.page_size if spec.paginated else None
    while True:
        obj = await call(send, action, params_for(action, max_results=size, next_token=token), **kw)
        res.pages += 1
        res.items.extend(items_at(obj, spec.item_path))
        token = (obj.get("nextToken") or None) if isinstance(obj, dict) else None
        if not token or not spec.paginated:
            return res
        if max_pages > 0 and res.pages >= max_pages:
            res.truncated = True
            return res


async def enabled_regions(send: Send, **kw: Any) -> list[str]:
    """`ec2:DescribeRegions` without AllRegions → the regions enabled for the account, sorted."""
    obj = await call(send, "DescribeRegions", params_for("DescribeRegions"), **kw)
    return sorted(
        {str(r.get("regionName")) for r in items_at(obj, ("regionInfo",)) if r.get("regionName")}
    )
