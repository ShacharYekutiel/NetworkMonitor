"""[infra-S6] S6-07 the PSRP allow-list (architecture § IT.11.6; NL-4, network-lead condition (a)).

The allow-list is enforced by our code before anything is sent: a static test fails when a
non-`Get` verb or script text enters the list, and the send-time check refuses anything off it."""

from __future__ import annotations

from typing import Any

import pytest

from netmon.infra.psrp import catalog


def test_the_complete_command_set() -> None:
    assert catalog.ALLOWED_CMDLETS == {
        "Get-MailboxDatabaseCopyStatus",
        "Get-MailboxDatabase",
        "Get-DatabaseAvailabilityGroup",
        "Get-ExchangeServer",
        "Get-ServerComponentState",
        "Get-Queue",
        "Get-ExchangeCertificate",
        "Get-Command",
    }
    assert set(catalog.REFS) == {
        "exchange.copy_status", "exchange.database_status", "exchange.dag_status",
        "exchange.servers", "exchange.component_state", "exchange.queues",
        "exchange.certificates",
    }  # fmt: skip


def test_static_only_get_verbs_no_script() -> None:
    for e in catalog.ENTRIES:
        verb, _, noun = e.cmdlet.partition("-")
        assert verb == "Get" and noun.isalpha(), e.cmdlet
        for p in (*e.params, *e.switches, *e.properties):
            assert p.isidentifier(), p
        assert e.member_param in (None, *e.params)
    for name in catalog.ALLOWED_CMDLETS:
        assert name.startswith("Get-") and not set("{}$;|&`()'\" \n") & set(name), name
    # certificate key material is never kept; queue errors (addresses) neither
    cert = catalog.CATALOG["exchange.certificates"].properties
    assert not {"PrivateKey", "RawData", "HasPrivateKey", "PrivateKeyExportable"} & set(cert)
    assert "LastError" not in catalog.CATALOG["exchange.queues"].properties


@pytest.mark.parametrize(
    ("ref", "args", "params"),
    [
        ("exchange.copy_status", None, ()),
        ("exchange.copy_status", {"Server": "EX01"}, (("Server", "EX01"),)),
        ("exchange.copy_status", {"Identity": "DB 01_a.b-c"}, (("Identity", "DB 01_a.b-c"),)),
        ("exchange.database_status", None, (("Status", True),)),
        ("exchange.dag_status", {}, (("Status", True),)),
        ("exchange.servers", None, ()),
        ("exchange.component_state", {"Identity": "EX02"}, (("Identity", "EX02"),)),
        ("exchange.queues", {"Server": "ex-03"}, (("Server", "ex-03"),)),
        ("exchange.certificates", {"Server": "EX01"}, (("Server", "EX01"),)),
    ],
)
def test_build(ref: str, args: Any, params: tuple[Any, ...]) -> None:
    spec = catalog.build(ref, args)
    assert spec.cmdlet == catalog.CATALOG[ref].cmdlet and spec.parameters == params
    assert spec.label() == f"{ref} ({len(params)} parameter{'s' if len(params) != 1 else ''})"


@pytest.mark.parametrize(
    ("ref", "args"),
    [
        ("exchange.set_mailbox", None),
        ("Set-MailboxDatabase", None),
        ("exchange.copy_status", {"Server": "EX01", "Identity": "DB1"}),
        ("exchange.copy_status", {"Filter": "Name -like '*'"}),
        ("exchange.component_state", None),
        ("exchange.queues", {"Server": "EX01; Remove-Item x"}),
        ("exchange.queues", {"Server": "$(Invoke-Expression 'x')"}),
        ("exchange.queues", {"Server": "ex01.example.test"}),
        ("exchange.copy_status", {"Identity": "DB'1"}),
        ("exchange.queues", {"Server": 7}),
        ("exchange.servers", {"Identity": "EX01"}),
    ],
)
def test_build_refused(ref: str, args: Any) -> None:
    with pytest.raises(catalog.CatalogError) as e:
        catalog.build(ref, args)
    for v in (args or {}).values():  # the message never carries the value
        assert str(v) not in str(e.value) or str(v) in ("EX01",)


@pytest.mark.parametrize(
    "spec",
    [
        catalog.CommandSpec("exchange.servers", "Set-ExchangeServer", ()),
        catalog.CommandSpec("exchange.servers", "Get-ExchangeServer", (("Identity", "EX01"),)),
        catalog.CommandSpec("exchange.database_status", "Get-MailboxDatabase", ()),
        catalog.CommandSpec("exchange.database_status", "Get-MailboxDatabase", (("Status", "x"),)),
        catalog.CommandSpec("exchange.queues", "Get-Queue", (("Server", "A"), ("Server", "B"))),
        catalog.CommandSpec("x", "Invoke-Expression", (("Command", "Get-Date"),)),
        catalog.CommandSpec("exchange.servers", "Get-Command", ()),
        catalog.CommandSpec("excess_check", "Get-Command", (("Name", "Set-*"),)),
    ],
)
def test_send_time_check_refuses(spec: catalog.CommandSpec) -> None:
    with pytest.raises(catalog.CatalogError):
        catalog.check(spec)


def test_get_command_only_for_the_excess_check() -> None:
    spec = catalog.get_command()
    assert catalog.check(spec) is spec and spec.parameters == ()
    assert catalog.properties("excess_check") == ("Name", "CommandType")
    assert "Get-Command" not in {e.cmdlet for e in catalog.ENTRIES}  # never referable
