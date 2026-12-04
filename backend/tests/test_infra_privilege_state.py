"""[infra-S2] S2-07 the shared privilege rules (`netmon.infra.privileges.state`, pure): S1's rules
moved unchanged (S1's own tests run unmodified as the proof; here the names S1 exports are the
shared ones), parameterised by `PrivilegeSource`; the storage texts; the collector-side check
timing (`privileges.check.maybe_check`) and its fallback while the ONTAP reader is missing."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from netmon.infra.inventory import sources as s1
from netmon.infra.privileges import check, state
from netmon.infra.vsphere import privileges as vprivileges

D1, D2 = "a" * 64, "b" * 64


def _ex(*names: str) -> list[dict[str, Any]]:
    return [{"privilege": n, "entities": [], "more": 0} for n in names]


def _old(st: str, digest: str | None, accepted: str | None, *names: str) -> Any:
    return SimpleNamespace(
        privilege_state=st,
        privileges_digest=digest,
        risk_accepted_digest=accepted,
        privileges_excess=_ex(*names),
    )


def test_s1_names_are_the_shared_rules() -> None:
    assert s1.warning_of is state.warning_of and s1.sort_warnings is state.sort_warnings
    assert s1.WARNING_ORDER == state.WARNING_ORDER
    for rep, acc, prot in (
        ({"state": "excess", "digest": D1}, None, True),
        ({"state": "excess", "digest": D1}, D1, True),
        ({"state": "excess", "digest": D1}, None, False),
        ({"state": "unknown"}, None, True),
        (None, None, True),
    ):
        assert state.blocking(rep, acc, prot) == vprivileges.blocking(rep, acc, prot)
    rep = {"excess": _ex("x", "y")}
    assert state.blocked_message(state.VSPHERE, rep) == vprivileges.blocked_message(rep)
    assert state.blocked_message(state.STORAGE, rep) == (
        "Collection blocked: the ONTAP account can change the system (2 rights beyond read) "
        "— accept the risk or use a read-only account"
    )


def test_decide() -> None:
    rep = {"state": "excess", "digest": D2, "excess": _ex("a")}
    # first report: blocked, mark excess_privileges
    d = state.decide(None, rep, True)
    assert (d.after_block, d.before_block, d.new_mark, d.old_mark) == (
        True,
        False,
        "excess_privileges",
        None,
    )
    # a subset of the accepted set keeps the acceptance (new digest accepted)
    d = state.decide(_old("excess", D1, D1, "a", "b"), rep, True)
    assert d.subset_kept and d.accepted == D2 and not d.after_block
    assert d.new_mark == d.old_mark == "excess_privileges_accepted"
    # a new right blocks again
    more = {"state": "excess", "digest": D2, "excess": _ex("a", "c")}
    d = state.decide(_old("excess", D1, D1, "a", "b"), more, True)
    assert not d.subset_kept and d.accepted == D1 and d.after_block and not d.before_block
    # an acceptance not in force (older digest) is never extended
    d = state.decide(_old("excess", D1, "c" * 64, "a", "b"), rep, True)
    assert not d.subset_kept and d.after_block
    # protection OFF: warning only, the mark unchanged
    d = state.decide(None, rep, False)
    assert not d.after_block and d.new_mark == "excess_privileges"
    # unknown: never blocks, mark privileges_unknown
    d = state.decide(_old("read_only", None, None), {"state": "unknown"}, True)
    assert not d.after_block and d.new_mark == "privileges_unknown" and d.old_mark is None


def test_sources() -> None:
    # [infra-S5] + db, [infra-S6] + psrp
    assert set(state.SOURCES) == {"vsphere", "storage_api", "winrm", "db", "psrp"}
    ex = state.EXCHANGE
    assert (ex.table, ex.key_column, ex.feature) == (
        "infra_exchange_orgs", "binding_id", "infra_mgmt_cmdlets"
    )  # fmt: skip
    assert ex.protection_key == "infra_mgmt_cmdlets_block_excess"
    assert ex.interval_key == "infra_exchange_privilege_check_interval_s"
    assert ex.audit_prefix == "infra_exchange" and ex.session_kind == "mgmt_cmdlet"
    assert state.SQL.table == "infra_sql_sources" and state.SQL.key_column == "binding_id"
    assert state.SQL.protection_key == "infra_sql_block_excess_privileges"
    assert state.SQL.interval_key == "infra_sql_privilege_check_interval_s"
    assert state.STORAGE.table == "infra_storage_sources" and not state.STORAGE.via
    assert state.VSPHERE.table == "infra_vsphere_sources" and state.VSPHERE.via
    assert state.STORAGE.protection_key == "infra_storage_block_excess_privileges"
    assert state.STORAGE.interval_key == "infra_storage_privilege_check_interval_s"


async def test_check_timing_and_fallback() -> None:
    calls: list[int] = []

    async def fake(_sess: Any) -> dict[str, Any]:
        calls.append(1)
        return {"state": "read_only", "digest": None, "excess": []}

    sess = SimpleNamespace()
    rep, ran = await check.maybe_check(sess, False, 3600, fake)
    assert ran and rep["state"] == "read_only" and len(calls) == 1
    rep, ran = await check.maybe_check(sess, False, 3600, fake)  # within the interval
    assert not ran and len(calls) == 1
    rep, ran = await check.maybe_check(sess, True, 3600, fake)  # forced
    assert ran and len(calls) == 2
    # the ONTAP reader (S2-04) missing: unknown, warning only
    rep = await check.storage_checker()(SimpleNamespace())
    if rep.get("detail"):
        assert rep["state"] == "unknown" and rep["method"] == "none"
        assert not state.blocking(rep, None, True)


@pytest.mark.parametrize("st", ["excess", "unknown", "read_only", "not_checked"])
def test_storage_messages(st: str) -> None:
    from netmon.infra.storage import sources as st_sources

    m = st_sources.message_l10n({"state": st, "excess": _ex("role admin (predefined)")})
    assert set(m) == {"en", "he"} and all(m.values())
