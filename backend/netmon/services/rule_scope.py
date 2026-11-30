"""[scope] The scope of an alert rule: all sensors, or chosen sensors / sensor types / groups /
devices (release 1.8.0; api.md / data-model.md "[scope]").

Two implementations of one matching rule, kept equal by tests (tests/test_rule_scope.py):

- the SQL function `alert_rule_covers(rule_id, sensor_id)` (migration 0025): one (rule, sensor)
  pair, used by the alert engine wherever it decides whether a rule applies to a sensor (status
  change, due rows, maintenance / flapping re-arm, incidents);
- `matches_cte` here: set-based, every sensor a scope matches, for a stored rule (or many) or for
  an unsaved draft; used for `matched_sensor_count`, the scope preview, existing problems and the
  `alert_rule_id` sensor filter.

A sensor matches a `selected` scope when it is one of `sensor_ids`, or when a filter exists (any
of `sensor_types` / `group_ids` / `device_ids` non-empty) and it passes it: its type is listed
(or none is), and its device is listed or its device's group or an ancestor is listed (or
neither devices nor groups are listed). A `selected` scope with nothing in it matches nothing."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from netmon.api.errors import validation_error

MODES = ("all", "selected")
# SQL boolean: rule alias `r` covers sensor id expression (the engine's per-row check)
COVERS = "(({r}.scope_mode = 'all') OR alert_rule_covers({r}.id, {s}))"


@dataclass
class Scope:
    mode: str = "all"
    sensor_ids: list[int] = field(default_factory=list)
    sensor_types: list[str] = field(default_factory=list)
    group_ids: list[int] = field(default_factory=list)
    device_ids: list[int] = field(default_factory=list)

    def normalized(self) -> Scope:
        return Scope(
            mode=self.mode,
            sensor_ids=sorted({int(x) for x in self.sensor_ids}),
            sensor_types=sorted({str(x) for x in self.sensor_types}),
            group_ids=sorted({int(x) for x in self.group_ids}),
            device_ids=sorted({int(x) for x in self.device_ids}),
        )

    @property
    def lists_empty(self) -> bool:
        return not (self.sensor_ids or self.sensor_types or self.group_ids or self.device_ids)

    @property
    def has_filter(self) -> bool:
        return bool(self.sensor_types or self.group_ids or self.device_ids)

    @property
    def empty(self) -> bool:
        """`selected` with nothing in it: matches nothing (api.md `scope_empty`)."""
        return self.mode == "selected" and self.lists_empty

    @property
    def legacy_sensor_id(self) -> int | None:
        """api.md: `sensor_id` = N when the scope is exactly one specific sensor."""
        if (
            self.mode == "selected"
            and len(self.sensor_ids) == 1
            and not self.has_filter
        ):
            return int(self.sensor_ids[0])
        return None

    def out(self) -> dict[str, Any]:
        n = self.normalized()
        return {
            "mode": n.mode,
            "sensor_ids": n.sensor_ids,
            "sensor_types": n.sensor_types,
            "group_ids": n.group_ids,
            "device_ids": n.device_ids,
        }

    @classmethod
    def of_legacy(cls, sensor_id: int | None) -> Scope:
        if sensor_id is None:
            return cls("all")
        return cls("selected", sensor_ids=[int(sensor_id)])

    @classmethod
    def of_input(cls, body: Any) -> Scope:
        """From the request model (`RuleScopeIn`)."""
        return cls(
            mode=str(body.mode),
            sensor_ids=list(body.sensor_ids or []),
            sensor_types=list(body.sensor_types or []),
            group_ids=list(body.group_ids or []),
            device_ids=list(body.device_ids or []),
        ).normalized()


def from_request(body: Any, fields: set[str] | None = None) -> Scope | None:
    """The scope a create / PATCH / draft body asks for (api.md "[scope] Writing a scope"):
    `scope` wins; else the legacy `sensor_id` (when given, or always for a create: `fields` None);
    None = unchanged (PATCH without either)."""
    fs = set(body.model_fields_set) if fields is None else fields
    if "scope" in fs:
        if body.scope is None:
            raise validation_error(["body", "scope"], "must be a scope object")
        return Scope.of_input(body.scope)
    if fields is None or "sensor_id" in fs:
        return Scope.of_legacy(getattr(body, "sensor_id", None))
    return None


# ---------------------------------------------------------------- validation
async def validate(session: Any, scope: Scope, *, allow_empty: bool = False) -> None:
    """422 for a contradictory scope or unknown ids / types (api.md "[scope] Writing a scope")."""
    from netmon.poller.sensor_types import SENSOR_TYPES

    loc = ["body", "scope"]
    if scope.mode not in MODES:
        raise validation_error([*loc, "mode"], "must be all or selected")
    if scope.mode == "all" and not scope.lists_empty:
        raise validation_error(loc, "mode all takes no sensors, types, groups or devices")
    if scope.empty and not allow_empty:
        raise validation_error(
            loc, "select at least one sensor, sensor type, group or device"
        )
    bad_types = [t for t in scope.sensor_types if t not in SENSOR_TYPES]
    if bad_types:
        raise validation_error([*loc, "sensor_types"], f"unknown sensor type(s): {bad_types}")
    for key, table, what in (
        ("sensor_ids", "sensors", "sensor"),
        ("group_ids", "groups", "group"),
        ("device_ids", "devices", "device"),
    ):
        ids = list(getattr(scope, key))
        if not ids:
            continue
        found = {
            int(r[0])
            for r in await session.execute(
                text(f"SELECT id FROM {table} WHERE id = ANY(:ids)"),  # noqa: S608 - fixed names
                {"ids": ids},
            )
        }
        missing = [i for i in ids if i not in found]
        if missing:
            raise validation_error([*loc, key], f"unknown {what} id(s): {missing}")


# ---------------------------------------------------------------- storage
async def load(session: Any, rule_ids: list[int]) -> dict[int, Scope]:
    ids = sorted({int(i) for i in rule_ids})
    if not ids:
        return {}
    out = {
        int(r.id): Scope(str(r.scope_mode), sensor_types=sorted(r.scope_sensor_types or []))
        for r in await session.execute(
            text("SELECT id, scope_mode, scope_sensor_types FROM alert_rules WHERE id = ANY(:i)"),
            {"i": ids},
        )
    }
    for table, col, attr in (
        ("alert_rule_sensors", "sensor_id", "sensor_ids"),
        ("alert_rule_groups", "group_id", "group_ids"),
        ("alert_rule_devices", "device_id", "device_ids"),
    ):
        for r in await session.execute(
            text(
                f"SELECT rule_id, {col} AS x FROM {table} "  # noqa: S608 - fixed names
                f"WHERE rule_id = ANY(:i) ORDER BY rule_id, {col}"
            ),
            {"i": ids},
        ):
            sc = out.get(int(r.rule_id))
            if sc is not None:
                getattr(sc, attr).append(int(r.x))
    return out


async def save(session: Any, rule_id: int, scope: Scope) -> None:
    """Replace the stored scope of a rule (the rule row exists, flushed)."""
    sc = scope.normalized()
    await session.execute(
        text(
            "UPDATE alert_rules SET scope_mode = :m, scope_sensor_types = CAST(:t AS text[]) "
            "WHERE id = :r"
        ),
        {"m": sc.mode, "t": sc.sensor_types, "r": rule_id},
    )
    for table, col, ids in (
        ("alert_rule_sensors", "sensor_id", sc.sensor_ids),
        ("alert_rule_groups", "group_id", sc.group_ids),
        ("alert_rule_devices", "device_id", sc.device_ids),
    ):
        await session.execute(
            text(f"DELETE FROM {table} WHERE rule_id = :r"),  # noqa: S608 - fixed names
            {"r": rule_id},
        )
        if ids:
            await session.execute(
                text(
                    f"INSERT INTO {table} (rule_id, {col}) "  # noqa: S608 - fixed names
                    "SELECT :r, x FROM unnest(CAST(:ids AS integer[])) x ON CONFLICT DO NOTHING"
                ),
                {"r": rule_id, "ids": ids},
            )


# ---------------------------------------------------------------- set-based matching
_SOURCES_STORED = """
    sc_rules(id, types) AS (
        SELECT id, scope_sensor_types FROM alert_rules
        WHERE id = ANY(CAST(:sc_ids AS integer[])) AND scope_mode = 'selected'),
    sc_sensors(rule_id, sensor_id) AS (
        SELECT x.rule_id, x.sensor_id FROM alert_rule_sensors x JOIN sc_rules ON sc_rules.id = x.rule_id),
    sc_groups(rule_id, group_id) AS (
        SELECT x.rule_id, x.group_id FROM alert_rule_groups x JOIN sc_rules ON sc_rules.id = x.rule_id),
    sc_devices(rule_id, device_id) AS (
        SELECT x.rule_id, x.device_id FROM alert_rule_devices x JOIN sc_rules ON sc_rules.id = x.rule_id),
"""
_SOURCES_DRAFT = """
    sc_rules(id, types) AS (
        SELECT 0, CAST(:sc_types AS text[]) WHERE CAST(:sc_mode AS text) = 'selected'),
    sc_sensors(rule_id, sensor_id) AS (
        SELECT 0, x FROM unnest(CAST(:sc_sids AS integer[])) x, sc_rules),
    sc_groups(rule_id, group_id) AS (
        SELECT 0, x FROM unnest(CAST(:sc_gids AS integer[])) x, sc_rules),
    sc_devices(rule_id, device_id) AS (
        SELECT 0, x FROM unnest(CAST(:sc_dids AS integer[])) x, sc_rules),
"""
_BODY = """
    sc_sub(rule_id, group_id) AS (
        SELECT rule_id, group_id FROM sc_groups
        UNION
        SELECT sc_sub.rule_id, g.id FROM groups g JOIN sc_sub ON g.parent_id = sc_sub.group_id),
    sc_rd(rule_id, device_id) AS (
        SELECT rule_id, device_id FROM sc_devices
        UNION
        SELECT sc_sub.rule_id, d.id FROM sc_sub JOIN devices d ON d.group_id = sc_sub.group_id),
    sc_f(id, types, has_tree) AS (
        SELECT r.id, r.types,
               EXISTS (SELECT 1 FROM sc_groups x WHERE x.rule_id = r.id)
               OR EXISTS (SELECT 1 FROM sc_devices x WHERE x.rule_id = r.id)
        FROM sc_rules r),
    sc_m(rule_id, sensor_id) AS (
        SELECT rule_id, sensor_id FROM sc_sensors
        UNION
        SELECT f.id, se.id FROM sc_f f
        JOIN sc_rd ON sc_rd.rule_id = f.id
        JOIN sensors se ON se.device_id = sc_rd.device_id
        WHERE cardinality(f.types) = 0 OR se.type = ANY(f.types)
        UNION
        SELECT f.id, se.id FROM sc_f f JOIN sensors se ON se.type = ANY(f.types)
        WHERE NOT f.has_tree AND cardinality(f.types) > 0)
"""


def matches_cte(*, stored: bool) -> str:
    """`WITH RECURSIVE ..., sc_m(rule_id, sensor_id)`: the sensors each **selected** scope
    matches (`all` scopes yield no rows: the caller treats them as every sensor). `stored`:
    the rules `:sc_ids`; else the draft `:sc_mode`, `:sc_sids`, `:sc_types`, `:sc_gids`,
    `:sc_dids` (rule id 0). Append the main SELECT (no leading WITH)."""
    return "WITH RECURSIVE " + (_SOURCES_STORED if stored else _SOURCES_DRAFT) + _BODY


def draft_params(scope: Scope) -> dict[str, Any]:
    sc = scope.normalized()
    return {
        "sc_mode": sc.mode,
        "sc_sids": sc.sensor_ids,
        "sc_types": sc.sensor_types,
        "sc_gids": sc.group_ids,
        "sc_dids": sc.device_ids,
    }


async def counts(session: Any, scopes: dict[int, Scope]) -> dict[int, int]:
    """rule id -> `matched_sensor_count` (two queries for any number of rules)."""
    if not scopes:
        return {}
    out = {rid: 0 for rid in scopes}
    if any(sc.mode == "all" for sc in scopes.values()):
        total = int((await session.execute(text("SELECT count(*) FROM sensors"))).scalar() or 0)
        for rid, sc in scopes.items():
            if sc.mode == "all":
                out[rid] = total
    sel = [rid for rid, sc in scopes.items() if sc.mode == "selected" and not sc.empty]
    if sel:
        for r in await session.execute(
            text(
                matches_cte(stored=True)
                + " SELECT rule_id, count(*) AS n FROM sc_m GROUP BY rule_id"
            ),
            {"sc_ids": sel},
        ):
            out[int(r.rule_id)] = int(r.n)
    return out


async def preview(session: Any, scope: Scope, limit: int) -> dict[str, Any]:
    """api.md `ScopePreview` for an unsaved scope."""
    sc = scope.normalized()
    if sc.empty:
        return {"matched_sensor_count": 0, "scope_empty": True, "sensors": [], "truncated": False}
    cols = (
        "SELECT se.id AS sensor_id, se.name AS sensor_name, se.type AS sensor_type, "
        "se.status, d.id AS device_id, d.name AS device_name, g.id AS group_id, "
        "g.name AS group_name, count(*) OVER () AS total "
        "FROM sensors se JOIN devices d ON d.id = se.device_id JOIN groups g ON g.id = d.group_id "
    )
    order = " ORDER BY d.name, d.id, se.name, se.id LIMIT :lim"
    if sc.mode == "all":
        sql, params = cols + order, {}
    else:
        sql = (
            matches_cte(stored=False)
            + " "
            + cols
            + "WHERE se.id IN (SELECT sensor_id FROM sc_m)"
            + order
        )
        params = draft_params(sc)
    rows = (await session.execute(text(sql), {**params, "lim": limit})).all()
    total = int(rows[0].total) if rows else 0
    return {
        "matched_sensor_count": total,
        "scope_empty": False,
        "sensors": [
            {
                "sensor_id": int(r.sensor_id),
                "sensor_name": r.sensor_name,
                "sensor_type": r.sensor_type,
                "status": r.status,
                "device_id": int(r.device_id),
                "device_name": r.device_name,
                "group_id": int(r.group_id),
                "group_name": r.group_name,
            }
            for r in rows
        ],
        "truncated": total > len(rows),
    }


def sensor_filter(scope: Scope, se: str = "se") -> tuple[str, str, dict[str, Any]]:
    """(CTE prefix, WHERE condition on `{se}.id`, params) restricting a sensor query to a
    scope. `all`: no prefix, TRUE. The prefix starts with `WITH RECURSIVE` (put it before the
    SELECT)."""
    sc = scope.normalized()
    if sc.mode == "all":
        return "", "TRUE", {}
    if sc.empty:
        return "", "FALSE", {}
    return (
        matches_cte(stored=False),
        f"{se}.id IN (SELECT sensor_id FROM sc_m)",
        draft_params(sc),
    )
