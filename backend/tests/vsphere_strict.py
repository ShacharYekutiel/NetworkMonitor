"""A strict PropertyCollector in front of vcsim (owner's round on vCenter 7.0.3).

vcsim accepts property paths that a real vCenter refuses: a segment that exists only on a
**subtype** of the declared type (`configurationEx.dasConfig.enabled`, `info.nas.remoteHost`),
or a path going on through an array or a managed-object reference. `strict_collector` wraps
pyVmomi's SOAP stub so that `CreateFilter`, `RetrieveContents`, `RetrieveProperties` and
`RetrievePropertiesEx` raise `vmodl.query.InvalidProperty(name=<path>)` for such a path, before
the request leaves the client, exactly as pyVmomi raises the real server's fault.

The check walks each path against pyVmomi's declared types (`netmon.infra.vsphere.schema.walk`).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from netmon.infra.vsphere import client, schema

CHECKED = ("CreateFilter", "RetrieveContents", "RetrieveProperties", "RetrievePropertiesEx")


def _specs(name: str, args: Any) -> list[Any]:
    if not args:
        return []
    first = args[0]
    if name == "CreateFilter":
        return [first]
    return list(first or [])


def check(pv: Any, specs: list[Any]) -> None:
    """Raise `InvalidProperty` for the first path a real server would refuse."""
    for spec in specs:
        for ps in getattr(spec, "propSet", None) or []:
            wsdl = ps.type._wsdlName  # noqa: SLF001 - pyVmomi's type name
            for p in ps.pathSet or []:
                if schema.walk(pv, wsdl, p).stop is not None:
                    raise pv.vmodl.query.InvalidProperty(
                        name=p, msg=f"property {p} is not valid for {wsdl} on this server"
                    )


@contextmanager
def strict_collector(log: list[tuple[str, str]] | None = None) -> Iterator[None]:
    """Every pyVmomi SOAP stub in the process checks property specs while inside; refused
    paths are appended to `log` as (method, path)."""
    pv = client.import_pyvmomi()
    from pyVmomi import SoapAdapter  # noqa: PLC0415 - tests only

    cls = SoapAdapter.SoapStubAdapter
    real = cls.InvokeMethod

    def invoke(self: Any, mo: Any, info: Any, args: Any, *a: Any, **kw: Any) -> Any:
        if info.name in CHECKED:
            try:
                check(pv, _specs(info.name, args))
            except pv.vmodl.query.InvalidProperty as exc:
                if log is not None:
                    log.append((info.name, str(exc.name)))
                raise
        return real(self, mo, info, args, *a, **kw)

    cls.InvokeMethod = invoke  # type: ignore[method-assign]
    try:
        yield
    finally:
        cls.InvokeMethod = real  # type: ignore[method-assign]
