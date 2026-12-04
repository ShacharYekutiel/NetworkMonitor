"""[infra-F0] F0-04b: template import (dry run with the safety summary, apply with the digest,
replace rules), export, schema-2 list items, the safety summary per kind class, the area
toggles and `infra_user_sql_allowed` (api.md § [infra-F0] Endpoints, Type changes, Types)."""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from sqlalchemy import text

from netmon.infra import kinds, safety
from netmon.infra.kinds.base import KindFieldError, KindSpec, ValidatedFields
from netmon.runtime import Runtime
from netmon.services.features import INFRA_AREA_FEATURES
from netmon.templates import registry, schema2
from tests.conftest import make_device, requires_db

pytestmark = requires_db

FIXTURES = Path(__file__).parent / "fixtures" / "templates_infra"
V1 = (FIXTURES / "v1" / "qa_appliance.yaml").read_text(encoding="utf-8")
V2 = (FIXTURES / "v2_adds" / "qa_appliance.yaml").read_text(encoding="utf-8")
BROKEN = (FIXTURES / "broken" / "qa_bad_range.yaml").read_text(encoding="utf-8")
SCHEMA1 = """schema: 1
id: generic_ping
name: {en: "My ping"}
priority: 1
match: [{requires_snmp: false}]
entries: [{kind: sensor, type: ping, name: {en: Ping}}]
"""


ITEM_KEYS = {
    "id",
    "schema",
    "version",
    "vendor",
    "name",
    "description",
    "verified",
    "verified_note",
    "source",
    "file",
    "overrides_builtin",
    "maturity",
    "requires",
    "applies_to",
    "coverage_date",
    "supported_versions",
    "best_effort_below",
    "support_phases",  # [infra-S1] S1-16
    "coverage_note",  # [infra-S1] S1-16
    "counts",
    "safety",
    "bound_count",
    "upgrade_available_count",
}


def _digest(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


@pytest.fixture
async def lib(rt: Runtime) -> AsyncIterator[Path]:
    """The user template directory, emptied before and after (shared by the session's runtime)."""
    udir = registry.user_dir(rt)

    def wipe() -> None:
        if udir.exists():
            shutil.rmtree(udir)
        udir.mkdir(parents=True)

    wipe()
    await registry.reload(rt, broadcast=False)
    yield udir
    wipe()
    await registry.reload(rt, broadcast=False)


async def _on(rt: Runtime, *names: str) -> None:
    await rt.features.apply(dict.fromkeys(names, True))


async def _import(c: httpx.AsyncClient, content: str, name: str = "qa_appliance.yaml", **kw: Any):
    return await c.post(
        "/api/device-templates/import", json={"file_name": name, "content": content, **kw}
    )


async def _apply(c: httpx.AsyncClient, content: str, name: str = "qa_appliance.yaml", **kw: Any):
    return await _import(c, content, name, dry_run=False, digest=_digest(content), **kw)


async def _audit(rt: Runtime, action: str) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as s:
        rows = await s.execute(
            text("SELECT changes FROM audit_log WHERE action = :a ORDER BY id"), {"a": action}
        )
        return [r[0] if isinstance(r[0], dict) else json.loads(r[0]) for r in rows]


# ------------------------------------------------------------------ OFF is today
async def test_off_nothing_new(admin: httpx.AsyncClient, rt: Runtime, lib: Path) -> None:
    before = (await admin.get("/api/device-templates")).json()["items"]
    (lib / "qa_appliance.yaml").write_text(V1, encoding="utf-8")
    await registry.reload(rt, broadcast=False)
    after = (await admin.get("/api/device-templates")).json()["items"]
    assert after == before  # a schema-2 file adds nothing while its area is OFF
    assert all("safety" not in t and "schema" not in t for t in after)  # schema-1 items unchanged
    assert (await admin.get("/api/device-templates/qa_appliance")).status_code == 404
    for r in (
        await _import(admin, V1),
        await admin.get("/api/device-templates/qa_appliance/export"),
        await admin.get("/api/device-templates/generic_ping/export"),
    ):
        assert r.status_code == 409
        err = r.json()["error"]
        assert err["code"] == "feature_disabled"
        assert [d["feature"] for d in err["details"]] == list(INFRA_AREA_FEATURES)


# ------------------------------------------------------------------ import
async def test_import_dry_run_and_apply(admin: httpx.AsyncClient, rt: Runtime, lib: Path) -> None:
    await _on(rt, "infra_applications", "audit")
    r = await _import(admin, V1)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and body["errors"] == [] and body["exists"] == "none"
    assert body["digest"] == _digest(V1)
    s = body["summary"]
    assert s["template_id"] == "qa_appliance" and s["schema"] == 2 and s["version"] == 1
    assert s["source"] == "user" and s["overrides_builtin"] is False
    assert s["kinds"] == [{"kind": "http_get", "safety_class": "R1", "queries": 5}]
    assert s["hosts"] == "bound_device_only" and s["by_reference"] == [] and s["user_sql"] == 0
    assert s["features_required"] == ["infra_applications"]
    assert [x["query_id"] for x in s["reads"]] == [
        "about", "health", "health", "volumes", "volumes", "services", "services", "metrics"
    ]  # fmt: skip
    assert s["reads"][0]["what"] == "HTTP GET :{param: port}/api/about (version, edition, platform)"
    assert s["reads"][1]["what"].endswith("[variant 1: >=2.0]")
    assert "not verified on real equipment" in s["warnings"]
    assert not list(lib.rglob("*.yaml"))  # noqa: ASYNC240 - a dry run writes nothing

    r = await _import(admin, V1, dry_run=False)
    assert r.status_code == 422  # the digest of the dry run is required
    for bad in ("abc", "A" * 64, _digest(V1).upper(), 5):
        r = await _import(admin, V1, dry_run=False, digest=bad)
        assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error", bad
        assert r.json()["error"]["details"][0]["loc"] == ["body", "digest"]
    r = await _import(admin, V1, dry_run=False, digest="0" * 64)
    assert r.status_code == 409 and r.json()["error"]["code"] == "import_digest_mismatch"
    r = await _import(admin, V2, dry_run=False, digest=_digest(V1))  # other content
    assert r.status_code == 409 and r.json()["error"]["code"] == "import_digest_mismatch"

    r = await _apply(admin, V1)
    assert r.status_code == 201, r.text
    item = r.json()["template"]
    assert r.json()["summary"] == s
    assert item["schema"] == 2 and item["id"] == "qa_appliance" and item["safety"] == s
    assert item["bound_count"] == 0 and item["upgrade_available_count"] == 0
    assert item["maturity"] == "user" and item["source"] == "user"
    assert item["file"] == "custom/qa_appliance.yaml"
    assert (lib / "custom" / "qa_appliance.yaml").read_text(encoding="utf-8") == V1
    items = (await admin.get("/api/device-templates")).json()["items"]
    assert [t for t in items if t["id"] == "qa_appliance"] == [item]
    assert set(item) == ITEM_KEYS  # exactly ServiceTemplateListItem
    assert item["counts"] == {
        "params": 2,
        "queries": 5,
        "sensors": 3,
        "instance_sets": 2,
        "rollups": 1,
        "views": 2,
        "dashboards": 1,
    }
    detail = (await admin.get("/api/device-templates/qa_appliance")).json()
    assert {k: detail[k] for k in item} == item  # the item plus the full template
    assert detail["queries"][1]["variants"][0]["when"]["version"] == ">=2.0"
    assert detail["instance_sets"][0]["name"] == {"en": "Volumes", "he": "כרכים"}
    assert {"params", "sensors", "views", "dashboards", "version_probe"} <= set(detail)
    rows = await _audit(rt, "template.import")
    assert len(rows) == 1
    assert rows[0]["template_id"] == [None, "qa_appliance"] and rows[0]["version"] == [None, 1]
    assert rows[0]["file"] == [None, "custom/qa_appliance.yaml"]
    assert "summary" in json.dumps(rows[0])

    # a second import of the same id: exists "user", needs replace
    r = await _import(admin, V2)
    assert r.json()["exists"] == "user"
    r = await _apply(admin, V2)
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
    r = await _apply(admin, V2, replace=True)
    assert r.status_code == 201 and r.json()["template"]["version"] == 2
    assert len(await _audit(rt, "template.import")) == 2


async def test_import_json_replaces_yaml_file(
    admin: httpx.AsyncClient, rt: Runtime, lib: Path
) -> None:
    await _on(rt, "infra_applications")
    assert (await _apply(admin, V1)).status_code == 201
    as_json = json.dumps(yaml.safe_load(V2))
    r = await _apply(admin, as_json, name="qa_appliance.json", replace=True)
    assert r.status_code == 201, r.text
    names = sorted(p.name for p in lib.rglob("qa_appliance.*"))  # noqa: ASYNC240
    assert names == ["qa_appliance.json"]
    r = await admin.get("/api/device-templates/qa_appliance/export")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    assert r.content == as_json.encode("utf-8")


async def test_import_errors(admin: httpx.AsyncClient, rt: Runtime, lib: Path) -> None:
    await _on(rt, "infra_servers")
    r = await _import(admin, BROKEN, name="qa_bad_range.yaml")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False and body["summary"] is None and body["exists"] == "none"
    assert body["errors"] == [
        {
            "source": "user",
            "file": "qa_bad_range.yaml",
            "template_id": "qa_bad_range",
            "path": "supported_versions[0]",
            "message": "invalid version range: ~2",
        }
    ]
    r = await _apply(admin, BROKEN, name="qa_bad_range.yaml")
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_template"
    # the file name decides the id check and the parser
    r = await _import(admin, V1, name="other.yaml")
    assert r.json()["errors"][0]["message"] == 'id must match the file name (expected "other")'
    r = await _import(admin, V1, name="qa_appliance.txt")
    assert r.json()["errors"][0]["message"].startswith("invalid value: the file name must end")
    r = await _import(admin, "{", name="x.json")
    assert r.json()["errors"][0]["message"].startswith("invalid JSON")
    for bad in ("../x.yaml", "a/b.yaml", ""):
        assert (await _import(admin, V1, name=bad)).status_code == 422
    assert (await _import(admin, "x" * (256 * 1024 + 1))).status_code == 422
    assert not list(lib.rglob("*.*"))  # noqa: ASYNC240


async def test_import_schema1_and_builtin_override(
    admin: httpx.AsyncClient, rt: Runtime, lib: Path
) -> None:
    await _on(rt, "infra_hardware")
    r = await _import(admin, SCHEMA1, name="generic_ping.yaml")
    body = r.json()
    assert body["ok"] is True and body["summary"] is None and body["exists"] == "builtin"
    r = await _apply(admin, SCHEMA1, name="generic_ping.yaml")
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
    r = await _apply(admin, SCHEMA1, name="generic_ping.yaml", replace=True)
    assert r.status_code == 201, r.text
    assert r.json()["summary"] is None and r.json()["template"]["name"]["en"] == "My ping"
    assert "safety" not in r.json()["template"]  # schema-1 item: unchanged shape
    assert "generic_ping" in registry.current().overridden
    assert (await _import(admin, SCHEMA1, name="generic_ping.yaml")).json()["exists"] == "user"
    # a schema-2 file overriding a built-in id: the summary says so
    content = V1.replace("qa_appliance", "generic_ping")
    r = await _import(admin, content, name="generic_ping.yaml")
    assert r.json()["summary"]["overrides_builtin"] is True
    assert "replaces the built-in template generic_ping" in r.json()["summary"]["warnings"]


async def test_import_permissions(
    app: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, rt: Runtime, lib: Path
) -> None:
    await _on(rt, "infra_applications")
    assert (await _import(viewer, V1)).status_code == 403
    assert (await viewer.get("/api/device-templates/qa_appliance/export")).status_code == 403
    tok = (await admin.post("/api/tokens", json={"name": "ci", "role": "admin"})).json()["token"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        headers={"Authorization": f"Bearer {tok}"},
    ) as c:
        r = await _import(c, V1)
        assert r.status_code == 403
        assert (await c.get("/api/device-templates/generic_ping/export")).status_code == 200


# ------------------------------------------------------------------ export, listing
async def test_export_builtin_and_visibility(
    admin: httpx.AsyncClient, rt: Runtime, lib: Path
) -> None:
    await _on(rt, "infra_storage")
    r = await admin.get("/api/device-templates/generic_ping/export")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/yaml")
    t = registry.current().by_id["generic_ping"]
    assert r.content == (registry.BUILTIN_DIR / t["file"]).read_bytes()
    assert 'attachment; filename="generic_ping.yaml"' == r.headers["content-disposition"]
    assert (await admin.get("/api/device-templates/nope/export")).status_code == 404
    # qa_appliance requires infra_applications: imported (another area ON), then invisible
    assert (await _apply(admin, V1)).status_code == 201
    items = (await admin.get("/api/device-templates")).json()["items"]
    assert "qa_appliance" not in [t["id"] for t in items]
    assert (await admin.get("/api/device-templates/qa_appliance")).status_code == 404
    assert (await admin.get("/api/device-templates/qa_appliance/export")).status_code == 404
    await _on(rt, "infra_applications")
    r = await admin.get("/api/device-templates/qa_appliance/export")
    assert r.status_code == 200 and r.content == V1.encode("utf-8")
    items = (await admin.get("/api/device-templates")).json()["items"]
    assert "qa_appliance" in [t["id"] for t in items]
    reg = registry.current()

    def order(t: dict) -> tuple:
        return registry.sort_key(t if "priority" in t else reg.service_by_id[t["id"]])

    assert items == sorted(items, key=order)  # merged in priority order


async def test_list_binding_counts(admin: httpx.AsyncClient, rt: Runtime, lib: Path) -> None:
    await _on(rt, "infra_applications")
    assert (await _apply(admin, V2)).status_code == 201  # version 2
    devs = [await make_device(admin, name=f"d{i}", host=f"10.9.0.{i}") for i in range(4)]
    rows = [(devs[0], 1, None), (devs[1], 1, 2), (devs[2], 2, None), (devs[3], 1, 1)]
    async with rt.sessionmaker() as s:
        for dev, ver, skipped in rows:
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest, skipped_version) VALUES "
                    "(:d, 'qa_appliance', :v, 'user', '{}'::jsonb, :g, :k)"
                ),
                {"d": dev["id"], "v": ver, "g": "0" * 64, "k": skipped},
            )
        await s.commit()
    item = (await admin.get("/api/device-templates/qa_appliance")).json()
    # 4 bound; behind: d0 (v1), d3 (v1, skipped 1 < 2); d1 skipped v2, d2 current
    assert item["bound_count"] == 4 and item["upgrade_available_count"] == 2


# ------------------------------------------------------------------ settings, user SQL switch
def _fields_any(fields: Any, path: str) -> ValidatedFields:
    from netmon.infra.kinds import sql_query  # [infra-S5] shipped mssql_* files load too

    for k in fields:
        if k not in ("statement", "ref", "args", *sql_query.KEYS):
            raise KindFieldError(path, f"unknown key: {k}")
    return ValidatedFields(fields=dict(fields), row_fields=None)


def _spec(kind: str, cls: str, authorable: str, source: str) -> KindSpec:
    return KindSpec(
        kind=kind,
        source=source,
        safety_class=cls,  # type: ignore[arg-type]
        user_authorable=authorable,  # type: ignore[arg-type]
        field_schema=_fields_any,
        deny_checks=(),
        executor=lambda *a: None,
        session_factory=object,
        describe=lambda f: f"{kind} {f.get('statement') or f.get('ref')}",
    )


@pytest.fixture
def fake_kinds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(kinds.REGISTRY, "sql_query", _spec("sql_query", "R2", "switch", "db"))
    monkeypatch.setitem(
        kinds.REGISTRY, "ssh_command", _spec("ssh_command", "X", "reference_only", "ssh")
    )
    monkeypatch.setitem(
        kinds.REGISTRY, "mgmt_cmdlet", _spec("mgmt_cmdlet", "R2", "reference_only", "psrp")
    )


def _template(*queries: dict[str, Any], tid: str = "t_mixed") -> dict[str, Any]:
    return {
        "schema": 2,
        "id": tid,
        "name": {"en": "Mixed", "he": "מעורב"},
        "priority": 0,
        "match": [],
        "verified": True,
        "requires": {"source": "db", "feature": "infra_applications"},
        "queries": [{"id": f"q{i}x", "interval_s": 60, **q} for i, q in enumerate(queries)],
    }


@pytest.mark.usefixtures("fake_kinds")
def test_safety_summary_per_kind_class() -> None:
    data = _template(
        {"kind": "sql_query", "statement": "SELECT 1"},
        {"kind": "sql_query", "statement": "SELECT 2"},
        {"kind": "ssh_command", "ref": "linux.df"},
        # [infra-S6] IT.11.11: a mgmt_cmdlet query always carries requires_opt_in
        {"kind": "mgmt_cmdlet", "ref": "exchange.copy_status", "requires_opt_in": "mgmt_cmdlets"},
        {"kind": "http_get", "path": "/x", "extract": [{"field": "a", "regex": "a"}]},
    )
    t = schema2.validate(data, "t_mixed", schema2.LoadContext(source="shipped"))
    s = safety.summary(t, "builtin")
    assert s["source"] == "builtin" and s["features_required"] == ["infra_applications"]
    assert s["kinds"] == [
        {"kind": "sql_query", "safety_class": "R2", "queries": 2},
        {"kind": "ssh_command", "safety_class": "X", "queries": 1},
        {"kind": "mgmt_cmdlet", "safety_class": "R2", "queries": 1},
        {"kind": "http_get", "safety_class": "R1", "queries": 1},
    ]
    assert s["by_reference"] == ["linux.df", "exchange.copy_status"] and s["user_sql"] == 2
    assert s["reads"][0] == {"query_id": "q0x", "kind": "sql_query", "what": "sql_query SELECT 1"}
    w = " ".join(s["warnings"])
    assert "safety class R2" in w and "safety class X" in w and "infra_user_sql_allowed" in w
    assert "not verified" not in w
    # user files: R2 / X refused as the loader refuses them (one message per file)
    for queries, msg in (
        (({"kind": "sql_query", "statement": "SELECT 1"},), "user SQL is turned off"),
        (({"kind": "mgmt_cmdlet", "ref": "x.y"},), "kind mgmt_cmdlet is not allowed"),
        (({"kind": "ssh_command", "statement": "rm -rf /"},), "kind ssh_command can only be"),
    ):
        content = yaml.safe_dump(_template(*queries))
        tpl, errors = schema2.check_import("t_mixed.yaml", content)
        assert tpl is None and errors[0]["message"].startswith(msg)
        assert errors[0]["path"] == "queries[0].kind"
    ok, errors = schema2.check_import(
        "t_mixed.yaml",
        yaml.safe_dump(_template({"kind": "sql_query", "statement": "SELECT 1"})),
        user_sql_allowed=True,
    )
    assert ok is not None and errors == []
    ok, errors = schema2.check_import(
        "t_mixed.yaml", yaml.safe_dump(_template({"kind": "ssh_command", "ref": "linux.df"}))
    )
    assert ok is not None


async def test_settings_toggles_and_user_sql_switch(
    admin: httpx.AsyncClient, rt: Runtime, lib: Path, fake_kinds: None
) -> None:
    s = (await admin.get("/api/settings")).json()
    for n in INFRA_AREA_FEATURES:
        assert s[f"feature_{n}_enabled"] is False
    assert s["infra_user_sql_allowed"] is False
    pub = (await admin.get("/api/settings/public")).json()["features"]
    assert all(pub[n] is False for n in INFRA_AREA_FEATURES)
    assert (await admin.put("/api/settings", json={"infra_user_sql_allowed": 1})).status_code == 422
    r = await admin.put("/api/settings", json={"feature_infra_applications_enabled": True})
    assert r.status_code == 200 and r.json()["feature_infra_applications_enabled"] is True
    assert rt.features.enabled("infra_applications")
    # a user SQL template is an error while the switch is OFF and loads once it is ON
    content = yaml.safe_dump(_template({"kind": "sql_query", "statement": "SELECT 1"}))
    (lib / "t_mixed.yaml").write_text(content, encoding="utf-8")
    await registry.reload(rt, broadcast=False)
    assert registry.current().errors[0]["message"].startswith("user SQL is turned off")
    assert (await _import(admin, content, name="t_mixed.yaml")).json()["ok"] is False
    r = await admin.put("/api/settings", json={"infra_user_sql_allowed": True})
    assert r.status_code == 200 and r.json()["infra_user_sql_allowed"] is True
    assert registry.current().errors == [] and "t_mixed" in registry.current().service_by_id
    assert (await _import(admin, content, name="t_mixed.yaml")).json()["ok"] is True
    r = await admin.put("/api/settings", json={"infra_user_sql_allowed": False})
    assert "t_mixed" not in registry.current().service_by_id


# ------------------------------------------------------------------ hostile file names and ids
@pytest.fixture
def outside(tmp_path: Path) -> Path:
    """A directory outside the user template directory with a file that must stay untouched."""
    d = tmp_path / "outside"
    d.mkdir()
    (d / "qa_appliance.yaml").write_text("keep", encoding="utf-8")
    return d


def _tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


HOSTILE_NAMES = (
    "../qa_appliance.yaml",
    "qa_appliance.yaml/../../a.yaml",
    "..\\qa_appliance.yaml",
    "a\\b.yaml",
    "qa_appliance\x00.yaml",
    " qa_appliance.yaml",
    "qa_appliance.yaml ",
    "qa_appliance.",
    "qa_appliance",
    "qa_appliance.yaml.",
    "qa_appliance..yaml",
    "qa_appliance.yaml.yaml",
    ".yaml",
    "-qa_appliance.yaml",
    "QA_APPLIANCE.yaml",
    "qa_appliance.txt",
    "x" * 200 + ".yaml",
)


@pytest.mark.parametrize("name", HOSTILE_NAMES)
async def test_hostile_file_names(
    admin: httpx.AsyncClient, rt: Runtime, lib: Path, outside: Path, name: str
) -> None:
    """Nothing is written, listed or removed, the answer is a clean 422 (or a dry run with
    errors), never a server error."""
    await _on(rt, "infra_applications")
    (lib / "keep").mkdir()
    (lib / "keep" / "qa_appliance.yaml").write_text(V1, encoding="utf-8")
    before, before_out = _tree(lib), _tree(outside)
    r = await _import(admin, V1, name=name)
    assert r.status_code in (200, 422), r.text
    if r.status_code == 200:
        assert r.json()["ok"] is False and r.json()["errors"]
    r = await _apply(admin, V1, name=name, replace=True)
    assert r.status_code == 422, r.text
    assert _tree(lib) == before and _tree(outside) == before_out
    assert (outside / "qa_appliance.yaml").read_text(encoding="utf-8") == "keep"


HOSTILE_IDS = ("*", "..", "../outside/qa_appliance", "a/b", "a\\b", "qa_*", "x\x00y", "", "CON")


@pytest.mark.parametrize("bad_id", HOSTILE_IDS)
async def test_hostile_ids(
    admin: httpx.AsyncClient, rt: Runtime, lib: Path, outside: Path, bad_id: str
) -> None:
    await _on(rt, "infra_applications")
    (lib / "x").mkdir()
    (lib / "x" / "qa_appliance.yaml").write_text(V1, encoding="utf-8")
    content = yaml.safe_dump({**yaml.safe_load(V1), "id": bad_id})
    before, before_out = _tree(lib), _tree(outside)
    r = await _import(admin, content)
    assert r.status_code == 200 and r.json()["ok"] is False
    assert r.json()["exists"] == "none"  # a rejected id is never looked up on disk
    r = await _apply(admin, content, replace=True)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_template"
    assert _tree(lib) == before and _tree(outside) == before_out


def test_user_files_builds_no_pattern(tmp_path: Path, outside: Path) -> None:
    from netmon.api.templates import _user_files, contained, import_name, safe_id, vendor_dir

    udir = tmp_path / "templates"
    (udir / "v").mkdir(parents=True)
    for name in ("qa_appliance.yaml", "qa_appliance.json", "qa_appliance.bak", "other.yaml"):
        (udir / "v" / name).write_text("x", encoding="utf-8")
    (udir / "linked").symlink_to(outside, target_is_directory=True)
    assert [p.name for p in _user_files(udir, "qa_appliance")] == [
        "qa_appliance.json",
        "qa_appliance.yaml",
    ]  # the symlinked directory (outside) is not walked
    for bad in HOSTILE_IDS:
        assert _user_files(udir, bad) == []
    assert safe_id("qa_appliance") == "qa_appliance" and safe_id("qa_appliance\n") is None
    assert import_name("qa_appliance.YAML") == ("qa_appliance", ".yaml")
    assert import_name("con.yaml") is None and import_name("qa_appliance.yaml\n") is None
    assert vendor_dir("../../etc") == "etc" and vendor_dir("..") == "custom"
    assert vendor_dir("NUL") == "custom" and vendor_dir(None) == "custom"
    assert contained(udir, "v", "qa_appliance.yaml") == (udir / "v" / "qa_appliance.yaml").resolve()
    assert contained(udir, "..", "x.yaml") is None
    assert contained(udir, "linked", "qa_appliance.yaml") is None  # resolves outside
    assert contained(udir) is None  # the base itself is not a file inside it


async def test_symlinked_vendor_dir_and_target(
    admin: httpx.AsyncClient, rt: Runtime, lib: Path, outside: Path
) -> None:
    await _on(rt, "infra_applications")
    # a vendor folder that is a symlink to a directory outside
    (lib / "custom").symlink_to(outside, target_is_directory=True)
    r = await _apply(admin, V1)
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == [
        "body",
        "file_name",
    ]
    assert _tree(outside) == ["qa_appliance.yaml"]
    assert (outside / "qa_appliance.yaml").read_text(encoding="utf-8") == "keep"
    (lib / "custom").unlink()
    # a target file that is a symlink to a file outside: not written through
    (lib / "custom").mkdir()
    (lib / "custom" / "qa_appliance.yaml").symlink_to(outside / "qa_appliance.yaml")
    r = await _apply(admin, V1, replace=True)
    assert r.status_code == 422
    assert (outside / "qa_appliance.yaml").read_text(encoding="utf-8") == "keep"


async def test_export_does_not_follow_symlinks_out(
    admin: httpx.AsyncClient, rt: Runtime, lib: Path, outside: Path
) -> None:
    await _on(rt, "infra_applications")
    (outside / "qa_appliance.yaml").write_text(V1, encoding="utf-8")
    (lib / "qa_appliance.yaml").symlink_to(outside / "qa_appliance.yaml")
    await registry.reload(rt, broadcast=False)
    assert "qa_appliance" in registry.current().service_by_id  # the loader read it
    assert (await admin.get("/api/device-templates/qa_appliance/export")).status_code == 404


async def test_windows_device_names_refused(
    admin: httpx.AsyncClient, rt: Runtime, lib: Path
) -> None:
    await _on(rt, "infra_applications")
    for name in ("con.yaml", "NUL.json", "com1.yml", "lpt9.yaml"):
        content = V1.replace("qa_appliance", name.split(".")[0].lower())
        for r in (
            await _import(admin, content, name=name),
            await _apply(admin, content, name=name),
        ):
            assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
            assert r.json()["error"]["details"][0]["loc"] == ["body", "file_name"]
    # a vendor that maps to a device name is stored under custom/
    content = V1.replace("vendor: null", "vendor: AUX")
    assert (await _apply(admin, content)).json()["template"]["file"] == "custom/qa_appliance.yaml"
    assert not list(lib.rglob("*.*")) or (lib / "custom" / "qa_appliance.yaml").is_file()  # noqa: ASYNC240


async def test_community_maturity(
    admin: httpx.AsyncClient,
    rt: Runtime,
    lib: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from netmon.api import templates as templates_api

    community = tmp_path / "community" / "qa"
    community.mkdir(parents=True)
    (community / "qa_appliance.yaml").write_text(V1, encoding="utf-8")
    monkeypatch.setattr(templates_api, "COMMUNITY_DIR", tmp_path / "community")
    await _on(rt, "infra_applications")
    r = await _import(admin, V1)
    assert r.json()["summary"]["source"] == "community"
    r = await _apply(admin, V1)
    assert r.status_code == 201, r.text
    item = r.json()["template"]
    assert item["maturity"] == "community" and item["safety"]["source"] == "community"
    assert item["source"] == "user"  # kept in the user directory
    assert (lib / "custom" / "qa_appliance.community").is_file()  # noqa: ASYNC240
    listed = (await admin.get("/api/device-templates")).json()["items"]
    assert [t["maturity"] for t in listed if t["id"] == "qa_appliance"] == ["community"]
    # replaced by a file that is not from the community folder: a user template again
    r = await _apply(admin, V2, replace=True)
    assert r.json()["template"]["maturity"] == "user"
    assert r.json()["summary"]["source"] == "user"
    assert not (lib / "custom" / "qa_appliance.community").exists()  # noqa: ASYNC240


# ------------------------------------------------------------------ [infra-S1] S1-16 support phases
async def test_list_item_support_phases(admin: httpx.AsyncClient, rt: Runtime, lib: Path) -> None:
    await _on(rt, "infra_applications")
    content = V1.replace(
        'supported_versions: [">=2.0,<3.0"]',
        "supported_versions:\n"
        '  - range: ">=2.0,<3.0"\n'
        "    phases:\n"
        "      - {phase: general, ends: 2026-10-02}\n"
        "      - {phase: technical_guidance, ends: 2027-04-02}\n"
        "      - {phase: paid_esu, ends: null}\n"
        '  - ">=3.0,<4.0"\n'
        "coverage_note: {en: Dates from a secondary source, he: תאריכים ממקור משני}",
    )
    assert content != V1
    r = await _apply(admin, content)
    assert r.status_code == 201, r.text
    item = r.json()["template"]
    assert set(item) == ITEM_KEYS
    assert item["supported_versions"] == [">=2.0,<3.0", ">=3.0,<4.0"]
    assert item["support_phases"] == [
        {
            "range": ">=2.0,<3.0",
            "phases": [
                {"phase": "general", "ends": "2026-10-02", "counted": True},
                {"phase": "technical_guidance", "ends": "2027-04-02", "counted": True},
                {"phase": "paid_esu", "ends": None, "counted": False},
            ],
            "support_ends": "2027-04-02",
        }
    ]
    assert item["coverage_note"] == {
        "en": "Dates from a secondary source",
        "he": "תאריכים ממקור משני",
    }
    detail = (await admin.get("/api/device-templates/qa_appliance")).json()
    assert {k: detail[k] for k in item} == item
    # a file without maps: the keys are there, empty
    r = await _apply(admin, V1, replace=True)
    assert r.status_code == 201, r.text
    item = r.json()["template"]
    assert item["support_phases"] == [] and item["coverage_note"] is None
