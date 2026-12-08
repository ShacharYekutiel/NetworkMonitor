"""[infra-S3] S3-11 CodeQL fix: the `{item: f}` text patterns are linear on hostile template text
(an uploaded template's strings): "{item:" followed by 100 000 spaces is rejected quickly, and the
loader messages for item references are unchanged."""

# ruff: noqa: E501
from __future__ import annotations

import time
from typing import Any

import pytest

from netmon.infra.bindings import resolve
from netmon.templates import schema2
from tests.test_template_object_list import _err, _t, _with

FIELDS = {"provider": {"key": "provider", "type": "string"}}
HOSTILE = [
    "{item:" + " " * 100_000,
    "{item:" + " " * 100_000 + "x",
    "{ item :" + " " * 100_000 + "}",
    "{item: provider" + " " * 100_000,
]


@pytest.mark.parametrize("text", HOSTILE, ids=["open", "trailing", "empty-closed", "no-brace"])
def test_hostile_item_text_is_linear(text: str) -> None:
    t0 = time.perf_counter()
    try:
        schema2._items_to_params(text, FIELDS, "p", [])
    except schema2.TemplateError:
        pass
    schema2._params_to_items("{param: item__" + text[6:])
    resolve._item_value(text, {"provider": "PerfOS"})
    assert time.perf_counter() - t0 < 0.05


def test_hostile_text_in_a_template_is_rejected_quickly() -> None:
    d = _with(["queries", 1, "provider"], "{item:" + " " * 100_000 + "}")
    t0 = time.perf_counter()
    assert _err(d) == ("queries[1].provider", "unknown item field: ")
    assert time.perf_counter() - t0 < 0.5  # the whole load; the patterns themselves are < 50 ms


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("{item:}", "unknown item field: "),
        ("{ item : }", "unknown item field: "),
        ("x{item: nope}", "unknown item field: nope"),
        ("{item: provider}", None),
        ("{ item :provider }", None),
    ],
)
def test_messages_unchanged(value: str, message: str | None) -> None:
    used: list[str] = []
    if message is None:
        assert (
            schema2._items_to_params(value, {"provider": {"type": "string"}}, "p", used)
            == "{param: item__provider}"
        )
        assert used == ["provider"]
        return
    with pytest.raises(schema2.TemplateError) as e:
        schema2._items_to_params(value, {"provider": {"type": "string"}}, "p", used)
    assert e.value.message == message


def test_template_messages_unchanged() -> None:
    assert _err(_with(["queries", 1, "provider"], {"item": "nope"})) == (
        "queries[1].provider",
        "unknown item field: nope",
    )
    assert _err(_with(["queries", 0, "class"], {"item": "provider"})) == (
        "queries[0].class",
        "invalid value: {item} is only allowed in a for_each entry",
    )
    assert (
        _t()
    )  # the base template still loads (covered with every message in test_template_object_list)


# ------------------------------------------------------------------ http_get `{param: key}` path segments
HOSTILE_PATHS = [
    "/{param:" + " " * 100_000,
    "/{param:" + " " * 100_000 + "x",
    "/" + "{param:" * 15_000 + "x" * 100_000,
    "/{ param :" + " " * 100_000 + "}",
]


@pytest.mark.parametrize(
    "text", HOSTILE_PATHS, ids=["open", "trailing", "many-starts", "empty-closed"]
)
def test_http_get_placeholder_is_linear(text: str) -> None:
    from netmon.infra.kinds import http_get

    t0 = time.perf_counter()
    list(http_get._PLACEHOLDER.finditer(text))
    http_get._EMPTY_PLACEHOLDER.search(text)
    assert time.perf_counter() - t0 < 0.05


@pytest.mark.parametrize(
    ("path", "want"),
    [
        ("/a/{param: }", "invalid value: invalid parameter name: "),
        ("/a/{param: x-y}", "invalid value: invalid parameter name: x-y"),
        ("/a/{param:", "invalid value: a path segment may only be {param: key}"),
        ("/a/{ param : ver }/b", ("/a/{ param : ver }/b", ("ver",))),
    ],
)
def test_http_get_path_messages_unchanged(path: str, want: Any) -> None:
    from netmon.infra.kinds import KindFieldError, http_get

    if isinstance(want, tuple):
        assert http_get._path(path, "path") == want
        return
    with pytest.raises(KindFieldError) as e:
        http_get._path(path, "path")
    assert e.value.message == want
