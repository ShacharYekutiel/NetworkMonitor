"""[1.11 stage B] One device-kind field (owner decision H8): `devices.kind`.

Before 1.11 a device's kind lived in two fields that did not talk: `identity.device_class` (what
discovery found: router, switch, access_point, printer, nas, server, workstation, unknown) and
`devices.infra_kind` (server, hypervisor, vm, storage, bmc, service; NULL = a network device).
`devices.kind` is the one field, `devices.kind_source` says who decided it:

- `discovery`: derived from the two old fields (`derive`); discovery (identify, the import of a
  discovery result, the port inventory's class detection) keeps it current;
- `infra`: set through `infra_kind` by a 1.10 path (device form, binding answer, vSphere / AD /
  cluster / Exchange / SharePoint flows) or migrated from it: the kind is `infra_kind`;
  discovery never changes it (as it never changed `infra_kind` in 1.10);
- `manual`: chosen on `PUT /api/devices/{id}/kind`. The manual value wins: discovery never
  changes it, and both old fields are written from it (dual-write, `legacy_of`) so every 1.10
  code path, and a downgrade, sees it: `infra_kind` always, `identity.device_class` when the
  device has an identity (a device never identified keeps its detected class for the port
  inventory). A re-identify keeps the manual class in the identity.

`kind_detected` is what discovery itself last found (the class mapping only), NULL before the
device was ever identified.

The ORM hook (`install`, at import) keeps `kind` in step when a 1.10 path writes `infra_kind` or
`identity` through the ORM (every 1.10 writer does); it writes only the new columns, except for a
`manual` kind, whose class it writes back into a new identity. Pure functions besides the hook;
nothing here reads a monitored system."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

KINDS: tuple[str, ...] = (
    "router",
    "switch",
    "access_point",
    "firewall",
    "printer",
    "nas",
    "server",
    "workstation",
    "hypervisor",
    "vm",
    "storage",
    "bmc",
    "service",
    "unknown",
)
SOURCES: tuple[str, ...] = ("discovery", "infra", "manual")
DEVICE_CLASSES: tuple[str, ...] = (
    "router", "switch", "access_point", "printer", "nas", "server", "workstation", "unknown",
)  # fmt: skip
INFRA_KINDS: tuple[str, ...] = ("server", "hypervisor", "vm", "storage", "bmc", "service")
# vendors (discovery's vendor slugs) whose "router" is a firewall
FIREWALL_VENDORS: frozenset[str] = frozenset(
    {"fortinet", "paloalto", "checkpoint", "pfsense", "opnsense"}
)
# kind -> (infra_kind, identity.device_class): the dual-write of a manual kind
LEGACY: dict[str, tuple[str | None, str]] = {
    "router": (None, "router"),
    "switch": (None, "switch"),
    "access_point": (None, "access_point"),
    "firewall": (None, "router"),
    "printer": (None, "printer"),
    "nas": (None, "nas"),
    "server": ("server", "server"),
    "workstation": (None, "workstation"),
    "hypervisor": ("hypervisor", "server"),
    "vm": ("vm", "server"),
    "storage": ("storage", "nas"),
    "bmc": ("bmc", "unknown"),
    "service": ("service", "unknown"),
    "unknown": (None, "unknown"),
}
# infra_kind -> the discovered classes that agree with it (unknown / none always agree)
COMPATIBLE: dict[str, frozenset[str]] = {
    "server": frozenset({"server"}),
    "hypervisor": frozenset({"server"}),
    "vm": frozenset({"server", "workstation"}),
    "storage": frozenset({"nas", "server"}),
    "bmc": frozenset(),
    "service": frozenset(),
}


def legacy_of(kind: str) -> tuple[str | None, str]:
    """(infra_kind, device_class) a manual kind writes into the old fields."""
    return LEGACY.get(kind, (None, "unknown"))


def class_kind(device_class: Any, vendor: Any = None) -> str | None:
    """The kind of a discovered class (None: no class known). A router of a firewall vendor is
    a firewall; a value outside the class list is `unknown`."""
    if device_class is None:
        return None
    cls = str(device_class)
    if cls not in DEVICE_CLASSES:
        return "unknown"
    if cls == "router" and str(vendor or "").lower() in FIREWALL_VENDORS:
        return "firewall"
    return cls


def discovered(identity: Mapping[str, Any] | None, detected_class: str | None = None) -> str | None:
    """What discovery found: the identity's class (and vendor), else the port inventory's
    detected class; None when the device was never classified."""
    if isinstance(identity, Mapping):
        return class_kind(identity.get("device_class") or "unknown", identity.get("vendor"))
    return class_kind(detected_class) if detected_class else None


def derive(
    infra_kind: str | None,
    identity: Mapping[str, Any] | None,
    detected_class: str | None = None,
) -> tuple[str, bool]:
    """(kind, ambiguous) from the two old fields — the mapping of the migration and of a
    `discovery` kind. An `infra_kind` wins when the discovered class agrees with it (or is
    unknown); a class that contradicts it is ambiguous: `unknown`."""
    found = discovered(identity, detected_class)
    if infra_kind is not None:
        ik = str(infra_kind)
        if ik not in INFRA_KINDS:
            return "unknown", True
        cls = legacy_of(found)[1] if found is not None else "unknown"
        if cls == "unknown" or cls in COMPATIBLE[ik]:
            return ik, False
        return "unknown", True
    return (found or "unknown"), False


def with_class(identity: Mapping[str, Any] | None, kind: str) -> dict[str, Any] | None:
    """The identity with the class of `kind` (None stays None: never invented)."""
    if not isinstance(identity, Mapping):
        return None
    cls = legacy_of(kind)[1]
    if identity.get("device_class") == cls:
        return dict(identity)
    return {**identity, "device_class": cls}


def set_manual(device: Any, kind: str) -> dict[str, list[Any]]:
    """Make `kind` the device's manual kind and dual-write the old fields; returns the audit
    changes (`[old, new]` per changed field)."""
    if kind not in KINDS:
        raise ValueError(kind)
    infra_kind, _cls = legacy_of(kind)
    before = {
        "kind": device.kind,
        "kind_source": device.kind_source,
        "infra_kind": device.infra_kind,
        "device_class": (device.identity or {}).get("device_class") if device.identity else None,
    }
    device.kind = kind
    device.kind_source = "manual"
    device.infra_kind = infra_kind
    ident = with_class(device.identity, kind)
    if ident is not None and ident != device.identity:
        device.identity = ident
    after = {
        "kind": device.kind,
        "kind_source": device.kind_source,
        "infra_kind": device.infra_kind,
        "device_class": (device.identity or {}).get("device_class") if device.identity else None,
    }
    device.__dict__["_netmon_kind_explicit"] = True
    return {k: [before[k], after[k]] for k in before if before[k] != after[k]}


def set_discovery(device: Any) -> dict[str, list[Any]]:
    """Give the kind back to discovery (`PUT …/kind` with `kind: null`): derived from the old
    fields as they are now (nothing else changes)."""
    before = {"kind": device.kind, "kind_source": device.kind_source}
    device.kind = derive(device.infra_kind, device.identity)[0]
    device.kind_source = "discovery"
    device.__dict__["_netmon_kind_explicit"] = True
    after = {"kind": device.kind, "kind_source": device.kind_source}
    return {k: [before[k], after[k]] for k in before if before[k] != after[k]}


def view(device: Any) -> dict[str, Any]:
    """`DeviceKind` (api.md § [1.11 stage B] Device kind)."""
    return {
        "device_id": int(device.id),
        "kind": device.kind or "unknown",
        "source": device.kind_source or "discovery",
        "detected": device.kind_detected,
        "infra_kind": device.infra_kind,
        "device_class": ((device.identity or {}).get("device_class") if device.identity else None),
        "kinds": list(KINDS),
    }


# ------------------------------------------------------------------ the ORM hook
def _changed(device: Any, attr: str) -> bool:
    return bool(inspect(device).attrs[attr].history.has_changes())


def sync(device: Any, *, new: bool) -> None:
    """Keep the kind in step with a 1.10 write of `infra_kind` / `identity` (see the module
    docstring). Idempotent."""
    if device.__dict__.pop("_netmon_kind_explicit", False):
        return
    infra_changed = new or _changed(device, "infra_kind")
    ident_changed = new or _changed(device, "identity")
    if not (infra_changed or ident_changed):
        return
    if ident_changed:
        device.kind_detected = discovered(device.identity)
    source = device.kind_source or "discovery"
    if infra_changed and device.infra_kind is not None:
        device.kind = str(device.infra_kind)  # an explicit 1.10 choice of the kind
        device.kind_source = "infra"
        return
    if infra_changed and not new and source != "discovery":
        source = "discovery"  # infra_kind cleared by a 1.10 path: the latest choice wins
    if source == "manual":
        ident = with_class(device.identity, device.kind or "unknown")
        if ident is not None and ident != device.identity:
            device.identity = ident  # the manual class wins over a re-identify
        return
    device.kind = derive(device.infra_kind, device.identity)[0]
    device.kind_source = source


def _before_flush(session: Session, _ctx: Any, _instances: Any) -> None:
    from netmon.models import Device

    for obj in list(session.new):
        if isinstance(obj, Device):
            sync(obj, new=True)
    for obj in list(session.dirty):
        if isinstance(obj, Device):
            sync(obj, new=False)


def install() -> None:
    """Idempotent (module import installs it)."""
    if not event.contains(Session, "before_flush", _before_flush):
        event.listen(Session, "before_flush", _before_flush)


install()
