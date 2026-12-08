"""[1.8.0] Assistant tables as files: Excel (.xlsx) or CSV (api.md § [1.8.0] Assistant table
export).

- ``GET /api/assistant/tables/{message_id}/{seq}?format=xlsx|csv`` — a **data table**: the rows
  of tool call `seq` of assistant message `message_id`, rebuilt from the system's data. The tool
  is run again with its stored arguments (IP placeholders translated with the conversation's
  map), for the current user, at the answer's time (`started_at`, so relative time windows are
  the answer's), with its row limit raised to `tables.EXPORT_MAX_ROWS`; the result passes the
  assistant's redaction (secrets always; control characters removed). The tool's feature gate
  must still be open (409 ``feature_disabled`` otherwise).
- ``GET /api/assistant/messages/{message_id}/tables/{index}?format=xlsx|csv`` — a **table as
  shown**: the `index`-th Markdown table (0-based, document order) of the stored answer text,
  labelled "as shown in the chat" in the file.

Same access as the chat: admin and an interactive session (API tokens 403), the `assistant`
feature ON, and only the owner of the conversation (another user's message → 404). Every
download is audited ``assistant.export`` (message, source, tool, format, rows, capped — no
arguments, no cell data). There are no public links: the browser downloads with its session.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from netmon.api.assistant_chat import AdminSession
from netmon.api.deps import DB, RT, Audit
from netmon.api.errors import ApiError, not_found
from netmon.assistant import agent, conversations, redact, tables, tools
from netmon.services import audit
from netmon.services.features import feature_disabled

router = APIRouter(dependencies=[Depends(feature_disabled("assistant"))])
EXPORT_TIMEOUT_S = 30.0
Format = Literal["xlsx", "csv"]


def _now(rt: Any) -> datetime:
    clock = getattr(rt, "clock", None)
    if clock is not None:
        return clock.now()  # type: ignore[no-any-return]
    from netmon.services.serialize import now_utc

    return now_utc()


async def _question(session: AsyncSession, conversation_id: int, seq: int) -> str:
    """The user's question this answer replies to (secrets redacted, ≤ 2000 characters)."""
    q = (
        await session.execute(
            text(
                "SELECT content FROM assistant_messages WHERE conversation_id = :c AND seq < :s "
                "AND role = 'user' ORDER BY seq DESC LIMIT 1"
            ),
            {"c": conversation_id, "s": seq},
        )
    ).scalar()
    return redact.apply_text(q or "")[:2000]


def _file_response(data: bytes, media_type: str, name: str, capped: bool) -> Response:
    headers = {
        "Content-Disposition": f'attachment; filename="{name}"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    if capped:
        headers["X-Netmon-Truncated"] = "true"
    return Response(data, media_type=media_type, headers=headers)


async def _audit(session: AsyncSession, ctx: Any, message_id: int, changes: dict[str, Any]) -> None:
    await audit.record(
        session,
        ctx,
        "assistant.export",
        audit.entity("assistant_message", message_id),
        {"message_id": message_id, **changes},
    )
    await session.commit()


async def _rerun(
    rt: Any,
    tool: tools.ToolDef,
    *,
    args: dict[str, Any],
    redaction_map: dict[str, str],
    user: Any,
    now: datetime,
    timezone: str,
    gate: tools.GateInfo,
    limit: int = tables.EXPORT_MAX_ROWS,
    timeout_s: float = EXPORT_TIMEOUT_S,
) -> tools.ToolOutput:
    ipmap = redact.IpMap.from_stored(redaction_map) if redaction_map else None
    try:
        real = tool.args.model_validate(redact.translate_args(args, ipmap))
    except Exception as exc:  # noqa: BLE001 (stored args no longer valid / unknown placeholder)
        raise ApiError(409, "export_unavailable", "This table can no longer be rebuilt") from exc
    if "limit" in type(real).model_fields:
        # the file holds the full result up to the export cap, not the chat's few rows
        object.__setattr__(real, "limit", limit)

    async def call() -> tools.ToolOutput:
        async with rt.sessionmaker() as session:
            try:
                await tools.read_only(session)
                ctx = tools.ToolCtx(
                    rt=rt,
                    session=session,
                    user_id=user.id,
                    username=user.username,
                    role=user.role,
                    now=now,
                    timezone=timezone,
                    purpose=gate.purpose,
                    gate=gate,
                )
                return await tool.handler(ctx, real)
            finally:
                await session.rollback()

    try:
        return await asyncio.wait_for(call(), timeout_s)
    except TimeoutError:
        raise ApiError(504, "export_timeout", "Building the file took too long") from None
    except tools.ToolError as exc:
        if exc.code == "not_found":
            raise not_found("Table data") from None
        raise ApiError(409, "export_unavailable", exc.detail or exc.code) from None


async def direct_max_rows(session: AsyncSession) -> int:
    """[ops] `assistant_export_direct_max_rows` (was the fixed `tables.EXPORT_MAX_ROWS`)."""
    from netmon.services import settings as settings_svc

    return int(await settings_svc.get(session, "assistant_export_direct_max_rows"))


def _lang(user: Any) -> str:
    return "he" if (getattr(user, "language", "en") or "en") == "he" else "en"


async def data_table_source(
    rt: Any, session: AsyncSession, user: Any, message_id: int, seq: int
) -> dict[str, Any]:
    """[ops] The checks of a data table file (owner's message, tool known, its gate open):
    404 / 409 as the direct download. Shared with the `export.assistant_table` kind."""
    row = (
        (
            await session.execute(
                text(
                    "SELECT t.tool, t.ok, t.arguments, t.started_at, m.purpose, m.seq AS mseq, "
                    "m.created_at, m.conversation_id, c.redaction_map FROM assistant_tool_calls t "
                    "JOIN assistant_messages m ON m.id = t.message_id "
                    "JOIN assistant_conversations c ON c.id = m.conversation_id "
                    "WHERE t.message_id = :m AND t.seq = :s AND c.user_id = :u"
                ),
                {"m": message_id, "s": seq, "u": user.id},
            )
        )
        .mappings()
        .first()
    )
    tools.ensure_loaded()
    tool = tools.REGISTRY.get(row["tool"]) if row is not None else None
    if row is None or not row["ok"] or tool is None or tool.name == "export_table":
        raise not_found("Table")
    s = await agent._settings(rt, session)  # noqa: SLF001
    gate = agent.gate_info(rt, s, row["purpose"])
    reason = tools.gate_reason(tool, gate)
    if reason is not None:
        raise ApiError(
            409,
            "feature_disabled",
            "The data behind this table is turned off",
            [{"tool": tool.name, "reason": reason}],
        )
    return {"row": dict(row), "tool": tool, "settings": s, "gate": gate}


async def data_table_export(
    rt: Any,
    session: AsyncSession,
    user: Any,
    src: dict[str, Any],
    *,
    max_rows: int,
    timeout_s: float,
    now: datetime,
) -> tables.Export:
    """Re-run the tool (row limit `max_rows`) and build the export (redacted)."""
    row, tool, s = src["row"], src["tool"], src["settings"]
    stored = row["redaction_map"]
    args = row["arguments"]
    out = await _rerun(
        rt,
        tool,
        args=json.loads(args) if isinstance(args, str) else dict(args or {}),
        redaction_map=json.loads(stored) if isinstance(stored, str) else dict(stored or {}),
        user=user,
        now=row["started_at"],
        timezone=s.get("timezone") or "UTC",
        gate=src["gate"],
        limit=max_rows,
        timeout_s=timeout_s,
    )
    data = redact.apply(out.data)  # secrets always (the user sees real addresses, as in chat)
    rows = tables.find_rows(data)
    if not rows:
        raise not_found("Table data")
    tz = tables.zone(s.get("timezone"))
    return tables.data_export(
        rows,
        tool=tool.name,
        capped=bool(out.truncated),
        max_rows=max_rows,
        lang=_lang(user),
        tz=tz,
        question=await _question(session, int(row["conversation_id"]), int(row["mseq"])),
        username=user.username,
        generated_at=now,
        answered_at=row["created_at"],
    )


def data_table_name(src: dict[str, Any], now: datetime, fmt: str) -> str:
    tz = tables.zone(src["settings"].get("timezone"))
    return tables.filename("data", src["tool"].name, now, tz, fmt)


async def shown_table_source(
    rt: Any, session: AsyncSession, user: Any, message_id: int, index: int
) -> dict[str, Any]:
    """[ops] The checks of a "table as shown" file: 404 as the direct download."""
    msg = await conversations.get_message_row(session, message_id, user.id)
    if msg is None or msg["role"] != "assistant":
        raise not_found("Message")
    found = tables.markdown_tables(msg.get("content") or "")
    if index < 0 or index >= len(found):
        raise not_found("Table")
    s = await agent._settings(rt, session)  # noqa: SLF001
    return {"msg": dict(msg), "table": found[index], "settings": s}


async def shown_table_export(
    session: AsyncSession, user: Any, src: dict[str, Any], *, max_rows: int, now: datetime
) -> tables.Export:
    msg, tbl, s = src["msg"], src["table"], src["settings"]
    tz = tables.zone(s.get("timezone"))
    tbl.rows = [[redact.apply_text(c) for c in r] for r in tbl.rows]
    tbl.header = [redact.apply_text(c) for c in tbl.header]
    return tables.shown_export(
        tbl,
        max_rows=max_rows,
        lang=_lang(user),
        tz=tz,
        question=await _question(session, int(msg["conversation_id"]), int(msg["seq"])),
        username=user.username,
        generated_at=now,
        answered_at=msg["created_at"],
    )


def shown_table_name(src: dict[str, Any], now: datetime, fmt: str) -> str:
    tz = tables.zone(src["settings"].get("timezone"))
    return tables.filename("shown", None, now, tz, fmt)


async def record_export(
    session: AsyncSession, ctx: Any, message_id: int, changes: dict[str, Any]
) -> None:
    """The `assistant.export` audit row (once per file)."""
    await _audit(session, ctx, message_id, changes)


@router.get("/api/assistant/tables/{message_id}/{seq}")
async def export_data_table(
    message_id: int,
    seq: int,
    user: AdminSession,
    rt: RT,
    session: DB,
    ctx: Audit,
    format: Format = Query("xlsx"),  # noqa: A002
) -> Response:
    src = await data_table_source(rt, session, user, message_id, seq)
    now = _now(rt)
    exp = await data_table_export(
        rt,
        session,
        user,
        src,
        max_rows=await direct_max_rows(session),
        timeout_s=EXPORT_TIMEOUT_S,
        now=now,
    )
    body, media = exp.build(format)
    await _audit(
        session,
        ctx,
        message_id,
        {
            "source": "data",
            "seq": seq,
            "tool": src["tool"].name,
            "format": format,
            "rows": len(exp.rows),
            "capped": exp.capped,
        },
    )
    return _file_response(body, media, data_table_name(src, now, format), exp.capped)


@router.get("/api/assistant/messages/{message_id}/tables/{index}")
async def export_shown_table(
    message_id: int,
    index: int,
    user: AdminSession,
    rt: RT,
    session: DB,
    ctx: Audit,
    format: Format = Query("xlsx"),  # noqa: A002
) -> Response:
    src = await shown_table_source(rt, session, user, message_id, index)
    now = _now(rt)
    exp = await shown_table_export(
        session, user, src, max_rows=await direct_max_rows(session), now=now
    )
    body, media = exp.build(format)
    await _audit(
        session,
        ctx,
        message_id,
        {
            "source": "shown",
            "index": index,
            "format": format,
            "rows": len(exp.rows),
            "capped": exp.capped,
        },
    )
    return _file_response(body, media, shown_table_name(src, now, format), exp.capped)
