#!/usr/bin/env python3
"""Offline unit tests for funding_radar.py.

All HTTP is replaced by recorded fixture responses; nothing here touches
the network. Run: python3 -m unittest test_funding_radar -v
"""
import json
import os
import unittest
from datetime import datetime, timezone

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
        self.assertEqual(info["instrument_errors"], 0)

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
        self.assertFalse(fr.has_cjk(md))
        self.assertFalse(fr.has_cjk(html_text))
        self.assertNotIn("http://", html_text)
        self.assertNotIn("https://", html_text)
        self.assertNotIn("src=", html_text)
        # Highest 8h-equivalent reading in fixtures: DOGE on Hyperliquid (0.0009 hourly)
        pos_section = md.split("## Highest funding rates")[1].split("## Lowest")[0]
        self.assertLess(pos_section.index("DOGE"), pos_section.index("BTC"))
        # Lowest: ETH on Binance at -0.0006 8h-equivalent
        neg_section = md.split("## Lowest funding rates")[1].split("## Largest")[0]
        self.assertLess(neg_section.index("ETH"), neg_section.index("DOGE"))


if __name__ == "__main__":
    unittest.main()
