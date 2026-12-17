"""Night pause (Exclude night 00–08) for the forecast."""

from __future__ import annotations

import json
import re
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from ai_meter.db import Row
from ai_meter.prognos import (
    aktiva_sekunder,
    femtimmarsprognoser,
    med_nattpaus,
    nattpaus_tillampas,
    prognoser,
)
from ai_meter.report import render

Z = ZoneInfo("Europe/Stockholm")
H = 3600.0
WEEK = "USAGE_PERIOD_TYPE_WEEKLY"


def L(*args: int) -> datetime:
    return datetime(*args, tzinfo=Z)


def kvot(tid: datetime, kalla: str, procent: float, reset: datetime | None, period: str) -> Row:
    return Row(tid, kalla, procent, reset, None, None, period, True, None)


def payload(page: str, element_id: str) -> list[dict]:
    match = re.search(r"<script type='application/json' id='" + element_id + r"'>(.*?)<\/script>", page, re.S)
    return json.loads(match.group(1)) if match else []


class AktivaSekunderTest(unittest.TestCase):
    def test_hela_dygn_tar_bort_atta_timmar_per_dygn(self) -> None:
        self.assertAlmostEqual(aktiva_sekunder(L(2026, 12, 10, 8), L(2026, 12, 11, 8), tz=Z) / H, 16.0)

    def test_bara_natt_ger_noll(self) -> None:
        self.assertEqual(aktiva_sekunder(L(2026, 12, 10, 1), L(2026, 12, 10, 5), tz=Z), 0.0)

    def test_baklanges_ger_noll(self) -> None:
        self.assertEqual(aktiva_sekunder(L(2026, 12, 10, 12), L(2026, 12, 10, 9), tz=Z), 0.0)

    def test_sommartid_och_vintertid(self) -> None:
        # Spring forward 2026-03-29: the week is 167 h and the night loses one hour.
        self.assertAlmostEqual(aktiva_sekunder(L(2026, 3, 25, 8), L(2026, 4, 1, 8), tz=Z) / H, 112.0)
        # Fall back 2026-10-25: the week is 169 h and the night gains one hour.
        self.assertAlmostEqual(aktiva_sekunder(L(2026, 10, 21, 8), L(2026, 10, 28, 8), tz=Z) / H, 112.0)
        self.assertAlmostEqual((L(2026, 4, 1, 8) - L(2026, 3, 25, 8)).total_seconds() / H, 168.0)

    def test_paus_over_midnatt(self) -> None:
        from datetime import time

        # Pause 22–06: from 20:00 to 08:00 next day is 12 h, 8 h of it paused.
        aktiv = aktiva_sekunder(L(2026, 12, 10, 20), L(2026, 12, 11, 8), time(22), time(6), tz=Z)
        self.assertAlmostEqual(aktiv / H, 4.0)

    def test_regeln_for_korta_fonster(self) -> None:
        self.assertFalse(nattpaus_tillampas(timedelta(hours=5)))
        self.assertFalse(nattpaus_tillampas(timedelta(hours=24)))
        self.assertTrue(nattpaus_tillampas(timedelta(days=7)))


class NattpausPrognosTest(unittest.TestCase):
    def test_av_ar_rak_prognos_oforandrad(self) -> None:
        reset = L(2026, 12, 17, 8)
        rows = [kvot(L(2026, 12, 10, 20), "supergrok", 12, reset, WEEK)]
        item = prognoser(rows)[0]
        elapsed = (L(2026, 12, 10, 20) - (reset - timedelta(days=7))).total_seconds()
        self.assertAlmostEqual(item.prognos_procent or 0, 12 * 7 * 24 * H / elapsed)
        page = render(rows, now=L(2026, 12, 10, 20))
        self.assertIn("id='nattpaus'", page)
        self.assertNotIn("<body class", page)

    def test_dag1_kvall_reset_08_ger_lagre_prognos(self) -> None:
        reset = L(2026, 12, 17, 8)
        rows = [kvot(L(2026, 12, 10, 20), "supergrok", 12, reset, WEEK)]
        item = prognoser(rows)[0]
        natt = med_nattpaus(item, tz=Z)
        # 12 h elapsed, all active; the week has 7 * 16 = 112 active hours.
        self.assertAlmostEqual(natt.prognos_procent or 0, 12 * 112 / 12)
        self.assertLess(natt.prognos_procent or 0, item.prognos_procent or 0)
        self.assertAlmostEqual(item.prognos_procent or 0, 168.0)

    def test_efter_hela_dygn_samma_som_rak(self) -> None:
        reset = L(2026, 12, 17, 8)
        rows = [kvot(L(2026, 12, 13, 8), "supergrok", 30, reset, WEEK)]
        item = prognoser(rows)[0]
        natt = med_nattpaus(item, tz=Z)
        self.assertAlmostEqual(item.prognos_procent or 0, 70.0)
        self.assertAlmostEqual(natt.prognos_procent or 0, 70.0)

    def test_reset_22_efter_tva_natter(self) -> None:
        reset = L(2026, 12, 16, 22)
        now = L(2026, 12, 12, 19, 53)
        rows = [kvot(now, "grok-bot", 20, reset, WEEK)]
        item = prognoser(rows)[0]
        natt = med_nattpaus(item, tz=Z)
        start = reset - timedelta(days=7)
        rak = 20 * (reset - start).total_seconds() / (now - start).total_seconds()
        vantat = 20 * aktiva_sekunder(start, reset, tz=Z) / aktiva_sekunder(start, now, tz=Z)
        self.assertAlmostEqual(item.prognos_procent or 0, rak)
        self.assertAlmostEqual(natt.prognos_procent or 0, vantat)
        # Two nights passed early, so active time lags clock time and the forecast is slightly higher.
        self.assertGreater(natt.prognos_procent or 0, item.prognos_procent or 0)

    def test_reset_mitt_i_nattpausen_ingen_krasch(self) -> None:
        reset = L(2026, 12, 17, 3)
        rows = [kvot(L(2026, 12, 10, 5), "supergrok", 4, reset, WEEK)]
        item = prognoser(rows)[0]
        natt = med_nattpaus(item, tz=Z)
        self.assertIsNotNone(item.prognos_procent)
        self.assertIsNone(natt.prognos_procent)
        self.assertFalse(natt.over_taket)
        page = render(rows, now=L(2026, 12, 10, 5))
        self.assertNotIn("nan", page.lower().replace("banana", ""))
        bars = payload(page, "nattpaus-stapel")
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0]["natt"]["text"], "")

    def test_kort_5h_fonster_oforandrat(self) -> None:
        reset = L(2026, 12, 10, 14)
        rows = [kvot(L(2026, 12, 10, 11), "codex:5h", 30, reset, "5h")]
        item = femtimmarsprognoser(rows)[0]
        self.assertIs(med_nattpaus(item, tz=Z), item)
        page = render(rows, now=L(2026, 12, 10, 11))
        self.assertEqual(payload(page, "nattpaus-stapel"), [])

    def test_over_taket_med_nattpaus_hoppar_over_natten(self) -> None:
        reset = L(2026, 12, 17, 8)
        rows = [kvot(L(2026, 12, 11, 8), "supergrok", 60, reset, WEEK)]
        natt = med_nattpaus(prognoser(rows)[0], tz=Z)
        self.assertTrue(natt.over_taket)
        self.assertIsNotNone(natt.nar_taket)
        start = reset - timedelta(days=7)
        # 60% after 16 active hours: 100% after 26.67 active hours, i.e. 8 active hours
        # into day two, which is 16:00 on 2026-12-11.
        aktiv = aktiva_sekunder(start, natt.nar_taket, tz=Z)
        self.assertAlmostEqual(aktiv / H, 100 * 16 / 60, places=4)

    def test_sidan_har_nattvarden_for_stapel_och_veckokort(self) -> None:
        reset = L(2026, 12, 17, 8)
        rows = [kvot(L(2026, 12, 10, 20), "supergrok", 12, reset, WEEK)]
        page = render(rows, now=L(2026, 12, 10, 20))
        bars = payload(page, "nattpaus-stapel")
        self.assertIn(">112.0%</text>", bars[0]["natt"]["text"])
        self.assertIn("168.0%", bars[0]["rak"]["text"])
        weeks = payload(page, "nattpaus-vecka")
        self.assertAlmostEqual(weeks[0]["natt"], 112.0)
        self.assertEqual(page.count("class='natt-ankare'"), 4)

