"""[infra-S8] S8-02: the runner protocol (netmon.scriptrunner.protocol; architecture § IT.13.3)
and the peer check of both sides (lead's condition 3: fail closed on 65534 and 0). Pure, except
the socketpair test of SO_PEERCRED."""

from __future__ import annotations

import io
import json
import os
import socket
import struct
import sys

import pytest

from netmon.scriptrunner import protocol as p
from netmon.scriptrunner.protocol import (
    BadRequest,
    ProtocolError,
    app_peer_refusal,
    encode_frame,
    parse_request,
    read_frame,
    runner_peer_refusal,
)
from tests.conftest_scriptrunner import limits

SHA = "a" * 64
RUN_ID = "0123456789abcdef0123456789abcdef"


def frame_reader(data: bytes):  # noqa: ANN201
    buf = io.BytesIO(data)
    return buf.read


def test_frame_round_trip() -> None:
    obj = {"protocol": 1, "op": "hello", "text": "שלום ✓"}
    data = encode_frame(obj)
    assert struct.unpack(">I", data[:4])[0] == len(data) - 4
    assert read_frame(frame_reader(data), 1 << 20) == obj


@pytest.mark.parametrize(
    "data",
    [
        b"",  # nothing
        b"\x00\x00",  # a short header
        struct.pack(">I", 10) + b"{}",  # closed inside the body
        struct.pack(">I", 2) + b"[]",  # not an object
        struct.pack(">I", 3) + b"\xff\xfe{",  # not UTF-8
        struct.pack(">I", 1 << 21) + b"{}",  # over the limit: refused before reading
    ],
)
def test_bad_frames(data: bytes) -> None:
    with pytest.raises(ProtocolError):
        read_frame(frame_reader(data), 1 << 20)


def test_request_limit_is_one_mib() -> None:
    assert p.MAX_REQUEST_BYTES == 1 << 20
    body = json.dumps({"protocol": 1, "op": "list", "pad": "x" * (1 << 20)}).encode()
    with pytest.raises(ProtocolError):
        read_frame(frame_reader(struct.pack(">I", len(body)) + body), p.MAX_REQUEST_BYTES)


def test_response_limit() -> None:
    assert p.response_limit(65536, 8192) == 65536 + 8192 + 64 * 1024


def run_obj(**over: object) -> dict:
    obj = {
        "protocol": 1, "op": "run", "run_id": RUN_ID, "path": "a/b.sh", "sha256": SHA,
        "limits": limits(),
    }  # fmt: skip
    obj.update(over)
    return obj


def test_run_request_defaults_are_the_safe_side() -> None:
    req = parse_request(run_obj())
    assert isinstance(req, p.RunRequest)
    assert (req.require_sealed_copy, req.require_admin_owned, req.follow_symlinks) == (
        True,
        True,
        False,
    )
    assert req.windows_powershell is False and req.argv == () and req.stdin is None
    assert req.limits.concurrency == 4 and req.limits.kill_deadline_s == 5.0
    assert req.limits.sealed_suspect_ms == 100  # custom_scripts_sealed_suspect_ms default


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"protocol": 2}, "protocol_mismatch"),
        ({"protocol": None}, "protocol_mismatch"),
        ({"op": "exec"}, "unknown_op"),
        ({"run_id": None}, "bad_request"),
        ({"run_id": "0123456789ABCDEF0123456789ABCDEF"}, "bad_request"),
        ({"run_id": "../../etc/x"}, "bad_request"),
        ({"run_id": "0123456789abcdef0123456789abcde"}, "bad_request"),
        ({"path": "/etc/passwd"}, "bad_request"),
        ({"path": "../x.sh"}, "bad_request"),
        ({"path": "a/../b.sh"}, "bad_request"),
        ({"path": "a//b.sh"}, "bad_request"),
        ({"path": ".hidden.sh"}, "bad_request"),
        ({"path": "a\\b.sh"}, "bad_request"),
        ({"path": "x" * 513}, "bad_request"),
        ({"path": "a\x00b"}, "bad_request"),
        ({"sha256": "A" * 64}, "bad_request"),
        ({"sha256": "a" * 63}, "bad_request"),
        ({"argv": "one string"}, "bad_request"),
        ({"argv": ["ok", "nul\x00"]}, "bad_request"),
        ({"argv": [1]}, "bad_request"),
        ({"env": {"LD_PRELOAD": "x"}}, "bad_request"),
        ({"env": {"NETMON_SECRET_X": 5}}, "bad_request"),
        ({"stdin": 5}, "bad_request"),
        ({"mask": "secret"}, "bad_request"),
        ({"limits": None}, "bad_request"),
        ({"limits": limits(timeout_s=0)}, "bad_request"),
        ({"limits": limits(max_processes=0)}, "bad_request"),
        ({"limits": limits(concurrency=True)}, "bad_request"),
        ({"limits": {k: v for k, v in limits().items() if k != "kill_deadline_s"}}, "bad_request"),
        ({"limits": limits(sealed_suspect_ms=-1)}, "bad_request"),
        ({"limits": limits(sealed_suspect_ms=0.5)}, "bad_request"),
        ({"require_sealed_copy": "yes"}, "bad_request"),
    ],
)
def test_bad_run_requests(over: dict, code: str) -> None:
    with pytest.raises(BadRequest) as e:
        parse_request(run_obj(**over))
    assert e.value.code == code


def test_no_ceiling_on_limits() -> None:
    """NL-8: every limit is a setting of the app; the runner has no ceiling of its own."""
    big = limits(timeout_s=86400, stdout_max=1 << 30, memory_mb=1 << 20, max_processes=1 << 20)
    req = parse_request(run_obj(limits=big))
    assert req.limits.stdout_max == 1 << 30 and req.limits.max_processes == 1 << 20


@pytest.mark.parametrize(
    "name",
    ["NETMON_ARG_HOST", "NETMON_SECRET_PASSWORD", "NETMON_PROFILE_USER", "NETMON_SECRET_PROFILE_PW",
     "NETMON_HOST", "NETMON_SENSOR_ID", "NETMON_TIMEOUT_S"],
)  # fmt: skip
def test_allowed_env_names(name: str) -> None:
    assert parse_request(run_obj(env={name: "v"})).env == {name: "v"}


def test_hello_list_read_requests() -> None:
    h = parse_request(
        {"protocol": 1, "op": "hello", "app_identity": {"uid": 10001}, "data_dir": "/data"}
    )
    assert h == p.HelloRequest(10001, None, "/data")
    for bad in ({"uid": -1}, {"uid": True}, {}, {"sid": 5}):
        with pytest.raises(BadRequest):
            parse_request({"protocol": 1, "op": "hello", "app_identity": bad, "data_dir": "/d"})
    lst = parse_request(
        {"protocol": 1, "op": "list", "max_files": 10, "max_depth": 4, "max_file_bytes": 1 << 20}
    )
    assert lst == p.ListRequest(10, 4, 1 << 20, False, True, False)
    with pytest.raises(BadRequest):
        parse_request(
            {"protocol": 1, "op": "list", "max_files": 0, "max_depth": 4, "max_file_bytes": 1}
        )
    rd = parse_request(
        {"protocol": 1, "op": "read", "path": "x.sh", "sha256": SHA, "max_bytes": 10}
    )
    assert rd == p.ReadRequest("x.sh", SHA, 10)


def test_error_and_refusal_shapes() -> None:
    assert p.error("protocol_mismatch") == {"error": "protocol_mismatch", "protocol": 1}
    assert p.error("bad_request", "x" * 900)["detail"] == "x" * 500
    assert p.refused("busy", "d") == {"result": "refused", "reason": "busy", "detail": "d"}


# --- peer checks, both sides (lead's condition 3) ----------------------------------------------


@pytest.mark.parametrize(
    ("peer", "text"),
    [
        (65534, "peer refused: unmapped uid"),
        (0, "peer refused: uid 0"),
        (41000, "peer refused: uid 41000 is the runner's own"),
        (999, "peer refused: uid 999"),
        (42000, None),
    ],
)
def test_runner_side_peer_check(peer: int, text: str | None) -> None:
    assert runner_peer_refusal(peer, client_uid=42000, own_uid=41000) == text


def test_runner_side_fails_closed_even_when_configured_with_65534_or_0() -> None:
    assert (
        runner_peer_refusal(65534, client_uid=65534, own_uid=41000) == "peer refused: unmapped uid"
    )
    assert runner_peer_refusal(0, client_uid=0, own_uid=41000) == "peer refused: uid 0"


@pytest.mark.parametrize(
    ("peer", "check"),
    [(65534, "peer_unmapped"), (0, "peer_root"), (10001, "same_identity"), (10002, None)],
)
def test_app_side_peer_check(peer: int, check: str | None) -> None:
    assert app_peer_refusal(peer, app_uid=10001) == check


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="SO_PEERCRED: Linux")
def test_so_peercred_of_a_socketpair_is_the_kernels_view() -> None:
    from netmon.scriptrunner.server import peer_uid

    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with a, b:
        uid = peer_uid(a)
    assert uid == os.getuid()
    # the same process on both ends is the runner's own identity: refused
    assert runner_peer_refusal(uid, client_uid=uid + 1, own_uid=uid) is not None
