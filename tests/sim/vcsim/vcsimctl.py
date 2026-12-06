#!/usr/bin/env python3
"""[infra-S1] S1-Q0 — start / stop vcsim (+ the privilege shim) for tests. Python stdlib + the openssl CLI.

    vcsimctl.py run   [options] [-- <extra vcsim flags>]   foreground; prints one "READY {json}" line, runs until
                                                          SIGTERM / SIGINT, then stops everything
    vcsimctl.py start [options] [-- <extra vcsim flags>]   background; returns after READY (same line on stdout)
    vcsimctl.py stop  --state-dir DIR                      stops what `start` started

run.sh is a thin wrapper around this file; the pytest fixture (backend/tests/conftest_vcsim.py) runs `run` with the
backend interpreter. Interface and READY fields: tests/sim/vcsim/README.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import aboutpatch  # noqa: E402

# Simulator login: the user name defaults to DEFAULT_USERNAME; the password is the caller's per-run one, read from
# stdin (--password-stdin). No password is stored in the repository or written to ready.json / env / stdout.
DEFAULT_USERNAME = "netmon-test"
SERVER_NAME = "vcsim.netmon.test"  # extra DNS name in the test certificate (name-bound TLS tests)
BASE_MODEL = HERE / "models" / "base"
READY_TIMEOUT_S = 30.0  # default; 600 s with model size flags (-vm 800 -host 20: ~60 s)


def log(msg: str) -> None:
    print(f"vcsimctl: {msg}", file=sys.stderr, flush=True)


# ------------------------------------------------------------------------------------------------ ports
def free_port(host: str, used: set[int]) -> int:
    """A free TCP port BELOW the ephemeral range (32768-60999), as tests/e2e/run.sh does: a port the kernel handed
    out for bind(0) can be taken by an outgoing connection before the simulator binds it."""
    for _ in range(500):
        p = random.randint(20000, 32000)
        if p in used:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, p))
            except OSError:
                continue
        used.add(p)
        return p
    raise RuntimeError("no free port in 20000-32000")


# ------------------------------------------------------------------------------------------------ certificates
def make_certs(cert_dir: Path, hosts: list[str]) -> dict[str, str]:
    """Test CA + server certificate (EC P-256, 2 days) for 127.0.0.1 / localhost / SERVER_NAME / the listen host."""
    cert_dir.mkdir(parents=True, exist_ok=True)
    ossl = shutil.which("openssl")
    if not ossl:
        raise RuntimeError("openssl CLI not found (needed for the test CA)")
    ca_key, ca_pem = cert_dir / "ca.key", cert_dir / "ca.pem"
    key, csr, pem = cert_dir / "server.key", cert_dir / "server.csr", cert_dir / "server.pem"
    ext = cert_dir / "server.ext"
    sans = []
    for h in dict.fromkeys(["127.0.0.1", "localhost", SERVER_NAME, *hosts]):
        try:
            socket.inet_pton(socket.AF_INET6 if ":" in h else socket.AF_INET, h)
            sans.append(f"IP:{h}")
        except OSError:
            sans.append(f"DNS:{h}")
    ext.write_text(
        "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n"
        f"subjectAltName={','.join(sans)}\n"
    )

    def run(*args: str) -> None:
        subprocess.run([ossl, *args], check=True, capture_output=True)

    run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(ca_key))
    run(
        "req", "-x509", "-new", "-key", str(ca_key), "-sha256", "-days", "2", "-out", str(ca_pem),
        "-subj", "/CN=NetworkMonitor vcsim test CA",
        "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        "-addext", "subjectKeyIdentifier=hash",
    )  # fmt: skip
    run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(key))
    run("req", "-new", "-key", str(key), "-out", str(csr), "-subj", f"/CN={SERVER_NAME}")
    run(
        "x509", "-req", "-in", str(csr), "-CA", str(ca_pem), "-CAkey", str(ca_key), "-CAcreateserial",
        "-days", "2", "-sha256", "-extfile", str(ext), "-out", str(pem),
    )  # fmt: skip
    der = ssl.PEM_cert_to_DER_cert(pem.read_text())
    return {
        "ca_file": str(ca_pem),
        "cert_file": str(pem),
        "key_file": str(key),
        "cert_sha256": hashlib.sha256(der).hexdigest(),
    }


# ------------------------------------------------------------------------------------------------ models
def compose_model(version: str, out: Path, home: Path, host: str, port: int) -> None:
    """models/base with the per-version AboutInfo strings and this instance's address / home directory."""
    values = aboutpatch.values_for(version)
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(BASE_MODEL, out)
    home.mkdir(parents=True, exist_ok=True)
    patched = 0
    for f in out.rglob("*.xml"):
        t = f.read_text(encoding="utf-8")
        n = (
            t.replace("@@VCSIM_HOME@@", str(home))
            .replace("@@VCSIM_ADDR@@", f"{host}:{port}")
            .replace("@@VCSIM_PORT@@", str(port))
        )
        n, c = aboutpatch.patch(n, values)
        patched += c
        if "-Datastore-" in f.name:
            for url in set(re.findall(r"<url>([^<]+)</url>", n)):
                if url.startswith(str(home)):
                    Path(url).mkdir(parents=True, exist_ok=True)
        if n != t:
            f.write_text(n, encoding="utf-8")
    if patched == 0:
        raise RuntimeError("no AboutInfo found in models/base (regenerate it with models/regen.sh)")


# ------------------------------------------------------------------------------------------------ processes
def wait_https(
    host: str, port: int, ca_file: str, proc: subprocess.Popen, path: str, timeout: float
) -> None:
    ctx = ssl.create_default_context(cafile=ca_file)
    deadline = time.monotonic() + timeout
    url = f"https://{host}:{port}{path}"
    last: Exception | None = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise ChildProcessError(f"exited with code {proc.returncode} before it answered")
        try:
            with urllib.request.urlopen(url, context=ctx, timeout=2) as r:
                if r.status == 200:
                    return
        except Exception as exc:  # noqa: BLE001 - not up yet
            last = exc
        time.sleep(0.05)
    raise TimeoutError(f"{url} did not answer within {timeout:.0f} s ({last})")


def stop_proc(proc: subprocess.Popen | None, grace: float = 5.0) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(grace)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(5)


def resolve_binary(explicit: str | None) -> str:
    if explicit:
        return explicit
    if os.environ.get("VCSIM_BIN"):
        return os.environ["VCSIM_BIN"]
    r = subprocess.run(
        ["bash", str(HERE / "fetch.sh"), "--print-path"], capture_output=True, text=True
    )
    path = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
    if r.returncode != 0 or not path:
        raise FileNotFoundError(
            "vcsim binary not found: set VCSIM_BIN or run tests/sim/vcsim/fetch.sh "
            f"(looked for {path or 'the fetch.sh cache'})"
        )
    return path


# ------------------------------------------------------------------------------------------------ run
def cmd_run(a: argparse.Namespace) -> int:
    if a.esx and a.version != "default":
        log("--version applies to the saved vCenter models only; use --esx --about <version>")
        return 2
    if a.about and not a.shim:
        a.shim = "passthrough"
    if a.version != "default":
        aboutpatch.values_for(a.version)  # unknown version → KeyError before anything starts
    if a.about:
        aboutpatch.values_for(a.about)
    binary = resolve_binary(a.vcsim_bin)

    created_state = a.state_dir is None
    state = Path(a.state_dir or tempfile.mkdtemp(prefix="netmon-vcsim-"))
    state.mkdir(parents=True, exist_ok=True)
    for name in ("ready.json", "env"):
        (state / name).unlink(missing_ok=True)
    host = a.host
    procs: dict[str, subprocess.Popen | None] = {"vcsim": None, "shim": None}

    def on_signal(signum: int, _frame: object) -> None:
        raise SystemExit(0)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, on_signal)

    try:
        certs = make_certs(state / "certs", [host])
        used: set[int] = set()
        public_port = a.port
        attempts = 1 if a.port and not a.shim else 3
        vport = 0
        for attempt in range(attempts):
            vport = a.port if (a.port and not a.shim) else free_port(host, used)
            vargs = [
                binary,
                "-l",
                f"{host}:{vport}",
                "-tlscert",
                certs["cert_file"],
                "-tlskey",
                certs["key_file"],
            ]
            if not a.any_login:
                vargs += ["-username", a.username, "-password", a.password]
            # vcsim prints GOVC_URL (with user:password) to -E; send it nowhere so no log holds the login
            vargs += ["-E", os.devnull]
            if a.esx:
                vargs.append("-esx")
            if a.version != "default":
                compose_model(a.version, state / "model", state / "home", host, vport)
                vargs += ["-load", str(state / "model")]
                if any(x.lstrip("-") in SIZE_FLAGS for x in a.vcsim_args):
                    log(
                        "model size flags are ignored by vcsim with a saved model (--version); use --about instead"
                    )
            vargs += a.vcsim_args
            vlog = open(state / "vcsim.log", "ab")  # noqa: SIM115 - lives as long as the child
            procs["vcsim"] = subprocess.Popen(
                vargs, stdout=vlog, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL
            )
            try:
                wait_https(
                    host,
                    vport,
                    certs["ca_file"],
                    procs["vcsim"],
                    "/sdk/vimServiceVersions.xml",
                    a.ready_timeout,
                )
                break
            except ChildProcessError as exc:
                log(
                    f"vcsim on port {vport} {exc} (attempt {attempt + 1}); see {state / 'vcsim.log'}"
                )
                procs["vcsim"] = None
                if attempt == attempts - 1:
                    return 1
        shim_info = None
        if a.shim:
            for attempt in range(attempts):
                public_port = a.port or free_port(host, used)
                sargs = [
                    sys.executable, str(HERE / "privshim.py"), "--listen", f"{host}:{public_port}",
                    "--upstream", f"https://{host}:{vport}", "--upstream-ca", certs["ca_file"],
                    "--cert", certs["cert_file"], "--key", certs["key_file"], "--profile", a.shim,
                    "--log", str(state / "shim-calls.jsonl"),
                ]  # fmt: skip
                if a.about:
                    sargs += ["--about", a.about]
                slog = open(state / "shim.log", "ab")  # noqa: SIM115
                procs["shim"] = subprocess.Popen(
                    sargs, stdout=slog, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL
                )
                try:
                    wait_https(
                        host,
                        public_port,
                        certs["ca_file"],
                        procs["shim"],
                        "/__shim/health",
                        a.ready_timeout,
                    )
                    break
                except ChildProcessError as exc:
                    log(
                        f"privshim on port {public_port} {exc} (attempt {attempt + 1}); see {state / 'shim.log'}"
                    )
                    procs["shim"] = None
                    if attempt == attempts - 1:
                        return 1
            shim_info = {
                "profile": a.shim,
                "control_url": f"https://{host}:{public_port}/__shim/",
                "calls_file": str(state / "shim-calls.jsonl"),
                "about": a.about,
            }
        else:
            public_port = vport
        if a.any_login:
            login_kind = "any"
        else:
            login_kind = "per_run"
        version = a.about or (a.version if a.version != "default" else "6.5.0")
        ready = {
            "url": f"https://{host}:{public_port}/sdk",
            "host": host,
            "port": public_port,
            "server_name": SERVER_NAME,
            # "per_run": the --username and the password the caller piped in (--password-stdin);
            # "any": vcsim accepts any pair. The password is never written out.
            "login": login_kind,
            "ca_file": certs["ca_file"],
            "cert_sha256": certs["cert_sha256"],
            "version": version,
            "model": "esx"
            if a.esx
            else ("saved:" + a.version if a.version != "default" else "generated"),
            "vcsim_url": f"https://{host}:{vport}/sdk",
            "vcsim_port": vport,
            "vcsim_pid": procs["vcsim"].pid,
            "vcsim_args": a.vcsim_args,
            "shim": shim_info,
            "state_dir": str(state),
        }
        (state / "ready.json").write_text(json.dumps(ready, indent=1))
        env_lines = {
            "VCSIM_URL": ready["url"],
            "VCSIM_HOST": host,
            "VCSIM_PORT": str(public_port),
            "VCSIM_SERVER_NAME": SERVER_NAME,
            "VCSIM_LOGIN": login_kind,
            "VCSIM_CA_FILE": certs["ca_file"],
            "VCSIM_CERT_SHA256": certs["cert_sha256"],
            "VCSIM_VERSION": version,
            "VCSIM_DIRECT_URL": ready["vcsim_url"],
            "VCSIM_SHIM_CONTROL_URL": shim_info["control_url"] if shim_info else "",
            "VCSIM_STATE_DIR": str(state),
        }
        (state / "env").write_text("".join(f"export {k}='{v}'\n" for k, v in env_lines.items()))
        print("READY " + json.dumps(ready), flush=True)
        while True:
            for name, p in procs.items():
                if p is not None and p.poll() is not None:
                    log(f"{name} exited with code {p.returncode}; see {state}")
                    return 1
            time.sleep(0.3)
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        stop_proc(procs["shim"])
        stop_proc(procs["vcsim"])
        if created_state and not os.environ.get("VCSIM_KEEP_STATE"):
            shutil.rmtree(state, ignore_errors=True)


SIZE_FLAGS = {
    "dc",
    "cluster",
    "host",
    "standalone-host",
    "ds",
    "vm",
    "pool",
    "app",
    "pod",
    "pg",
    "folder",
    "nsx",
}


# ------------------------------------------------------------------------------------------------ start / stop
def cmd_start(a: argparse.Namespace, raw: list[str]) -> int:
    state = Path(a.state_dir or tempfile.mkdtemp(prefix="netmon-vcsim-"))
    state.mkdir(parents=True, exist_ok=True)
    (state / "ready.json").unlink(missing_ok=True)
    args = [x for x in raw if x != "start"]
    if a.state_dir is None:
        args = ["--state-dir", str(state), *args]
    with open(state / "runner.log", "ab") as err:
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "run", *args],
            stdout=subprocess.DEVNULL,
            stderr=err,
            stdin=subprocess.PIPE if a.password is not None else subprocess.DEVNULL,
            start_new_session=True,
        )
        if a.password is not None:
            assert proc.stdin is not None
            proc.stdin.write((a.password + "\n").encode())
            proc.stdin.close()
    (state / "runner.pid").write_text(str(proc.pid))
    deadline = time.monotonic() + a.ready_timeout * 2 + 10
    while time.monotonic() < deadline:
        if (state / "ready.json").exists():
            print("READY " + json.dumps(json.loads((state / "ready.json").read_text())), flush=True)
            return 0
        if proc.poll() is not None:
            log(f"runner exited with code {proc.returncode}; see {state / 'runner.log'}")
            return 1
        time.sleep(0.1)
    log("timed out waiting for READY")
    os.killpg(proc.pid, signal.SIGTERM)
    return 1


def cmd_stop(a: argparse.Namespace) -> int:
    if not a.state_dir:
        log("stop needs --state-dir")
        return 2
    pid_file = Path(a.state_dir) / "runner.pid"
    if not pid_file.exists():
        log(f"nothing to stop ({pid_file} missing)")
        return 0
    pid = int(pid_file.read_text())
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pid_file.unlink(missing_ok=True)
        return 0
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    pid_file.unlink(missing_ok=True)
    return 0


def parse(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    extra: list[str] = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1 :]
    ap = argparse.ArgumentParser(prog="vcsimctl.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("command", nargs="?", default="run", choices=["run", "start", "stop"])
    ap.add_argument(
        "--version",
        default="default",
        help="saved model version (models/versions.json) or 'default'",
    )
    ap.add_argument(
        "--esx", action="store_true", help="standalone ESXi (vcsim -esx; generated model)"
    )
    ap.add_argument(
        "--shim",
        default=None,
        help="privilege shim profile (privileges/<name>.json or a JSON path)",
    )
    ap.add_argument(
        "--about", default=None, help="shim rewrites every AboutInfo to this versions.json version"
    )
    ap.add_argument("--state-dir", default=None)
    ap.add_argument("--host", default="127.0.0.1", help="listen address (default 127.0.0.1)")
    ap.add_argument(
        "--port", type=int, default=0, help="public port (default: a free port in 20000-32000)"
    )
    ap.add_argument("--username", default=DEFAULT_USERNAME, help=f"default: {DEFAULT_USERNAME}")
    ap.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the login's password (one line, generated per run by the caller) from stdin; never echoed",
    )
    ap.add_argument("--any-login", action="store_true", help="vcsim accepts any user / password")
    ap.add_argument(
        "--vcsim-bin",
        default=None,
        help="vcsim binary (default: $VCSIM_BIN, else fetch.sh's cache)",
    )
    ap.add_argument(
        "--ready-timeout",
        type=float,
        default=None,
        help="seconds to wait for vcsim (default 30; 600 with model size flags)",
    )
    a = ap.parse_args(argv)
    a.vcsim_args = extra
    if a.ready_timeout is None:
        sized = any(x.lstrip("-") in SIZE_FLAGS for x in extra)
        a.ready_timeout = 600.0 if sized else READY_TIMEOUT_S
    return a, argv + (["--", *extra] if extra else [])


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    a, raw_with_extra = parse(raw)
    a.password = None
    if a.command in ("run", "start") and not a.any_login:
        if not a.password_stdin:
            log("--password-stdin is required (pipe a per-run password in), or --any-login")
            return 2
        a.password = sys.stdin.readline().rstrip("\r\n")
        if len(a.password) < 8:
            log("the password from stdin must have at least 8 characters")
            return 2
    try:
        if a.command == "run":
            return cmd_run(a)
        if a.command == "start":
            return cmd_start(a, raw_with_extra)
        return cmd_stop(a)
    except (
        FileNotFoundError,
        KeyError,
        RuntimeError,
        subprocess.CalledProcessError,
        TimeoutError,
    ) as exc:
        log(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
