"""[infra-F0] F0-04c: schema-2 human texts and params (data-model § `params[]` "Params never hold
secrets", "Human-facing texts"): enum labels, `unit`, `required` without a default, the
secret-name refusal, query `name` / `description`, set `name` (required) / `description`,
shipped files need en + he, user files one language with fallback."""

from __future__ import annotations

from typing import Any

import pytest

from netmon.templates import schema2
from tests.schema2_cases import BASE, DROP, error_of, load, mut


def _param(**kw: Any) -> dict[str, Any]:
    p = {"key": "pp", "type": "string", "default": "", "label": {"en": "P", "he": "פ"}}
    p.update(kw)
    return {k: v for k, v in p.items() if v is not DROP}


SECRET = "params cannot hold secrets (credentials come from a connection profile)"

CASES: list[tuple[str, dict[str, Any], str, str, str]] = [
    # (name, edits, source, path, message)
    *[
        (f"secret_{w}", {"params.4": _param(key=f"x_{w}_y")}, "user", "params[4].key", SECRET)
        for w in schema2.SECRET_PARAM_WORDS
    ],
    ("secret_suffix", {"params.4": _param(key="db_passwords")}, "user", "params[4].key", None),
    (
        "default_missing",
        {"params.4": _param(default=DROP)},
        "user",
        "params[4]",
        "missing key: default",
    ),
    (
        "unit_not_number",
        {"params.4": _param(unit="%")},
        "user",
        "params[4].unit",
        "invalid value: unit applies only to integer / number",
    ),
    (
        "unit_too_long",
        {"params.3.unit": "u" * 17},
        "user",
        "params[3].unit",
        "invalid value: must be 0-16 characters",
    ),
    (
        "label_too_long",
        {"params.4": _param(label={"en": "x" * 65})},
        "user",
        "params[4].label.en",
        "invalid value: must be 0-64 characters",
    ),
    (
        "enum_value_dup",
        {"params.4": _param(type="enum", default="a", values=["a", {"value": "a", "label": "A"}])},
        "user",
        "params[4].values[1]",
        "duplicate value: a",
    ),
    (
        "enum_value_label_missing",
        {"params.4": _param(type="enum", default="a", values=[{"value": "a"}])},
        "user",
        "params[4].values[0]",
        "missing key: label",
    ),
    (
        "enum_value_unknown_key",
        {
            "params.4": _param(
                type="enum", default="a", values=[{"value": "a", "label": "A", "x": 1}]
            )
        },
        "user",
        "params[4].values[0]",
        "unknown key: x",
    ),
    (
        "query_name_empty",
        {"queries.0.name": {"en": ""}},
        "user",
        "queries[0].name.en",
        "invalid value: must be 1-64 characters",
    ),
    (
        "query_description_long",
        {"queries.0.description": "d" * 301},
        "user",
        "queries[0].description",
        "invalid value: must be 0-300 characters",
    ),
    (
        "variant_name",
        {"queries.1.variants.0.name": "v"},
        "user",
        "queries[1].variants[0]",
        "unknown key: name",
    ),
    (
        "set_name_missing",
        {"instance_sets.0.name": DROP},
        "user",
        "instance_sets[0]",
        "missing key: name",
    ),
    (
        "text_without_language",
        {"instance_sets.0.name": {}},
        "user",
        "instance_sets[0].name",
        "missing key: en or he",
    ),
    ("text_unknown_language", {"name": {"en": "x", "fr": "y"}}, "user", "name", "unknown key: fr"),
    # shipped files: both languages wherever a text is required
    ("shipped_name_no_he", {"name": {"en": "T"}}, "shipped", "name.he", schema2.MISSING_HE),
    ("shipped_name_no_en", {"name": {"he": "ת"}}, "shipped", "name.en", schema2.MISSING_EN),
    ("shipped_bare_string", {"name": "T"}, "shipped", "name.he", schema2.MISSING_HE),
    (
        "shipped_param_label",
        {"params.4": _param(label={"en": "P"})},
        "shipped",
        "params[4].label.he",
        schema2.MISSING_HE,
    ),
    (
        "shipped_set_name",
        {"instance_sets.0.name": {"he": "פריטים"}},
        "shipped",
        "instance_sets[0].name.en",
        schema2.MISSING_EN,
    ),
    (
        "shipped_enum_label",
        {
            "params.4": _param(
                type="enum", default="a", values=[{"value": "a", "label": {"en": "A"}}]
            )
        },
        "shipped",
        "params[4].values[0].label.he",
        schema2.MISSING_HE,
    ),
    (
        "shipped_view_column",
        {"views.0.columns.0.title": {"en": "Name", "he": ""}},
        "shipped",
        "views[0].columns[0].title.he",
        schema2.MISSING_HE,
    ),
]


@pytest.mark.parametrize(
    ("edits", "source", "path", "message"),
    [pytest.param(e, s, p, m, id=n) for n, e, s, p, m in CASES],
)
def test_error_cases(edits: dict[str, Any], source: str, path: str, message: str | None) -> None:
    got_path, got_msg = error_of(mut(edits), source)
    assert got_path == path
    assert got_msg == (message or SECRET)


def test_base_loads_as_shipped() -> None:
    t = load(mut({}), "shipped")
    assert t["instance_sets"][0]["name"] == {"en": "Items", "he": "Items (he)"}


def test_user_file_one_language_falls_back() -> None:
    t = load(
        mut(
            {
                "name": {"he": "שירות"},
                "description": "plain string",
                "params.0.label": "Port",
                "queries.0.name": {"he": "גרסה"},
                "queries.0.description": {"en": "Reads the version"},
                "instance_sets.0.name": {"he": "פריטים"},
                "instance_sets.0.description": {"he": "תיאור"},
            }
        )
    )
    assert t["name"] == {"en": "שירות", "he": "שירות"}
    assert t["description"] == {"en": "plain string", "he": "plain string"}
    assert t["params"][0]["label"] == {"en": "Port", "he": "Port"}
    q = t["queries"][0]
    assert q["name"] == {"en": "גרסה", "he": "גרסה"}
    assert q["description"] == {"en": "Reads the version", "he": "Reads the version"}
    assert t["queries"][1]["name"] is None and t["queries"][1]["description"] is None
    s = t["instance_sets"][0]
    assert s["name"] == {"en": "פריטים", "he": "פריטים"}
    assert s["description"] == {"en": "תיאור", "he": "תיאור"}


def test_params_new_keys() -> None:
    t = load(
        mut(
            {
                "params.3.unit": "%",
                "params.4": _param(
                    key="mode",
                    type="enum",
                    default="fast",
                    values=["fast", {"value": "safe", "label": {"en": "Safe", "he": "בטוח"}}],
                    help={"en": "How to read"},
                ),
                "params.5": _param(key="site", required=True, default=DROP),
            }
        )
    )
    level, mode, site = t["params"][3], t["params"][4], t["params"][5]
    assert level["unit"] == "%"
    assert mode["values"] == [
        {"value": "fast", "label": {"en": "fast", "he": "fast"}},
        {"value": "safe", "label": {"en": "Safe", "he": "בטוח"}},
    ]
    assert mode["help"] == {"en": "How to read", "he": "How to read"}
    assert schema2.enum_values(mode) == ["fast", "safe"]
    assert schema2.validate_param_value(mode, "safe")
    assert not schema2.validate_param_value(mode, "Safe")
    assert site["required"] is True and site["default"] is None
    assert not schema2.validate_param_value(site, None)
    # a required param may still have a default
    t2 = load(mut({"params.4": _param(required=True, default="x")}))
    assert t2["params"][4]["default"] == "x"


def test_secret_words_constant() -> None:
    assert schema2.SECRET_PARAM_WORDS == (
        "password",
        "passwd",
        "secret",
        "token",
        "apikey",
        "api_key",
        "credential",
    )
    # a word that only contains a fragment is fine ("key" alone is not a secret word)
    assert load(mut({"params.4": _param(key="key_name")}))["params"][4]["key"] == "key_name"


def test_case_names_unique() -> None:
    names = [c[0] for c in CASES]
    assert len(names) == len(set(names)) and BASE["schema"] == 2


def test_binding_params_required_without_default_and_enum_labels() -> None:
    """The two F0-04c edits of `infra/bindings/resolve.py` (Backend 2's file, approved): a
    `required` param without a default must be given; enum messages list the values."""
    from netmon.infra.bindings.resolve import ParamError, validate_params

    t = load(
        mut(
            {
                "params.4": _param(key="site", required=True, default=DROP),
                "params.5": _param(
                    key="mode",
                    type="enum",
                    default="fast",
                    values=["fast", {"value": "safe", "label": "Safe"}],
                ),
            }
        )
    )
    with pytest.raises(ParamError) as exc:
        validate_params(t, {})
    assert (exc.value.key, exc.value.message) == ("site", "a value is required")
    out = validate_params(t, {"site": "north"})
    assert out["site"] == "north" and out["mode"] == "fast"
    with pytest.raises(ParamError) as exc:
        validate_params(t, {"site": "north", "mode": "slow"})
    assert exc.value.message == "invalid value: must be one of fast, safe"
