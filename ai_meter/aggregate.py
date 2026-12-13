"""Usage between measurements, and utilization against the standard quota.

A reset (the percent drops) starts a new interval. Utilization is the summed
deltas divided by the standard quota available over the measured local days.
The window length comes from the period type (for example ``5h``). Anything
else is a week. The figure is not capped at 100%.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from ai_meter.db import Row

RESET_DROP = 1.0
_WEEK_HOURS = 24.0 * 7
_HOUR_WINDOW = re.compile(r"(\d+(?:[.,]\d+)?)\s*h\b")


def window_hours(periodtyp: str | None) -> float:
    """Hours in one standard quota window.

    A period type that names a length, such as ``5h``, uses that length.
    Weekly types, and types that do not name a length, are seven days.
    """
    text = (periodtyp or "").strip().lower()
    match = _HOUR_WINDOW.search(text)
    if match:
        hours = float(match.group(1).replace(",", "."))
        if hours > 0:
            return hours
    return _WEEK_HOURS


@dataclass
class Step:
    tid: datetime
    kalla: str
    procent: float
    delta: float
    reset: bool
    periodtyp: str | None = None


@dataclass
class Bucket:
    nyckel: str
    etikett: str
    kalla: str
    forbrukning: float
    start_procent: float
    slut_procent: float
    aterstallningar: int
    antal: int
    dagar: int = 0
    fonster_timmar: float = _WEEK_HOURS

    @property
    def tillgangligt(self) -> float:
        """Standard quota in the period, in percentage points."""
        if self.dagar <= 0 or self.fonster_timmar <= 0:
            return 0.0
        return self.dagar * 24.0 * 100.0 / self.fonster_timmar

    @property
    def utnyttjande(self) -> float:
        """Used divided by available, in percent. Not capped at 100%."""
        till = self.tillgangligt
        if till <= 0:
            return 0.0
        return self.forbrukning / till * 100.0

    @property
    def kvot_anvand(self) -> float:
        """Used percentage points as quota units (used / 100)."""
        return self.forbrukning / 100.0


def steps_for(rows: list[Row]) -> list[Step]:
    by_source: dict[str, list[Row]] = {}
    for row in rows:
        if not row.ok or row.procent_anvant is None:
            continue
        by_source.setdefault(row.kalla, []).append(row)
    out: list[Step] = []
    for source, group in by_source.items():
        group.sort(key=lambda item: item.tid)
        prev: float | None = None
        for row in group:
            percent = float(row.procent_anvant)
            if prev is None:
                delta = 0.0
                reset = False
            elif percent < prev - RESET_DROP:
                delta = percent
                reset = True
            else:
                delta = max(0.0, percent - prev)
                reset = False
            out.append(
                Step(
                    tid=row.tid,
                    kalla=source,
                    procent=percent,
                    delta=delta,
                    reset=reset,
                    periodtyp=row.periodtyp,
                )
            )
            prev = percent
    out.sort(key=lambda item: (item.tid, item.kalla))
    return out


def _local(dt: datetime) -> datetime:
    return dt.astimezone()


def buckets(rows: list[Row], kind: str) -> list[Bucket]:
    grouped: dict[tuple[str, str], list[Step]] = {}
    labels: dict[str, str] = {}
    for step in steps_for(rows):
        local = _local(step.tid)
        if kind == "day":
            key = local.strftime("%Y-%m-%d")
            label = local.strftime("%Y-%m-%d")
        elif kind == "week":
            iso = local.isocalendar()
            key = f"{iso.year}-W{iso.week:02d}"
            label = f"{iso.year} week {iso.week}"
        elif kind == "month":
            key = local.strftime("%Y-%m")
            label = local.strftime("%Y-%m")
        else:
            raise ValueError(kind)
        labels[key] = label
        grouped.setdefault((key, step.kalla), []).append(step)

    result: list[Bucket] = []
    for (key, source), group in grouped.items():
        group.sort(key=lambda item: item.tid)
        # One window length per source in the period. The latest reading names it.
        result.append(
            Bucket(
                nyckel=key,
                etikett=labels[key],
                kalla=source,
                forbrukning=sum(item.delta for item in group),
                start_procent=group[0].procent,
                slut_procent=group[-1].procent,
                aterstallningar=sum(1 for item in group if item.reset),
                antal=len(group),
                dagar=len({_local(item.tid).date() for item in group}),
                fonster_timmar=window_hours(group[-1].periodtyp),
            )
        )
    result.sort(key=lambda item: (item.nyckel, item.kalla), reverse=True)
    return result
