"""[infra-S1] S1-15 capacity forecast `days_to_full` (data-model § [infra-S1] Capacity
forecast; design § 7.1; shared with S2). Pure: no database, no remote call.

The schema-2 compute op `forecast_days {total, free | used}` keeps a ring of daily maxima of the
used fraction (0-1) per channel in the sensor's state (`infra_forecast.<key>`: `[[day, max], ...]`,
`day` = days since 1970-01-01 UTC, at most `RING` points) and fits a least-squares line over the
last `window_days` days. States: `ok`, `not_enough_data`, `not_growing`, `too_noisy`,
`no_capacity`; every state but `ok` gives no value (the channel reads `unknown`)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

RING = 30  # the largest window (design § 7.1)
DAY_S = 86_400
STATE_KEY = "infra_forecast"  # sensors.state: the rings (internal, never exposed)
INFO_KEY = "infra_forecast_state"  # sensors.state: the last evaluation (Sensor.forecast)
STATES = ("ok", "not_enough_data", "not_growing", "too_noisy", "no_capacity")

# data-model § [infra-S1] Settings keys -> (default, minimum, maximum)
SETTINGS: dict[str, tuple[int, int, int]] = {
    "infra_forecast_window_days": (14, 7, 30),
    "infra_forecast_min_days": (3, 2, 30),
    "infra_forecast_min_r2_pct": (50, 0, 100),
    "infra_forecast_max_days": (3650, 30, 36_500),
}
REASONS: dict[str, str] = {
    "infra_forecast_window_days": "days of daily maxima the days_to_full trend is fitted on; "
    "shorter reacts faster, longer is steadier",
    "infra_forecast_min_days": "days of data before a forecast is given; fewer points make a "
    "straight line meaningless",
    "infra_forecast_min_r2_pct": "how well usage must follow a straight line (R² in percent) "
    "before a forecast is trusted; below it the channel reads 'too irregular'",
    "infra_forecast_max_days": "longest forecast shown; a slower trend is shown as this value",
}

TEXTS: dict[str, dict[str, str]] = {
    "ok": {
        "en": "Full in about {days} days at the current growth",
        "he": "יתמלא בעוד כ-{days} ימים בקצב הגידול הנוכחי",
    },
    "not_enough_data": {
        "en": "Forecast: not enough data yet ({days_of_data} of {min_days} days)",
        "he": "תחזית: אין עדיין מספיק נתונים ({days_of_data} מתוך {min_days} ימים)",
    },
    "not_growing": {
        "en": "Forecast: usage is not growing",
        "he": "תחזית: השימוש אינו גדל",
    },
    "too_noisy": {
        "en": "Forecast: usage changes too irregularly for a forecast",
        "he": "תחזית: השימוש משתנה באופן לא סדיר מכדי לחזות",
    },
    "no_capacity": {
        "en": "Forecast: the capacity is not known",
        "he": "תחזית: הקיבולת אינה ידועה",
    },
}


@dataclass(frozen=True)
class Settings:
    window_days: int = 14
    min_days: int = 3
    min_r2_pct: int = 50
    max_days: int = 3650

    @classmethod
    def of(cls, values: Mapping[str, Any] | None) -> Settings:
        v = values or {}

        def get(key: str) -> int:
            default, lo, hi = SETTINGS[key]
            try:
                return max(lo, min(hi, int(v.get(key, default))))
            except (TypeError, ValueError):
                return default

        return cls(
            get("infra_forecast_window_days"),
            get("infra_forecast_min_days"),
            get("infra_forecast_min_r2_pct"),
            get("infra_forecast_max_days"),
        )


@dataclass(frozen=True)
class Forecast:
    state: str
    days: float | None
    days_of_data: int
    window_days: int
    min_days: int

    def info(self, channel: str) -> dict[str, Any]:
        """What is kept in `sensors.state.infra_forecast_state.<channel>`."""
        return {
            "state": self.state,
            "days": self.days,
            "days_of_data": self.days_of_data,
            "window_days": self.window_days,
            "min_days": self.min_days,
        }


def day_of(now: float) -> int:
    return int(now // DAY_S)


def record(ring: list[Any] | None, day: int, fraction: float) -> list[list[float]]:
    """The ring with today's maximum updated (a new day appends; older than RING days dropped).
    Points are kept sorted by day; a clock that went back writes into that earlier day."""
    pts: dict[int, float] = {}
    for p in ring or []:
        try:
            d, v = int(p[0]), float(p[1])
        except (TypeError, ValueError, IndexError):
            continue
        pts[d] = max(v, pts.get(d, v))
    pts[day] = max(fraction, pts.get(day, fraction))
    keep = sorted(d for d in pts if d > day - RING and d <= day)
    return [[d, round(pts[d], 6)] for d in keep]


def fit(points: list[tuple[float, float]]) -> tuple[float, float]:
    """Least-squares slope and R² of y over x (at least two distinct x)."""
    n = len(points)
    mx = sum(x for x, _ in points) / n
    my = sum(y for _, y in points) / n
    sxx = sum((x - mx) ** 2 for x, _ in points)
    sxy = sum((x - mx) * (y - my) for x, y in points)
    syy = sum((y - my) ** 2 for _, y in points)
    if sxx == 0:
        return 0.0, 0.0
    slope = sxy / sxx
    r2 = 1.0 if syy == 0 else (sxy * sxy) / (sxx * syy)
    return slope, r2


def forecast(ring: list[Any], day: int, current: float, s: Settings) -> Forecast:
    window = s.window_days
    min_days = min(s.min_days, window)
    pts = [(float(d), float(v)) for d, v in ring if day - window < int(d) <= day]
    n = len(pts)
    if n < min_days:
        return Forecast("not_enough_data", None, n, window, min_days)
    slope, r2 = fit(pts)
    if slope <= 0:
        return Forecast("not_growing", None, n, window, min_days)
    if r2 < s.min_r2_pct / 100.0:
        return Forecast("too_noisy", None, n, window, min_days)
    days = max(0.0, (1.0 - current) / slope)
    return Forecast("ok", round(min(days, float(s.max_days)), 1), n, window, min_days)


def fraction(total: float | None, used: float | None) -> float | None:
    if total is None or used is None or total <= 0:
        return None
    return max(0.0, used / total)


def evaluate(
    key: str,
    total: float | None,
    used: float | None,
    state: dict[str, Any],
    now: float,
    s: Settings,
) -> Forecast:
    """One evaluation of a `forecast_days` channel: updates the ring and the last state in
    `state` (the sensor's persisted state dict) and returns the forecast."""
    rings = dict(state.get(STATE_KEY) or {})
    infos = dict(state.get(INFO_KEY) or {})
    f = fraction(total, used)
    day = day_of(now)
    ring = list(rings.get(key) or [])
    if f is None:
        n = sum(1 for d, _ in ring if day - s.window_days < int(d) <= day)
        out = Forecast("no_capacity", None, n, s.window_days, min(s.min_days, s.window_days))
    else:
        ring = record(ring, day, f)
        rings[key] = ring
        out = forecast(ring, day, f, s)
    infos[key] = out.info(key)
    if rings != (state.get(STATE_KEY) or {}):
        state[STATE_KEY] = rings
    if infos != (state.get(INFO_KEY) or {}):
        state[INFO_KEY] = infos
    return out


def text(info: Mapping[str, Any]) -> dict[str, str]:
    t = TEXTS.get(str(info.get("state")), TEXTS["not_enough_data"])
    days = info.get("days")
    shown = "" if days is None else (str(int(days)) if float(days).is_integer() else str(days))
    v = {
        "days": shown,
        "days_of_data": info.get("days_of_data", 0),
        "min_days": info.get("min_days", 0),
    }
    return {lang: msg.format(**v) for lang, msg in t.items()}


def sensor_out(state: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """api.md `Sensor.forecast` from a sensor's state (None: no forecast channel evaluated).
    One forecast channel per sensor is the convention; with several, the first key."""
    infos = (state or {}).get(INFO_KEY) or {}
    if not isinstance(infos, Mapping) or not infos:
        return None
    key = sorted(infos)[0]
    info = infos[key] or {}
    return {
        "channel": key,
        "state": info.get("state"),
        "days": info.get("days") if info.get("state") == "ok" else None,
        "days_of_data": int(info.get("days_of_data") or 0),
        "window_days": int(info.get("window_days") or 0),
        "text": text(info),
    }
