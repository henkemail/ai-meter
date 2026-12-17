"""Builds a standalone HTML file. No external resources and nothing is sent out."""

from __future__ import annotations

import html
import json
import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from ai_meter.aggregate import buckets
from ai_meter.db import Row
from ai_meter.prognos import (
    Prognos,
    femtimmarsprognoser,
    med_nattpaus,
    nattpaus_tillampas,
    prognoser,
    skiljer_sig,
)
from ai_meter.labels import (
    COLORS,
    DARK_COLORS,
    UNKNOWN_DARK,
    UNKNOWN_LIGHT,
    plan_label,
    series_class,
    source_label,
    source_sort_key,
)

WIDTH = 760
HEIGHT = 240
PAD_L = 42
PAD_R = 16
PAD_T = 16
PAD_B = 32

# Both palettes must be readable: body text at least 4.5:1, lines at least 3:1.
LIGHT_THEME = {
    "paper": "#f3efe4",
    "card": "#fbf8f1",
    "ink": "#1c1915",
    "muted": "#5c564c",
    "line": "#e3d9c6",
    "accent": "#0f6e6e",
    "bad": "#9a3412",
    "banner-bg": "#f3e1c4",
    "banner-ink": "#6a3b12",
    "bar-track": "#ebe3d4",
    "chart": "#f7f3ea",
    "grid": "#efe8da",
    "grid-strong": "#e4dccb",
    "ok": "#166534",
    "over": "#b91c1c",
    "tak": "#9a3412",
    "ok-ink": "#14532d",
    "ok-bg": "#dcfce7",
    "over-ink": "#7f1d1d",
    "over-bg": "#fee2e2",
}
DARK_THEME = {
    "paper": "#141210",
    "card": "#221e19",
    "ink": "#f6f1e7",
    "muted": "#d5c9b8",
    "line": "#4a4339",
    "accent": "#6fa8a0",
    "bad": "#fdba74",
    "banner-bg": "#4a3216",
    "banner-ink": "#fff1d6",
    "bar-track": "#3a322a",
    "chart": "#1b1814",
    "grid": "#3c362e",
    "grid-strong": "#564e43",
    "ok": "#8fbf9a",
    "over": "#fca5a5",
    "tak": "#fdba74",
    "ok-ink": "#dcfce7",
    "ok-bg": "#052e16",
    "over-ink": "#fee2e2",
    "over-bg": "#450a0a",
}


# Simple meter: arc, needle, and hub. Its own background so it shows in the bookmark bar.
_FAVICON_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'>"
    "<rect width='16' height='16' rx='3' fill='#115e59'/>"
    "<path d='M3.2 11.2a4.8 4.8 0 0 1 9.6 0' fill='none' stroke='#f7f3ea' "
    "stroke-width='1.8' stroke-linecap='round'/>"
    "<path d='M8 11.2L11.3 6.4' fill='none' stroke='#f6d76b' "
    "stroke-width='1.8' stroke-linecap='round'/>"
    "<circle cx='8' cy='11.2' r='1.3' fill='#f7f3ea'/>"
    "</svg>"
)


def favicon_href() -> str:
    """Data URI with no raw http addresses. # is encoded so a fragment does not eat the icon."""
    return "data:image/svg+xml," + quote(_FAVICON_SVG, safe="")


def _theme_css() -> str:
    def block(theme: dict[str, str]) -> str:
        return "\n".join(f"    --{name}: {value};" for name, value in theme.items())

    return (
        ":root {\n"
        "    color-scheme: light dark;\n"
        f"{block(LIGHT_THEME)}\n"
        "  }\n"
        "  @media (prefers-color-scheme: dark) {\n"
        "    :root {\n"
        f"{block(DARK_THEME)}\n"
        "    }\n"
        "  }"
    )


def _series_css() -> str:
    def rules(colors: dict[str, str], unknown: str) -> str:
        lines = []
        items = [(series_class(source), color) for source, color in colors.items()]
        items.append(("s-unknown", unknown))
        for slug, color in items:
            lines.append(
                f"  .{slug} {{ stroke: {color}; }} "
                f".{slug}.dot {{ fill: {color}; stroke: none; }} "
                f".swatch.{slug} {{ background: {color}; }}"
            )
        return "\n".join(lines)

    return (
        f"{rules(COLORS, UNKNOWN_LIGHT)}\n"
        "  @media (prefers-color-scheme: dark) {\n"
        f"{rules(DARK_COLORS, UNKNOWN_DARK)}\n"
        "  }"
    )


def _esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.1f}%"


def _fmt_kvot(value: float) -> str:
    return f"{value:.2f}"


def format_alder(seconds: float) -> str:
    if seconds < 60:
        return "0 min"
    mins, _ = divmod(int(seconds), 60)
    hours, mins = divmod(mins, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days} d {hours} h"
    if hours:
        return f"{hours} h {mins} min"
    return f"{mins} min"


def alder_sekunder(tid: datetime, now: datetime) -> float:
    return (_aware(now) - _aware(tid)).total_seconds()


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _fmt_reset(seconds: int | None) -> str:
    if seconds is None:
        return "—"
    if seconds <= 0:
        return "now"
    mins, _ = divmod(int(seconds), 60)
    hours, mins = divmod(mins, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days} d {hours} h"
    if hours:
        return f"{hours} h {mins} min"
    return f"{mins} min"


def format_tid_kvar(sekunder: float | None) -> str:
    """Short time left until reset: '1d 4h', '5h 20m', or '38m'.

    At least one day is shown as days and hours, otherwise hours and minutes,
    otherwise minutes. Missing, zero, or already past time becomes '–'.
    """
    if sekunder is None or sekunder <= 0:
        return "–"
    minuter = int(sekunder // 60)
    if minuter < 60:
        return f"{minuter}m"
    timmar, minuter = divmod(minuter, 60)
    if timmar < 24:
        return f"{timmar}h {minuter}m"
    dygn, timmar = divmod(timmar, 24)
    return f"{dygn}d {timmar}h"


def _local(dt: datetime) -> datetime:
    return _aware(dt).astimezone()


def _sekunder_kvar(row: Row, now: datetime) -> int | None:
    if row.aterstallning_tid is None:
        return row.sekunder_till_aterstallning
    return int((_aware(row.aterstallning_tid) - _aware(now)).total_seconds())


CODEX_NOT = (
    "Codex CLI only, may underestimate: the figure updates only when Codex CLI runs, "
    "so Hermes use of the same ChatGPT quota in between is not shown."
)
EXPIRED_NOTE = "No measurement in the current window"


def _utgangen(row: Row, now: datetime) -> bool:
    """True when the quota window has reset after the measurement. The figure no longer applies."""
    kvar = _sekunder_kvar(row, now)
    if row.aterstallning_tid is None and row.sekunder_till_aterstallning is not None:
        kvar = int(
            (_aware(row.tid) + timedelta(seconds=int(row.sekunder_till_aterstallning)) - _aware(now)).total_seconds()
        )
    return kvar is not None and kvar <= 0


def _ar_okand(row: Row, now: datetime) -> bool:
    """Could not be read, or the window has reset after the measurement."""
    if not row.ok or row.procent_anvant is None:
        return True
    return _utgangen(row, now)


def _ar_ny_kvot(row: Row, now: datetime) -> bool:
    """A valid measurement shown as 0.0%, for example right after a reset."""
    if _ar_okand(row, now):
        return False
    return _fmt_pct(float(row.procent_anvant)) == "0.0%"


def _tillfalligt_fel(row: Row) -> bool:
    """The measurement could not be read. Distinct from an expired window, which has a figure."""
    return not row.ok or row.procent_anvant is None


def _senaste_bra_i_fonster(rows: list[Row], kalla: str, now: datetime) -> Row | None:
    """Latest successful measurement for the source whose quota window still applies."""
    best: Row | None = None
    for row in rows:
        if row.kalla != kalla or _tillfalligt_fel(row) or _utgangen(row, now):
            continue
        if best is None or _aware(row.tid) >= _aware(best.tid):
            best = row
    return best


def _rena_aldre_delposter(latest: dict[str, Row]) -> dict[str, Row]:
    """Drop SuperGrok line items that were missing from the latest response."""
    total = latest.get("supergrok")
    if total is None:
        return latest
    out = dict(latest)
    for source in [key for key in latest if key.startswith("supergrok:")]:
        if _aware(latest[source].tid) < _aware(total.tid):
            del out[source]
    return out


def _senaste_rad_per_kalla(rows: list[Row], *, bara_ok: bool) -> dict[str, Row]:
    latest: dict[str, Row] = {}
    for row in rows:
        if bara_ok and _tillfalligt_fel(row):
            continue
        prev = latest.get(row.kalla)
        if prev is None or _aware(row.tid) >= _aware(prev.tid):
            latest[row.kalla] = row
    return latest


def _senaste_per_kalla(rows: list[Row], *, bara_ok: bool) -> dict[str, Row]:
    """Latest row per source. Line items missing from the latest SuperGrok response are dropped.

    A line item measured at 0% that is in the latest response is kept.
    """
    return _rena_aldre_delposter(_senaste_rad_per_kalla(rows, bara_ok=bara_ok))


def _visa_per_kalla(rows: list[Row], now: datetime) -> tuple[dict[str, Row], dict[str, Row]]:
    """Latest row per source, where a temporary failure falls back to the last valid figure.

    An expired window is not replaced. The second dict maps a source to the error row that was skipped.
    """
    rak = _senaste_rad_per_kalla(rows, bara_ok=False)
    latest: dict[str, Row] = {}
    hoppade: dict[str, Row] = {}
    for kalla, row in rak.items():
        if _tillfalligt_fel(row):
            bra = _senaste_bra_i_fonster(rows, kalla, now)
            if bra is not None:
                latest[kalla] = bra
                hoppade[kalla] = row
                continue
        latest[kalla] = row
    return _rena_aldre_delposter(latest), hoppade


def _delar_text(latest: dict[str, Row]) -> str:
    """Every SuperGrok line item from the API, and their sum."""
    parts = [
        latest[source]
        for source in sorted(latest, key=source_sort_key)
        if source.startswith("supergrok:") and latest[source].ok and latest[source].procent_anvant is not None
    ]
    if not parts:
        return ""
    terms = " + ".join(f"{source_label(row.kalla)} {_fmt_pct(row.procent_anvant)}" for row in parts)
    summa = sum(float(row.procent_anvant or 0) for row in parts)
    return f"Parts: {terms} = {_fmt_pct(summa)}"


def _har_codex(rows: list[Row]) -> bool:
    return any(row.kalla.startswith("codex:") and row.ok and row.procent_anvant is not None for row in rows)


_CODEX_TOM = (
    "<article class='meter'>"
    "<header><h3>Codex</h3></header>"
    "<p class='big'>No data yet</p>"
    "<p class='meta'>Codex: no data yet</p>"
    "</article>"
)


def _chart(rows: list[Row], *, mode: str, now: datetime) -> str:
    if mode == "timme":
        start = now - timedelta(hours=48)
        chosen = [row for row in rows if row.ok and row.procent_anvant is not None and row.tid >= start]
        title = "Last 48 hours"
        tick_hours = 6
    else:
        start = now - timedelta(days=62)
        chosen = [row for row in rows if row.ok and row.procent_anvant is not None and row.tid >= start]
        collapsed: dict[tuple[str, str], Row] = {}
        for row in chosen:
            key = (_local(row.tid).strftime("%Y-%m-%d"), row.kalla)
            collapsed[key] = row
        chosen = list(collapsed.values())
        title = "Last two months, last measurement each day"
        tick_hours = 24 * 7

    if len(chosen) < 1:
        return (
            f"<section class='card'><h2>{_esc(title)}</h2>"
            "<p class='empty'>No measurements in this window yet.</p></section>"
        )

    sources = []
    for row in chosen:
        if row.kalla not in sources:
            sources.append(row.kalla)
    t0 = min(row.tid for row in chosen)
    t1 = max(row.tid for row in chosen)
    if t1 <= t0:
        t1 = t0 + timedelta(minutes=15)
    span = (t1 - t0).total_seconds() or 1
    y_max = max(100.0, max(float(row.procent_anvant or 0) for row in chosen))

    def x_of(dt: datetime) -> float:
        return PAD_L + (WIDTH - PAD_L - PAD_R) * ((dt - t0).total_seconds() / span)

    def y_of(pct: float) -> float:
        inner = HEIGHT - PAD_T - PAD_B
        return PAD_T + inner * (1 - pct / y_max)

    parts = [
        f"<section class='card'><h2>{_esc(title)}</h2>",
        f"<svg viewBox='0 0 {WIDTH} {HEIGHT}' role='img' aria-label='{_esc(title)}'>",
        f"<rect class='chart-bg' x='0' y='0' width='{WIDTH}' height='{HEIGHT}'/>",
    ]
    for tick in (0, 25, 50, 75, 100):
        if tick > y_max:
            continue
        y = y_of(tick)
        parts.append(
            f"<line class='grid-strong' x1='{PAD_L}' y1='{y:.1f}' x2='{WIDTH - PAD_R}' y2='{y:.1f}'/>"
        )
        parts.append(
            f"<text x='{PAD_L - 6}' y='{y + 4:.1f}' text-anchor='end' class='axis'>{tick}</text>"
        )

    cursor = t0
    while cursor <= t1:
        x = x_of(cursor)
        parts.append(
            f"<line class='grid' x1='{x:.1f}' y1='{PAD_T}' x2='{x:.1f}' y2='{HEIGHT - PAD_B}'/>"
        )
        label = _local(cursor).strftime("%d/%m %H") if mode == "timme" else _local(cursor).strftime("%d/%m")
        parts.append(
            f"<text x='{x:.1f}' y='{HEIGHT - 10}' text-anchor='middle' class='axis'>{_esc(label)}</text>"
        )
        cursor += timedelta(hours=tick_hours)

    for source in sources:
        pts = [(x_of(row.tid), y_of(float(row.procent_anvant or 0)), row) for row in chosen if row.kalla == source]
        pts.sort(key=lambda item: item[0])
        slug = series_class(source)
        poly = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in pts)
        parts.append(f"<polyline class='{slug}' fill='none' stroke-width='2.2' points='{poly}'/>")
        for x, y, row in pts:
            tip = (
                f"{source_label(source)} {_local(row.tid).strftime('%Y-%m-%d %H:%M')} "
                f"{_fmt_pct(row.procent_anvant)} used"
            )
            parts.append(
                f"<circle class='{slug} dot' cx='{x:.1f}' cy='{y:.1f}' r='3.2'><title>{_esc(tip)}</title></circle>"
            )

    parts.append("</svg><ul class='legend'>")
    for source in sources:
        parts.append(
            f"<li><i class='swatch {series_class(source)}'></i>{_esc(source_label(source))}</li>"
        )
    parts.append("</ul></section>")
    return "".join(parts)


def _table(rows: list[Row], kind: str, heading: str) -> str:
    found = buckets(rows, kind)
    body = []
    if not found:
        body.append("<tr><td colspan='7' class='empty'>No measurements yet.</td></tr>")
    for bucket in found:
        body.append(
            "<tr>"
            f"<td>{_esc(bucket.etikett)}</td>"
            f"<td>{_esc(source_label(bucket.kalla))}</td>"
            f"<td class='num'>{_fmt_pct(bucket.utnyttjande)}</td>"
            f"<td class='num'>{_fmt_kvot(bucket.kvot_anvand)}</td>"
            f"<td class='num'>{_fmt_pct(bucket.start_procent)}</td>"
            f"<td class='num'>{_fmt_pct(bucket.slut_procent)}</td>"
            f"<td class='num'>{bucket.aterstallningar}</td>"
            "</tr>"
        )
    return (
        f"<section class='card'><h2>{_esc(heading)}</h2>"
        "<table><thead><tr>"
        "<th>Period</th><th>Source</th><th>Utilization</th><th>Quota used</th>"
        "<th>First %</th><th>Last %</th><th>Resets</th>"
        "</tr></thead><tbody>"
        + "".join(body)
        + "</tbody></table>"
        "<p class='note'>Utilization is used percentage points divided by the standard "
        "quota available over the measured days, in percent. "
        "Available is measured days × (24 / window hours) × 100: "
        "a weekly window is 168 hours, so (measured days / 7) × 100, "
        "and a 5-hour window is measured days × (24 / 5) × 100. "
        "Measured days are the distinct local dates with a successful reading. "
        "The figure is not capped at 100%; an extra reset or purchased quota can go higher. "
        "Quota used is that usage in quota units (used / 100). "
        "Different sources are different pools and should not be added together. "
        "Grok Bot is shown as a total, because the usage report is not split per bot.</p>"
        "</section>"
    )


def _latest(rows: list[Row], now: datetime) -> str:
    latest, hoppade = _visa_per_kalla(rows, now)
    if not latest:
        return (
            "<section class='card'><h2>Right now</h2>"
            "<p class='empty'>No measurements yet.</p>"
            "<p class='meta'>Codex: no data yet</p></section>"
        )
    cards = []
    for source in sorted(latest, key=source_sort_key):
        row = latest[source]
        codex_not = f"<p class='meta'>{_esc(CODEX_NOT)}</p>" if source.startswith("codex:") else ""
        if _ar_okand(row, now):
            cards.append(_okant_kort(source, row, codex_not))
            continue
        left = max(0.0, 100.0 - float(row.procent_anvant))
        width = max(0.0, min(100.0, left))
        plan = plan_label(row.plan) or row.plan or ""
        age = ""
        mattad = ""
        delar = ""
        if source == "supergrok":
            text = _delar_text(latest)
            if text:
                delar = f"<p class='meta delar'>{_esc(text)}</p>"
        if source.startswith("codex:"):
            age = f"<p class='meta'>Data age {_esc(format_alder(alder_sekunder(row.tid, now)))}</p>"
            mattad = f" last measured at {_local(row.tid).strftime('%H:%M')}"
        elif source in hoppade:
            age = f"<p class='meta'>Data age {_esc(format_alder(alder_sekunder(row.tid, now)))}</p>"
        fel_html = ""
        if source in hoppade:
            fel = hoppade[source].fel or "the latest measurement failed"
            fel_html = (
                f"<p class='meta'>The latest attempt failed ({_esc(fel)}). "
                "Showing the last valid figure.</p>"
            )
        ny = _ar_ny_kvot(row, now)
        ny_html = "<p class='new-quota'>new quota</p>" if ny else ""
        cards.append(
            "<article class='meter'>"
            f"<header><h3>{_esc(source_label(source))}</h3>"
            f"<span>{_esc(plan)}</span></header>"
            f"<p class='big'>{_fmt_pct(left)} left</p>"
            f"{ny_html}"
            f"<div class='bar' aria-hidden='true'><span style='width:{width:.1f}%'></span></div>"
            f"<p class='meta'>Used {_fmt_pct(row.procent_anvant)}{mattad} · resets in {_fmt_reset(_sekunder_kvar(row, now))}</p>"
            f"<p class='meta'>Last reading {_esc(_local(row.tid).strftime('%Y-%m-%d %H:%M'))}</p>"
            f"{delar}"
            f"{age}"
            f"{fel_html}"
            f"{codex_not}"
            "</article>"
        )
    if not _har_codex(rows):
        cards.append(_CODEX_TOM)
    return "<section class='now'>" + "".join(cards) + "</section>"


def _okant_kort(source: str, row: Row, codex_not: str) -> str:
    """Unknown state, with no bar. Covers both an unreadable figure and an expired window."""
    if row.ok and row.procent_anvant is not None:
        meta = (
            f"{_esc(EXPIRED_NOTE)}. Last reading {_fmt_pct(row.procent_anvant)} used "
            f"on {_esc(_local(row.tid).strftime('%Y-%m-%d'))} at {_esc(_local(row.tid).strftime('%H:%M'))}; "
            "the window has reset since then."
        )
    else:
        meta = _esc(row.fel or "the latest measurement failed")
    return (
        "<article class='meter meter-unknown'>"
        f"<header><h3>{_esc(source_label(source))}</h3></header>"
        "<p class='big'>unknown</p>"
        f"<p class='meta'>{meta}</p>"
        f"{codex_not}"
        "</article>"
    )


def _prognos_avsnitt(rows: list[Row], now: datetime) -> str:
    found = prognoser(rows, now)
    if not found:
        return ""
    return (
        "<section class='card'><h2>Weekly forecast</h2>"
        "<p class='note'>Average rate from 0% at the start of the period, seven days before reset, "
        "drawn out to the reset date. If the rate over the last 48 hours differs by more than 20% "
        "that figure is mentioned too. A solid line is measured, a dashed line is the forecast, "
        "and the horizontal line is the 100% cap. With Exclude night (00–08) on, the average rate "
        "counts only the hours outside 00–08 local time, both since the start of the period and in "
        "the whole period.</p>"
        "<div class='forecasts'>"
        + "".join(
            _prognos_kort(item, f" data-kalla='{_esc(item.kalla)}'" if _har_natt(item) else "")
            for item in found
        )
        + "</div></section>"
        + _json_script(
            "nattpaus-vecka",
            [_vecka_natt_post(item) for item in found if _har_natt(item)],
        )
    )


def _ms(dt: datetime | None) -> int | None:
    return None if dt is None else int(round(_aware(dt).timestamp() * 1000))


def _vecka_natt_post(item: Prognos) -> dict[str, object]:
    """Numbers the page needs to redraw one weekly forecast card with the night pause."""
    natt = med_nattpaus(item)
    origin = item.period_start or item.punkter[0][0]
    t0 = min(origin, item.punkter[0][0])
    t1 = max(item.reset_tid, item.punkter[-1][0])
    mattad = ""
    if item.kalla.startswith("codex:") and item.punkter:
        mattad = f" last measured at {_local(item.punkter[-1][0]).strftime('%H:%M')}"
    return {
        "kalla": item.kalla,
        "namn": source_label(item.kalla),
        "serie": series_class(item.kalla),
        "punkter": [[_ms(t), pct] for t, pct in item.punkter],
        "origin": _ms(origin),
        "start": _ms(item.period_start),
        "reset": _ms(item.reset_tid),
        "ankare": _ms(item.ankare),
        "senaste": item.punkter[-1][1],
        "t0": _ms(t0),
        "t1": _ms(t1),
        "p48": item.prognos_48h,
        "mattad": mattad,
        "codex": item.kalla.startswith("codex:"),
        "natt": None if natt.prognos_procent is None else round(natt.prognos_procent, 6),
        "nar": _ms(natt.nar_taket),
    }


def _har_natt(item: Prognos) -> bool:
    """True when the night pause applies to this forecast and a plain forecast exists."""
    return (
        item.prognos_procent is not None
        and item.period is not None
        and nattpaus_tillampas(item.period)
    )


def _prognos_kort(item: Prognos, mark: str = "") -> str:
    namn = _esc(source_label(item.kalla))
    codex_not = f"<p class='meta'>{_esc(CODEX_NOT)}</p>" if item.kalla.startswith("codex:") else ""
    if item.utgangen:
        return (
            f"<article class='forecast'{mark}>"
            f"<header><h3>{namn}</h3></header>"
            f"<p class='meta'>{_esc(EXPIRED_NOTE)}, no forecast.</p>"
            f"{codex_not}"
            "</article>"
        )
    if item.prognos_procent is None or item.reset_tid is None or item.linje_vid_start is None:
        saknas = "no active hours yet" if mark and item.reset_tid is not None else "not enough data"
        return (
            f"<article class='forecast'{mark}>"
            f"<header><h3>{namn}</h3></header>"
            f"<p class='meta'>{saknas}</p>"
            "</article>"
        )
    if item.over_taket:
        klass, markering = "over", "over the cap"
    elif item.prognos_procent < 100 - 1e-4:
        klass, markering = "ok", "under the cap"
    else:
        klass, markering = "ok", "at the cap"
    reset_text = _local(item.reset_tid).strftime("%Y-%m-%d %H:%M")
    mattad = ""
    if item.kalla.startswith("codex:") and item.punkter:
        mattad = f" last measured at {_local(item.punkter[-1][0]).strftime('%H:%M')}"
    text = f"Forecast {_fmt_pct(item.prognos_procent)}{mattad} at reset {reset_text}."
    if item.prognos_48h is not None and skiljer_sig(item.prognos_procent, item.prognos_48h):
        text += f" The last 48 hours project {_fmt_pct(item.prognos_48h)}."
    if item.over_taket and item.nar_taket is not None:
        text += f" The cap is reached {_local(item.nar_taket).strftime('%Y-%m-%d %H:%M')}."
    elif item.over_taket:
        text += " The cap is already reached."
    return (
        f"<article class='forecast {klass}'{mark}>"
        f"<header><h3>{namn}</h3><span class='pill'>{markering}</span></header>"
        f"<p class='meta'>{_esc(text)}</p>"
        f"{codex_not}"
        f"{_prognos_svg(item)}"
        "</article>"
    )


def _prognos_svg(item: Prognos) -> str:
    assert item.reset_tid is not None
    assert item.prognos_procent is not None
    assert item.linje_vid_start is not None
    pts = item.punkter
    origin = item.period_start or pts[0][0]
    t0 = min(origin, pts[0][0])
    t1 = max(item.reset_tid, pts[-1][0])
    span = (t1 - t0).total_seconds() or 1.0
    values = [pct for _, pct in pts]
    values.extend([item.prognos_procent, 0.0, 100.0])
    y_min = min(0.0, min(values))
    y_max = max(100.0, max(values))
    pad = (y_max - y_min) * 0.08 or 1.0
    if y_min < 0:
        y_min -= pad
    y_max += pad
    height = 168

    def x_of(dt: datetime) -> float:
        return PAD_L + (WIDTH - PAD_L - PAD_R) * ((dt - t0).total_seconds() / span)

    def y_of(pct: float) -> float:
        inner = height - PAD_T - PAD_B
        clamped = min(max(pct, y_min), y_max)
        return PAD_T + inner * (1 - (clamped - y_min) / (y_max - y_min))

    slug = series_class(item.kalla)
    farg = "over" if item.over_taket else "ok"
    actual = " ".join(f"{x_of(tid):.1f},{y_of(pct):.1f}" for tid, pct in pts)
    forecast = (
        f"{x_of(origin):.1f},{y_of(0.0):.1f} "
        f"{x_of(item.reset_tid):.1f},{y_of(item.prognos_procent):.1f}"
    )
    y100 = y_of(100.0)
    label = f"{source_label(item.kalla)}, forecast {_fmt_pct(item.prognos_procent)}"
    parts = [
        f"<svg viewBox='0 0 {WIDTH} {height}' role='img' aria-label='{_esc(label)}'>",
        f"<rect class='chart-bg' x='0' y='0' width='{WIDTH}' height='{height}'/>",
        f"<line class='cap-line' x1='{PAD_L}' y1='{y100:.1f}' x2='{WIDTH - PAD_R}' y2='{y100:.1f}'/>",
        f"<text class='axis' x='{WIDTH - PAD_R}' y='{max(PAD_T + 11, y100 - 4):.1f}' text-anchor='end'>100 %</text>",
        f"<polyline class='{slug}' fill='none' stroke-width='2.2' points='{actual}'/>",
        f"<polyline class='forecast-line linje-{farg}' points='{forecast}'/>",
    ]
    for tid, pct in pts:
        parts.append(f"<circle class='{slug} dot' cx='{x_of(tid):.1f}' cy='{y_of(pct):.1f}' r='2.6'/>")
    parts.append(
        f"<circle class='dot-{farg}' cx='{x_of(item.reset_tid):.1f}' cy='{y_of(item.prognos_procent):.1f}' r='3.4'/>"
    )
    if item.nar_taket is not None and t0 <= _aware_utc(item.nar_taket) <= t1:
        parts.append(
            f"<circle class='dot-{farg}' cx='{x_of(item.nar_taket):.1f}' cy='{y100:.1f}' r='3.2'/>"
        )
    parts.append(f"<text class='axis' x='{PAD_L}' y='{height - 8}'>{_esc(_local(t0).strftime('%d/%m %H'))}</text>")
    parts.append(
        f"<text class='axis' x='{WIDTH - PAD_R}' y='{height - 8}' text-anchor='end'>"
        f"{_esc(_local(t1).strftime('%d/%m %H'))}</text>"
    )
    parts.append("</svg>")
    return "".join(parts)


def _aware_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


_STAPEL_MAX = 130.0
_STAPEL_FONT = 11.0
_STAPEL_FONT_MIN = 8.0
# Fraction of the font size. Generous so neighboring labels do not meet.
_STAPEL_TECKEN = 0.62


def _reset_tid_rad(row: Row) -> datetime | None:
    if row.aterstallning_tid is not None:
        return _aware(row.aterstallning_tid)
    if row.sekunder_till_aterstallning is None:
        return None
    return _aware(row.tid) + timedelta(seconds=int(row.sekunder_till_aterstallning))


def _stapel_reset(row: Row, latest: dict[str, Row]) -> datetime | None:
    """Own reset time. A sub-quota with no resets_at inherits SuperGrok's."""
    if row.aterstallning_tid is not None:
        return _aware(row.aterstallning_tid)
    if row.kalla.startswith("supergrok:"):
        parent = latest.get("supergrok")
        if parent is not None:
            inherited = _reset_tid_rad(parent)
            if inherited is not None:
                return inherited
    return _reset_tid_rad(row)


def _stapel_kvar(row: Row, latest: dict[str, Row], now: datetime, utgangen: bool) -> str:
    """Time left from when the report is generated. An expired window or a missing time becomes a dash."""
    if utgangen:
        return format_tid_kvar(None)
    reset = _stapel_reset(row, latest)
    if reset is None:
        return format_tid_kvar(None)
    sekunder = (_aware(reset) - _aware(now)).total_seconds()
    return format_tid_kvar(sekunder)


def _css_px(value: float) -> str:
    text = f"{value:.1f}"
    return text[:-2] if text.endswith(".0") else text


def _stapel_px(text: str, font: float) -> float:
    return len(text) * font * _STAPEL_TECKEN


def _stapel_yta(namn: list[str]) -> tuple[float, float]:
    """SVG width and font size so the labels under the bars do not collide.

    The text shrinks first, down to 8 px. If that is not enough the chart widens and
    the card scrolls sideways, so the letters are not scaled into mush.
    """
    pad_l, pad_r = 46.0, 12.0
    glapp = 6.0
    count = max(len(namn), 1)
    prover = list(namn) + ["new quota", "100.0%", "↑ 999.9%", "unknown"]
    font = _STAPEL_FONT
    bredd = float(WIDTH)

    def ryms(font_px: float, svg_bredd: float) -> bool:
        slot = (svg_bredd - pad_l - pad_r) / count
        for text in prover:
            storlek = min(9.0, font_px) if text == "new quota" else font_px
            if _stapel_px(text, storlek) + glapp > slot:
                return False
        return True

    while font > _STAPEL_FONT_MIN + 1e-9 and not ryms(font, bredd):
        font = round(font - 0.5, 1)
    if not ryms(font, bredd):
        behov = max(
            _stapel_px(text, min(9.0, font) if text == "new quota" else font) + glapp for text in prover
        )
        bredd = pad_l + pad_r + behov * count
    return bredd, font


def _stapel_ordning(source: str) -> tuple[int, str]:
    """SuperGrok, every line item (including new ones), Grok Bot, Codex week, Codex 5 h."""
    if source == "supergrok":
        return (0, "")
    if source.startswith("supergrok:"):
        return (1, source_label(source).lower())
    fast = {"grok-bot": 2, "codex:vecka": 3, "codex:5h": 4}
    return (fast.get(source, 5), source)



def _med_kanda_delkvoter(rows: list[Row], latest: dict[str, Row]) -> dict[str, Row]:
    """Show previously known SuperGrok sub-quotas as a measured 0% when the response has no line items.

    After a reset the API often sends no line items at all. The chart should still
    show every quota, so a known sub-quota that is missing counts as 0% with the total's time
    and reset. This applies only when the total is a valid measurement.
    """
    total = latest.get("supergrok")
    if total is None or not total.ok or total.procent_anvant is None:
        return latest
    if any(kalla.startswith("supergrok:") for kalla in latest):
        # The response has its own line items; a missing one was removed or renamed.
        return latest
    kanda = {row.kalla for row in rows if row.kalla.startswith("supergrok:")}
    out = dict(latest)
    for kalla in kanda:
        if kalla not in out:
            out[kalla] = replace(total, kalla=kalla, procent_anvant=0.0)
    return out


def _stapel(rows: list[Row], now: datetime) -> str:
    """One bar per quota. The filled part is the level now, the dashed part is the forecast at reset.

    A measured 0% gets the figure and the label new quota, but no bar.
    Unknown is not drawn either. A temporary failure draws the last valid figure
    in the window, with its age. Each sub-quota in the latest response has its own column.
    """
    latest, hoppade = _visa_per_kalla(rows, now)
    if not latest:
        return ""
    tillagda = set(_med_kanda_delkvoter(rows, latest)) - set(latest)
    latest = _med_kanda_delkvoter(rows, latest)
    forecast = {item.kalla: item for item in prognoser(rows, now)}
    forecast.update({item.kalla: item for item in femtimmarsprognoser(rows, now)})
    for kalla in tillagda:
        forecast.pop(kalla, None)
    visa_natt = any(_har_natt(item) for item in forecast.values())
    stapel_natt: list[dict[str, object]] = []
    sources = sorted(latest, key=_stapel_ordning)
    count = len(sources)
    # Same drawing area as before (208 px). Extra bottom room fits the new quota label.
    height = 372
    pad_l, pad_r, pad_t, pad_b = 46.0, 12.0, 20.0, 144.0
    bredd, font = _stapel_yta([source_label(source) for source in sources])
    bredd_hel = WIDTH if bredd <= WIDTH + 0.1 else int(bredd + 0.999)
    inner_w = bredd_hel - pad_l - pad_r
    inner_h = height - pad_t - pad_b
    slot = inner_w / count
    bar_w = min(40.0, slot * 0.46)
    svg_style = f" style='width:{bredd_hel}px;max-width:none'" if bredd_hel > WIDTH else ""
    y_namn = height - 120
    y_varde = height - 102
    y_ny = height - 86
    y_prognos = height - 68
    y_tid = height - 46
    y_alder = height - 28

    def y_of(pct: float) -> float:
        clamped = min(max(pct, 0.0), _STAPEL_MAX)
        return pad_t + inner_h * (1 - clamped / _STAPEL_MAX)

    y_base = y_of(0.0)
    y100 = y_of(100.0)
    parts = [
        "<section class='card stapeldiagram'>",
        "<div class='stapel-huvud'><h2>Usage</h2>"
        "<details class='info'><summary title='Explanation' aria-label='Explanation'>i</summary>"
        "<p class='note'>A filled bar is the level now. A measured 0% is shown as 0.0% with the label "
        "new quota and no bar, so a fresh quota does not look like usage. If a "
        "measurement fails, the last valid figure in the same window is shown, with its age under the time "
        "left. If there is no such figure, or the window has reset, the label is unknown in grey and "
        "there is no bar. Each SuperGrok sub-quota has its "
        "own bar, including at 0%. If the API sends no line items after a reset, "
        "previously known sub-quotas are shown as new quota. The dashed part is the forecast at reset, green "
        "at or under 100% and red above. The line is 100%. Above 130% the bar is clipped and gets an arrow. "
        "Under the figures is the time left until reset, grey, and red if the forecast is over "
        "100%. Exclude night (00–08) leaves out the hours 00–08 local time when the forecast is "
        "worked out, so the forecast follows the waking hours. It applies to periods longer than "
        "a day; shorter windows such as Codex 5 h keep the plain forecast.</p></details></div>",
        "<div class='stapel-legend'><span><i class='lg-nu'></i>Used</span>"
        "<span><i class='lg-prognos'></i>Forecast at reset</span>"
        + (
            "<label class='nattpaus-val'><input type='checkbox' id='nattpaus'> "
            "Exclude night (00–08)</label>"
            if visa_natt
            else ""
        )
        + "</div>",
        f"<svg class='stapel'{svg_style} viewBox='0 0 {bredd_hel} {height}' role='img' "
        "aria-label='Quota and forecast at reset'>",
        f"<rect class='chart-bg' x='0' y='0' width='{bredd_hel}' height='{height}'/>",
    ]
    for index, source in enumerate(sources):
        row = latest[source]
        okand = _ar_okand(row, now)
        ny = _ar_ny_kvot(row, now)
        current = 0.0 if okand else float(row.procent_anvant or 0)
        item = forecast.get(source)
        prognos = None if okand or item is None else item.prognos_procent
        cx = pad_l + slot * (index + 0.5)
        x = cx - bar_w / 2
        kolumn_start = len(parts)
        if prognos is not None and item is not None and _har_natt(item):
            delar_kalla = _esc(source)
            parts.append(f"<g class='natt-ankare' data-for='{delar_kalla}' data-del='ghost'></g>")
        if prognos is not None and prognos > min(current, _STAPEL_MAX) + 0.05:
            y_top = y_of(prognos)
            y_from = y_of(min(current, _STAPEL_MAX))
            ghost_h = y_from - y_top
            if ghost_h > 0.4:
                farg = "ok" if prognos <= 100 + 1e-4 else "over"
                parts.append(
                    f"<rect class='bar-forecast {farg}' x='{x:.1f}' y='{y_top:.1f}' "
                    f"width='{bar_w:.1f}' height='{ghost_h:.1f}'/>"
                )
        if not okand and not ny:
            y_cur = y_of(current)
            solid_h = y_base - y_cur
            if solid_h > 0.4:
                parts.append(
                    f"<rect class='bar-nu' x='{x:.1f}' y='{y_cur:.1f}' width='{bar_w:.1f}' height='{solid_h:.1f}'/>"
                )
        if prognos is not None and item is not None and _har_natt(item):
            parts.append(f"<g class='natt-ankare' data-for='{_esc(source)}' data-del='pil'></g>")
        if prognos is not None and prognos > _STAPEL_MAX + 1e-4:
            tip = y_of(_STAPEL_MAX)
            parts.append(
                f"<polygon class='bar-pil' points='{cx:.1f},{tip - 9:.1f} "
                f"{cx - 4.5:.1f},{tip - 1:.1f} {cx + 4.5:.1f},{tip - 1:.1f}'/>"
            )
        if prognos is not None and prognos > _STAPEL_MAX + 1e-4:
            prognos_text = f"↑ {_fmt_pct(prognos)}"
        else:
            prognos_text = None if prognos is None else _fmt_pct(prognos)
        kvar_text = _stapel_kvar(row, latest, now, okand)
        kvar_klass = "bar-kvar over" if prognos is not None and prognos > 100 + 1e-4 else "bar-kvar"
        varde_klass = "bar-unknown" if okand else "bar-varde"
        varde_text = "unknown" if okand else _fmt_pct(current)
        stil = f" style='font-size:{_css_px(font)}px'"
        ny_stil = f" style='font-size:{_css_px(min(9.0, font))}px'"
        parts.append(
            f"<text class='axis' x='{cx:.1f}' y='{y_namn:.1f}' text-anchor='middle'{stil}>"
            f"{_esc(source_label(source))}</text>"
        )
        parts.append(
            f"<text class='{varde_klass}' x='{cx:.1f}' y='{y_varde:.1f}' text-anchor='middle'{stil}>"
            f"{_esc(varde_text)}</text>"
        )
        if ny:
            parts.append(
                f"<text class='bar-ny' x='{cx:.1f}' y='{y_ny:.1f}' text-anchor='middle'{ny_stil}>"
                "new quota</text>"
            )
        if prognos is not None and item is not None and _har_natt(item):
            parts.append(f"<g class='natt-ankare' data-for='{_esc(source)}' data-del='text'></g>")
        if prognos_text is not None:
            parts.append(
                f"<text class='bar-varde' x='{cx:.1f}' y='{y_prognos:.1f}' text-anchor='middle'{stil}>"
                f"{_esc(prognos_text)}</text>"
            )
        if prognos is not None and item is not None and _har_natt(item):
            parts.append(f"<g class='natt-ankare' data-for='{_esc(source)}' data-del='kvar'></g>")
        parts.append(
            f"<text class='{kvar_klass}' x='{cx:.1f}' y='{y_tid:.1f}' text-anchor='middle'{stil}>"
            f"{_esc(kvar_text)}</text>"
        )
        if prognos is not None and item is not None and _har_natt(item):
            delar = parts[kolumn_start:]
            stapel_natt.append(
                _stapel_natt_post(
                    source, delar, med_nattpaus(item).prognos_procent, current, x, bar_w, cx, y_of, stil,
                    y_prognos, y_tid,
                )
            )
        if source in hoppade:
            alder_stil = f" style='font-size:{_css_px(min(9.0, font))}px'"
            alder_text = f"{format_alder(alder_sekunder(row.tid, now))} ago"
            parts.append(
                f"<text class='bar-alder' x='{cx:.1f}' y='{y_alder:.1f}' text-anchor='middle'{alder_stil}>"
                f"{_esc(alder_text)}</text>"
            )
    parts.append(
        f"<line class='cap-line' x1='{pad_l}' y1='{y100:.1f}' x2='{bredd_hel - pad_r}' y2='{y100:.1f}'/>"
    )
    parts.append(
        f"<text class='axis' x='{pad_l - 6}' y='{y100 + 4:.1f}' text-anchor='end'>100 %</text>"
    )
    parts.append("</svg></section>")
    if stapel_natt:
        parts.append(_json_script("nattpaus-stapel", stapel_natt))
    return "".join(parts)


def _json_script(element_id: str, data: object) -> str:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    for ch in "<>&":
        text = text.replace(ch, "\\u%04x" % ord(ch))
    return f"<script type='application/json' id='{element_id}'>{text}</script>"


def _stapel_natt_post(
    source, delar, prognos, current, x, bar_w, cx, y_of, stil, y_prognos, y_tid
) -> dict[str, object]:
    """Night-pause markup for one column: forecast bar, arrow, forecast figure and time colour.

    The page keeps the plain markup and puts it back when the toggle is off.
    """
    ghost = pil = ""
    if prognos is not None and prognos > min(current, _STAPEL_MAX) + 0.05:
        y_top = y_of(prognos)
        y_from = y_of(min(current, _STAPEL_MAX))
        ghost_h = y_from - y_top
        if ghost_h > 0.4:
            farg = "ok" if prognos <= 100 + 1e-4 else "over"
            ghost = (
                f"<rect class='bar-forecast {farg}' x='{x:.1f}' y='{y_top:.1f}' "
                f"width='{bar_w:.1f}' height='{ghost_h:.1f}'/>"
            )
    if prognos is not None and prognos > _STAPEL_MAX + 1e-4:
        tip = y_of(_STAPEL_MAX)
        pil = (
            f"<polygon class='bar-pil' points='{cx:.1f},{tip - 9:.1f} "
            f"{cx - 4.5:.1f},{tip - 1:.1f} {cx + 4.5:.1f},{tip - 1:.1f}'/>"
        )
    if prognos is None:
        text = ""
    else:
        if prognos > _STAPEL_MAX + 1e-4:
            prognos_text = f"↑ {_fmt_pct(prognos)}"
        else:
            prognos_text = _fmt_pct(prognos)
        text = (
            f"<text class='bar-varde' x='{cx:.1f}' y='{y_prognos:.1f}' text-anchor='middle'{stil}>"
            f"{_esc(prognos_text)}</text>"
        )
    kvar_text = ""
    rak_kvar = next((d for d in delar if d.startswith("<text class='bar-kvar")), "")
    if rak_kvar:
        inne = rak_kvar[rak_kvar.index(">") + 1 : rak_kvar.rindex("</text>")]
        kvar_klass = "bar-kvar over" if prognos is not None and prognos > 100 + 1e-4 else "bar-kvar"
        kvar_text = (
            f"<text class='{kvar_klass}' x='{cx:.1f}' y='{y_tid:.1f}' text-anchor='middle'{stil}>"
            f"{inne}</text>"
        )
    rak_ghost = next((d for d in delar if "class='bar-forecast " in d), "")
    rak_pil = next((d for d in delar if "class='bar-pil'" in d), "")
    y_p = f"y='{y_prognos:.1f}'"
    rak_text = next((d for d in delar if d.startswith("<text class='bar-varde'") and y_p in d), "")
    return {
        "kalla": source,
        "rak": {"ghost": rak_ghost, "pil": rak_pil, "text": rak_text, "kvar": rak_kvar},
        "natt": {"ghost": ghost, "pil": pil, "text": text, "kvar": kvar_text},
    }


def render(rows: list[Row], *, demo: bool = False, now: datetime | None = None) -> str:
    clock = now or datetime.now(timezone.utc)
    banner = ""
    if demo:
        banner = "<p class='banner'>Sample data, not your real quotas.</p>"
    generated = _local(clock).strftime("%Y-%m-%d %H:%M")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<link rel="icon" type="image/svg+xml" href="{favicon_href()}">
<title>AI quota meter</title>
<style>
  {_theme_css()}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    background: var(--paper);
    color: var(--ink);
    font-family: "Avenir Next", "Segoe UI", "Helvetica Neue", sans-serif;
    line-height: 1.45;
  }}
  main {{ max-width: 980px; margin: 0 auto; padding: 28px 18px 64px; }}
  h1 {{ font-family: Palatino, "Palatino Linotype", Georgia, serif; font-weight: 600; font-size: 2rem; margin: 0 0 4px; letter-spacing: -0.02em; }}
  h2 {{ font-size: 1.05rem; margin: 0 0 12px; }}
  h3 {{ margin: 0; font-size: 0.95rem; }}
  .lede {{ color: var(--muted); margin: 0 0 18px; }}
  .banner {{ background: var(--banner-bg); color: var(--banner-ink); padding: 10px 12px; border-radius: 10px; }}
  .now {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; margin: 16px 0; }}
  .meter, .card {{ background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 14px 14px 12px; }}
  .meter header {{ display: flex; justify-content: space-between; gap: 8px; color: var(--muted); }}
  .big {{ font-family: Palatino, Georgia, serif; font-size: 1.7rem; margin: 8px 0; }}
  .meta, .note, .empty {{ color: var(--muted); font-size: 0.86rem; }}
  .bar {{ height: 8px; background: var(--bar-track); border-radius: 99px; overflow: hidden; }}
  .bar span {{ display: block; height: 100%; background: var(--accent); }}
  .new-quota {{ margin: -4px 0 8px; font-size: 0.75rem; color: var(--ink); }}
  .meter-unknown .big {{ color: var(--muted); }}
  .forecasts {{ display: grid; gap: 12px; }}
  .forecast {{ border: 1px solid var(--line); border-radius: 12px; padding: 10px 12px 8px; }}
  .forecast.ok {{ box-shadow: inset 4px 0 0 var(--ok); }}
  .forecast.over {{ box-shadow: inset 4px 0 0 var(--over); }}
  .forecast header {{ display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }}
  .pill {{ font-size: 0.78rem; font-weight: 650; border-radius: 99px; padding: 2px 8px; }}
  .forecast.ok .pill {{ color: var(--ok-ink); background: var(--ok-bg); }}
  .forecast.over .pill {{ color: var(--over-ink); background: var(--over-bg); }}
  .forecast-line {{ fill: none; stroke-width: 2; stroke-dasharray: 6 4; }}
  .linje-ok {{ stroke: var(--ok); }}
  .linje-over {{ stroke: var(--over); }}
  .dot-ok {{ fill: var(--ok); stroke: none; }}
  .dot-over {{ fill: var(--over); stroke: none; }}
  .cap-line {{ stroke: var(--tak); stroke-dasharray: 4 3; }}
  .stapel-huvud {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
  .stapel-huvud h2 {{ margin: 0; }}
  details.info {{ display: inline-block; }}
  details.info > summary {{ list-style: none; cursor: pointer; width: 18px; height: 18px; line-height: 18px; text-align: center; border-radius: 50%; border: 1px solid var(--muted); color: var(--muted); font-size: 12px; font-style: italic; font-family: Georgia, serif; user-select: none; }}
  details.info > summary::-webkit-details-marker {{ display: none; }}
  details.info[open] {{ display: block; flex-basis: 100%; }}
  details.info[open] > summary {{ display: inline-block; }}
  .stapel-legend {{ display: flex; gap: 18px; margin: 10px 0 8px; font-size: 12px; color: var(--muted); }}
  .stapel-legend span {{ display: inline-flex; align-items: center; gap: 6px; }}
  .stapel-legend i {{ display: inline-block; width: 18px; height: 10px; border-radius: 2px; }}
  .stapel-legend .lg-nu {{ background: var(--accent); }}
  .stapel-legend .lg-prognos {{ border: 1.5px dashed var(--ok); background: color-mix(in srgb, var(--ok) 16%, transparent); box-sizing: border-box; }}
  .bar-nu {{ fill: var(--accent); }}
  .bar-forecast {{ fill-opacity: 0.16; stroke-width: 1.5; stroke-dasharray: 4 3; }}
  .bar-forecast.ok {{ fill: var(--ok); stroke: var(--ok); }}
  .bar-forecast.over {{ fill: var(--over); stroke: var(--over); }}
  .nattpaus-val {{ display: inline-flex; align-items: center; gap: 5px; margin-left: auto; cursor: pointer; user-select: none; }}
  .nattpaus-val input {{ margin: 0; accent-color: var(--ink); }}
  .bar-pil {{ fill: var(--over); }}
  .bar-varde {{ fill: var(--ink); font-size: 11px; font-family: "Avenir Next", "Segoe UI", sans-serif; }}
  .bar-ny {{ fill: var(--ink); font-size: 9px; font-family: "Avenir Next", "Segoe UI", sans-serif; }}
  .bar-unknown {{ fill: var(--muted); font-size: 11px; font-family: "Avenir Next", "Segoe UI", sans-serif; }}
  .bar-kvar {{ fill: var(--muted); font-size: 11px; font-family: "Avenir Next", "Segoe UI", sans-serif; }}
  .bar-kvar.over {{ fill: var(--over); }}
  .bar-alder {{ fill: var(--muted); font-size: 9px; font-family: "Avenir Next", "Segoe UI", sans-serif; }}
  .card {{ margin-top: 14px; overflow-x: auto; }}
  svg {{ width: 100%; height: auto; display: block; }}
  .chart-bg {{ fill: var(--chart); }}
  .grid {{ stroke: var(--grid); }}
  .grid-strong {{ stroke: var(--grid-strong); }}
  .axis {{ fill: var(--muted); font-size: 11px; font-family: "Avenir Next", "Segoe UI", sans-serif; }}
  .legend {{ display: flex; flex-wrap: wrap; gap: 10px 16px; list-style: none; padding: 8px 0 0; margin: 0; }}
  .legend i {{ display: inline-block; width: 10px; height: 10px; border-radius: 99px; margin-right: 6px; }}
  {_series_css()}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.92rem; }}
  th, td {{ text-align: left; padding: 8px 8px; border-bottom: 1px solid var(--line); vertical-align: top; }}
  th {{ color: var(--muted); font-weight: 600; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  @media (max-width: 640px) {{
    h1 {{ font-size: 1.6rem; }}
    .big {{ font-size: 1.4rem; }}
  }}
</style>
</head>
<body>
<main>
  <h1>AI quota meter</h1>
  <p class="lede">Local log. The page opens as a file and does not talk to any server. Updated { _esc(generated) }.</p>
  {banner}
  {_stapel(rows, clock)}
  {_latest(rows, clock)}
  {_prognos_avsnitt(rows, clock)}
  {_chart(rows, mode="timme", now=clock)}
  {_chart(rows, mode="day", now=clock)}
  {_table(rows, "day", "Utilization per day")}
  {_table(rows, "week", "Utilization per week")}
  {_table(rows, "month", "Utilization per month")}
</main>
{_nattpaus_script()}
</body>
</html>
"""


def write_html(path, rows: list[Row], *, demo: bool = False, now: datetime | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(render(rows, demo=demo, now=now), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _nattpaus_script() -> str:
    return '<script>\n(function () {\n  var box = document.getElementById("nattpaus");\n  if (!box) return;\n  var key = "ai-meter-exclude-night";\n  var CODEX_NOTE = "Codex CLI only, may underestimate: the figure updates only when Codex CLI runs, so Hermes use of the same ChatGPT quota in between is not shown.";\n  function readData(id) {\n    var el = document.getElementById(id);\n    if (!el) return [];\n    try { return JSON.parse(el.textContent || "[]"); } catch (e) { return []; }\n  }\n  function svgNode(html) {\n    if (!html) return null;\n    var doc = new DOMParser().parseFromString("<body><svg>" + html + "</svg></body>", "text/html");\n    var first = doc.body.firstElementChild.firstElementChild;\n    return first ? document.importNode(first, true) : null;\n  }\n  function htmlNode(html) {\n    var t = document.createElement("template");\n    t.innerHTML = html;\n    return t.content.firstElementChild;\n  }\n  function esc(s) {\n    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/\'/g, "&#x27;").replace(/"/g, "&quot;");\n  }\n  function pct(v) { return v.toFixed(1) + "%"; }\n  function pad(n) { return (n < 10 ? "0" : "") + n; }\n  function localText(ms) {\n    var d = new Date(ms);\n    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " + pad(d.getHours()) + ":" + pad(d.getMinutes());\n  }\n  function differs(a, b) {\n    var base = Math.max(Math.abs(a), Math.abs(b));\n    return base > 1e-9 && Math.abs(a - b) / base > 0.2;\n  }\n\n  // Usage chart: each column with a night-pause variant has empty anchor groups\n  // right before its forecast bar, arrow, forecast figure and time left.\n  var bars = readData("nattpaus-stapel");\n  function anchor(kalla, del) {\n    var all = document.querySelectorAll("g.natt-ankare");\n    for (var i = 0; i < all.length; i++) {\n      if (all[i].getAttribute("data-for") === kalla && all[i].getAttribute("data-del") === del) return all[i];\n    }\n    return null;\n  }\n  function setNext(kalla, del, html) {\n    var a = anchor(kalla, del);\n    if (!a) return;\n    var next = a.nextElementSibling;\n    var owns = {ghost: "bar-forecast", pil: "bar-pil", text: "bar-varde", kvar: "bar-kvar"}[del];\n    if (next && next.classList.contains(owns)) {\n      next.remove();\n    }\n    var node = svgNode(html);\n    if (node) a.parentNode.insertBefore(node, a.nextSibling);\n  }\n  function applyBars(night) {\n    bars.forEach(function (b) {\n      var v = night ? b.natt : b.rak;\n      setNext(b.kalla, "ghost", v.ghost);\n      setNext(b.kalla, "pil", v.pil);\n      setNext(b.kalla, "text", v.text);\n      setNext(b.kalla, "kvar", v.kvar);\n    });\n  }\n\n  // Weekly cards.\n  var weeks = readData("nattpaus-vecka");\n  var saved = {};\n  var W = 760, PL = 42, PR = 16, PT = 16, PB = 32, H = 168;\n  function findCard(kalla) {\n    var all = document.querySelectorAll("article.forecast[data-kalla]");\n    for (var i = 0; i < all.length; i++) if (all[i].getAttribute("data-kalla") === kalla) return all[i];\n    return null;\n  }\n  function axisLabels(article) {\n    var out = "";\n    var labels = article.querySelectorAll("svg text.axis");\n    for (var i = 0; i < labels.length; i++) {\n      if (labels[i].textContent !== "100 %") out += labels[i].outerHTML;\n    }\n    return out;\n  }\n  function weekSvg(c, f, nar) {\n    var span = (c.t1 - c.t0) || 1;\n    var vals = c.punkter.map(function (p) { return p[1]; }).concat([f, 0, 100]);\n    var yMin = Math.min.apply(null, vals), yMax = Math.max.apply(null, vals);\n    var padv = (yMax - yMin) * 0.08 || 1;\n    if (yMin < 0) yMin -= padv;\n    yMax += padv;\n    function xOf(t) { return PL + (W - PL - PR) * ((t - c.t0) / span); }\n    function yOf(v) {\n      var inner = H - PT - PB;\n      var cl = Math.min(Math.max(v, yMin), yMax);\n      return PT + inner * (1 - (cl - yMin) / (yMax - yMin));\n    }\n    var col = f > 100 + 1e-4 ? "over" : "ok";\n    var actual = c.punkter.map(function (p) { return xOf(p[0]).toFixed(1) + "," + yOf(p[1]).toFixed(1); }).join(" ");\n    var y100 = yOf(100);\n    var out = "<svg viewBox=\'0 0 " + W + " " + H + "\' role=\'img\' aria-label=\'" + esc(c.namn + ", forecast " + pct(f)) + "\'>";\n    out += "<rect class=\'chart-bg\' x=\'0\' y=\'0\' width=\'" + W + "\' height=\'" + H + "\'></rect>";\n    out += "<line class=\'cap-line\' x1=\'" + PL + "\' y1=\'" + y100.toFixed(1) + "\' x2=\'" + (W - PR) + "\' y2=\'" + y100.toFixed(1) + "\'></line>";\n    out += "<text class=\'axis\' x=\'" + (W - PR) + "\' y=\'" + Math.max(PT + 11, y100 - 4).toFixed(1) + "\' text-anchor=\'end\'>100 %</text>";\n    out += "<polyline class=\'" + c.serie + "\' fill=\'none\' stroke-width=\'2.2\' points=\'" + actual + "\'></polyline>";\n    out += "<polyline class=\'forecast-" + "line linje-" + col + "\' points=\'" + xOf(c.origin).toFixed(1) + "," + yOf(0).toFixed(1) + " " + xOf(c.reset).toFixed(1) + "," + yOf(f).toFixed(1) + "\'></polyline>";\n    c.punkter.forEach(function (p) {\n      out += "<circle class=\'" + c.serie + " dot\' cx=\'" + xOf(p[0]).toFixed(1) + "\' cy=\'" + yOf(p[1]).toFixed(1) + "\' r=\'2.6\'></circle>";\n    });\n    out += "<circle class=\'dot-" + col + "\' cx=\'" + xOf(c.reset).toFixed(1) + "\' cy=\'" + yOf(f).toFixed(1) + "\' r=\'3.4\'></circle>";\n    if (nar !== null && nar !== undefined && c.t0 <= nar && nar <= c.t1) {\n      out += "<circle class=\'dot-" + col + "\' cx=\'" + xOf(nar).toFixed(1) + "\' cy=\'" + y100.toFixed(1) + "\' r=\'3.2\'></circle>";\n    }\n    return out + "</svg>";\n  }\n  function applyWeeks(night) {\n    weeks.forEach(function (c) {\n      var article = findCard(c.kalla);\n      if (!article) return;\n      if (!(c.kalla in saved)) saved[c.kalla] = article.outerHTML;\n      if (!night) {\n        article.parentNode.replaceChild(htmlNode(saved[c.kalla]), article);\n        return;\n      }\n      var codex = c.codex ? "<p class=\'meta\'>" + esc(CODEX_NOTE) + "</p>" : "";\n      var html;\n      var head = "<article class=\'forecast";\n      if (c.natt === null || c.natt === undefined) {\n        html = head + "\' data-kalla=\'" + esc(c.kalla) + "\'><header><h3>" + esc(c.namn) + "</h3></header><p class=\'meta\'>no active hours yet</p>" + codex + "</article>";\n      } else {\n        var f = c.natt, over = f > 100 + 1e-4;\n        var mark = over ? "over " + "the cap" : (f < 100 - 1e-4 ? "under " + "the cap" : "at " + "the cap");\n        var text = "Forecast " + pct(f) + c.mattad + " at reset " + localText(c.reset) + ".";\n        if (c.p48 !== null && c.p48 !== undefined && differs(f, c.p48)) text += " The last " + "48 hours project " + pct(c.p48) + ".";\n        if (over && c.nar !== null && c.nar !== undefined) text += " The cap is reached " + localText(c.nar) + ".";\n        else if (over) text += " The cap is already reached.";\n        var labels = axisLabels(article);\n        if (!labels && saved[c.kalla]) labels = axisLabels(htmlNode(saved[c.kalla]));\n        var svg = weekSvg(c, f, over ? c.nar : null).replace("</svg>", labels + "</svg>");\n        html = head + (over ? " over" : " ok") + "\' data-kalla=\'" + esc(c.kalla) + "\'><header><h3>" + esc(c.namn) + "</h3><span class=\'pill\'>" + mark + "</span></header><p class=\'meta\'>" + esc(text) + "</p>" + codex + svg + "</article>";\n      }\n      article.parentNode.replaceChild(htmlNode(html), article);\n    });\n  }\n\n  function apply() {\n    applyBars(box.checked);\n    applyWeeks(box.checked);\n    try { localStorage.setItem(key, box.checked ? "1" : "0"); } catch (e) {}\n  }\n  try { box.checked = localStorage.getItem(key) === "1"; } catch (e) {}\n  box.addEventListener("change", apply);\n  if (box.checked) apply();\n})();\n</script>'
