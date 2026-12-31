# Funding Radar

A read-only radar for perpetual swap funding rates across three public
exchanges, built for traders and market makers who track funding extremes
and cross-venue dislocations.

Funding Radar pulls the current funding rate of every listed perpetual on
Hyperliquid, Binance and OKX from public, key-free REST endpoints, then
publishes three ranked views:

- Highest funding rates (longs paying the most, per 8-hour-equivalent rate)
- Lowest funding rates (shorts paying the most, per 8-hour-equivalent rate)
- Largest cross-exchange funding spreads for symbols listed on two or more
  venues

## Why it exists

Funding is the carrying cost of a perpetual position. When the rate on one
venue drifts far from the same symbol on another venue, desks quoting or
hedging across venues see it here first, in one table, with the raw
interval rate and the funding interval shown next to every normalised
figure.

## Key properties

- Pure Python standard library. Zero third-party dependencies.
- Read-only by design. No API keys, no account, no wallet, and no order
  placement of any kind.
- Every reading keeps its raw interval rate and interval length. The
  8-hour-equivalent rate (raw rate x 8 / interval hours) is computed only
  for comparison across venues with different funding intervals.
- Annualised figures in the report are arithmetic extrapolations of a
  single reading (8h rate x 3 x 365). They are not forecasts.
- Generated reports are self-contained: the HTML report inlines its styles
  and references no external files, fonts or scripts.
- Source failures are printed in the report, never hidden. If a venue is
  unreachable, its row shows the recorded error and the other venues still
  publish.

## Requirements

- Python 3.10 or newer (developed and tested on 3.12)

## Quick start

```bash
python3 funding_radar.py
```

This writes a snapshot into ./snapshot/ :

- funding_radar_report.md - Markdown report
- funding_radar_report.html - self-contained HTML report
- radar_raw.json - every reading and source status, machine readable

To write into a different directory:

```bash
python3 funding_radar.py path/to/output_dir
```

## Tests

The test suite is fully offline. Exchange responses are replaced by
recorded fixtures in fixtures/, so the suite runs with no network access:

```bash
python3 -m unittest discover -v
```

## Compliance scan

scan_release.py walks the package and fails if any file contains CJK
characters, escaped CJK sequences, currency symbols, banned wording or
credential-shaped strings:

```bash
python3 scan_release.py
```

## Data sources

- Hyperliquid: POST https://api.hyperliquid.xyz/info (metaAndAssetCtxs)
- Binance: GET https://fapi.binance.com/fapi/v1/premiumIndex and
  https://fapi.binance.com/fapi/v1/fundingInfo
- OKX: GET https://www.okx.com/api/v5/public/instruments and
  https://www.okx.com/api/v5/public/funding-rate

All endpoints are public market-data endpoints. No credentials are used
or required.

## License

MIT. See LICENSE.

## Links & Contact

- **Hosted Cloud Actors (Apify Store)**: https://apify.com/bespoken/funding-radar
- **Updates & Direct Contact (X)**: https://x.com/amberintel
- **GitHub Profile**: https://github.com/rogzd7dev
