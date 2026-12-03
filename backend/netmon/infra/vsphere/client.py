"""[infra-S1] The only module that imports pyVmomi (architecture § IT.6.1), and only inside
`import_pyvmomi()`: the rest of the product starts and runs without the package.

S1-01 holds the import part: `installed()` (evaluated once, `importlib.util.find_spec`), and
`import_pyvmomi()` → the module or `NotInstalled`. The connect / login / logout part arrives
with the session (S1-02)."""

from __future__ import annotations

import functools
import importlib.util
from types import ModuleType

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
