"""[infra-S1] The vSphere collector (architecture § IT.6.1): collector code only — no database,
no runtime (tests/test_infra_import_rules.py).

**Lazy import rule:** nothing in this package imports pyVmomi at module level; only
`netmon.infra.vsphere.client` imports it, inside `client.import_pyvmomi()`. A missing package
makes the `vsphere` source report "collector not installed" (`client.NotInstalled`), never an
import error at start-up (tests/test_infra_vsphere_notinstalled.py)."""
