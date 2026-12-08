"""Every sensor type the backend registers has a label in both UI languages (`sensorType.<type>`
in frontend/src/i18n/locales/{en,he}.json), and so does every channel the collector itself
writes (the collection-status sensor's `ok` / `duration_ms`). A type without a label shows the
raw i18n key in the sensor list (ESXi finding 1: "sensorType.vsphere")."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from netmon.poller.sensor_types import BINDING_ONLY_SOURCES, SENSOR_TYPES, SENSOR_TYPES_ORDER

LOCALES = Path(__file__).resolve().parents[2] / "frontend" / "src" / "i18n" / "locales"
LANGS = ("en", "he")
# the channels of the collection-status sensor (infra/bindings/service.build_status_sensor)
STATUS_CHANNELS = ("ok", "duration_ms")


def _locale(lang: str) -> dict:
    path = LOCALES / f"{lang}.json"
    if not path.is_file():  # a backend-only checkout (the Docker backend image)
        pytest.skip(f"no frontend locale at {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_registry_is_consistent() -> None:
    assert set(SENSOR_TYPES_ORDER) == set(SENSOR_TYPES)
    assert set(BINDING_ONLY_SOURCES) <= set(SENSOR_TYPES)


@pytest.mark.parametrize("lang", LANGS)
def test_every_registered_sensor_type_has_a_label(lang: str) -> None:
    labels = _locale(lang).get("sensorType") or {}
    missing = [t for t in SENSOR_TYPES_ORDER if not str(labels.get(t) or "").strip()]
    assert not missing, f"{lang}.json sensorType.* has no label for {missing}"


@pytest.mark.parametrize("lang", LANGS)
def test_collection_status_channels_have_a_label(lang: str) -> None:
    labels = _locale(lang).get("channel") or {}
    missing = [c for c in STATUS_CHANNELS if not str(labels.get(c) or "").strip()]
    assert not missing, f"{lang}.json channel.* has no label for {missing}"
