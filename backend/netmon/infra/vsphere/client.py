"""[infra-S1] The only module that imports pyVmomi (architecture § IT.6.1), and only inside
`import_pyvmomi()`: the rest of the product starts and runs without the package.

Import part (S1-01): `installed()` (evaluated once, `importlib.util.find_spec`), and
`import_pyvmomi()` → the module or `NotInstalled`. Connect part (S1-02): the SmartConnect
replacement (version discovery over our own connection, the SOAP stub on the egress-checked
address with `tls.NameBoundContext`), login / logout, `about`, per-call socket timeouts."""

from __future__ import annotations

import functools
import http.client
import importlib.util
from types import ModuleType
from typing import Any
from xml.etree import ElementTree

from netmon.infra import texts
from netmon.infra.collector.interface import CollectFailure

PACKAGE = "pyVmomi"  # the import name of the `pyvmomi` distribution
NOT_INSTALLED_MESSAGE = texts.VSPHERE_NOT_INSTALLED["en"]


class NotInstalled(CollectFailure):
    """pyVmomi cannot be imported: the job fails `connect` / `not_installed` (never counts for
    back-off), the bind preview reports every query `error` with this message."""

    step = "connect"
    error_class = "not_installed"

    def __init__(self) -> None:
        super().__init__(NOT_INSTALLED_MESSAGE)


def _available() -> bool:
    try:
        return importlib.util.find_spec(PACKAGE) is not None
    except (ImportError, ValueError):  # hidden (`sys.modules[name] = None`) or broken
        return False


@functools.cache
def installed() -> bool:
    """Whether pyVmomi can be imported — evaluated once (at the first ask, i.e. start-up);
    `GET /api/infra/kinds` reports it as the `vsphere` kind's `installed`."""
    return _available()


def import_pyvmomi() -> ModuleType:
    """The pyVmomi package, imported on first use; `NotInstalled` when it is missing. Every
    pyVmomi use goes through here."""
    try:
        import pyVmomi  # noqa: PLC0415 - the lazy import rule (architecture § IT.6.1)
    except ImportError:
        raise NotInstalled() from None
    return pyVmomi


# ------------------------------------------------------------------ [S1-02] connect / login
# Every function below is synchronous and runs in the vSphere thread pool (session.py); each
# takes the pyVmomi module from `import_pyvmomi()`.
SDK_PATH = "/sdk"


def _versions_xml(ip: str, port: int, ctx: Any, timeout: float) -> bytes | None:
    """`/sdk/vimServiceVersions.xml` over our own connection (the egress-checked address, the
    name-bound context with the pin check, a timeout) — pyVim's discovery has no timeout."""
    conn = http.client.HTTPSConnection(ip, port=port, context=ctx, timeout=timeout)
    try:
        conn.request("GET", f"{SDK_PATH}/vimServiceVersions.xml")
        resp = conn.getresponse()
        body = resp.read(1_048_576)
        return body if resp.status == 200 else None
    finally:
        conn.close()


def negotiate_version(pv: ModuleType, xml: bytes | None) -> str | None:
    """The newest `vim25` API version pyVmomi knows that the server lists (as pyVim's
    SmartConnect: the namespace's version or one of its prior versions)."""
    if not xml:
        return None
    try:
        root = ElementTree.fromstring(xml)  # noqa: S314 - the server's own version list
    except ElementTree.ParseError:
        return None
    if root.tag != "namespaces":
        return None
    offered: set[str] = set()
    for ns in root.findall("namespace"):
        v = ns.findtext("version")
        if v:
            offered.add(v)
        offered.update(e.text for e in ns.findall("priorVersions/version") if e.text)
    vs = pv.VmomiSupport
    for ver in vs.GetServiceVersions("vim25"):
        if vs.versionIdMap.get(ver) in offered:
            return str(ver)
    return None


def connect(ip: str, port: int, ctx: Any, timeout: float) -> tuple[Any, Any]:
    """SmartConnect replacement: version discovery and the SOAP stub on the checked address
    with our context (SNI / hostname check / pin by `tls.NameBoundContext`). Returns
    (service instance, content). No credential has been sent yet."""
    pv = import_pyvmomi()
    version = negotiate_version(pv, _versions_xml(ip, port, ctx, timeout))
    if version is None:
        raise CollectFailure(
            "not a vSphere server (no supported API version at /sdk)",
            step="connect",
            cls="protocol",
        )
    stub = pv.SoapStubAdapter(
        host=ip,
        port=port,
        path=SDK_PATH,
        version=version,
        sslContext=ctx,
        httpConnectionTimeout=timeout,
        poolSize=1,
    )
    si = pv.vim.ServiceInstance("ServiceInstance", stub)
    return si, si.RetrieveContent()


def is_fault(pv: ModuleType, exc: BaseException, name: str) -> bool:
    cls = getattr(pv.vim.fault, name, None)
    return cls is not None and isinstance(exc, cls)


def login(content: Any, username: str, password: str) -> None:
    content.sessionManager.Login(username, password)


def logout(content: Any) -> None:
    content.sessionManager.Logout()


def about(content: Any) -> dict[str, str | None]:
    """The `about` row (architecture § IT.6.2): version, build, api_type, api_version,
    product_line, instance_uuid."""
    a = content.about

    def s(v: Any) -> str | None:
        return None if v is None else str(v)

    return {
        "version": s(a.version),
        "build": s(a.build),
        "api_type": s(a.apiType),
        "api_version": s(a.apiVersion),
        "product_line": s(a.productLineId),
        "instance_uuid": s(a.instanceUuid),
        "product": s(getattr(a, "name", None)),  # [S1-14] e.g. "VMware vCenter Server"
    }


def set_timeout(si: Any, timeout: float) -> None:
    """The socket timeout of the stub's next call (pooled connections included)."""
    stub = getattr(si, "_stub", None)
    if stub is None:
        return
    args = getattr(stub, "schemeArgs", None)
    if isinstance(args, dict):
        args["timeout"] = timeout
    for conn, _t in list(getattr(stub, "pool", []) or []):
        conn.timeout = timeout
        sock = getattr(conn, "sock", None)
        if sock is not None:
            try:
                sock.settimeout(timeout)
            except OSError:
                pass


def idle_connections(si: Any) -> int:
    """Kept-alive connections in the stub's pool: the next call reuses one of them."""
    stub = getattr(si, "_stub", None)
    return len(getattr(stub, "pool", None) or [])


def drop_connections(si: Any) -> None:
    stub = getattr(si, "_stub", None)
    drop = getattr(stub, "DropConnections", None)
    if drop is not None:
        try:
            drop()
        except Exception:  # noqa: BLE001, S110 - closing never fails
            pass
