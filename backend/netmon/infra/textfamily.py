"""[infra-owner] A family of server-written texts in en / he that can be read back from the
stored English text (the `infra_attr_change` pattern of `sets/attrs.py`, generalised).

Each template is `{"en": …, "he": …}` with the same `{slot}`s. The writer renders the English
from the family (`render(key, **values)["en"]`), so what is stored is always one of the
templates; at read time `l10n(message)` matches the stored English against the templates (in
order: the first full match wins) and renders the Hebrew with the values found.

A slot is **data** (inserted as it is in both languages: names, users, counts) unless it has a
Hebrew mapping: a table (`he={en: he}`, the slot then matches only those values) or a function
(en value → he value, `None` = not one of ours: the template does not match). A message no
template matches gives `None` (the client shows the stored English)."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

L10n = dict[str, str]
_SLOT = re.compile(r"\{(\w+)\}")


@dataclass(frozen=True)
class Slot:
    rx: str = r".+?"
    he: Mapping[str, str] | Callable[[str], str | None] | None = None
    sample: str = "X1"  # a value the slot accepts (the round-trip tests)

    def to_he(self, value: str) -> str | None:
        if self.he is None:
            return value
        if callable(self.he):
            return self.he(value)
        return self.he.get(value)


def table(he: Mapping[str, str], sample: str | None = None) -> Slot:
    """A slot that takes only the values of `he` (longest first in the pattern)."""
    keys = sorted(he, key=len, reverse=True)
    return Slot("|".join(re.escape(k) for k in keys), dict(he), sample or keys[-1])


COUNT = Slot(r"\d+", None, "3")


class Family:
    def __init__(
        self,
        templates: Mapping[str, Mapping[str, str]],
        slots: Mapping[str, Slot] | None = None,
    ) -> None:
        self.templates = {k: dict(v) for k, v in templates.items()}
        self.slots = dict(slots or {})
        self._rx: dict[str, re.Pattern[str]] = {}
        for key, t in self.templates.items():
            if set(_SLOT.findall(t["en"])) != set(_SLOT.findall(t["he"])):
                raise ValueError(f"{key}: en / he slots differ")
            parts = re.split(r"\{(\w+)\}", t["en"])
            rx = "".join(
                f"(?P<{p}>{self.slot(p).rx})" if i % 2 else re.escape(p)
                for i, p in enumerate(parts)
            )
            self._rx[key] = re.compile(rx, re.DOTALL)

    def slot(self, name: str) -> Slot:
        return self.slots.get(name) or Slot()

    def render(self, key: str, **values: Any) -> L10n:
        """`{en, he}` of one template; a value without a Hebrew mapping stays as it is."""
        t = self.templates[key]
        en = {k: str(v) for k, v in values.items()}
        he = {k: self.slot(k).to_he(v) or v for k, v in en.items()}
        return {"en": t["en"].format(**en), "he": t["he"].format(**he)}

    def parse(self, message: str) -> tuple[str, dict[str, str]] | None:
        for key, rx in self._rx.items():
            m = rx.fullmatch(message)
            if m is None:
                continue
            values = m.groupdict()
            if all(self.slot(k).to_he(v) is not None for k, v in values.items()):
                return key, values
        return None

    def l10n(self, message: str | None) -> L10n | None:
        """`{en, he}` of a stored English message (`en` is the message itself), else None."""
        got = self.parse(message or "")
        if got is None:
            return None
        return {**self.render(got[0], **got[1]), "en": message or ""}
