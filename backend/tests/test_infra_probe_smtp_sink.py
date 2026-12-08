"""[infra-S6] QA negative test (NL-4): the product's SMTP probe (kind `probe`, mode `smtp`,
netmon/infra/probe/smtp.py) against QA's SMTP sink (tests/sim/smtp_sink.py) in `--no-mail` mode.

The sink is an independent SMTP server (aiosmtpd) that logs every verb it receives and records
MAIL / RCPT / DATA as violations. The probe must send only EHLO / HELO / STARTTLS / QUIT, never
store a message, and leave zero violations, with STARTTLS, with `starttls: false`, and against a
server that offers no STARTTLS. No database.
"""

from __future__ import annotations

import http.client
import json
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from netmon.infra.probe import smtp
from tests.test_infra_probe_kind import _q, _run, certs, trusted  # noqa: F401 - fixtures

SINK = Path(__file__).resolve().parents[2] / "tests" / "sim" / "smtp_sink.py"
NEVER = {"MAIL", "RCPT", "DATA", "AUTH", "VRFY", "EXPN", "RSET", "NOOP", "HELP"}


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = int(s.getsockname()[1])
    s.close()
    return port


class Sink:
    def __init__(self, cert_paths: Any, tls: bool) -> None:
        self.smtp_port, self.http_port = _free_port(), _free_port()
        cmd = [
            sys.executable,
            str(SINK),
            "--smtp-port",
            str(self.smtp_port),
            "--http-port",
            str(self.http_port),
            "--no-mail",
            "--banner",
            "QA sink ESMTP",
        ]
        if tls:
            cmd += ["--tls-cert", str(cert_paths.server), "--tls-key", str(cert_paths.server_key)]
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )
        assert self.proc.stdout is not None
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            line = self.proc.stdout.readline()
            if line.startswith("READY"):
                return
            if not line and self.proc.poll() is not None:
                break
        self.proc.kill()
        raise RuntimeError("smtp_sink.py did not start")

    def get(self, path: str) -> Any:
        c = http.client.HTTPConnection("127.0.0.1", self.http_port, timeout=10)
        c.request("GET", path)
        return json.loads(c.getresponse().read())

    def verbs(self) -> list[str]:
        return [c["verb"] for c in self.get("/commands")]

    def stop(self) -> None:
        self.proc.terminate()
        self.proc.wait(10)


@pytest.fixture
def tls_sink(certs: Any) -> Iterator[Sink]:  # noqa: F811
    s = Sink(certs, tls=True)
    yield s
    s.stop()


@pytest.fixture
def plain_sink(certs: Any) -> Iterator[Sink]:  # noqa: F811
    s = Sink(certs, tls=False)
    yield s
    s.stop()


def _no_mail(sink: Sink) -> None:
    verbs = sink.verbs()
    assert set(verbs) <= smtp.COMMANDS, verbs
    assert not set(verbs) & NEVER, verbs
    assert sink.get("/violations") == []
    assert sink.get("/messages") == []


async def test_probe_with_starttls_sends_no_mail(tls_sink: Sink, trusted: Any) -> None:  # noqa: F811
    res = await _run(_q("smtp", mode="smtp", port=tls_sink.smtp_port))
    assert res.outcome == "ok", res
    row = res.results[0].rows[0]
    assert row["banner_ok"] is True and row["starttls_offered"] is True and row["tls_ok"] is True
    assert tls_sink.verbs() == ["EHLO", "STARTTLS", "EHLO", "QUIT"]
    assert [c["tls"] for c in tls_sink.get("/commands")] == [False, False, True, True]
    _no_mail(tls_sink)


async def test_probe_with_starttls_off_sends_no_mail(tls_sink: Sink) -> None:
    res = await _run(_q("smtp", mode="smtp", port=tls_sink.smtp_port, starttls=False))
    assert res.outcome == "ok", res
    row = res.results[0].rows[0]
    assert row["starttls_offered"] is True and row["tls_ok"] is None
    assert tls_sink.verbs() == ["EHLO", "QUIT"]
    _no_mail(tls_sink)


async def test_probe_against_a_server_without_starttls_sends_no_mail(plain_sink: Sink) -> None:
    res = await _run(_q("smtp", mode="smtp", port=plain_sink.smtp_port))
    row = res.results[0].rows[0]
    assert row["banner_ok"] is True and row["starttls_offered"] is False, row
    assert plain_sink.verbs() == ["EHLO", "QUIT"]
    _no_mail(plain_sink)
