"""[infra-S4] S4-07 request bodies of the failover-cluster endpoints and the bind body's `cluster`
(api.md § [infra-S4] Endpoints)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

NodeChoice = Literal["link", "create", "skip"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClusterNodesIn(_In):
    """The node choice (bind body `cluster.nodes`, `POST …/nodes/confirm`)."""

    group_id: int
    templates: list[str] | None = Field(default=None, max_length=10)
    overrides: dict[str, NodeChoice] | None = None


class ClusterBindIn(_In):
    """`cluster` of the bind body (`windows_failover_cluster`)."""

    seed_device_id: int
    nodes: ClusterNodesIn | None = None


class NodeOrderIn(_In):
    device_ids: list[int] = Field(max_length=64)
