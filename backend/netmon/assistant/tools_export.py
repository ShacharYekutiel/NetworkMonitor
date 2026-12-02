"""[1.8.0] ``export_table``: the model's way to hand the user a table as a file ("give me this
in Excel"). It writes nothing and builds no file: it checks that the ``table_ref`` belongs to a
tool result of this user's conversations and answers ``download_ready``; the chat shows a
download card (Excel or CSV, the user's choice) for that step, and the file itself is built by
``GET /api/assistant/tables/{message_id}/{seq}`` from the system's data
(`netmon.assistant.tables`)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field
from sqlalchemy import text

from netmon.assistant import tables
from netmon.assistant.tools import (
    Args,
    ToolCtx,
    ToolDef,
    ToolError,
    ToolOutput,
    purpose_gate,
    register,
)

DESCRIPTION = (
    "Give the user a downloadable file (Excel .xlsx or CSV) of a table. Call it whenever the "
    "user asks for a file, a spreadsheet, Excel, xlsx, CSV or an export of data (in any "
    "language, e.g. 'give me this in Excel', 'export to CSV', 'תן לי את זה באקסל', "
    "'אפשר קובץ אקסל?', 'ייצא ל-CSV'). `table_ref` is the `table_ref` of the tool result that "
    "holds the rows (exactly as given there, e.g. table/12/3); if no result in this "
    "conversation holds the data yet, call the tool that fetches it first. The file holds the "
    "full result (up to 5,000 rows), not only the rows shown in the chat. Use format csv only "
    "when CSV is asked for. After the call, tell the user in one short sentence that the "
    "download is under the answer; do not write the table or the file contents yourself."
)


class ExportTableArgs(Args):
    table_ref: str = Field(
        ...,
        pattern=r"^table/\d{1,19}/\d{1,10}$",
        description="The table_ref of the tool result to export, e.g. table/12/3.",
    )
    format: Literal["xlsx", "csv"] = Field(
        "xlsx", description="xlsx (Excel, the default) or csv; the user can still switch."
    )


async def export_table(ctx: ToolCtx, a: ExportTableArgs) -> ToolOutput:
    parsed = tables.parse_table_ref(a.table_ref)
    if parsed is None:
        raise ToolError("invalid_arguments", "table_ref must look like table/12/3")
    mid, seq = parsed
    row = (
        await ctx.session.execute(
            text(
                "SELECT t.tool, t.ok, t.rows FROM assistant_tool_calls t "
                "JOIN assistant_messages m ON m.id = t.message_id "
                "JOIN assistant_conversations c ON c.id = m.conversation_id "
                "WHERE t.message_id = :m AND t.seq = :s AND c.user_id = :u"
            ),
            {"m": mid, "s": seq, "u": ctx.user_id},
        )
    ).first()
    if row is None or not row[1] or row[0] == "export_table":
        raise ToolError(
            "not_found",
            "unknown table_ref: use the table_ref of a tool result in this conversation",
        )
    return ToolOutput(
        {
            "status": "download_ready",
            "file_ref": a.table_ref,
            "format": a.format,
            "source_tool": row[0],
        },
        1,
        note=(
            "The user now sees a download card for this table under your answer (Excel or "
            "CSV, their choice). Say so in one short sentence; do not repeat the table."
        ),
    )


register(
    ToolDef(
        name="export_table",
        description=DESCRIPTION,
        args=ExportTableArgs,
        handler=export_table,
        gate=purpose_gate("ask"),
    )
)
