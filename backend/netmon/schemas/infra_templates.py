"""[infra-F0] F0-04b: request shapes of template import (api.md § [infra-F0] Endpoints) and the
`SafetySummary` / list-item types (documentation of the response dicts)."""

from __future__ import annotations

from typing import Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field

MAX_CONTENT_CHARS = 256 * 1024  # the file limit (bytes are checked again after encoding)
FILE_NAME_RE = r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$"


class TemplateImportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_name: str = Field(min_length=1, max_length=128, pattern=FILE_NAME_RE)
    content: str = Field(min_length=1, max_length=MAX_CONTENT_CHARS)
    dry_run: bool = True
    digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    replace: bool = False


class SafetyKind(TypedDict):
    kind: str
    safety_class: Literal["R1", "R2", "X"]
    queries: int


class SafetyRead(TypedDict):
    query_id: str
    kind: str
    what: str


class SafetySummary(TypedDict):
    template_id: str
    schema: Literal[2]
    version: int
    source: Literal["builtin", "user", "community"]
    overrides_builtin: bool
    kinds: list[SafetyKind]
    reads: list[SafetyRead]
    hosts: Literal["bound_device_only"]
    by_reference: list[str]
    user_sql: int
    features_required: list[str]
    warnings: list[str]


class TemplateLoadError(TypedDict):
    source: str
    file: str
    template_id: str | None
    path: str
    message: str


# keys a schema-2 list item adds over the normalised template (schema-1 items: none)
SCHEMA2_ITEM_KEYS = (
    "safety",
    "bound_count",
    "upgrade_available_count",
    "maturity",
)
