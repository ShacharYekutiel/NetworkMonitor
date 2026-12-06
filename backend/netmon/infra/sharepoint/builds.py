"""[infra-S7] S7-04 SharePoint Server Subscription Edition public-update builds → release month
(architecture § IT.12.5; data only, no database).

Copied from Microsoft Learn *SharePoint updates*
(learn.microsoft.com/officeupdates/sharepoint-updates, page date 2026-11-10, read 2026-12-04):
every "SharePoint Server Subscription Edition" row, the build and the month of its release
date (61 builds, 16.0.14326.20620 of December 2021 to 16.0.20326.20278 of November 10, 2026),
plus RTM. Refreshed at each template version, like the vendor-lifecycle register (IT.3.13).

Since the January 2023 update each SE build is supported for one year from its release (the
servicing-policy page, verified): `older_than_12_months` lets the farm card and the server views
say "build released <month>; older than 12 months". Whether that turns anything yellow is owner
item 37 (provisional: shown only). Only SE builds (`>= 16.0.14000`) have a month; 2016 / 2019
builds are told apart by range only."""

from __future__ import annotations

from datetime import date

COVERAGE_DATE = "2026-11-10"  # the update page's own date
SE_FIRST = (16, 0, 14000, 0)  # IT.12.5: SE builds are >= 16.0.14000 (verified ranges)
SE_RTM = "16.0.14326.20450"  # 2021-11-02 (the servicing-policy page; RTM, not in the update list)
SE_BUILDS: dict[str, str] = {
    SE_RTM: "2021-11",
    "16.0.14326.20620": "2021-12",
    "16.0.14326.20714": "2022-01",
    "16.0.14326.20742": "2022-02",
    "16.0.14326.20796": "2022-03",
    "16.0.14931.20196": "2022-04",
    "16.0.14931.20286": "2022-05",
    "16.0.14931.20418": "2022-06",
    "16.0.14931.20502": "2022-07",
    "16.0.14931.20612": "2022-08",
    "16.0.15601.20052": "2022-09",
    "16.0.15601.20158": "2022-10",
    "16.0.15601.20238": "2022-11",
    "16.0.15601.20316": "2022-12",
    "16.0.15601.20418": "2023-01",
    "16.0.15601.20478": "2023-02",
    "16.0.16130.20206": "2023-03",
    "16.0.16130.20314": "2023-04",
    "16.0.16130.20420": "2023-05",
    "16.0.16130.20548": "2023-06",
    "16.0.16130.20642": "2023-07",
    "16.0.16130.20684": "2023-08",
    "16.0.16731.20180": "2023-09",
    "16.0.16731.20252": "2023-10",
    "16.0.16731.20350": "2023-11",
    "16.0.16731.20402": "2023-12",
    "16.0.16731.20462": "2024-01",
    "16.0.16731.20526": "2024-02",
    "16.0.17328.20136": "2024-03",
    "16.0.17328.20246": "2024-04",
    "16.0.17328.20292": "2024-05",
    "16.0.17328.20362": "2024-06",
    "16.0.17328.20424": "2024-07",
    "16.0.17328.20510": "2024-08",
    "16.0.17928.20086": "2024-09",
    "16.0.17928.20162": "2024-10",
    "16.0.17928.20238": "2024-11",
    "16.0.17928.20290": "2024-12",
    "16.0.17928.20356": "2025-01",
    "16.0.17928.20396": "2025-02",
    "16.0.18526.20080": "2025-03",
    "16.0.18526.20172": "2025-04",
    "16.0.18526.20286": "2025-05",
    "16.0.18526.20396": "2025-06",
    "16.0.18526.20424": "2025-07",
    "16.0.18526.20508": "2025-07",
    "16.0.18526.20518": "2025-08",
    "16.0.19127.20100": "2025-09",
    "16.0.19127.20262": "2025-10",
    "16.0.19127.20338": "2025-11",
    "16.0.19127.20378": "2025-12",
    "16.0.19127.20442": "2026-01",
    "16.0.19127.20518": "2026-02",
    "16.0.19725.20076": "2026-03",
    "16.0.19725.20210": "2026-04",
    "16.0.19725.20280": "2026-05",
    "16.0.19725.20384": "2026-06",
    "16.0.19725.20434": "2026-07",
    "16.0.19725.20522": "2026-08",
    "16.0.20326.20136": "2026-09",
    "16.0.20326.20190": "2026-10",
    "16.0.20326.20278": "2026-11",
}


def _parse(text: object) -> tuple[int, ...] | None:
    if not isinstance(text, str):
        return None
    parts = text.strip().split(".")
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


_ORDERED = sorted((p, m) for b, m in SE_BUILDS.items() if (p := _parse(b)) is not None)


def build_month(version: object) -> str | None:
    """The release month (`YYYY-MM`) of an SE build: the build's own, or — a build between two
    listed updates (a hotfix) — the month of the newest listed build not above it; None for a
    build that is not SE or older than RTM, or a version that is not `a.b.c.d`."""
    v = _parse(version)
    if v is None or v < SE_FIRST:
        return None
    month = None
    for p, m in _ORDERED:
        if p > v:
            break
        month = m
    return month


def older_than_12_months(month: str | None, today: date) -> bool | None:
    """Whether a build released in `month` is past its one-year support (owner item 37: shown
    only). The year counts to the same month a year later (the second Tuesday is not tracked
    here: a build of month M is "older" from month M + 13 on); None without a month."""
    if not month:
        return None
    y, m = (int(x) for x in month.split("-"))
    return (today.year * 12 + today.month) - (y * 12 + m) > 12
