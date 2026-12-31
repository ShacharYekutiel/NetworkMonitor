"""[1.11 H7] Nested templates: a template may `include:` other templates (docs/design-1.11.md
§1.6, data-model.md § [1.11 H7] Nested templates).

`include:` is an optional list of template ids, in schema 1 (device templates) and in schema 2
(service templates). A file without it loads exactly as before: the key is added to the
normalised template only when the file has it.

The include tree of a template is checked once all files are loaded (`check`), and a template
whose tree has a problem is refused like a file that does not load (its error names the problem,
in English and Hebrew):

- a **cycle** (`a -> b -> a`, a template including itself);
- a **missing** included template (no such id, it did not load itself, or it has the other
  schema);
- a **duplicate**: the same item (a sensor of the same identity, the same table column, the
  interfaces, a service sensor or instance set id) in two templates of the tree, or a template
  included twice in the tree; the conflicting templates and the item are named;
- a tree deeper than the setting `template_include_max_depth` (the root is depth 0);
- schema 2 only: an included template's required parameter that the root does not declare with
  the same type (the root's parameters are what the bind gives every template of the tree).

Everything here is pure (no I/O)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from netmon.templates.library import ID_RE, TemplateError

KEY = "include"
# the default of the setting `template_include_max_depth` (services.settings.SYNC_LIMITS): three
# levels below the template that is linked (a vendor template, the model family it includes, the
# shared parts that includes) covers every layout we know of; deeper trees are an explicit choice
DEFAULT_MAX_DEPTH = 3
SETTING = "template_include_max_depth"
MAX_INCLUDES = 100  # ids in one `include:` list (as the 100 `entries`), a file-size bound


@dataclass(frozen=True)
class Problem:
    path: str
    en: str
    he: str


@dataclass(frozen=True)
class Node:
    """One template of an include tree (the root not included), depth-first, in file order."""

    template_id: str
    parent_id: str
    depth: int


@dataclass
class _Walk:
    nodes: list[Node] = field(default_factory=list)
    items: dict[str, tuple[str, str]] = field(default_factory=dict)  # item -> (template, label)
    seen: dict[str, str] = field(default_factory=dict)  # template -> the template including it


def parse(v: Any, path: str = KEY) -> list[str]:
    """The `include:` value of a file: a list of 1-100 distinct template ids."""
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_INCLUDES:
        raise TemplateError(path, f"invalid value: must be a list of 1-{MAX_INCLUDES} template ids")
    out: list[str] = []
    for i, x in enumerate(v):
        p = f"{path}[{i}]"
        if not isinstance(x, str) or not ID_RE.match(x):
            raise TemplateError(p, "invalid value: a template id (^[a-z][a-z0-9_]{1,31}$)")
        if x in out:
            raise TemplateError(p, f"duplicate id: {x}")
        out.append(x)
    return out


def includes(template: Mapping[str, Any] | None) -> list[str]:
    return list((template or {}).get(KEY) or [])


# ------------------------------------------------------------------ items
def _name(v: Any) -> str:
    if isinstance(v, dict):
        return str(v.get("en") or "")
    return str(v or "")


def _key(*parts: Any) -> str:
    return json.dumps(list(parts), separators=(",", ":"), ensure_ascii=False, sort_keys=True)


def items(template: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(item key, label) of every item the template creates itself (not its includes). Schema 1:
    a sensor entry by its identity (`templates.apply.identity`, else its type and name), a table
    entry by its column (and percentage column), the interfaces entry once. Schema 2: its
    sensors, instance sets and rollups by id."""
    out: list[tuple[str, str]] = []
    if int(template.get("schema") or 1) == 2:
        for kind in ("sensors", "instance_sets", "rollups"):
            for x in template.get(kind) or []:
                word = kind[:-1].replace("_", " ")
                out.append((_key(kind, x.get("id")), f"{word} {x.get('id')}"))
        return out
    from netmon.templates.apply import identity

    for e in template.get("entries") or []:
        kind = e.get("kind")
        if kind == "snmp_interfaces":
            out.append((_key("snmp_interfaces"), "interfaces"))
        elif kind == "snmp_table":
            walk = str(e.get("walk_oid") or "").strip(".")
            out.append((_key("snmp_table", walk, e.get("percent_of_column")),
                        f"table {walk} ({_name(e.get('name'))})"))  # fmt: skip
        elif kind == "sensor":
            ident = _identity(identity, e)
            label = f"{_name(e.get('name'))} ({e.get('type')})"
            if ident is None:
                out.append((_key("sensor", e.get("type"), _name(e.get("name"))), label))
            else:
                out.append((_key("sensor", *ident), label))
    return out


def _identity(identity: Any, e: Mapping[str, Any]) -> tuple[Any, ...] | None:
    from netmon.poller.sensor_types import validate_config

    try:
        cfg = validate_config(str(e.get("type")), dict(e.get("config") or {}))
    except Exception:  # noqa: BLE001 - the loader validated it; fall back to the raw config
        cfg = dict(e.get("config") or {})
    return identity(str(e.get("type")), cfg)


# ------------------------------------------------------------------ tree
def tree(template: Mapping[str, Any], by_id: Mapping[str, Mapping[str, Any]]) -> list[Node]:
    """The templates the template includes, depth-first in file order (each once; a cycle or a
    missing id is skipped: `check` refuses such a template at load)."""
    out: list[Node] = []
    seen = {str(template.get("id"))}

    def visit(t: Mapping[str, Any], depth: int) -> None:
        for cid in includes(t):
            child = by_id.get(cid)
            if child is None or cid in seen:
                continue
            seen.add(cid)
            out.append(Node(cid, str(t.get("id")), depth + 1))
            visit(child, depth + 1)

    visit(template, 0)
    return out


def tree_ids(template: Mapping[str, Any], by_id: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """The root and every template it includes (depth-first)."""
    return [str(template["id"]), *(n.template_id for n in tree(template, by_id))]


def _problem_of(
    root: Mapping[str, Any],
    by_id: Mapping[str, Mapping[str, Any]],
    other: Mapping[str, Any],
    max_depth: int,
) -> Problem | None:
    rid = str(root["id"])
    w = _Walk()
    for k, label in items(root):
        w.items.setdefault(k, (rid, label))
    schema2 = int(root.get("schema") or 1) == 2
    root_params = {p["key"]: p for p in root.get("params") or []} if schema2 else {}

    def visit(
        t: Mapping[str, Any], depth: int, chain: list[str], top: int | None
    ) -> Problem | None:
        tid = str(t["id"])
        for i, cid in enumerate(includes(t)):
            at = top if top is not None else i
            path = f"{KEY}[{at}]"
            if cid in chain:
                cyc = " -> ".join([*chain[chain.index(cid) :], cid])
                return Problem(path, f"include cycle: {cyc}", f"הכללה מעגלית: {cyc}")
            child = by_id.get(cid)
            if child is None:
                if cid in other:
                    want = "service" if schema2 else "device"
                    want_he = "שירות" if schema2 else "התקן"
                    return Problem(
                        path,
                        f'included template "{cid}" (in "{tid}") is not a {want} template: a '
                        f"template includes only templates of its own schema",
                        f'התבנית המוכללת "{cid}" (ב-"{tid}") אינה תבנית {want_he}: תבנית מכלילה '
                        f"רק תבניות מאותה סכמה",
                    )
                return Problem(
                    path,
                    f'included template "{cid}" (in "{tid}") not found or not loaded',
                    f'התבנית המוכללת "{cid}" (ב-"{tid}") לא נמצאה או לא נטענה',
                )
            if depth + 1 > max_depth:
                return Problem(
                    path,
                    f'include depth {depth + 1} ("{" -> ".join([*chain, cid])}") is over the '
                    f"limit {max_depth} (setting {SETTING})",
                    f'עומק ההכללה {depth + 1} ("{" -> ".join([*chain, cid])}") גבוה מהמגבלה '
                    f"{max_depth} (ההגדרה {SETTING})",
                )
            if cid in w.seen:
                return Problem(
                    path,
                    f'duplicate: template "{cid}" is included twice (by "{w.seen[cid]}" and by '
                    f'"{tid}")',
                    f'כפילות: התבנית "{cid}" מוכללת פעמיים (על ידי "{w.seen[cid]}" ועל ידי '
                    f'"{tid}")',
                )
            w.seen[cid] = tid
            for k, label in items(child):
                if k in w.items:
                    first, _ = w.items[k]
                    return Problem(
                        path,
                        f'duplicate item {label}: in "{first}" and in "{cid}"',
                        f'פריט כפול {label}: ב-"{first}" וב-"{cid}"',
                    )
                w.items[k] = (cid, label)
            if schema2:
                bad = _param_problem(root_params, child, rid, path)
                if bad is not None:
                    return bad
            w.nodes.append(Node(cid, tid, depth + 1))
            got = visit(child, depth + 1, [*chain, cid], at)
            if got is not None:
                return got
        return None

    return visit(root, 0, [rid], None)


def _param_problem(
    root_params: Mapping[str, Any], child: Mapping[str, Any], rid: str, path: str
) -> Problem | None:
    for p in child.get("params") or []:
        mine = root_params.get(p["key"])
        if mine is not None and mine.get("type") != p.get("type"):
            return Problem(
                path,
                f'included template "{child["id"]}": parameter {p["key"]} is a {p.get("type")}, '
                f'in "{rid}" a {mine.get("type")}',
                f'התבנית המוכללת "{child["id"]}": הפרמטר {p["key"]} מסוג {p.get("type")}, '
                f'וב-"{rid}" מסוג {mine.get("type")}',
            )
        if mine is None and p.get("required") and p.get("default") is None:
            return Problem(
                path,
                f'included template "{child["id"]}" needs parameter {p["key"]}, which "{rid}" '
                f"does not declare",
                f'התבנית המוכללת "{child["id"]}" צריכה את הפרמטר {p["key"]}, ש-"{rid}" אינה מגדירה',
            )
    return None


def check(
    templates: list[dict[str, Any]],
    other: Mapping[str, Any],
    max_depth: int,
) -> tuple[list[dict[str, Any]], dict[str, Problem]]:
    """(the templates kept, template id -> its problem) for one schema's merged templates;
    `other` = the other schema's ids (for the message). A template whose tree includes a refused
    template is refused too. Templates without `include:` are always kept."""
    by_id = {str(t["id"]): t for t in templates}
    problems: dict[str, Problem] = {}
    for t in templates:
        if includes(t):
            got = _problem_of(t, by_id, other, max_depth)
            if got is not None:
                problems[str(t["id"])] = got
    changed = True
    while changed:  # a parent of a refused template: refused (its tree is not whole)
        changed = False
        for t in templates:
            tid = str(t["id"])
            if tid in problems or not includes(t):
                continue
            for n in tree(t, by_id):
                if n.template_id in problems:
                    i = _top_index(t, n, by_id)
                    problems[tid] = Problem(
                        f"{KEY}[{i}]",
                        f'included template "{n.template_id}" was refused: '
                        f"{problems[n.template_id].en}",
                        f'התבנית המוכללת "{n.template_id}" נדחתה: {problems[n.template_id].he}',
                    )
                    changed = True
                    break
    return [t for t in templates if str(t["id"]) not in problems], problems


def _top_index(root: Mapping[str, Any], node: Node, by_id: Mapping[str, Any]) -> int:
    """The index in the root's own `include:` of the branch that holds `node`."""
    own = includes(root)
    for i, cid in enumerate(own):
        if cid == node.template_id:
            return i
        child = by_id.get(cid)
        if child is not None and node.template_id in tree_ids(child, by_id):
            return i
    return 0


def check_one(
    template: Mapping[str, Any],
    templates: Mapping[str, Mapping[str, Any]],
    other: Mapping[str, Any],
    max_depth: int,
) -> Problem | None:
    """The problem of one template (an import dry run) against the loaded templates of its schema
    (`templates`, the template itself replacing a loaded one of the same id)."""
    if not includes(template):
        return None
    by_id = {**templates, str(template["id"]): template}
    got = _problem_of(template, by_id, other, max_depth)
    if got is not None:
        return got
    for n in tree(template, by_id):  # a loaded child that itself does not resolve
        child = by_id[n.template_id]
        if includes(child) and _problem_of(child, by_id, other, max_depth) is not None:
            return Problem(
                f"{KEY}[{_top_index(template, n, by_id)}]",
                f'included template "{n.template_id}" was refused',
                f'התבנית המוכללת "{n.template_id}" נדחתה',
            )
    return None


def error(source: str, template: Mapping[str, Any], p: Problem) -> dict[str, Any]:
    """A TemplateLoadError of an include problem (with the Hebrew text in `message_l10n`)."""
    return {
        "source": source,
        "file": template.get("file") or "",
        "template_id": template.get("id"),
        "path": p.path,
        "message": p.en,
        "message_l10n": {"en": p.en, "he": p.he},
    }


def view(template: Mapping[str, Any], by_id: Mapping[str, Mapping[str, Any]]) -> list[dict]:
    """`includes` of the API: the tree as `[{id, name, parent, depth, schema}]` (absent from a
    template without `include:`)."""
    out = []
    for n in tree(template, by_id):
        t = by_id[n.template_id]
        out.append({"id": n.template_id, "name": t.get("name"), "parent": n.parent_id,
                    "depth": n.depth, "schema": int(t.get("schema") or 1)})  # fmt: skip
    return out


def flat(template: dict[str, Any], by_id: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """[1.11 H7] One schema-1 view of the whole tree for the apply dialog's reads (interfaces to
    choose, sensors the template replaces): every entry of the tree (each with `from_template`),
    `replaces` of the whole tree without a type the tree creates, and `tree_ids`. The template
    itself when it includes nothing."""
    if not includes(template):
        return template
    ids = tree_ids(template, by_id)
    order = [template, *(by_id[i] for i in ids[1:])]
    entries = [{**e, "from_template": str(t["id"])} for t in order for e in t.get("entries") or []]
    own = {e.get("type") for e in entries if e.get("kind") == "sensor"}
    replaces: list[str] = []
    for t in order:
        replaces += [x for x in t.get("replaces") or [] if x not in replaces and x not in own]
    return {**template, "entries": entries, "replaces": replaces, "tree_ids": ids}
