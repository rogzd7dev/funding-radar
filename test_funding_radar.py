#!/usr/bin/env python3
"""Offline unit tests for funding_radar.py.

All HTTP is replaced by recorded fixture responses; nothing here touches
the network. Run: python3 -m unittest test_funding_radar -v
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import funding_radar as fr

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def load(name):
    with open(os.path.join(FIX, name)) as f:
        return json.load(f)


def fake_post(url, payload):
    assert "hyperliquid" in url
    return 200, load("hl_meta_ctxs.json")


def fake_get(url):
    if "premiumIndex" in url:
        return 200, load("binance_premium.json")
    if "fundingInfo" in url:
        return 200, load("binance_funding_info.json")
    if "exchangeInfo" in url:
        return 200, load("binance_exchange_info.json")
    if "instruments" in url:
        return 200, load("okx_instruments.json")
    if "funding-rate" in url:
        inst = url.split("instId=")[1]
        return 200, load("okx_funding_" + inst + ".json")
    raise AssertionError("unexpected url: " + url)


def boom_get(url):
    raise RuntimeError("boom-network-down")


def boom_post(url, payload):
    raise RuntimeError("boom-network-down")


class TestParsers(unittest.TestCase):
    def test_hyperliquid_parse_and_normalise(self):
        entries, info = fr.fetch_hyperliquid(post_json=fake_post)
        self.assertEqual(info["count"], 3)
        self.assertIsNone(info["error"])
        btc = [e for e in entries if e["symbol"] == "BTC"][0]
        self.assertAlmostEqual(btc["rate"], 0.0000125)
        self.assertEqual(btc["interval_hours"], 1.0)
        self.assertAlmostEqual(btc["rate_8h"], 0.0001)

    def test_binance_parse_filters_and_interval(self):
        entries, info = fr.fetch_binance(get_json=fake_get)
        symbols = sorted(e["symbol"] for e in entries)
        self.assertEqual(symbols, ["BTC", "ETH"])  # dated future and USDC pair excluded
        eth = [e for e in entries if e["symbol"] == "ETH"][0]
        self.assertEqual(eth["interval_hours"], 4.0)
        self.assertAlmostEqual(eth["rate_8h"], -0.0006)

    def test_okx_parse_filters_and_interval(self):
        entries, info = fr.fetch_okx(get_json=fake_get, sleep_s=0)
        symbols = sorted(e["symbol"] for e in entries)
        self.assertEqual(symbols, ["BTC", "ETH"])  # USD swap and suspended excluded
        btc = [e for e in entries if e["symbol"] == "BTC"][0]
        eth = [e for e in entries if e["symbol"] == "ETH"][0]
        self.assertEqual(btc["interval_hours"], 8.0)
        self.assertEqual(eth["interval_hours"], 4.0)
        self.assertAlmostEqual(eth["rate_8h"], -0.0005)
        self.assertEqual(info["skipped"], 0)

    def test_fetch_failure_is_recorded_not_hidden(self):
        entries, info = fr.fetch_binance(get_json=boom_get)
        self.assertEqual(entries, [])
        self.assertIn("boom-network-down", info["error"])
        entries2, info2 = fr.fetch_hyperliquid(post_json=boom_post)
        self.assertEqual(entries2, [])
        self.assertIn("boom-network-down", info2["error"])


class TestRankingsAndReport(unittest.TestCase):
    def setUp(self):
        hl, _ = fr.fetch_hyperliquid(post_json=fake_post)
        bn, _ = fr.fetch_binance(get_json=fake_get)
        okx, _ = fr.fetch_okx(get_json=fake_get, sleep_s=0)
        self.entries = hl + bn + okx
        self.infos = [
            {"exchange": "Hyperliquid", "status": 200, "count": len(hl), "error": None},
            {"exchange": "Binance", "status": 200, "count": len(bn), "error": None},
            {"exchange": "OKX", "status": 200, "count": len(okx), "error": None},
        ]

    def test_cross_exchange_spread(self):
        spreads = fr.cross_exchange_spreads(self.entries)
        btc = [s for s in spreads if s["symbol"] == "BTC"][0]
        self.assertEqual(btc["venues"], 3)
        self.assertAlmostEqual(btc["high_8h"], 0.0001)
        self.assertAlmostEqual(btc["low_8h"], 0.00008)
        self.assertAlmostEqual(btc["spread_8h"], 0.00002)

    def test_report_ordering_and_compliance(self):
        md, html_text, _ = fr.build_reports(
            self.entries, self.infos, datetime(2026, 12, 30, tzinfo=timezone.utc))
        self.assertNotIn(chr(36), md)
        self.assertNotIn(chr(36), html_text)
        self.assertTrue(md.isascii())
        self.assertTrue(html_text.isascii())
        self.assertNotIn("http://", html_text)
        self.assertNotIn("https://", html_text)
        self.assertNotIn("src=", html_text)
        # Highest 8h-equivalent reading in fixtures: DOGE on Hyperliquid (0.0009 hourly)
        pos_section = md.split("## Highest funding rates")[1].split("## Lowest")[0]
        self.assertLess(pos_section.index("DOGE"), pos_section.index("BTC"))
        # Lowest: ETH on Binance at -0.0006 8h-equivalent
        neg_section = md.split("## Lowest funding rates")[1].split("## Largest")[0]
        self.assertLess(neg_section.index("ETH"), neg_section.index("DOGE"))

    def test_annualised_column_is_the_entry_value(self):
        # 0.01% per 8h is 0.01 x 3 x 365 = 10.95% a year
        md, html_text, _ = fr.build_reports(
            [fr.entry("Binance", "AAA", "0.0001", 8)], [], WHEN)
        row = [l for l in md.splitlines() if l.startswith("| 1 | AAA")][0]
        self.assertEqual(row, "| 1 | AAA | Binance | 0.01000 | 8 | 0.01000 | 10.95 |")
        self.assertEqual(html_text.count("<td>10.95</td>"), 2)


WHEN = datetime(2026, 12, 30, tzinfo=timezone.utc)


def replace_get(part, body):
    """fake_get with the response of one endpoint replaced."""
    def get(url):
        if part not in url:
            return fake_get(url)
        if isinstance(body, Exception):
            raise body
        return 200, body
    return get


class TestHostileResponses(unittest.TestCase):
    def test_entry_rejects_unusable_numbers(self):
        for rate, hours in (("nan", 8), ("inf", 8), ("", 8), (None, 8),
                            (0.1, 0), (0.1, -8), (0.1, "nan"), (0.1, "inf")):
            with self.subTest(rate=rate, hours=hours):
                with self.assertRaises((TypeError, ValueError)):
                    fr.entry("X", "AAA", rate, hours)

    def test_binance_never_guesses_when_a_list_is_missing(self):
        for part in ("fundingInfo", "exchangeInfo"):
            for body in (RuntimeError("rate-limited"), {"code": -1003, "msg": "limit"}):
                with self.subTest(part=part, body=body):
                    entries, info = fr.fetch_binance(get_json=replace_get(part, body))
                    self.assertEqual(entries, [])
                    self.assertIsNotNone(info["error"])

    def test_binance_bad_row_is_counted_and_others_kept(self):
        rows = load("binance_premium.json")
        rows[0]["lastFundingRate"] = ""
        entries, info = fr.fetch_binance(get_json=replace_get("premiumIndex", rows))
        self.assertEqual([e["symbol"] for e in entries], ["ETH"])
        self.assertEqual((info["count"], info["skipped"], info["error"]), (1, 1, None))

    def test_binance_contract_not_trading_is_left_out(self):
        listed = load("binance_exchange_info.json")
        listed["symbols"][0]["status"] = "SETTLING"
        entries, info = fr.fetch_binance(get_json=replace_get("exchangeInfo", listed))
        self.assertEqual([e["symbol"] for e in entries], ["ETH"])
        self.assertEqual(info["skipped"], 0)

    def test_hyperliquid_delisted_out_and_bad_row_counted(self):
        data = load("hl_meta_ctxs.json")
        data[0]["universe"][0]["isDelisted"] = True
        data[1][1] = None
        entries, info = fr.fetch_hyperliquid(post_json=lambda u, p: (200, data))
        self.assertEqual([e["symbol"] for e in entries], ["DOGE"])
        self.assertEqual(info["skipped"], 1)

    def test_hyperliquid_misaligned_lists_fail(self):
        data = load("hl_meta_ctxs.json")
        data[1].pop(0)
        entries, info = fr.fetch_hyperliquid(post_json=lambda u, p: (200, data))
        self.assertEqual(entries, [])
        self.assertIn("length", info["error"])

    def test_okx_error_code_is_reported(self):
        body = {"code": "50011", "msg": "Too Many Requests", "data": []}
        entries, info = fr.fetch_okx(get_json=replace_get("instruments", body), sleep_s=0)
        self.assertEqual(entries, [])
        self.assertIn("50011", info["error"])

    def test_okx_unusable_interval_is_skipped_not_assumed(self):
        good = load("okx_funding_BTC-USDT-SWAP.json")
        for change in ({"nextFundingTime": good["data"][0]["fundingTime"]},
                       {"nextFundingTime": ""}):
            body = {"code": "0", "data": [{**good["data"][0], **change}]}
            entries, info = fr.fetch_okx(
                get_json=replace_get("funding-rate?instId=BTC", body), sleep_s=0)
            self.assertEqual([e["symbol"] for e in entries], ["ETH"])
            self.assertEqual(info["skipped"], 1)

    def test_report_survives_any_symbol_and_error_text(self):
        cjk = chr(0x9F99) + chr(0x867E)
        entries = [fr.entry(x, cjk, 0.01, 8) for x in ("Binance", "OKX")]
        infos = [{"exchange": "OKX", "status": None, "count": 0, "skipped": 7,
                  "error": "a|b\n" + chr(36) + " https://example.com <a src=x>"}]
        md, html_text, _ = fr.build_reports(entries, infos, WHEN)
        self.assertEqual(md.count(cjk), 5)
        self.assertEqual(html_text.count(cjk), 5)
        self.assertIn("| OKX | None | 0 | 7 | a\\|b " + chr(36), md)
        self.assertIn("<td>7</td>", html_text)
        self.assertNotIn("<a ", html_text)

    def test_run_writes_utf8_and_exit_code_shows_total_failure(self):
        script = (
            "import sys, runpy, urllib.request\n"
            "def down(*a, **k): raise OSError('offline')\n"
            "urllib.request.urlopen = down\n"
            "sys.argv = ['funding_radar.py', sys.argv[1]]\n"
            "runpy.run_path(%r, run_name='__main__')\n" % fr.__file__)
        with tempfile.TemporaryDirectory() as tmp:
            done = subprocess.run([sys.executable, "-c", script, tmp],
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 1, done.stderr)
            with open(os.path.join(tmp, "funding_radar_report.md"), encoding="utf-8") as f:
                self.assertEqual(f.read().count("offline"), 3)
            one = {"exchange": "Binance", "status": 200, "count": 1,
                   "skipped": 0, "error": None}
            found = [fr.entry("Binance", chr(0x9F99), 0.01, 8)]
            none = ([], {**one, "count": 0})
            with mock.patch.object(fr, "fetch_binance", lambda: (found, one)), \
                    mock.patch.object(fr, "fetch_hyperliquid", lambda: none), \
                    mock.patch.object(fr, "fetch_okx", lambda: none), \
                    mock.patch("locale.getpreferredencoding", lambda *a: "ascii"), \
                    contextlib.redirect_stdout(io.StringIO()):
                fr.run_snapshot(tmp)
            with open(os.path.join(tmp, "funding_radar_report.html"), encoding="utf-8") as f:
                self.assertIn(chr(0x9F99), f.read())


if __name__ == "__main__":
    unittest.main()
