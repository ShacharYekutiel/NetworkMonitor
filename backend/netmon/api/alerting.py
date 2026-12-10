"""Notification channels and alert rules."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Response
from pydantic import ValidationError
from sqlalchemy import delete, func, select

from netmon.alerts.email import SmtpError
from netmon.alerts.engine import build_payload, send_to_channel
from netmon.alerts.teams import TeamsError
from netmon.alerts.telegram import TelegramError
from netmon.alerts.webhook import WebhookError
from netmon.api.common import commit_or_conflict, flush_or_conflict
from netmon.api.deps import DB, RT, Admin, Audit, Page
from netmon.api.errors import ApiError, conflict, not_found, validation_error
from netmon.models import AlertRule, AlertRuleChannel, NotificationChannel, Sensor
from netmon.schemas import (
    AlertRuleCreate,
    AlertRulePatch,
    EmailConfig,
    ExistingProblemsAction,
    ExistingProblemsDraft,
    NotificationChannelCreate,
    NotificationChannelPatch,
    ScopePreviewIn,
    TeamsConfig,
    TelegramConfig,
    WebhookConfig,
)
from netmon.services import audit, rule_scope, secretbox
from netmon.services import notification_log as nlog_svc
from netmon.services import settings as settings_svc
from netmon.services.serialize import iso, notification_channel_out, now_utc, page
from netmon.util import netcause

router = APIRouter()


def validate_channel_config(
    type_: str, config: Any, stored: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Validate a channel config. For telegram, `bot_token` follows the secret rules against
    `stored` (omitted/null keep, a new string replaces, "" is rejected)."""
    model: Any = {
        "email": EmailConfig,
        "webhook": WebhookConfig,
        "telegram": TelegramConfig,
        "teams": TeamsConfig,
    }[type_]
    try:
        out = model.model_validate(config).model_dump()
    except ValidationError as exc:
        details = [
            {
                "loc": ["body", "config", *[p for p in e["loc"]]],
                "msg": str(e["msg"]).removeprefix("Value error, "),
            }
            for e in exc.errors()
        ]
        raise ApiError(422, "validation_error", "Invalid channel config", details) from exc
    if type_ == "telegram":
        out.pop("bot_token_set", None)
        token = out.get("bot_token")
        if token is None and stored is not None:
            token = stored.get("bot_token")
        if not token:
            raise validation_error(["body", "config", "bot_token"], "a bot token is required")
        out["bot_token"] = token
    if type_ == "webhook":  # [1.8.1] url and header values: write-only secrets
        for k in ("url_set", "url_host", "headers_set"):
            out.pop(k, None)
        url = out.get("url")
        if url is None and stored is not None:
            url = stored.get("url")
        if not url:
            raise validation_error(["body", "config", "url"], "a webhook URL is required")
        out["url"] = url
        old_headers = dict((stored or {}).get("headers") or {})
        given = out.get("headers")
        if given is None:
            headers = old_headers
        else:
            headers = {}
            for name, value in given.items():
                value = old_headers.get(name) if value is None else value
                if value is None:
                    raise validation_error(
                        ["body", "config", "headers", name], "a value is required"
                    )
                headers[name] = value
        out["headers"] = headers
    if type_ == "teams":  # [2b-3] url: write-only secret like bot_token
        for k in ("url_set", "url_host", "legacy"):
            out.pop(k, None)
        url = out.get("url")
        if url is None and stored is not None:
            url = stored.get("url")
        if not url:
            raise validation_error(["body", "config", "url"], "a Teams Workflows URL is required")
        out["url"] = url
    return out


async def check_channel_egress(type_: str, config: dict[str, Any]) -> None:
    """[1.4.1] Early field error for a webhook / Teams URL the SSRF egress filter refuses
    (the filter itself is enforced when the request is made, on every hop)."""
    if type_ not in ("webhook", "teams"):
        return
    from netmon.util import egress

    reason = await egress.url_block_reason(config.get("url"))
    if reason:
        raise validation_error(["body", "config", "url"], reason)


# [1.4.2] webhook URLs often embed a token: masked in the audit like the Teams URL
CHANNEL_SECRETS = {
    "teams": ("config.url",),
    "telegram": ("config.bot_token",),
    "webhook": ("config.url",),
}


def _plain_config(ch: NotificationChannel) -> dict[str, Any]:
    """[1.4.2] The channel config with its secrets decrypted (stored encrypted)."""
    return secretbox.open_channel(ch.type, ch.id, ch.config)


def _channel_values(ch: NotificationChannel) -> dict[str, Any]:
    return {"name": ch.name, "type": ch.type, "enabled": ch.enabled, "config": _plain_config(ch)}


def _channel_entity(ch: NotificationChannel) -> audit.Entity:
    return audit.entity("notification_channel", ch.id, ch.name)


async def _unique_channel_name(session: DB, name: str, exclude: int | None = None) -> None:
    q = select(NotificationChannel.id).where(func.lower(NotificationChannel.name) == name.lower())
    if exclude is not None:
        q = q.where(NotificationChannel.id != exclude)
    if (await session.execute(q)).first():
        raise conflict("name")


async def _channels_out(session: DB, rows: list[NotificationChannel]) -> list[dict]:
    """[notif-log] the channel read model plus last send / last error from the log."""
    from netmon.api.notification_log import channel_stats

    stats = await channel_stats(session, [int(c.id) for c in rows])
    return [{**notification_channel_out(c), **stats[int(c.id)]} for c in rows]


async def _channel_out(session: DB, ch: NotificationChannel) -> dict:
    return (await _channels_out(session, [ch]))[0]


@router.get("/api/notification-channels")
async def list_channels(_: Admin, session: DB, pg: Page) -> dict:
    total = (
        await session.execute(select(func.count()).select_from(NotificationChannel))
    ).scalar_one()
    rows = (
        await session.execute(
            select(NotificationChannel)
            .order_by(NotificationChannel.name)
            .offset(pg.offset)
            .limit(pg.page_size)
        )
    ).scalars()
    return page(await _channels_out(session, list(rows)), total, pg.page, pg.page_size)


@router.post("/api/notification-channels", status_code=201)
async def create_channel(
    body: NotificationChannelCreate, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    cfg = validate_channel_config(body.type, body.config)
    await check_channel_egress(body.type, cfg)
    await _unique_channel_name(session, body.name.strip())
    ch = NotificationChannel(
        name=body.name.strip(),
        type=body.type,
        config=secretbox.strip_channel(body.type, cfg),  # sealed below: the id is in the AAD
        enabled=body.enabled,
    )
    session.add(ch)
    await flush_or_conflict(session)
    ch.config = secretbox.seal_channel(ch.type, ch.id, cfg)
    await audit.record(
        session,
        ctx,
        "notification_channel.create",
        _channel_entity(ch),
        audit.created(_channel_values(ch), CHANNEL_SECRETS.get(ch.type, ())),
        secret_keys=CHANNEL_SECRETS.get(ch.type, ()),
    )
    await commit_or_conflict(session)
    await session.refresh(ch)
    rt.config_changed("notification_channel", ch.id, "created")
    return await _channel_out(session, ch)


@router.get("/api/notification-channels/{channel_id}")
async def get_channel(channel_id: int, _: Admin, session: DB) -> dict:
    ch = await session.get(NotificationChannel, channel_id)
    if ch is None:
        raise not_found("Notification channel")
    return await _channel_out(session, ch)


@router.patch("/api/notification-channels/{channel_id}")
async def patch_channel(
    channel_id: int, body: NotificationChannelPatch, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    ch = await session.get(NotificationChannel, channel_id)
    if ch is None:
        raise not_found("Notification channel")
    before = _channel_values(ch)
    fields = body.model_fields_set
    if "type" in fields and body.type is not None and body.type != ch.type:
        raise validation_error(["body", "type"], "the channel type cannot be changed")
    if "name" in fields and body.name:
        await _unique_channel_name(session, body.name.strip(), ch.id)
        ch.name = body.name.strip()
    if "enabled" in fields and body.enabled is not None:
        ch.enabled = body.enabled
    if "config" in fields and body.config is not None:
        stored = _plain_config(ch)
        new_config = validate_channel_config(ch.type, body.config, stored=stored)
        await check_channel_egress(ch.type, new_config)
        if new_config != stored:
            ch.config = secretbox.seal_channel(ch.type, ch.id, new_config)
    secrets = CHANNEL_SECRETS.get(ch.type, ())
    changes = audit.diff(before, _channel_values(ch), secrets)
    if changes:
        await audit.record(
            session, ctx, "notification_channel.update", _channel_entity(ch), changes
        )
    await commit_or_conflict(session)
    await session.refresh(ch)
    rt.config_changed("notification_channel", ch.id, "updated")
    return await _channel_out(session, ch)


@router.delete("/api/notification-channels/{channel_id}", status_code=204)
async def delete_channel(channel_id: int, _: Admin, rt: RT, session: DB, ctx: Audit) -> Response:
    ch = await session.get(NotificationChannel, channel_id)
    if ch is None:
        raise not_found("Notification channel")
    await audit.record(
        session,
        ctx,
        "notification_channel.delete",
        _channel_entity(ch),
        audit.deleted(_channel_values(ch), CHANNEL_SECRETS.get(ch.type, ())),
    )
    await session.delete(ch)
    await session.commit()
    rt.config_changed("notification_channel", channel_id, "deleted")
    return Response(status_code=204)


@router.post("/api/notification-channels/{channel_id}/test")
async def test_channel(channel_id: int, _: Admin, rt: RT, session: DB) -> dict:
    ch = await session.get(NotificationChannel, channel_id)
    if ch is None:
        raise not_found("Notification channel")
    cfg = await settings_svc.get_all(session)
    payload = build_payload(None, None, None, None, None, None, test_time=iso(now_utc()))
    channel = {"id": ch.id, "name": ch.name, "type": ch.type, "config": _plain_config(ch)}
    await session.close()
    sender = rt.alerts.sender if rt.alerts is not None else send_to_channel
    started = rt.clock.now()
    att = await nlog_svc.attempt(sender, channel, payload, cfg["smtp"], cfg["default_language"])
    # [notif-log] the test writes a log row (stage `test`); its error text is the 502 message
    fields = att.fields(nlog_svc.channel_secrets(channel["config"], cfg["smtp"]))
    detail = None
    if isinstance(att.receipt, dict) and att.receipt.get("subject"):
        detail = {"subject": str(att.receipt["subject"])[:200]}
    await nlog_svc.log_entries(
        rt,
        [
            nlog_svc.Entry(
                time=started,
                stage="test",
                **nlog_svc.channel_ref(channel),
                **fields,
                detail=detail,
            )
        ],
    )
    exc = att.exc
    if exc is None:
        return {"ok": True, "message": "sent"}
    msg = fields.get("error") or type(exc).__name__
    err: ApiError | None = None
    if isinstance(exc, SmtpError):
        err = ApiError(502, "smtp_error", msg)
    elif isinstance(exc, WebhookError):
        err = ApiError(502, "webhook_error", msg)
    elif isinstance(exc, TelegramError):
        err = ApiError(502, "telegram_error", msg)
    elif isinstance(exc, TeamsError):
        err = ApiError(502, "teams_error", msg)
    if err is None:
        raise exc
    # [1.10.0] owner item 3: the plain cause + "What to check" hints of a connection failure
    err.extra.update(netcause.error_extra(exc, host=_channel_host(channel, cfg["smtp"])))
    if isinstance(exc, SmtpError | WebhookError):
        raise err from exc
    raise err from None


def _channel_host(channel: dict[str, Any], smtp: dict[str, Any]) -> str | None:
    """The host a channel Test reaches (for the hints' values): the SMTP server, the webhook /
    Teams URL's host, or the Telegram API."""
    if channel["type"] == "email":
        return (smtp or {}).get("host") or None
    if channel["type"] == "telegram":
        from netmon.alerts import telegram

        return netcause.host_of_url(telegram.api_base())
    return netcause.host_of_url((channel.get("config") or {}).get("url"))


# ---------------------------------------------------------------- alert rules
async def _rules_out(session: DB, rows: list[AlertRule]) -> list[dict]:
    """[scope] scopes and matched counts for a page of rules in a few queries."""
    scopes = await rule_scope.load(session, [r.id for r in rows])
    counts = await rule_scope.counts(session, scopes)
    return [await _rule_out(session, r, scopes.get(r.id), counts.get(r.id, 0)) for r in rows]


async def _rule_out(
    session: DB, r: AlertRule, scope: rule_scope.Scope | None = None, count: int | None = None
) -> dict:
    if scope is None:
        scope = (await rule_scope.load(session, [r.id])).get(r.id) or rule_scope.Scope()
    if count is None:
        count = (await rule_scope.counts(session, {r.id: scope})).get(r.id, 0)
    legacy = scope.legacy_sensor_id
    chans = (
        (
            await session.execute(
                select(AlertRuleChannel.channel_id)
                .where(AlertRuleChannel.rule_id == r.id)
                .order_by(AlertRuleChannel.channel_id)
            )
        )
        .scalars()
        .all()
    )
    sensor_name = None
    if legacy is not None:
        sensor_name = (
            await session.execute(select(Sensor.name).where(Sensor.id == legacy))
        ).scalar_one_or_none()
    return {
        "id": r.id,
        "name": r.name,
        "sensor_id": legacy,  # [scope] legacy: the one specific sensor, else null
        "sensor_name": sensor_name,
        "scope": scope.out(),  # [scope]
        "scope_empty": scope.empty,
        "matched_sensor_count": int(count),
        "on_statuses": list(r.on_statuses),
        "delay_s": r.delay_s,
        "enabled": r.enabled,
        "channel_ids": list(chans),
        "escalation_after_s": r.escalation_after_s,
        "escalation_channel_ids": sorted(r.escalation_channel_ids or []),
        "repeat_every_s": r.repeat_every_s,
        "ai_note": bool(getattr(r, "ai_note", False)),  # [3b]
        "severities": _severities(getattr(r, "severities", None)),  # [severity]
        "grouping_mode": getattr(r, "grouping_mode", None),  # [grouping] null = global mode
        "created_at": iso(r.created_at),
        "updated_at": iso(r.updated_at),
    }


async def _check_refs(
    session: DB,
    sensor_id: int | None,
    channel_ids: list[int] | None,
    scope: rule_scope.Scope | None = None,
    *,
    allow_empty_scope: bool = False,
) -> None:
    """`sensor_id`: the legacy input (pass it only when no `scope` was given, [scope])."""
    if sensor_id is not None and await session.get(Sensor, sensor_id) is None:
        raise validation_error(["body", "sensor_id"], "sensor does not exist")
    if scope is not None:
        await rule_scope.validate(session, scope, allow_empty=allow_empty_scope)
    if channel_ids is not None:
        found = set(
            (
                await session.execute(
                    select(NotificationChannel.id).where(NotificationChannel.id.in_(channel_ids))
                )
            ).scalars()
        )
        missing = [c for c in channel_ids if c not in found]
        if missing:
            raise validation_error(["body", "channel_ids"], f"unknown channel id(s): {missing}")


def _legacy_sensor_id(body: Any) -> int | None:
    """[scope] The legacy `sensor_id` input: only when the body has no `scope` (which wins)."""
    fields = body.model_fields_set
    if "scope" in fields or "sensor_id" not in fields:
        return None
    return body.sensor_id  # type: ignore[no-any-return]


def _dedupe(values: list[Any]) -> list[Any]:
    return list(dict.fromkeys(values))


async def _check_escalation(
    session: DB,
    on_statuses: list[str],
    delay_s: int,
    escalation_after_s: int | None,
    escalation_channel_ids: list[int],
    repeat_every_s: int | None,
    check_channels: bool,
) -> None:
    """[2b-1] escalation_after_s and escalation_channel_ids together; >= delay_s;
    escalation/repeat need down or warning in on_statuses; channels must exist."""
    if (escalation_after_s is None) != (not escalation_channel_ids):
        loc = "escalation_channel_ids" if escalation_after_s is not None else "escalation_after_s"
        raise validation_error(
            ["body", loc], "escalation_after_s and escalation_channel_ids must be given together"
        )
    if escalation_after_s is not None and escalation_after_s < delay_s:
        raise validation_error(["body", "escalation_after_s"], "must be >= delay_s")
    if (escalation_after_s is not None or repeat_every_s is not None) and not (
        {"down", "warning"} & set(on_statuses)
    ):
        raise validation_error(
            ["body", "on_statuses"], "escalation and reminders need down or warning"
        )
    if check_channels and escalation_channel_ids:
        found = set(
            (
                await session.execute(
                    select(NotificationChannel.id).where(
                        NotificationChannel.id.in_(escalation_channel_ids)
                    )
                )
            ).scalars()
        )
        missing = [c for c in escalation_channel_ids if c not in found]
        if missing:
            raise validation_error(
                ["body", "escalation_channel_ids"], f"unknown channel id(s): {missing}"
            )


@router.get("/api/alert-rules")
async def list_rules(_: Admin, session: DB, pg: Page, sensor_id: str | None = None) -> dict:
    stmt = select(AlertRule)
    if sensor_id is not None:
        if sensor_id == "global":
            stmt = stmt.where(AlertRule.scope_mode == "all")
        else:
            try:
                sid = int(sensor_id)
                if not 0 < sid < 2**31:  # [1.8.1] an id out of range is a 422, not a 500
                    raise ValueError(sensor_id)
            except ValueError as exc:
                raise validation_error(
                    ["query", "sensor_id"], "must be an integer or 'global'"
                ) from exc
            # [scope] the selected rules whose scope matches the sensor now
            stmt = stmt.where(
                AlertRule.scope_mode == "selected",
                func.alert_rule_covers(AlertRule.id, sid),
            )
    total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = (
        (
            await session.execute(
                stmt.order_by(AlertRule.name, AlertRule.id).offset(pg.offset).limit(pg.page_size)
            )
        )
        .scalars()
        .all()
    )
    return page(await _rules_out(session, list(rows)), total, pg.page, pg.page_size)


def _rule_values(r: AlertRule, channel_ids: list[int], scope: rule_scope.Scope) -> dict[str, Any]:
    return {
        "name": r.name,
        "scope": scope.out(),  # [scope] in place of the 1.7.0 `sensor_id`
        "on_statuses": list(r.on_statuses or []),
        "delay_s": r.delay_s,
        "enabled": r.enabled,
        "channel_ids": sorted(channel_ids),
        "escalation_after_s": r.escalation_after_s,
        "escalation_channel_ids": sorted(r.escalation_channel_ids or []),
        "repeat_every_s": r.repeat_every_s,
        "ai_note": bool(r.ai_note),  # [3b] audited by alert_rule.update
        "severities": _severities(r.severities),  # [severity]
        "grouping_mode": r.grouping_mode,  # [grouping]
    }


def _severities(values: Any) -> list[str]:
    """[severity] stored set in level order (critical first)."""
    from netmon.services.severity import LEVELS

    got = set(values or [])
    return [lvl for lvl in LEVELS if lvl in got]


async def _rule_scope(session: DB, rule_id: int) -> rule_scope.Scope:
    return (await rule_scope.load(session, [rule_id])).get(rule_id) or rule_scope.Scope()


async def _rule_channel_ids(session: DB, rule_id: int) -> list[int]:
    return list(
        (
            await session.execute(
                select(AlertRuleChannel.channel_id).where(AlertRuleChannel.rule_id == rule_id)
            )
        ).scalars()
    )


def _rule_entity(r: AlertRule) -> audit.Entity:
    return audit.entity("alert_rule", r.id, r.name)


@router.post("/api/alert-rules", status_code=201)
async def create_rule(body: AlertRuleCreate, _: Admin, rt: RT, session: DB, ctx: Audit) -> dict:
    channel_ids = _dedupe(body.channel_ids)
    scope = rule_scope.from_request(body, None)
    assert scope is not None
    await _check_refs(session, _legacy_sensor_id(body), channel_ids, scope)
    esc_ids = _dedupe(body.escalation_channel_ids)
    await _check_escalation(
        session,
        list(body.on_statuses),
        body.delay_s,
        body.escalation_after_s,
        esc_ids,
        body.repeat_every_s,
        True,
    )
    r = AlertRule(
        name=body.name.strip(),
        on_statuses=_dedupe(list(body.on_statuses)),
        delay_s=body.delay_s,
        enabled=body.enabled,
        escalation_after_s=body.escalation_after_s,
        escalation_channel_ids=esc_ids,
        repeat_every_s=body.repeat_every_s,
        ai_note=body.ai_note,
        severities=_severities(body.severities),
        grouping_mode=body.grouping_mode,  # [grouping]
    )
    session.add(r)
    await session.flush()
    await rule_scope.save(session, r.id, scope)  # [scope]
    for cid in channel_ids:
        session.add(AlertRuleChannel(rule_id=r.id, channel_id=cid))
    await audit.record(
        session,
        ctx,
        "alert_rule.create",
        _rule_entity(r),
        audit.created(_rule_values(r, channel_ids, scope)),
    )
    await commit_or_conflict(session)
    await session.refresh(r)
    rt.config_changed("alert_rule", r.id, "created")
    return await _rule_out(session, r)


@router.post("/api/alert-rules/scope-preview")
async def scope_preview(body: ScopePreviewIn, _: Admin, session: DB) -> dict:
    """[scope] What an unsaved scope matches now (an empty `selected` scope previews 0)."""
    scope = rule_scope.Scope.of_input(body.scope)
    await rule_scope.validate(session, scope, allow_empty=True)
    return await rule_scope.preview(session, scope, body.limit)


@router.get("/api/alert-rules/{rule_id}")
async def get_rule(rule_id: int, _: Admin, session: DB) -> dict:
    r = await session.get(AlertRule, rule_id)
    if r is None:
        raise not_found("Alert rule")
    return await _rule_out(session, r)


@router.patch("/api/alert-rules/{rule_id}")
async def patch_rule(
    rule_id: int, body: AlertRulePatch, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    r = await session.get(AlertRule, rule_id)
    if r is None:
        raise not_found("Alert rule")
    old_channels = await _rule_channel_ids(session, r.id)
    old_scope = await _rule_scope(session, r.id)
    before = _rule_values(r, old_channels, old_scope)
    fields = body.model_fields_set
    channel_ids = _dedupe(body.channel_ids) if body.channel_ids is not None else None
    if "channel_ids" in fields and body.channel_ids is None:
        raise validation_error(["body", "channel_ids"], "must be a non-empty list")
    if "on_statuses" in fields and body.on_statuses is None:
        raise validation_error(["body", "on_statuses"], "must be a non-empty list")
    new_scope = rule_scope.from_request(body, set(fields))  # [scope] None = unchanged
    await _check_refs(session, _legacy_sensor_id(body), channel_ids, new_scope)
    if "name" in fields and body.name:
        r.name = body.name.strip()
    if body.on_statuses is not None:
        r.on_statuses = _dedupe(list(body.on_statuses))
    if body.delay_s is not None:
        r.delay_s = body.delay_s
    if body.enabled is not None:
        r.enabled = body.enabled
    if "escalation_after_s" in fields:
        r.escalation_after_s = body.escalation_after_s
        if body.escalation_after_s is None:
            r.escalation_channel_ids = []  # clearing the escalation clears its channels
    if "escalation_channel_ids" in fields and body.escalation_channel_ids is not None:
        r.escalation_channel_ids = _dedupe(body.escalation_channel_ids)
    if "repeat_every_s" in fields:
        r.repeat_every_s = body.repeat_every_s
    if body.ai_note is not None:  # [3b]
        r.ai_note = body.ai_note
    if body.severities is not None:  # [severity] [] = every severity
        r.severities = _severities(body.severities)
    if "grouping_mode" in fields:  # [grouping] null = the global alert_grouping_mode
        r.grouping_mode = body.grouping_mode
    await _check_escalation(
        session,
        list(r.on_statuses),
        int(r.delay_s),
        r.escalation_after_s,
        list(r.escalation_channel_ids or []),
        r.repeat_every_s,
        "escalation_channel_ids" in fields,
    )
    if channel_ids is not None:
        await session.execute(delete(AlertRuleChannel).where(AlertRuleChannel.rule_id == r.id))
        for cid in channel_ids:
            session.add(AlertRuleChannel(rule_id=r.id, channel_id=cid))
    scope = old_scope
    if new_scope is not None and new_scope.out() != old_scope.out():
        await session.flush()
        await rule_scope.save(session, r.id, new_scope)
        scope = new_scope
        r.updated_at = now_utc()  # the scope lives in other tables
    changes = audit.diff(
        before,
        _rule_values(r, channel_ids if channel_ids is not None else old_channels, scope),
    )
    if changes:
        await audit.record(session, ctx, "alert_rule.update", _rule_entity(r), changes)
    await commit_or_conflict(session)
    await session.refresh(r)
    rt.config_changed("alert_rule", r.id, "updated")
    return await _rule_out(session, r)


@router.delete("/api/alert-rules/{rule_id}", status_code=204)
async def delete_rule(rule_id: int, _: Admin, rt: RT, session: DB, ctx: Audit) -> Response:
    r = await session.get(AlertRule, rule_id)
    if r is None:
        raise not_found("Alert rule")
    await audit.record(
        session,
        ctx,
        "alert_rule.delete",
        _rule_entity(r),
        audit.deleted(
            _rule_values(
                r, await _rule_channel_ids(session, r.id), await _rule_scope(session, r.id)
            )
        ),
    )
    await session.delete(r)
    await session.commit()
    if rt.alerts is not None:  # [grouping] members without a rule are dropped
        await rt.alerts.members_changed(None)
    rt.config_changed("alert_rule", rule_id, "deleted")
    return Response(status_code=204)


# ---------------------------------------------------------------- [existing]
@router.post("/api/alert-rules/existing-problems/preview")
async def existing_problems_draft_preview(
    body: ExistingProblemsDraft, _: Admin, rt: RT, session: DB, pg: Page
) -> dict:
    """[existing] The create form: sensors the draft rule would cover that are already in a
    problem state, and what each option would send (docs/alert-existing-problems.md)."""
    from netmon.services import existing_problems as ep

    channel_ids = _dedupe(body.channel_ids)
    scope = rule_scope.from_request(body, None)  # [scope] `scope` wins over `sensor_id`
    assert scope is not None
    await _check_refs(session, _legacy_sensor_id(body), channel_ids, scope, allow_empty_scope=True)
    if body.rule_id is not None and await session.get(AlertRule, body.rule_id) is None:
        raise not_found("Alert rule")
    spec = ep.Spec(
        id=body.rule_id,  # [scope] an edit: the rule's live rows are `already_handled`
        name=(body.name or "").strip(),
        scope=scope,
        on_statuses=_dedupe(list(body.on_statuses)),
        severities=_severities(body.severities),
        channel_ids=channel_ids,
        escalation_after_s=body.escalation_after_s,
        escalation_channel_ids=_dedupe(body.escalation_channel_ids),
        repeat_every_s=body.repeat_every_s,
        grouping_mode=body.grouping_mode,
    )
    return await ep.preview(session, rt, spec, pg.page, min(pg.page_size, 100))


@router.get("/api/alert-rules/{rule_id}/existing-problems")
async def existing_problems_preview(rule_id: int, _: Admin, rt: RT, session: DB, pg: Page) -> dict:
    """[existing] The stored rule as if it were enabled now (the enable switch asks first)."""
    from netmon.services import existing_problems as ep

    spec = await ep.spec_of_rule(session, rule_id)
    if spec is None:
        raise not_found("Alert rule")
    spec.enabled = True
    return await ep.preview(session, rt, spec, pg.page, min(pg.page_size, 100))


@router.post("/api/alert-rules/{rule_id}/existing-problems")
async def existing_problems_action(
    rule_id: int, body: ExistingProblemsAction, user: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    """[existing] Send one summary per channel (`summary`) or notify the existing problems as
    new ones (`notify`). Idempotent by `request_id`."""
    from types import SimpleNamespace

    from netmon.services import existing_problems as ep

    actor = SimpleNamespace(id=user.id, username=user.username)
    await session.close()  # the action runs in its own transactions (under the engine lock)
    rid = body.request_id.lower()
    if body.action == "summary":
        return await ep.run_summary(rt, rule_id, rid, actor, ctx)
    return await ep.run_notify(
        rt,
        rule_id,
        rid,
        actor,
        ctx,
        confirm_flood=body.confirm_flood,
        expected_messages=body.expected_messages,
    )
