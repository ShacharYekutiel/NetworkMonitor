"""[1.11] `template_bindings` holds the links of both template schemas. Every 1.10 code path
that reads bindings through the ORM must keep seeing exactly the schema-2 rows it saw in 1.10,
so a session-wide criteria adds `schema = 2` to every ORM SELECT / UPDATE / DELETE that touches
`TemplateBinding` (subqueries, relationship loads and `Session.get` included). Link-aware code
opts out per statement with `.execution_options(**ALL_SCHEMAS)`.

Raw SQL (`text()`) is not covered: the raw statements that enumerate bindings by device or
without a filter carry `schema = 2` themselves (tests: test_links_guard.py)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import ORMExecuteState, Session, with_loader_criteria

from netmon.models.infra import TemplateBinding

OPTION = "netmon_all_link_schemas"
ALL_SCHEMAS: dict[str, Any] = {OPTION: True}

_SCHEMA2_ONLY = with_loader_criteria(
    TemplateBinding, TemplateBinding.schema == 2, include_aliases=True
)


def _schema2_only(state: ORMExecuteState) -> None:
    if state.execution_options.get(OPTION):
        return
    if state.is_select or state.is_update or state.is_delete:
        state.statement = state.statement.options(_SCHEMA2_ONLY)


def install() -> None:
    """Idempotent (module import installs it)."""
    if not event.contains(Session, "do_orm_execute", _schema2_only):
        event.listen(Session, "do_orm_execute", _schema2_only)


install()
