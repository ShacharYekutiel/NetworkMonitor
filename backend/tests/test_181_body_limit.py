"""[1.8.1] Request body size limit (security hardening item 1)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from netmon.util.bodylimit import DEFAULT_MAX_BODY_BYTES, BodySizeLimit
from tests.conftest import requires_db

BIG = DEFAULT_MAX_BODY_BYTES + 1


def _anon(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


@requires_db
async def test_large_body_is_refused_before_login(app: Any, admin: httpx.AsyncClient) -> None:
    """Before 1.8.1 a multi-megabyte body was read and parsed, also without a login."""
    body = json.dumps({"username": "x" * BIG, "password": "y"})
    async with _anon(app) as anon:
        r = await anon.post(
            "/api/auth/login", content=body, headers={"content-type": "application/json"}
        )
    assert r.status_code == 413, r.text
    assert r.json()["error"]["code"] == "payload_too_large"


@requires_db
async def test_large_chunked_body_is_refused(app: Any, admin: httpx.AsyncClient) -> None:
    """No Content-Length (chunked): counted while it is read."""

    async def chunks() -> AsyncIterator[bytes]:
        yield b'{"name": "'
        for _ in range(40):
            yield b"a" * 65536
        yield b'"}'

    r = await admin.post(
        "/api/groups", content=chunks(), headers={"content-type": "application/json"}
    )
    assert r.status_code == 413, r.text
    assert r.json()["error"]["code"] == "payload_too_large"


@requires_db
async def test_normal_bodies_still_work(admin: httpx.AsyncClient) -> None:
    r = await admin.post("/api/groups", json={"name": "g" * 100, "description": "d" * 9000})
    assert r.status_code == 201, r.text


@requires_db
async def test_limit_can_be_turned_off(rt: Any, app: Any, admin: httpx.AsyncClient) -> None:
    saved = rt.settings.netmon_max_body_bytes
    rt.settings.netmon_max_body_bytes = 0
    try:
        body = json.dumps({"username": "x" * BIG, "password": "y"})
        async with _anon(app) as anon:
            r = await anon.post(
                "/api/auth/login", content=body, headers={"content-type": "application/json"}
            )
        assert r.status_code != 413
    finally:
        rt.settings.netmon_max_body_bytes = saved


async def _call(mw: BodySizeLimit, headers: list[tuple[bytes, bytes]]) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        raise AssertionError("the body must not be read")

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {"type": "http", "path": "/api/auth/login", "method": "POST", "headers": headers}
    await mw(scope, receive, send)
    return sent


async def test_declared_length_is_refused_without_reading_the_body() -> None:
    async def inner(scope: Any, receive: Any, send: Any) -> None:
        raise AssertionError("the application must not run")

    mw = BodySizeLimit(inner, lambda: 1024)
    sent = await _call(mw, [(b"content-length", b"1025")])
    assert sent[0]["status"] == 413
    sent = await _call(mw, [(b"content-length", b"abc")])
    assert sent[0]["status"] == 400


def test_default_and_env_override(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from netmon.config import load_settings

    monkeypatch.setenv("NETMON_DATA_DIR", str(tmp_path))
    assert load_settings().netmon_max_body_bytes == DEFAULT_MAX_BODY_BYTES
    monkeypatch.setenv("NETMON_MAX_BODY_BYTES", "0")
    assert load_settings().netmon_max_body_bytes == 0
