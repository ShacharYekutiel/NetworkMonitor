"""[1.11 stage I] The shared cloud layer's one stepped Test and one policy endpoint
(docs/design-1.11.md §10, §12.2; api.md "[1.11 stage I] Shared cloud layer").

- `POST /api/cloud/test` — one stepped test on `aws.testconn.run_chain` for every cloud object:
  `target` = `connection` (1.10 `POST /api/aws/connections/test`), `account` (the default: 1.10's
  `POST /api/cloud/test`, the same body) or `traffic_source` (1.10 `POST /api/aws/flowlogs/test`).
  The rest of the body is the 1.10 body of that test, unchanged; so is the answer (same steps,
  hints and `test_id` rules).
- `POST /api/cloud/policy` — the provider's one policy generator (`netmon.aws.policies`):
  `for` = `connection` (with `connection_id`, optional `role_arn` / `external_id`; 1.10
  `POST /api/aws/connections/{id}/policies`), `traffic_source` (`source_id` and / or `source`;
  1.10 `POST /api/aws/flowlogs/policies`) or `inventory` (= `GET /api/cloud/policy`).

Admin and session only (API tokens are barred on both paths). A target follows its own toggle:
`account` / `inventory` need `cloud_inventory`, `traffic_source` needs `cloud_traffic`
(`409 feature_disabled`); a connection is configuration (no toggle). Read-only toward the cloud."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError

from netmon.api import cloud as cloud_api
from netmon.api import cloud_connections as conn_api
from netmon.api import cloud_traffic as traffic_api
from netmon.api.deps import DB, RT, Admin, Audit, SessionUser
from netmon.api.errors import ApiError
from netmon.schemas.aws import AwsTestIn, PoliciesIn
from netmon.schemas.cloud import CloudTestIn
from netmon.services.features import require

router = APIRouter()

TEST_TARGETS: dict[str, tuple[type[BaseModel], str | None]] = {
    "connection": (AwsTestIn, None),
    "account": (CloudTestIn, "cloud_inventory"),
    "traffic_source": (traffic_api.TestIn, "cloud_traffic"),
}
POLICY_TARGETS: dict[str, str | None] = {
    "connection": None,
    "traffic_source": "cloud_traffic",
    "inventory": "cloud_inventory",
}


async def _body(request: Request) -> dict[str, Any]:
    try:
        raw = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ApiError(400, "bad_request", "Malformed JSON body") from None
    if not isinstance(raw, dict):
        raise ApiError(422, "validation_error", "Request validation failed",
                       [{"loc": ["body"], "msg": "an object is required"}])  # fmt: skip
    return raw


def _choice(raw: dict[str, Any], key: str, default: str | None, allowed: dict[str, Any]) -> str:
    value = raw.pop(key, default)
    if value not in allowed:
        raise ApiError(
            422, "validation_error", "Request validation failed",
            [{"loc": ["body", key], "msg": f"one of {', '.join(allowed)}"}],
        )  # fmt: skip
    return str(value)


def _parse(model: type[BaseModel], raw: dict[str, Any]) -> Any:
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        errors = [{**e, "loc": ("body", *e.get("loc", ()))} for e in exc.errors()]
        raise RequestValidationError(errors) from None


@router.post("/api/cloud/test")
async def cloud_test(
    request: Request, user: Admin, su: SessionUser, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    raw = await _body(request)
    target = _choice(raw, "target", "account", TEST_TARGETS)
    model, feature = TEST_TARGETS[target]
    if feature is not None:
        require(rt, feature)
    body = _parse(model, raw)
    if target == "connection":
        return await conn_api.test_connection(body, user, su, rt, session, ctx)
    if target == "traffic_source":
        return await traffic_api.test_source(body, user, su, rt, session, ctx)
    return await cloud_api.test_account(body, user, su, rt, session)


class _ConnectionPolicyIn(PoliciesIn):
    connection_id: int


@router.post("/api/cloud/policy")
async def cloud_policy(
    request: Request, user: Admin, su: SessionUser, rt: RT, session: DB
) -> dict[str, Any]:
    raw = await _body(request)
    target = _choice(raw, "for", None, POLICY_TARGETS)
    feature = POLICY_TARGETS[target]
    if feature is not None:
        require(rt, feature)
    if target == "inventory":
        if raw:
            _parse(_Empty, raw)
        return await cloud_api.expected_policy(user)
    if target == "traffic_source":
        return await traffic_api.policies(_parse(traffic_api.TestIn, raw), user, su, rt, session)
    body = _parse(_ConnectionPolicyIn, raw)
    hop = PoliciesIn(role_arn=body.role_arn, external_id=body.external_id)
    return await conn_api.get_policies(body.connection_id, user, su, rt, session, hop)


class _Empty(BaseModel):
    model_config = {"extra": "forbid"}
