"""[infra-S8] S8-02: the runner protocol (architecture § IT.13.3, normative).

One request per connection; a frame is a 4-byte big-endian length followed by one UTF-8 JSON
object. Requests are at most 1 MiB. Every request carries `{"protocol": 1, "op": ...}`.

The request objects are validated here into typed dataclasses, so the server and the executors
never see an unchecked value. Validation is about types and shapes only: every limit is a
setting of the app (IT.13.11) and travels in the request, so there is no ceiling here.

`run` carries `run_id` (a uuid4 in hex, chosen by the app); the reply carries it back with
`leftover_killed`, `orphans_killed` and `notes: [{code, n, run_id}]` (IT.13.5). `hello` replies
carry `lost_runs` (runs a previous server never answered, swept at its restart).

Fields beyond IT.13.3 (sent by the app; the defaults are the safe side):
- `run.limits`: `concurrency` (IT.13.3 text), `kill_grace_s`, `kill_deadline_s` (settings of
  IT.13.11), `max_file_bytes` (`custom_scripts_max_file_mb`, the sealed copy's size cap) and
  `sealed_suspect_ms` (`custom_scripts_sealed_suspect_ms`, optional, default 100, 0 = off: the
  window of the `sealed_exec_suspect` run note);
- `run`: `require_sealed_copy` (default true), `require_admin_owned` (default true),
  `follow_symlinks` (default false), `windows_powershell` (default false), the protections of
  IT.13.11 the runner enforces itself;
- `read`: `follow_symlinks`, `require_admin_owned` as for `run`.
"""

from __future__ import annotations

import json
import re
import struct
from dataclasses import dataclass, field
from typing import Any

PROTOCOL = 1
VERSION = "1.0.0"
MAX_REQUEST_BYTES = 1 << 20  # IT.13.3: a request is at most 1 MiB
RESPONSE_SLACK_BYTES = 64 * 1024  # IT.13.3: response <= stdout_max + stderr_max + 64 KiB
HEADER = struct.Struct(">I")
PATH_MAX_CHARS = 512  # IT.13.3: a listed path is at most 512 characters
SEALED_SUSPECT_MS_DEFAULT = 100  # custom_scripts_sealed_suspect_ms (IT.13.11 default; 0 = off)

OPS = ("hello", "list", "read", "run")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")  # a uuid4 in hex, chosen by the app per run
# IT.13.5 / IT.13.6: the only variables a run may add to the child's allow-listed environment
ENV_NAME_RE = re.compile(
    r"^(NETMON_(ARG|SECRET|PROFILE|SECRET_PROFILE)_[A-Z0-9_]{1,64}|"
    r"NETMON_HOST|NETMON_SENSOR_ID|NETMON_TIMEOUT_S)$"
)


class ProtocolError(Exception):
    """A frame that cannot be read: the connection is closed (`protocol_error`)."""


class BadRequest(Exception):
    """A well-formed frame whose content is not a valid request."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


# --- frames ------------------------------------------------------------------------------------


def encode_frame(obj: dict[str, Any]) -> bytes:
    body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return HEADER.pack(len(body)) + body


def decode_body(body: bytes) -> dict[str, Any]:
    try:
        obj = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        raise ProtocolError("frame is not a UTF-8 JSON document") from e
    if not isinstance(obj, dict):
        raise ProtocolError("frame is not a JSON object")
    return obj


def read_exact(recv: Any, n: int) -> bytes:
    """`n` bytes from `recv(k) -> bytes` (a socket's recv or a pipe reader); EOF → ProtocolError."""
    chunks: list[bytes] = []
    got = 0
    while got < n:
        chunk = recv(min(n - got, 1 << 16))
        if not chunk:
            raise ProtocolError("connection closed inside a frame")
        chunks.append(chunk)
        got += len(chunk)
    return b"".join(chunks)


def read_frame(recv: Any, max_bytes: int) -> dict[str, Any]:
    (length,) = HEADER.unpack(read_exact(recv, HEADER.size))
    if length > max_bytes:
        raise ProtocolError(f"frame of {length} bytes is over the limit of {max_bytes}")
    return decode_body(read_exact(recv, length))


def response_limit(stdout_max: int, stderr_max: int) -> int:
    """The largest `run` response the app accepts (IT.13.3). The JSON text of the output can be
    longer than its bytes (escapes): the runner cuts the output so that the frame fits."""
    return stdout_max + stderr_max + RESPONSE_SLACK_BYTES


# --- requests ----------------------------------------------------------------------------------


def _int(obj: dict[str, Any], name: str, *, minimum: int = 0) -> int:
    v = obj.get(name)
    if isinstance(v, bool) or not isinstance(v, int) or v < minimum:
        raise BadRequest("bad_request", f"{name} must be an integer >= {minimum}")
    return v


def _num(obj: dict[str, Any], name: str, *, minimum: float = 0.0, default: float | None = None):
    v = obj.get(name, default)
    if isinstance(v, bool) or not isinstance(v, int | float) or v != v or v < minimum:
        raise BadRequest("bad_request", f"{name} must be a number >= {minimum}")
    return float(v)


def _bool(obj: dict[str, Any], name: str, default: bool) -> bool:
    v = obj.get(name, default)
    if not isinstance(v, bool):
        raise BadRequest("bad_request", f"{name} must be true or false")
    return v


def _text(v: Any, name: str) -> str:
    if not isinstance(v, str) or "\x00" in v:
        raise BadRequest("bad_request", f"{name} must be a string without NUL")
    return v


def check_rel_path(v: Any) -> str:
    """A path relative to the scripts directory: `/`-separated, no empty, `.`, `..` or hidden
    component, at most 512 characters. The executor still opens it component by component."""
    path = _text(v, "path")
    if not path or len(path) > PATH_MAX_CHARS or path.startswith("/") or "\\" in path:
        raise BadRequest("bad_request", "path must be a relative /-separated path")
    for part in path.split("/"):
        if part in ("", ".", "..") or part.startswith("."):
            raise BadRequest("bad_request", "path has an empty, dot or hidden component")
    return path


def _sha(v: Any) -> str:
    if not isinstance(v, str) or not SHA256_RE.match(v):
        raise BadRequest("bad_request", "sha256 must be 64 lower-case hex characters")
    return v


@dataclass(frozen=True, slots=True)
class HelloRequest:
    app_uid: int | None
    app_sid: str | None
    data_dir: str


@dataclass(frozen=True, slots=True)
class ListRequest:
    max_files: int
    max_depth: int
    max_file_bytes: int
    follow_symlinks: bool
    require_admin_owned: bool
    windows_powershell: bool


@dataclass(frozen=True, slots=True)
class ReadRequest:
    path: str
    sha256: str
    max_bytes: int
    follow_symlinks: bool = False
    require_admin_owned: bool = True


@dataclass(frozen=True, slots=True)
class RunLimits:
    timeout_s: float
    stdout_max: int
    stderr_max: int
    cpu_s: int
    memory_mb: int
    max_processes: int
    concurrency: int
    kill_grace_s: float
    kill_deadline_s: float
    max_file_bytes: int
    sealed_suspect_ms: int = SEALED_SUSPECT_MS_DEFAULT


@dataclass(frozen=True, slots=True)
class RunRequest:
    run_id: str
    path: str
    sha256: str
    argv: tuple[str, ...]
    env: dict[str, str]
    stdin: str | None
    limits: RunLimits
    mask: tuple[str, ...] = ()
    require_sealed_copy: bool = True
    require_admin_owned: bool = True
    follow_symlinks: bool = False
    windows_powershell: bool = False
    extra: dict[str, Any] = field(default_factory=dict)  # unknown members, ignored


def parse_limits(v: Any) -> RunLimits:
    if not isinstance(v, dict):
        raise BadRequest("bad_request", "limits must be an object")
    return RunLimits(
        timeout_s=_num(v, "timeout_s", minimum=0.001),
        stdout_max=_int(v, "stdout_max"),
        stderr_max=_int(v, "stderr_max"),
        cpu_s=_int(v, "cpu_s", minimum=1),
        memory_mb=_int(v, "memory_mb", minimum=1),
        max_processes=_int(v, "max_processes", minimum=1),
        concurrency=_int(v, "concurrency", minimum=1),
        kill_grace_s=_num(v, "kill_grace_s"),
        kill_deadline_s=_num(v, "kill_deadline_s", minimum=0.001),
        max_file_bytes=_int(v, "max_file_bytes", minimum=1),
        sealed_suspect_ms=(
            SEALED_SUSPECT_MS_DEFAULT
            if v.get("sealed_suspect_ms") is None
            else _int(v, "sealed_suspect_ms")
        ),
    )


def parse_request(obj: dict[str, Any]) -> HelloRequest | ListRequest | ReadRequest | RunRequest:
    """A typed request, or BadRequest (`protocol_mismatch`, `unknown_op`, `bad_request`)."""
    if obj.get("protocol") != PROTOCOL:
        raise BadRequest("protocol_mismatch")
    op = obj.get("op")
    if op == "hello":
        ident = obj.get("app_identity")
        if not isinstance(ident, dict):
            raise BadRequest("bad_request", "app_identity must be an object")
        uid = ident.get("uid")
        sid = ident.get("sid")
        if uid is not None and (isinstance(uid, bool) or not isinstance(uid, int) or uid < 0):
            raise BadRequest("bad_request", "app_identity.uid must be an integer >= 0")
        if sid is not None:
            _text(sid, "app_identity.sid")
        if uid is None and sid is None:
            raise BadRequest("bad_request", "app_identity needs uid or sid")
        return HelloRequest(uid, sid, _text(obj.get("data_dir"), "data_dir"))
    if op == "list":
        return ListRequest(
            max_files=_int(obj, "max_files", minimum=1),
            max_depth=_int(obj, "max_depth", minimum=1),
            max_file_bytes=_int(obj, "max_file_bytes", minimum=1),
            follow_symlinks=_bool(obj, "follow_symlinks", False),
            require_admin_owned=_bool(obj, "require_admin_owned", True),
            windows_powershell=_bool(obj, "windows_powershell", False),
        )
    if op == "read":
        return ReadRequest(
            path=check_rel_path(obj.get("path")),
            sha256=_sha(obj.get("sha256")),
            max_bytes=_int(obj, "max_bytes", minimum=1),
            follow_symlinks=_bool(obj, "follow_symlinks", False),
            require_admin_owned=_bool(obj, "require_admin_owned", True),
        )
    if op == "run":
        argv = obj.get("argv", [])
        if not isinstance(argv, list):
            raise BadRequest("bad_request", "argv must be a list")
        env = obj.get("env", {})
        if not isinstance(env, dict):
            raise BadRequest("bad_request", "env must be an object")
        for k, val in env.items():
            if not isinstance(k, str) or not ENV_NAME_RE.match(k):
                raise BadRequest("bad_request", f"env name {k!r} is not allowed (IT.13.5)")
            _text(val, f"env {k}")
        stdin = obj.get("stdin")
        if stdin is not None:
            _text(stdin, "stdin")
        mask = obj.get("mask", [])
        if not isinstance(mask, list):
            raise BadRequest("bad_request", "mask must be a list")
        known = {
            "protocol", "op", "run_id", "path", "sha256", "argv", "env", "stdin", "limits", "mask",
            "require_sealed_copy", "require_admin_owned", "follow_symlinks", "windows_powershell",
        }  # fmt: skip
        run_id = obj.get("run_id")
        if not isinstance(run_id, str) or not RUN_ID_RE.match(run_id):
            raise BadRequest("bad_request", "run_id must be 32 lower-case hex characters (uuid4)")
        return RunRequest(
            run_id=run_id,
            path=check_rel_path(obj.get("path")),
            sha256=_sha(obj.get("sha256")),
            argv=tuple(_text(a, "argv item") for a in argv),
            env={k: str(val) for k, val in env.items()},
            stdin=stdin,
            limits=parse_limits(obj.get("limits")),
            mask=tuple(_text(m, "mask item") for m in mask),
            require_sealed_copy=_bool(obj, "require_sealed_copy", True),
            require_admin_owned=_bool(obj, "require_admin_owned", True),
            follow_symlinks=_bool(obj, "follow_symlinks", False),
            windows_powershell=_bool(obj, "windows_powershell", False),
            extra={k: v for k, v in obj.items() if k not in known},
        )
    raise BadRequest("unknown_op", str(op)[:32])


def error(code: str, detail: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {"error": code}
    if code == "protocol_mismatch":
        out["protocol"] = PROTOCOL
    if detail:
        out["detail"] = detail[:500]
    return out


def refused(reason: str, detail: str = "") -> dict[str, Any]:
    """`run` / `read` refusal (IT.13.3): script_changed, script_missing, not_runnable, busy."""
    return {"result": "refused", "reason": reason, "detail": detail[:500]}


# --- peer checks (IT.13.3: identity comes from the kernel, never from `hello`) -----------------

UNMAPPED_UID = 65534  # what a server inside a user namespace sees for an unmapped peer


def runner_peer_refusal(peer_uid: int, client_uid: int, own_uid: int) -> str | None:
    """The runner side: None when the connecting UID (SO_PEERCRED, as seen in the runner's own
    namespace) is the app's; else the log text. Fails closed on 65534 and on 0."""
    if peer_uid == UNMAPPED_UID:
        return "peer refused: unmapped uid"
    if peer_uid == 0:
        return "peer refused: uid 0"
    if peer_uid == own_uid:
        return f"peer refused: uid {peer_uid} is the runner's own"
    if peer_uid != client_uid:
        return f"peer refused: uid {peer_uid}"
    return None


def app_peer_refusal(peer_uid: int, app_uid: int) -> str | None:
    """The app side (S8-06 client): None when the runner on the socket is a separate identity;
    else the `not_isolated` check name. Fails closed on 65534 and on 0."""
    if peer_uid == UNMAPPED_UID:
        return "peer_unmapped"
    if peer_uid == 0:
        return "peer_root"
    if peer_uid == app_uid:
        return "same_identity"
    return None
