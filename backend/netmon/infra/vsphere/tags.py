"""[infra-S1] vSphere tags of VMs (architecture § IT.6.4 "Tags").

Every `infra_vsphere_tags_interval_s` the tags and their attached VM objects are listed over the
tagging REST endpoints, through the F0 egress-guarded httpx client with the credential's TLS
(`kinds.tlspin.client`: verify / CA / pin checked before any byte, redirects off). Two endpoint
families are tried (which one a version answers is **unverified**): `/api/…` (vSphere 7.0 U2+)
and `/rest/com/vmware/cis/…` (older, and what vcsim v0.56.2 serves). The REST session is opened
and closed for every read. A failure is never a collection error: the delta says
`tags_available: false`.

Result: `vm ref → ["name1", "name2"]` (≤ 32 names of ≤ 128 characters, sorted) — the `tags`
attribute of VMs (an array, reading S1-F1)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx

from netmon.infra.kinds import tlspin

MAX_TAGS = 32
HEADER = "vmware-api-session-id"
TIMEOUT_S = 30.0


class TagsUnavailable(Exception):
    pass


def _host(host: str) -> str:
    h = host.strip().strip("[]")
    return f"[{h}]" if ":" in h else h


async def _api(c: httpx.AsyncClient, auth: tuple[str, str]) -> dict[str, list[str]] | None:
    """`/api` family; None when the server does not have it (404)."""
    r = await c.post("/api/session", auth=auth)
    if r.status_code == 404:
        return None
    if r.status_code not in (200, 201):
        raise TagsUnavailable(f"tagging session: HTTP {r.status_code}")
    h = {HEADER: str(r.json())}
    try:
        ids = (await c.get("/api/cis/tagging/tag", headers=h)).raise_for_status().json()
        if not ids:
            return {}
        names = {}
        for tid in ids:
            d = (await c.get(f"/api/cis/tagging/tag/{tid}", headers=h)).raise_for_status().json()
            names[tid] = str(d.get("name") or tid)
        assoc = (
            (
                await c.post(
                    "/api/cis/tagging/tag-association",
                    params={"action": "list-attached-objects-on-tags"},
                    json={"tag_ids": list(ids)},
                    headers=h,
                )
            )
            .raise_for_status()
            .json()
        )
    finally:
        await c.delete("/api/session", headers=h)
    return _by_vm(assoc, names)


async def _rest(c: httpx.AsyncClient, auth: tuple[str, str]) -> dict[str, list[str]]:
    base = "/rest/com/vmware/cis"
    r = await c.post(f"{base}/session", auth=auth)
    if r.status_code != 200:
        raise TagsUnavailable(f"tagging session: HTTP {r.status_code}")
    h = {HEADER: str(r.json()["value"])}
    try:
        ids = (await c.get(f"{base}/tagging/tag", headers=h)).raise_for_status().json()["value"]
        if not ids:
            return {}
        names = {}
        for tid in ids:
            d = (await c.get(f"{base}/tagging/tag/id:{tid}", headers=h)).raise_for_status()
            names[tid] = str(d.json()["value"].get("name") or tid)
        assoc = (
            (
                await c.post(
                    f"{base}/tagging/tag-association",
                    params={"~action": "list-attached-objects-on-tags"},
                    json={"tag_ids": list(ids)},
                    headers=h,
                )
            )
            .raise_for_status()
            .json()["value"]
        )
    finally:
        await c.delete(f"{base}/session", headers=h)
    return _by_vm(assoc, names)


def _by_vm(assoc: Any, names: Mapping[str, str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for a in assoc or []:
        name = names.get(a.get("tag_id"))
        if name is None:
            continue
        for obj in a.get("object_ids") or []:
            if obj.get("type") == "VirtualMachine" and obj.get("id"):
                out.setdefault(str(obj["id"]), []).append(name)
    return out


def joined(by_vm: Mapping[str, list[str]]) -> dict[str, list[str]]:
    return {ref: sorted({x[:128] for x in n})[:MAX_TAGS] for ref, n in by_vm.items()}


async def read(host: str, secret: Mapping[str, Any]) -> dict[str, list[str]]:
    """`vm ref → tags` (raises `TagsUnavailable`; the caller reports `tags_available: false`)."""
    s = dict(secret)
    port = int(s.get("port") or 443)
    auth = (str(s.get("username") or ""), str(s.get("password") or ""))
    try:
        async with tlspin.client(
            s,
            base_url=f"https://{_host(host)}:{port}",
            follow_redirects=False,
            trust_env=False,
            timeout=TIMEOUT_S,
        ) as c:
            found = await _api(c, auth)
            if found is None:
                found = await _rest(c, auth)
    except TagsUnavailable:
        raise
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise TagsUnavailable(f"{type(exc).__name__}: {exc}"[:300]) from None
    return joined(found)
