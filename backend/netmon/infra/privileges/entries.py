"""[infra] The en / he texts of privilege-report entries (`excess[].privilege`).

A checker builds each entry from one kind's English template (`EntryTexts.make`); the stored
report keeps that English string (its digest is the accepted risk). At read time
`EntryTexts.l10n` recognises the entry again and gives `{en, he}` (`excess[].privilege_l10n`,
api.md `PrivilegeReport`), so a report stored before a language was added needs no migration.
Names inside an entry (a group, a role, an account, a database, a permission, a path) are data:
the same in both languages; only the words around them are translated. Pure."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache

L10n = dict[str, str]
_SLOT = re.compile(r"\{(\w+)\}")
ANY = r".+?"


@dataclass(frozen=True)
class EntryTexts:
    """kind → `{"en": template, "he": template}` (`{slot}` = a data value); `slots`: a stricter
    pattern for a slot (default: any text). Kinds are tried in order: the first match wins."""

    kinds: Mapping[str, Mapping[str, str]]
    slots: Mapping[str, str] = field(default_factory=dict)

    def make(self, kind: str, **values: str) -> str:
        return self.kinds[kind]["en"].format(**values)

    def parse(self, entry: str) -> tuple[str, dict[str, str]] | None:
        slots = tuple(sorted(self.slots.items()))
        for kind, texts in self.kinds.items():
            m = _pattern(texts["en"], slots).match(entry)
            if m:
                return kind, m.groupdict()
        return None

    def l10n(self, entry: str) -> L10n | None:
        hit = self.parse(entry)
        if hit is None:
            return None
        kind, values = hit
        return {lang: t.format(**values) for lang, t in self.kinds[kind].items()}


@lru_cache(maxsize=256)
def _pattern(en: str, slots: tuple[tuple[str, str], ...]) -> re.Pattern[str]:
    strict = dict(slots)
    out, last = "", 0
    for m in _SLOT.finditer(en):
        out += re.escape(en[last : m.start()])
        out += f"(?P<{m.group(1)}>{strict.get(m.group(1), ANY)})"
        last = m.end()
    return re.compile("^" + out + re.escape(en[last:]) + "$", re.DOTALL)


def l10n_of(entry: str, tables: Iterable[EntryTexts]) -> L10n | None:
    for t in tables:
        out = t.l10n(entry)
        if out is not None:
            return out
    return None


def with_l10n(
    excess: Iterable[Mapping[str, object]], tables: Iterable[EntryTexts]
) -> list[dict[str, object]]:
    """`excess` entries with `privilege_l10n` (`None`: an entry that is a vendor identifier
    itself, or one this build does not know — the client shows `privilege`)."""
    tabs = list(tables)
    return [{**e, "privilege_l10n": l10n_of(str(e.get("privilege") or ""), tabs)} for e in excess]


def shown(
    excess: Iterable[Mapping[str, object]], tables: Iterable[EntryTexts], lang: str
) -> list[str]:
    """The entries' texts in one language (the report's `message_l10n` list)."""
    tabs = list(tables)
    out = []
    for e in excess:
        p = str(e.get("privilege") or "")
        t = l10n_of(p, tabs)
        out.append(t[lang] if t else p)
    return out
