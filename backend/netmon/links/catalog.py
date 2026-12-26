"""[1.11 stage B] One template list by device kind (duplications 1-2).

Device templates (schema 1: `match` rules on class / vendor / SNMP, applied once) and service
templates (schema 2: `applies_to.infra_kind`, bound) are offered for a device in one list of one
shape (`TemplateChoice`, api.md § [1.11 stage B] Templates by kind):

- `fits`: schema 1 — one of the template's `match` rules matches the device (its kind's class,
  the identity's vendor / sysObjectID / sysDescr / open ports); schema 2 — `applies_to` names
  the kind's server kind (or the template has no `applies_to`: any kind).
- `recommended`: schema 1 — the best match (the template discovery would suggest for this kind:
  the highest priority, as `templates.builtin.suggest`); schema 2 — `applies_to` names the kind.
- `why`: the reasons, as codes (`kind`, `vendor`, `vendor_oid`, `system_description`,
  `open_ports`, `snmp`, `generic`, `best_match`, `any_kind`).

A schema-2 template is listed only while its area toggle (`requires.feature`) is ON — exactly
the rule of `GET /api/device-templates` — so with every toggle OFF only device templates are
offered. Pure but for the link rows read by the caller."""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping
from typing import Any

from netmon.links import kind as kind_svc

RULE_REASONS = (
    ("device_classes", "kind"),
    ("vendors", "vendor"),
    ("enterprises", "vendor_oid"),
    ("sys_object_id_prefixes", "vendor_oid"),
    ("sys_descr_regex", "system_description"),
    ("any_open_ports", "open_ports"),
    ("requires_snmp", "snmp"),
)


def device_facts(device_kind: str, identity: Mapping[str, Any] | None) -> dict[str, Any]:
    """The inputs of the schema-1 `match` rules for a device of `device_kind`: the kind's class
    and what discovery found (a device never identified: SNMP is not ruled out)."""
    ident = identity if isinstance(identity, Mapping) else {}
    return {
        "device_class": kind_svc.legacy_of(device_kind)[1],
        "vendor": ident.get("vendor"),
        "snmp_ok": bool(ident.get("snmp_ok")) if identity else True,
        "open_ports": [int(p) for p in ident.get("open_ports") or [] if isinstance(p, int)],
        "sys_object_id": ident.get("sys_object_id"),
        "sys_descr": ident.get("sys_descr"),
    }


def _rule_reasons(rule: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    for key, code in RULE_REASONS:
        if rule.get(key) and code not in out:
            out.append(code)
    return out or ["generic"]


def schema1_fit(template: Mapping[str, Any], facts: Mapping[str, Any]) -> list[str] | None:
    """The reasons of the first matching rule; None when no rule matches."""
    from netmon.templates.builtin import rule_matches

    for rule in template.get("match") or []:
        if rule_matches(rule, **facts):
            return _rule_reasons(rule)
    return None


def best_schema1(templates: Iterable[Mapping[str, Any]], facts: Mapping[str, Any]) -> str | None:
    """The highest-priority matching template (the registry's order), as discovery suggests."""
    for t in templates:
        if schema1_fit(t, facts) is not None:
            return str(t["id"])
    return None


def _links_of(links: Iterable[Mapping[str, Any]], template_id: str) -> list[dict[str, Any]]:
    return [
        {
            "link_id": int(x["id"]),
            "instance_key": str(x["instance_key"] or ""),
            "state": str(x["state"]),
        }
        for x in links
        if x["template_id"] == template_id
    ]


def _schema1_item(
    t: Mapping[str, Any],
    reasons: list[str] | None,
    best: bool,
    links: list[dict[str, Any]],
) -> dict[str, Any]:
    why = list(reasons or [])
    if best:
        why.insert(0, "best_match")
    return {
        "id": str(t["id"]),
        "schema": 1,
        "name": copy.deepcopy(t.get("name")),
        "description": copy.deepcopy(t.get("description")),
        "vendor": t.get("vendor"),
        "version": int(t.get("version") or 1),
        "source": t.get("source"),
        "fits": reasons is not None,
        "recommended": best,
        "why": why,
        "requires": {"snmp": bool(t.get("requires_snmp")), "source": None, "feature": None},
        "applies_to": None,
        "links": links,
        "link": "apply",
        "params_required": False,
    }


def schema2_fit(template: Mapping[str, Any], device_kind: str) -> tuple[bool, bool, list[str]]:
    """(fits, recommended, why) of a service template for a device of `device_kind`."""
    applies = list((template.get("applies_to") or {}).get("infra_kind") or [])
    if not applies:
        return True, False, ["any_kind"]
    infra = kind_svc.legacy_of(device_kind)[0]
    if infra is not None and infra in applies:
        return True, True, ["kind"]
    return False, False, []


def _params_required(t: Mapping[str, Any]) -> bool:
    return any(bool(p.get("required")) and p.get("default") is None for p in t.get("params") or [])


def _schema2_item(
    t: Mapping[str, Any], device_kind: str, links: list[dict[str, Any]]
) -> dict[str, Any]:
    fits, rec, why = schema2_fit(t, device_kind)
    req = t.get("requires") or {}
    return {
        "id": str(t["id"]),
        "schema": 2,
        "name": copy.deepcopy(t.get("name")),
        "description": copy.deepcopy(t.get("description")),
        "vendor": t.get("vendor"),
        "version": int(t.get("version") or 1),
        "source": t.get("source"),
        "fits": fits,
        "recommended": rec,
        "why": why,
        "requires": {"snmp": False, "source": req.get("source"), "feature": req.get("feature")},
        "applies_to": copy.deepcopy(t.get("applies_to")),
        "links": links,
        "link": "bind",
        "params_required": _params_required(t),
    }


def choices(
    *,
    device_kind: str,
    identity: Mapping[str, Any] | None,
    schema1: list[Mapping[str, Any]],
    schema2: list[Mapping[str, Any]],
    links: list[Mapping[str, Any]],
    include_all: bool = False,
) -> list[dict[str, Any]]:
    """`TemplateChoice` items: recommended first, then the other fitting ones, then (with
    `include_all`) the rest; within each, schema 1 in registry order, then schema 2 by id.
    `schema2` holds only the service templates whose area is ON (the caller filters)."""
    facts = device_facts(device_kind, identity)
    best = best_schema1(schema1, facts)
    items: list[dict[str, Any]] = []
    for t in schema1:
        reasons = schema1_fit(t, facts)
        items.append(_schema1_item(t, reasons, best == t["id"], _links_of(links, str(t["id"]))))
    for t in sorted(schema2, key=lambda x: str(x["id"])):
        items.append(_schema2_item(t, device_kind, _links_of(links, str(t["id"]))))
    if not include_all:
        items = [i for i in items if i["fits"]]
    rank = {id(i): (0 if i["recommended"] else 1 if i["fits"] else 2) for i in items}
    return sorted(items, key=lambda i: rank[id(i)])
