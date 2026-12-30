#!/usr/bin/env python3
"""Release-pack tests: packaging files, numeric boundaries, failure modes.

Offline only; no network access. Runs together with the parser suite:
    python3 -m unittest discover -v
"""
import os
import unittest
from datetime import datetime, timezone

import funding_radar as fr

ROOT = os.path.dirname(os.path.abspath(__file__))


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class TestReleaseFiles(unittest.TestCase):
    def test_license_is_standard_mit(self):
        text = read("LICENSE")
        self.assertIn("MIT License", text)
        self.assertIn("Copyright (c) 2026 Contributors", text)
        self.assertIn("Permission is hereby granted, free of charge", text)
        self.assertIn("THE SOFTWARE IS PROVIDED", text)

    def test_readme_covers_audience_and_usage(self):
        text = read("README.md")
        for needle in ("Hyperliquid", "Binance", "OKX", "read-only",
                       "8-hour-equivalent", "unittest", "funding_radar.py"):
            self.assertIn(needle, text)
        self.assertGreater(len(text), 1200)

    def test_ci_workflow_keyless_offline(self):
        text = read(os.path.join(".github", "workflows", "ci.yml"))
        self.assertIn("actions/checkout@v4", text)
        self.assertIn("actions/setup-python@v5", text)
        self.assertIn("unittest", text)
        self.assertNotIn("secrets", text.lower())
        self.assertNotIn(chr(36), text)


class TestEntryBoundaries(unittest.TestCase):
    def test_interval_normalisation(self):
        self.assertAlmostEqual(fr.entry("X", "AAA", 0.001, 1)["rate_8h"], 0.008)
        self.assertAlmostEqual(fr.entry("X", "AAA", 0.001, 4)["rate_8h"], 0.002)
        self.assertAlmostEqual(fr.entry("X", "AAA", 0.001, 8)["rate_8h"], 0.001)

    def test_zero_and_negative_rates(self):
        self.assertEqual(fr.entry("X", "AAA", 0, 8)["rate_8h"], 0.0)
        self.assertAlmostEqual(fr.entry("X", "AAA", -0.002, 4)["rate_8h"], -0.004)

    def test_spreads_need_two_venues(self):
        entries = [fr.entry("OnlyVenue", "AAA", 0.001, 8)]
        self.assertEqual(fr.cross_exchange_spreads(entries), [])
        entries.append(fr.entry("OtherVenue", "AAA", 0.001, 8))
        spreads = fr.cross_exchange_spreads(entries)
        self.assertEqual(len(spreads), 1)
        self.assertAlmostEqual(spreads[0]["spread_8h"], 0.0)


FAILED_INFOS = [
    {"exchange": "Hyperliquid", "status": None, "count": 0,
     "error": "RuntimeError('boom-network-down')"},
    {"exchange": "Binance", "status": None, "count": 0,
     "error": "RuntimeError('boom-network-down')"},
    {"exchange": "OKX", "status": None, "count": 0,
     "error": "RuntimeError('boom-network-down')", "instrument_errors": 0},
]


class TestDegenerateReports(unittest.TestCase):
    def test_report_builds_with_zero_entries(self):
        md, html_text, spreads = fr.build_reports(
            [], FAILED_INFOS[:1], datetime(2026, 12, 30, tzinfo=timezone.utc))
        self.assertIn("## Source status", md)
        self.assertIn("## Highest funding rates", md)
        self.assertEqual(spreads, [])
        self.assertTrue(html_text.startswith("<!DOCTYPE html>"))

    def test_report_records_all_source_failures(self):
        md, html_text, _ = fr.build_reports(
            [], FAILED_INFOS, datetime(2026, 12, 30, tzinfo=timezone.utc))
        self.assertEqual(md.count("boom-network-down"), 3)
        self.assertNotIn(chr(36), md)
        self.assertFalse(fr.has_cjk(md))

    def test_generated_html_is_self_contained(self):
        entries = [fr.entry("Hyperliquid", "BTC", 0.0001, 1),
                   fr.entry("Binance", "BTC", 0.00008, 8)]
        infos = [{"exchange": "Hyperliquid", "status": 200, "count": 1, "error": None},
                 {"exchange": "Binance", "status": 200, "count": 1, "error": None}]
        _, html_text, _ = fr.build_reports(
            entries, infos, datetime(2026, 12, 30, tzinfo=timezone.utc))
        for marker in ("http://", "https://", "src=", "<link", "@import", "url("):
            self.assertNotIn(marker, html_text)
        self.assertIn("<style>", html_text)


if __name__ == "__main__":
    unittest.main()
