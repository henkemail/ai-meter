"""Weekly forecast. No network.

The period starts at reset_tid minus seven days, with 0% used. The main forecast
is the average rate: the latest percent divided by the time since the period start,
drawn out to the reset date.

Codex comes only from session logs. If there is no newer Codex measurement, usage
is assumed unchanged, and elapsed time runs from the period start until now.
The same rule applies to Codex 5 h, using that window's length.

If the window has already reset since the latest measurement, there is no measurement
in the current window. No forecast is made (utgangen=True) instead of extending old figures.

Least squares across the whole window is not the main forecast. Dense measurements
on a plateau would outweigh the usage and the slope would be too flat. That fit is
done only on the last 48 hours and is mentioned when it differs by more than 20%
from the main forecast.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from ai_meter.aggregate import RESET_DROP
from ai_meter.db import Row
from ai_meter.labels import source_sort_key

VECKA = timedelta(days=7)
FEM_TIMMAR = timedelta(hours=5)
TIMMAR_48 = timedelta(hours=48)
MIN_PUNKTER = 2
_TAK = 100.0
_SKILJER = 0.20


@dataclass(frozen=True)
class Prognos:
    kalla: str
    punkter: tuple[tuple[datetime, float], ...]
    reset_tid: datetime | None
    takt_per_timme: float | None
    prognos_procent: float | None
    linje_vid_start: float | None
    nar_taket: datetime | None
    over_taket: bool
    prognos_48h: float | None = None
    period_start: datetime | None = None
    utgangen: bool = False
    # Time the average rate is measured up to (latest sample, or now for Codex).
    ankare: datetime | None = None
    period: timedelta | None = None


# Night pause for the forecast. Local clock time; a pause may cross midnight.
NATT_START = time(0, 0)
NATT_SLUT = time(8, 0)
ETT_DYGN = timedelta(hours=24)


def lokal_tidszon():
    """The local zone with daylight saving rules (ZoneInfo), not a fixed offset."""
    namn = os.environ.get("TZ", "").strip().lstrip(":")
    if not namn:
        try:
            mal = os.path.realpath("/etc/localtime")
            if "zoneinfo/" in mal:
                namn = mal.split("zoneinfo/", 1)[1]
        except OSError:
            namn = ""
    if namn:
        try:
            return ZoneInfo(namn)
        except Exception:  # noqa: BLE001 - unknown zone name, fall back
            pass
    return datetime.now().astimezone().tzinfo


def _paus_per_dygn(paus_start: time, paus_slut: time) -> float:
    a = paus_start.hour * 3600 + paus_start.minute * 60 + paus_start.second
    b = paus_slut.hour * 3600 + paus_slut.minute * 60 + paus_slut.second
    if a == b:
        return 0.0
    return float(b - a) if b > a else float(86400 - a + b)


def nattpaus_tillampas(period: timedelta, paus_start: time = NATT_START, paus_slut: time = NATT_SLUT) -> bool:
    """Night pause only for periods longer than one day that contain both pause and active time.

    A short window (for example Codex 5 h) keeps the plain clock-time forecast: inside
    a window shorter than a day the pause would cover the whole window or shift the
    rate depending only on the time of day.
    """
    paus = _paus_per_dygn(paus_start, paus_slut)
    return period > ETT_DYGN and 0 < paus < 86400


def aktiva_sekunder(
    start: datetime,
    slut: datetime,
    paus_start: time = NATT_START,
    paus_slut: time = NATT_SLUT,
    tz=None,
) -> float:
    """Seconds between start and slut that do not fall inside the daily pause (local time).

    The pause is [paus_start, paus_slut) on the local clock, crossing midnight when
    paus_slut <= paus_start. Real elapsed seconds are used, so a daylight saving
    change shortens or lengthens the night as the clock does.
    """
    start = _aware(start)
    slut = _aware(slut)
    if slut <= start:
        return 0.0
    total = (slut - start).total_seconds()
    if _paus_per_dygn(paus_start, paus_slut) <= 0:
        return total
    zon = tz or lokal_tidszon()
    forsta = start.astimezone(zon).date() - timedelta(days=1)
    sista = slut.astimezone(zon).date() + timedelta(days=1)
    paus = 0.0
    dag = forsta
    while dag <= sista:
        a = datetime.combine(dag, paus_start, tzinfo=zon)
        slutdag = dag if paus_slut > paus_start else dag + timedelta(days=1)
        b = datetime.combine(slutdag, paus_slut, tzinfo=zon)
        lo = max(a.timestamp(), start.timestamp())
        hi = min(b.timestamp(), slut.timestamp())
        if hi > lo:
            paus += hi - lo
        dag += timedelta(days=1)
    return max(0.0, total - paus)


def _nar_aktiva_sekunder(start: datetime, behov: float, paus_start: time, paus_slut: time, tz) -> datetime:
    """Earliest time t >= start where aktiva_sekunder(start, t) == behov."""
    lo = _aware(start).timestamp()
    hi = lo + max(behov, 1.0)
    while aktiva_sekunder(start, datetime.fromtimestamp(hi, timezone.utc), paus_start, paus_slut, tz) < behov:
        hi = lo + (hi - lo) * 2
    for _ in range(60):
        mitt = (lo + hi) / 2
        if aktiva_sekunder(start, datetime.fromtimestamp(mitt, timezone.utc), paus_start, paus_slut, tz) >= behov:
            hi = mitt
        else:
            lo = mitt
    return datetime.fromtimestamp(hi, timezone.utc)


def med_nattpaus(
    item: Prognos,
    paus_start: time = NATT_START,
    paus_slut: time = NATT_SLUT,
    tz=None,
) -> Prognos:
    """The same forecast with the daily night pause excluded from elapsed and total time.

    forecast = latest percent * active seconds in the period / active seconds elapsed.
    Returns the item unchanged when the pause does not apply or there is no forecast.
    Returns a copy without a forecast when no active time has elapsed yet.
    """
    if (
        item.prognos_procent is None
        or item.period_start is None
        or item.reset_tid is None
        or item.ankare is None
        or item.period is None
        or not item.punkter
        or not nattpaus_tillampas(item.period, paus_start, paus_slut)
    ):
        return item
    start = item.period_start
    aktiv_total = aktiva_sekunder(start, item.reset_tid, paus_start, paus_slut, tz)
    aktiv_gattu = aktiva_sekunder(start, min(item.ankare, item.reset_tid), paus_start, paus_slut, tz)
    if aktiv_total <= 0 or aktiv_gattu <= 0:
        return replace(item, takt_per_timme=None, prognos_procent=None, nar_taket=None, over_taket=False)
    senaste = item.punkter[-1][1]
    prognos = senaste * aktiv_total / aktiv_gattu
    over = prognos > _TAK + 1e-4
    nar = None
    if over and senaste > 1e-12:
        nar = _nar_aktiva_sekunder(start, _TAK * aktiv_gattu / senaste, paus_start, paus_slut, tz)
    return replace(
        item,
        takt_per_timme=senaste / aktiv_gattu * 3600.0,
        prognos_procent=prognos,
        nar_taket=nar,
        over_taket=over,
    )


def skiljer_sig(a: float, b: float) -> bool:
    """True when two forecasts differ by more than 20% of the larger one."""
    bas = max(abs(a), abs(b))
    if bas <= 1e-9:
        return False
    return abs(a - b) / bas > _SKILJER


def prognoser(rows: list[Row], now: datetime | None = None) -> list[Prognos]:
    """One forecast per quota that has a week window. Other sources are skipped."""
    return _samla(rows, now, kind="vecka")


def femtimmarsprognoser(rows: list[Row], now: datetime | None = None) -> list[Prognos]:
    """Codex 5 h with the same average rate. Empty list if the window is missing."""
    return _samla(rows, now, kind="5h")


def _samla(rows: list[Row], now: datetime | None, *, kind: str) -> list[Prognos]:
    grouped: dict[str, list[Row]] = {}
    latest: dict[str, Row] = {}
    for row in rows:
        if not row.ok or row.procent_anvant is None:
            continue
        grouped.setdefault(row.kalla, []).append(row)
        latest[row.kalla] = row

    found: list[Prognos] = []
    for source in sorted(latest, key=source_sort_key):
        current = latest[source]
        if kind == "vecka":
            if not _ar_vecka(current):
                continue
            period = VECKA
        elif current.kalla != "codex:5h":
            continue
        else:
            period = FEM_TIMMAR
        points = [row for row in grouped[source] if row.periodtyp == current.periodtyp]
        points.sort(key=lambda item: (_aware(item.tid), item.procent_anvant or 0))
        found.append(_en_prognos(source, points, now=now, period=period))
    return found


def _en_prognos(
    source: str,
    points: list[Row],
    *,
    now: datetime | None = None,
    period: timedelta = VECKA,
) -> Prognos:
    if not points:
        return _tom(source, (), None)
    current = points[_index_efter_droppe(points) :]
    reset = _senaste_reset(current)
    if reset is None:
        samples = tuple((_aware(row.tid), float(row.procent_anvant or 0)) for row in current)
        return _tom(source, samples, None)
    if now is not None and _aware(now) >= reset:
        samples = tuple((_aware(row.tid), float(row.procent_anvant or 0)) for row in current)
        return Prognos(source, samples, reset, None, None, None, None, False, utgangen=True)
    period_start = reset - period
    current = [row for row in current if period_start <= _aware(row.tid) <= reset]
    samples = tuple((_aware(row.tid), float(row.procent_anvant or 0)) for row in current)
    if not samples:
        return _tom(source, samples, reset)
    latest_t, latest_p = samples[-1]
    anchor = _ankare(source, latest_t, now)
    elapsed = (anchor - period_start).total_seconds()
    if elapsed <= 0:
        return _tom(source, samples, reset)
    rate = latest_p / elapsed
    prognos = rate * period.total_seconds()
    over = prognos > _TAK + 1e-4
    nar = period_start + timedelta(seconds=_TAK / rate) if over and rate > 1e-12 else None
    return Prognos(
        kalla=source,
        punkter=samples,
        reset_tid=reset,
        takt_per_timme=rate * 3600.0,
        prognos_procent=prognos,
        linje_vid_start=0.0,
        nar_taket=nar,
        over_taket=over,
        prognos_48h=_prognos_48h(samples, reset),
        period_start=period_start,
        ankare=anchor,
        period=period,
    )


def _ankare(source: str, latest_t: datetime, now: datetime | None) -> datetime:
    """Codex with no newer measurement stays put. Time still moves forward to now."""
    if now is None or not source.startswith("codex:"):
        return latest_t
    clock = _aware(now)
    if clock > latest_t:
        return clock
    return latest_t


def _tom(source: str, samples: tuple[tuple[datetime, float], ...], reset: datetime | None) -> Prognos:
    return Prognos(source, samples, reset, None, None, None, None, False)


def _ar_vecka(row: Row) -> bool:
    if row.kalla == "codex:5h":
        return False
    period = (row.periodtyp or "").lower()
    if "week" in period or "vecka" in period:
        return True
    return row.kalla == "codex:vecka"


def _index_efter_droppe(points: list[Row]) -> int:
    start = 0
    prev: float | None = None
    for index, row in enumerate(points):
        percent = float(row.procent_anvant or 0)
        if prev is not None and percent < prev - RESET_DROP:
            start = index
        prev = percent
    return start


def _senaste_reset(points: list[Row]) -> datetime | None:
    found: datetime | None = None
    for row in points:
        tid = _reset_tid(row)
        if tid is not None:
            found = tid
    return found


def _reset_tid(row: Row) -> datetime | None:
    if row.aterstallning_tid is not None:
        return _aware(row.aterstallning_tid)
    if row.sekunder_till_aterstallning is None:
        return None
    return _aware(row.tid) + timedelta(seconds=int(row.sekunder_till_aterstallning))


def _prognos_48h(
    samples: tuple[tuple[datetime, float], ...],
    reset: datetime,
) -> float | None:
    latest_t = samples[-1][0]
    grans = latest_t - TIMMAR_48
    recent = tuple(sample for sample in samples if sample[0] >= grans)
    if len(recent) < MIN_PUNKTER:
        return None
    fit = _minsta_kvadrat(recent)
    if fit is None:
        return None
    slope, intercept = fit
    return slope * reset.timestamp() + intercept


def _minsta_kvadrat(samples: tuple[tuple[datetime, float], ...]) -> tuple[float, float] | None:
    xs = [tid.timestamp() for tid, _ in samples]
    ys = [percent for _, percent in samples]
    count = float(len(xs))
    mean_x = sum(xs) / count
    mean_y = sum(ys) / count
    var = sum((item - mean_x) ** 2 for item in xs)
    if var <= 0:
        return None
    cov = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    slope = cov / var
    return slope, mean_y - slope * mean_x


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)
