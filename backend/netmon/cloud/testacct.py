"""[1.10] The AWS inventory account Test (api.md "POST /api/cloud/test") on top of the connection
Test's chain (`aws.testconn.run_chain`), with the same step / hint shapes as the flow-log Test.

Steps: `config` → the chain (`credentials` / `identity` / `hop` / `hop_identity`) → `account`
(the identity is in the account) → `regions` (DescribeRegions; the typed regions must be enabled)
→ `ec2:<region>` (DescribeVpcs in the first region: the account is readable) → `permissions`
(one small call per inventory action in that region: a refused action is a warning
`missing:<action>`, never a failure). Read-only; nothing is stored here; hints carry exact values,
never a secret or an AWS error message."""

from __future__ import annotations

import contextlib
import time
from typing import Any

import httpx

from netmon.aws import connections as conns
from netmon.aws import testconn as awstest
from netmon.aws import transport as tp
from netmon.aws.errors import AssistantError, map_exception, network_hints
from netmon.aws.sts import role_arn_of_session
from netmon.cloud import accounts as accts
from netmon.cloud import aws_send, ec2api, project, texts
from netmon.cloud.inventory import INVENTORY_OPERATIONS

PROBE_RESULTS = 5  # MaxResults of a permission probe (the smallest every Describe call accepts)

HINTS: dict[str, str] = {
    "account_mismatch": (
        "The credentials are in account {got}, not {account}: use a role in {account} "
        "(access assume_role) or the connection of that account."
    ),
    "regions_not_enabled": (
        "Not enabled in this account: {regions}. Enable them in AWS or remove them here."
    ),
    "missing_action": "Allow {action} for {role_arn} (the expected policy lists every action).",
    "ec2_refused": "{action} was refused ({aws_code}): allow it for {role_arn}.",
}


class _Fmt(dict):  # type: ignore[type-arg]
    def __missing__(self, key: str) -> str:
        return "?"


def hint(code: str, **values: Any) -> dict[str, Any]:
    vals = {k: str(v) for k, v in values.items() if v not in (None, "")}
    text = HINTS[code].format_map(_Fmt(vals))
    used = {k: v for k, v in vals.items() if "{" + k + "}" in HINTS[code]}
    return {"code": code, "text": text, "values": used}


class Run:
    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []
        self.warnings: list[str] = []
        self.error: dict[str, Any] | None = None
        self.missing: list[str] = []

    def ok(self, name: str, hop: int | None, detail: str, t0: float, hints: Any = None) -> None:
        self.steps.append(awstest.step(name, hop, True, detail, t0, None, hints))

    def ok_l10n(
        self, name: str, hop: int | None, line: dict[str, str], t0: float, hints: Any = None
    ) -> None:
        """[1.11 cloud fixes] E: a successful step whose detail has its Hebrew."""
        self.steps.append(awstest.step(name, hop, True, line["en"], t0, None, hints, l10n=line))

    def fail(
        self, name: str, hop: int | None, code: str, detail: str, t0: float, hints: Any = None
    ) -> None:
        self.steps.append(awstest.step(name, hop, False, detail, t0, code, hints))
        self.error = {"code": code, "message": detail}


def _as_aws_error(exc: BaseException, url: str, view: dict[str, Any]) -> AssistantError | None:
    if isinstance(exc, AssistantError):
        return exc
    if isinstance(exc, httpx.HTTPError | TimeoutError):
        return map_exception(exc, host=tp.host_of(url), via=tp.via(url, view))
    return None


def expected_policy() -> dict[str, Any]:
    """[1.11 stage I] The AWS provider's one policy generator (`netmon.aws.policies`)."""
    from netmon.aws.policies import inventory_policy

    return inventory_policy()


def _result(run: Run, identity: Any, hop_identity: Any, regions: list[str]) -> dict[str, Any]:
    return {
        "ok": run.error is None,
        "steps": run.steps,
        "warnings": list(dict.fromkeys(run.warnings)),
        "error": run.error,
        "identity": identity,
        "hop_identity": hop_identity,
        "regions": regions,
        "missing": run.missing,
    }


async def run_test(
    rt: Any, acct: dict[str, Any], conn_row: dict[str, Any] | None, *, test_mode: bool
) -> dict[str, Any]:
    run = Run()
    t0 = time.monotonic()
    errs = accts.validate(acct)
    view = conns.view(conn_row) if conn_row is not None else None
    if not errs:
        errs = accts.access_errors(acct.get("access") or {}, acct["account_id"], view)
    if errs:
        detail = "; ".join(f"{e['loc'][-1]}: {e['msg']}" for e in errs)
        run.fail("config", None, "validation_error", detail, t0)
        return _result(run, None, None, [])
    if view is None or not conns.configured(view):
        run.fail(
            "config", None, "aws_connection_unconfigured",
            "The AWS connection is missing or incomplete", t0,
        )  # fmt: skip
        return _result(run, None, None, [])
    access = conns.normalize_access(acct.get("access"))
    account_id = str(acct["account_id"])
    run.ok_l10n("config", None, texts.detail("account", account=account_id), t0)
    chain = await awstest.run_chain(
        view,
        [access],
        secret_key=rt.secret_key,
        test_mode=test_mode,
        consumer="cloud_inventory_test",
    )
    run.steps += [s for s in chain.steps if s["step"] != "config"]
    run.warnings += chain.warnings
    if not chain.ok:
        run.error = chain.error
        return _result(run, chain.identity, chain.hop_identity, [])
    hop = 1 if access.get("mode") != "direct" else 0
    ident = chain.hop_identity or chain.identity or {}
    role_arn = role_arn_of_session(ident.get("arn")) or access.get("role_arn")
    # the identity is in this account
    t0 = time.monotonic()
    got = ident.get("account")
    if got != account_id:
        run.fail(
            "account", hop, "account_mismatch", f"the credentials are in account {got}", t0,
            [hint("account_mismatch", got=got, account=account_id)],
        )  # fmt: skip
        return _result(run, chain.identity, chain.hop_identity, [])
    run.ok_l10n("account", hop, texts.detail("account", account=account_id), t0)

    from netmon.aws.credentials import CachingProvider

    provider = CachingProvider(awstest.FixedProvider(chain.creds))  # type: ignore[arg-type]
    http = tp.make_client(view, operations=INVENTORY_OPERATIONS)
    regions: list[str] = []
    try:

        def sender(region: str) -> Any:
            url = aws_send.ec2_endpoint(view, region)
            return aws_send.make_send(provider, http, region, url, now=rt.clock.now), url

        # regions
        t0 = time.monotonic()
        send, url = sender(str(view["region"]))
        try:
            enabled = await ec2api.enabled_regions(send, retries=1)
        except Exception as exc:  # noqa: BLE001 — the step's code and hints
            await _ec2_failed(run, "regions", hop, "ec2:DescribeRegions", exc, url, view, t0,
                              role_arn, region=str(view["region"]))  # fmt: skip
            return _result(run, chain.identity, chain.hop_identity, [])
        if acct.get("all_regions"):
            regions = enabled
        else:
            regions = list(acct.get("regions") or [])
            off = [r for r in regions if r not in enabled]
            if off:
                run.fail(
                    "regions", hop, "regions_not_enabled", f"not enabled: {', '.join(off)}", t0,
                    [hint("regions_not_enabled", regions=", ".join(off))],
                )  # fmt: skip
                return _result(run, chain.identity, chain.hop_identity, regions)
        run.ok_l10n(
            "regions", hop, texts.detail("regions", n=len(regions), list=", ".join(regions[:8])), t0
        )
        if not regions:
            return _result(run, chain.identity, chain.hop_identity, regions)
        # the account is readable in the first region
        first = regions[0]
        send, url = sender(first)
        t0 = time.monotonic()
        try:
            await ec2api.call(send, "DescribeVpcs",
                              ec2api.params_for("DescribeVpcs", max_results=PROBE_RESULTS),
                              retries=1)  # fmt: skip
        except Exception as exc:  # noqa: BLE001
            await _ec2_failed(run, f"ec2:{first}", hop, "ec2:DescribeVpcs", exc, url, view, t0,
                              role_arn, region=first)  # fmt: skip
            return _result(run, chain.identity, chain.hop_identity, regions)
        run.ok_l10n(f"ec2:{first}", hop, texts.detail("vpcs_answered"), t0)
        # one small call per inventory action (refused = a warning, never a failure)
        t0 = time.monotonic()
        hints: list[dict[str, Any]] = []
        for spec in project.TYPES:
            action = spec.action.split(":", 1)[1]
            size = PROBE_RESULTS if spec.paginated else None  # [1.11] e.g. DescribeVpnConnections
            try:
                await ec2api.call(send, action,
                                  ec2api.params_for(action, max_results=size),
                                  retries=1)  # fmt: skip
            except ec2api.Ec2Error as err:
                if err.kind == "access":
                    run.missing.append(spec.action)
                    run.warnings.append(f"missing:{spec.action}")
                    hints.append(hint("missing_action", action=spec.action, role_arn=role_arn))
                # another error (throttling, a transient fault) is not a missing permission
            except Exception:  # noqa: BLE001 — a network fault already showed in ec2:<region>
                continue
        line = (
            texts.detail("all_allowed", n=len(project.TYPES))
            if not run.missing
            else texts.detail("some_refused", n=len(run.missing))
        )
        run.ok_l10n("permissions", hop, line, t0, hints or None)
    finally:
        with contextlib.suppress(Exception):
            await http.aclose()
    return _result(run, chain.identity, chain.hop_identity, regions)


async def _ec2_failed(
    run: Run,
    step: str,
    hop: int,
    action: str,
    exc: BaseException,
    url: str,
    view: dict[str, Any],
    t0: float,
    role_arn: Any,
    *,
    region: str,
) -> None:
    if isinstance(exc, ec2api.Ec2Error):
        code = "aws_ec2_access_denied" if exc.kind == "access" else f"aws_ec2_{exc.kind}"
        refused = hint("ec2_refused", action=action, aws_code=exc.code, role_arn=role_arn)
        run.fail(step, hop, code, f"{action} was refused ({exc.code})", t0, [refused])
        return
    if isinstance(exc, ec2api.XmlError):
        run.fail(step, hop, "aws_invalid_response", f"{action}: invalid response", t0)
        return
    err = _as_aws_error(exc, url, view)
    if err is None:
        raise exc
    run.fail(step, hop, err.code, f"{action}: {err.message}", t0,
             network_hints(err, {"service": "ec2", "region": region}) or None)  # fmt: skip
