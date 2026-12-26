"""[1.11] Thresholds that follow the template (docs/design-1.11.md §1.5), the same rule for both
template schemas. Pure.

A channel row stores its four bounds (`warning_min/max`, `down_min/max`) and `follow`:

- `follow = true`: the bounds are the template prototype's. A template upgrade (schema 2) or a
  template reload (schema 1) writes the prototype's new bounds into the row.
- `follow = false`: the bounds are the sensor's own (an override). They survive every template
  upgrade. Every channel that existed before 1.11 has `follow = false`, so nothing changes
  silently; for schema 2 the 1.10 rule still applies to them (a bound the user never edited
  takes the new template value, `edited` below).
- A user who sets any bound of a channel (PATCH /api/sensors/{id} `channels`) makes it an
  override (`follow = false`); only a bound whose value really changes counts.

The poller and the collector keep reading the stored bounds: following changes what is stored,
never how a value is evaluated."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

BOUNDS = ("warning_min", "warning_max", "down_min", "down_max")

Bounds = dict[str, float | None]


def bounds_of(row: Any) -> Bounds:
    if isinstance(row, Mapping):
        return {b: row.get(b) for b in BOUNDS}
    return {b: getattr(row, b) for b in BOUNDS}


def same(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    return all(_num(a.get(x)) == _num(b.get(x)) for x in BOUNDS)


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def follows_at_creation(stored: Mapping[str, Any], prototype: Mapping[str, Any] | None) -> bool:
    """A channel a template creates follows the template when its bounds are the prototype's
    (not when the template derived a device-specific bound, e.g. `expect_from_probe`)."""
    return prototype is not None and same(stored, prototype)


def after_user_edit(follow: bool, before: Mapping[str, Any], after: Mapping[str, Any]) -> bool:
    """`follow` after a user's PATCH of the channel's bounds."""
    return follow and same(before, after)


def take_template(
    follow: bool, *, edited: bool | None = None, take_new_defaults: bool = False
) -> bool:
    """Does a template upgrade write the prototype's bounds into this channel?

    `edited`: schema 2 only, the 1.10 inference (the row differs from the previous template's
    bounds); None for schema 1, which had no upgrade before 1.11 (its bounds were copied once)."""
    if follow or take_new_defaults:
        return True
    if edited is None:
        return False
    return not edited


def upgraded(
    row: Mapping[str, Any], follow: bool, prototype: Mapping[str, Any], **kw: Any
) -> Bounds:
    """The bounds after a template upgrade."""
    return dict(bounds_of(prototype)) if take_template(follow, **kw) else dict(bounds_of(row))
