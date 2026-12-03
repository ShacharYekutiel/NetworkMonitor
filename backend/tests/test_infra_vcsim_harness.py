"""[infra-S1] S1-Q0 — the vcsim harness itself (tests/sim/vcsim): start / stop, TLS (test
CA, pin), login, one WaitForUpdatesEx round, the per-version models and the privilege shim
fixtures.

The pyVmomi side runs in a subprocess (tests/sim/vcsim/smoke.py) with ``vcsim_python``: this
interpreter once S1-D1 put pyvmomi into the backend environment, else ``$VCSIM_PYTHON``;
skipped (with the reason) when neither has it.
"""

from __future__ import annotations

import json
import re
import socket
import subprocess
import sys
import urllib.request

import pytest

from tests.conftest_vcsim import VCSIM_DIR, missing_reason

READ_SET = ["System.Anonymous", "System.Read", "System.View"]
EXCESS = [
    "Authorization.ModifyPermissions",
    "Host.Config.Maintenance",
    "VirtualMachine.Interact.PowerOff",
    "VirtualMachine.Interact.PowerOn",
]


def smoke(python: str, inst, *flags: str, password: str | None = None) -> dict:
    """smoke.py with the instance's login: user on argv, password on stdin (never argv)."""
    pw = password if password is not None else inst.password
    login = (
        ["--user", inst.username, "--password-stdin"] if pw is not None and inst.username else []
    )
    r = subprocess.run(
        [python, str(VCSIM_DIR / "smoke.py"), json.dumps(inst.info), *login, *flags],
        input=(pw + "\n") if login else "",
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert r.stdout.strip(), (
        f"smoke.py printed nothing (rc {r.returncode}): {r.stderr[-2000:]}\n{inst.logs()}"
    )
    return json.loads(r.stdout.strip().splitlines()[-1])


def port_open(host: str, port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def test_shim_drops_headers_with_control_characters():
    """CodeQL (response splitting): an upstream header carrying CR / LF or another control
    character, or with a name that is not an RFC 7230 token, is never forwarded."""
    sys.path.insert(0, str(VCSIM_DIR))
    import privshim

    upstream = [
        ("Content-Type", "text/xml; charset=utf-8"),
        ("Set-Cookie", 'vmware_soap_session="abc"; Path=/; HttpOnly'),
        ("X-Evil", "x\r\nSet-Cookie: injected=1"),
        ("X-Lf", "a\nb"),
        ("X-Nul", "a\x00b"),
        ("Bad Name", "v"),
        ("X-Evil\r\nInjected", "v"),
        ("X-Tab", "a\tb"),
        ("Transfer-Encoding", "chunked"),
    ]
    assert privshim.safe_headers(upstream) == [
        ("Content-Type", "text/xml; charset=utf-8"),
        ("Set-Cookie", 'vmware_soap_session="abc"; Path=/; HttpOnly'),
        ("X-Tab", "a\tb"),
    ]
    assert privshim.safe_reason("OK\r\nSet-Cookie: injected=1") == ""
    assert privshim.safe_reason("Internal Server Error") == "Internal Server Error"


def test_ready_line_and_files_never_carry_the_password():
    """CodeQL (clear-text storage / logging): no password in the repository, the READY JSON,
    env or logs — the fixture generates one per run and pipes it in."""
    assert not (VCSIM_DIR / "credentials.py").exists()
    for name in ("vcsimctl.py", "vimctl.py", "smoke.py", "privshim.py"):
        src = (VCSIM_DIR / name).read_text()
        assert '"password"' not in src and "VCSIM_PASSWORD" not in src, name
        assert not re.search(r"(?i)password\s*=\s*[\"'][^\"']", src), name


def test_skip_reason_names_binary_and_fetch_sh():
    reason = missing_reason()
    assert "vcsim binary not found" in reason
    assert "tests/sim/vcsim/fetch.sh" in reason
    assert "VCSIM_BIN" in reason


def test_versions_file_and_base_model_agree():
    sys.path.insert(0, str(VCSIM_DIR))
    import aboutpatch

    versions = aboutpatch.load_versions()
    assert set(versions) >= {"7.0.3", "8.0.3", "9.1.0", "9.2.0"}
    assert {v["expect"] for v in versions.values()} == {"best_effort", "supported", "newer"}
    base = VCSIM_DIR / "models" / "base"
    si = next(base.glob("*-ServiceInstance-ServiceInstance.xml")).read_text()
    _, n = aboutpatch.patch(si, aboutpatch.values_for("8.0.3"))
    assert n == 1  # the vCenter's about
    host = next(base.glob("*-HostSystem-*.xml")).read_text()
    patched, n = aboutpatch.patch(host, aboutpatch.values_for("8.0.3"))
    assert n >= 1 and "<version>8.0.3</version>" in patched
    # host-independent: no absolute temp path, no saving session
    for f in base.rglob("*.xml"):
        text = f.read_text()
        assert "/tmp/govcsim-" not in text, f.name
    assert "<name>sessionList</name>" not in next(base.glob("*-SessionManager-*.xml")).read_text()


@pytest.mark.vcsim
def test_start_stop_within_5_seconds(vcsim_factory):
    inst = vcsim_factory()
    assert inst.started_in_s < 5, inst.started_in_s
    assert 20000 <= inst.port <= 32000  # below the ephemeral range, as tests/e2e/run.sh
    assert port_open(inst.host, inst.port)
    # the endpoint answers with the test CA, verification on
    with urllib.request.urlopen(
        f"https://{inst.host}:{inst.port}/sdk/vimServiceVersions.xml",
        context=inst.ssl_context(),
        timeout=5,
    ) as r:
        assert b"urn:vim25" in r.read()
    inst.stop()
    assert not port_open(inst.host, inst.port)
    assert not (inst.state_dir / "ready.json").exists() or inst.proc.returncode is not None


@pytest.mark.vcsim
def test_login_and_one_waitforupdatesex_round_with_test_ca(vcsim, vcsim_python):
    out = smoke(vcsim_python, vcsim, "--poweroff")
    assert out["ok"], out
    assert out["about"]["api_type"] == "VirtualCenter"
    assert out["about"]["version"] == "6.5.0"  # vcsim's own, whatever -api-version says
    assert out["initial"]["vms"] == 4 and out["initial"]["hosts"] == 4
    inc = out["incremental"]
    assert inc["task_state"] == "success"
    # exactly one modify of the powered-off VM, only the changed property (IT.6.4)
    assert inc["changes"] == [
        {"ref": inc["vm"], "kind": "modify", "changes": {"runtime.powerState": "poweredOff"}}
    ]
    assert out["sessions_before_logout"] == 1


@pytest.mark.vcsim
def test_login_with_pin_and_wrong_pin_reaches_no_soap_body(vcsim_factory, vcsim_python):
    inst = vcsim_factory(shim="passthrough")  # the shim logs every request that reaches the server
    out = smoke(vcsim_python, inst, "--pin")
    assert out["ok"], out
    inst.shim_clear_calls()
    bad = smoke(vcsim_python, inst, "--wrong-pin")
    assert bad == {"ok": False, "error": "('certificate pin mismatch',)", "error_type": "SSLError"}
    assert inst.shim_calls() == []


@pytest.mark.vcsim
def test_no_credential_in_ready_env_or_logs(vcsim_factory):
    inst = vcsim_factory(shim="read_only")
    assert inst.info["login"] == "per_run"
    assert "password" not in inst.info and "username" not in inst.info
    assert inst.username == "netmon-test" and len(inst.password or "") >= 20
    blobs = [json.dumps(inst.info)]
    for f in inst.state_dir.rglob("*"):
        if f.is_file() and f.suffix not in (".key",):
            blobs.append(f.read_text(errors="replace"))
    assert not [b for b in blobs if inst.password in b]


@pytest.mark.vcsim
def test_wrong_password_is_invalid_login(vcsim, vcsim_python):
    out = smoke(vcsim_python, vcsim, password="not-the-run-password")
    assert out["ok"] is False and out["error_type"] == "vim.fault.InvalidLogin"


@pytest.mark.vcsim
@pytest.mark.parametrize("version", ["7.0.3", "8.0.3", "9.1.0", "9.2.0"])
def test_per_version_models(vcsim_factory, vcsim_python, version):
    inst = vcsim_factory(version=version)
    assert inst.version == version and inst.model == f"saved:{version}"
    out = smoke(vcsim_python, inst, "--poweroff")
    assert out["ok"], out
    assert out["about"]["version"] == version
    assert out["about"]["api_type"] == "VirtualCenter"
    assert out["about"]["api_version"] == f"{version}.0"
    assert out["host_product_versions"] == [version]
    assert out["initial"]["vms"] == 4 and out["initial"]["hosts"] == 4
    assert out["incremental"]["task_state"] == "success"
    assert out["sessions_before_logout"] == 1  # the saved model carries no stale session


@pytest.mark.vcsim
def test_about_override_through_the_shim_for_generated_models(vcsim_factory, vcsim_python):
    inst = vcsim_factory(esx=True, about="8.0.3")
    out = smoke(vcsim_python, inst)
    assert out["ok"], out
    assert out["about"]["api_type"] == "HostAgent" and out["about"]["version"] == "8.0.3"
    assert out["host_product_versions"] == ["8.0.3"]
    assert out["negotiated_version"] == "vim.version.v8_0_3_0"
    big = vcsim_factory(about="9.1.0", args=["-cluster", "2", "-host", "4", "-vm", "3"])
    out = smoke(vcsim_python, big)
    assert out["about"]["version"] == "9.1.0" and out["host_product_versions"] == ["9.1.0"]
    assert out["initial"]["hosts"] == 2 * 4 + 1


@pytest.mark.vcsim
def test_privilege_shim_profiles(vcsim_factory, vcsim_python):
    inst = vcsim_factory(shim="read_only")

    def privs() -> dict:
        out = smoke(vcsim_python, inst, "--privileges")
        assert out["ok"], out
        return out["privileges"]

    p = privs()
    assert (
        p["privilege_list"] == p["privilege_list_via_pc"] == 482
    )  # the universe (vcsim's Admin role)
    assert p["has"] == {"granted": READ_SET, "asked": 482}
    assert p["fetch"] == {"privileges": READ_SET}

    inst.shim_set_profile("excess")
    p = privs()
    assert p["has"]["granted"] == sorted(READ_SET + EXCESS)
    assert p["fetch"]["privileges"] == sorted(READ_SET + EXCESS)

    inst.shim_set_profile("cannot_read")  # the contract's "method missing" fixture
    p = privs()
    assert p["has"] == {"fault": "MethodNotFound"} and p["fetch"] == {"fault": "MethodNotFound"}

    inst.shim_set_profile("fetch_only")
    p = privs()
    assert p["has"] == {"fault": "MethodNotFound"}
    assert p["fetch"]["privileges"] == sorted(READ_SET + EXCESS)

    inst.shim_set_profile("no_permission")
    p = privs()
    assert p["has"] == {"fault": "NoPermission"} and p["fetch"] == {"fault": "NoPermission"}

    # inline fixture: per-entity grant on the root folder only
    inst.shim_set_profile(
        {
            "privilege_list": ["System.Read", "Datastore.Delete"],
            "granted": {"group-d1": ["Datastore.Delete"]},
        }
    )
    p = privs()
    assert p["privilege_list"] == 2 and p["has"]["granted"] == ["Datastore.Delete"]

    # the call log names the privilege calls (S1-09: "no query beyond login / check / logout")
    methods = [c["method"] for c in inst.shim_calls()]
    assert "HasPrivilegeOnEntities" in methods and "FetchUserPrivilegeOnEntities" in methods
    assert all(
        c["host"] == f"{inst.host}:{inst.port}" for c in inst.shim_calls() if c["method"] == "Login"
    )


@pytest.mark.vcsim
def test_shim_keeps_not_authenticated(vcsim_factory):
    """An unauthenticated privilege call keeps vcsim's NotAuthenticated fault (forwarded first)."""
    inst = vcsim_factory(shim="excess")
    body = (
        b'<?xml version="1.0" encoding="UTF-8"?><soapenv:Envelope '
        b'xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"><soapenv:Body>'
        b'<HasPrivilegeOnEntities xmlns="urn:vim25">'
        b'<_this type="AuthorizationManager">AuthorizationManager</_this>'
        b'<entity type="Folder">group-d1</entity><sessionId>x</sessionId>'
        b"<privId>System.Read</privId></HasPrivilegeOnEntities></soapenv:Body></soapenv:Envelope>"
    )
    req = urllib.request.Request(
        inst.url, data=body, method="POST", headers={"Content-Type": "text/xml"}
    )
    with pytest.raises(urllib.request.HTTPError) as exc:
        urllib.request.urlopen(req, context=inst.ssl_context(), timeout=10)
    assert b"NotAuthenticated" in exc.value.read()
    assert inst.shim_calls()[-1]["fault"] == "NotAuthenticated"
