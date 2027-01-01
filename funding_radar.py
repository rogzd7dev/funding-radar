#!/usr/bin/env python3
"""Multi-exchange perpetual funding rate radar (M41).

Pure Python standard library, zero dependencies, read-only public APIs:
  - Hyperliquid: POST https://api.hyperliquid.xyz/info (metaAndAssetCtxs)
  - Binance:     GET  https://fapi.binance.com/fapi/v1/premiumIndex
                 GET  https://fapi.binance.com/fapi/v1/fundingInfo
                 GET  https://fapi.binance.com/fapi/v1/exchangeInfo
  - OKX:         GET  https://www.okx.com/api/v5/public/instruments?instType=SWAP
                 GET  https://www.okx.com/api/v5/public/funding-rate?instId=...

No wallet, no key, no order placement. Rates are normalised to an
8-hour-equivalent basis for cross-exchange comparison; the raw interval
rate and the funding interval are always reported alongside.

Outputs (English, self-contained, no external references):
  funding_radar_report.md / funding_radar_report.html / radar_raw.json
Historical and current funding readings are data observations only.
This tool states facts and gives no entry or no-entry conclusion.
"""
import html
import json
import math
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

HL_API = "https://api.hyperliquid.xyz/info"
BN_PREMIUM = "https://fapi.binance.com/fapi/v1/premiumIndex"
BN_FUNDING_INFO = "https://fapi.binance.com/fapi/v1/fundingInfo"
BN_EXCHANGE_INFO = "https://fapi.binance.com/fapi/v1/exchangeInfo"
OKX_BASE = "https://www.okx.com/api/v5/public"
TOP_N = 20


def http_get_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "funding-radar/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode())


def http_post_json(url, payload, timeout=20):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "funding-radar/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode())


def entry(exchange, symbol, rate, interval_hours):
    rate = float(rate)
    interval_hours = float(interval_hours)
    if not math.isfinite(rate):
        raise ValueError("funding rate is not a finite number")
    if not (math.isfinite(interval_hours) and interval_hours > 0):
        raise ValueError("funding interval is not a positive number")
    rate_8h = rate * (8.0 / interval_hours)
    return {
        "exchange": exchange,
        "symbol": symbol,
        "rate": rate,
        "interval_hours": interval_hours,
        "rate_8h": rate_8h,
        "annualized_pct": rate_8h * 3 * 365 * 100,
    }


def fetch_hyperliquid(post_json=None):
    post_json = post_json or http_post_json
    info = {"exchange": "Hyperliquid", "status": None, "count": 0, "skipped": 0, "error": None}
    try:
        status, data = post_json(HL_API, {"type": "metaAndAssetCtxs"})
        info["status"] = status
        meta, ctxs = data[0], data[1]
        out = []
        if len(meta["universe"]) != len(ctxs):
            raise ValueError("market list and context list differ in length")
        for item, ctx in zip(meta["universe"], ctxs):
            if item.get("isDelisted"):
                continue
            try:
                out.append(entry("Hyperliquid", item["name"], ctx["funding"], 1))
            except (KeyError, TypeError, ValueError):
                info["skipped"] += 1
        info["count"] = len(out)
        return out, info
    except Exception as exc:  # recorded verbatim, never hidden
        info["error"] = repr(exc)
        return [], info


def fetch_binance(get_json=None):
    get_json = get_json or http_get_json
    info = {"exchange": "Binance", "status": None, "count": 0, "skipped": 0, "error": None}
    try:
        status, data = get_json(BN_PREMIUM)
        info["status"] = status
        # Without these two lists an interval would have to be guessed and
        # settled contracts would look live, so a failure fails the source.
        _, finfo = get_json(BN_FUNDING_INFO)
        intervals = {row["symbol"]: row["fundingIntervalHours"] for row in finfo}
        _, exinfo = get_json(BN_EXCHANGE_INFO)
        trading = {row["symbol"] for row in exinfo["symbols"]
                   if row["status"] == "TRADING"}
        out = []
        for row in data:
            sym = row["symbol"]
            if not sym.endswith("USDT") or "_" in sym or sym not in trading:
                continue
            base = sym[: -len("USDT")]
            try:
                # fundingInfo lists only contracts that differ from the 8h default
                out.append(entry("Binance", base, row["lastFundingRate"],
                                 intervals.get(sym, 8)))
            except (KeyError, TypeError, ValueError):
                info["skipped"] += 1
        info["count"] = len(out)
        return out, info
    except Exception as exc:
        info["error"] = repr(exc)
        return [], info


def fetch_okx(get_json=None, sleep_s=0.21, max_instruments=None):
    get_json = get_json or http_get_json
    info = {"exchange": "OKX", "status": None, "count": 0, "skipped": 0, "error": None}
    try:
        status, inst = get_json(OKX_BASE + "/instruments?instType=SWAP")
        info["status"] = status
        if inst.get("code") != "0":
            raise ValueError("OKX error code %s: %s" % (inst.get("code"), inst.get("msg")))
        ids = [
            d["instId"]
            for d in inst["data"]
            if d.get("state") == "live" and d["instId"].endswith("-USDT-SWAP")
        ]
        if max_instruments:
            ids = ids[:max_instruments]
        out = []
        for inst_id in ids:
            try:
                _, fr = get_json(OKX_BASE + "/funding-rate?instId=" + inst_id)
                r = fr["data"][0]
                ft = int(r["fundingTime"])
                nft = int(r["nextFundingTime"])
                interval_h = (nft - ft) / 3600000.0
                base = inst_id[: -len("-USDT-SWAP")]
                out.append(entry("OKX", base, r["fundingRate"], interval_h))
            except Exception:
                info["skipped"] += 1
            if sleep_s:
                time.sleep(sleep_s)
        info["count"] = len(out)
        return out, info
    except Exception as exc:
        info["error"] = repr(exc)
        return [], info


def cross_exchange_spreads(entries):
    by_symbol = {}
    for e in entries:
        by_symbol.setdefault(e["symbol"], {})[e["exchange"]] = e["rate_8h"]
    spreads = []
    for sym, per in by_symbol.items():
        if len(per) < 2:
            continue
        hi_ex = max(per, key=per.get)
        lo_ex = min(per, key=per.get)
        spreads.append(
            {
                "symbol": sym,
                "venues": len(per),
                "high_exchange": hi_ex,
                "high_8h": per[hi_ex],
                "low_exchange": lo_ex,
                "low_8h": per[lo_ex],
                "spread_8h": per[hi_ex] - per[lo_ex],
            }
        )
    spreads.sort(key=lambda s: -abs(s["spread_8h"]))
    return spreads


def md_cell(value):
    """Keep one value inside one Markdown table cell."""
    return " ".join(str(value).split()).replace("|", "\\|")


def pct(x, digits=5):
    return "%.*f" % (digits, x * 100)


def build_reports(entries, infos, generated_at):
    spreads = cross_exchange_spreads(entries)
    top_pos = sorted(entries, key=lambda e: -e["rate_8h"])[:TOP_N]
    top_neg = sorted(entries, key=lambda e: e["rate_8h"])[:TOP_N]
    top_spread = spreads[:TOP_N]
    ts = generated_at.strftime("%Y-%m-%d %H:%M UTC")

    md = []
    md.append("# Perpetual Funding Rate Radar")
    md.append("")
    md.append("Generated: " + ts + " (read-only public data snapshot)")
    md.append("")
    md.append("Rates are shown per funding interval and normalised to an 8-hour-equivalent basis for comparison. Annualised figures are arithmetic extrapolations of the current reading (8h rate x 3 x 365), not forecasts.")
    md.append("")
    md.append("## Source status")
    md.append("")
    md.append("| Exchange | HTTP status | Instruments | Skipped | Error |")
    md.append("| --- | --- | --- | --- | --- |")
    for info in infos:
        err = info["error"] if info["error"] else "-"
        md.append("| %s | %s | %d | %d | %s |" % (
            info["exchange"], info["status"], info["count"], info.get("skipped", 0), md_cell(err)))
    md.append("")
    md.append("## Highest funding rates (8h-equivalent)")
    md.append("")
    md.append("| Rank | Symbol | Exchange | Interval rate % | Interval h | 8h-equiv % | Annualised % |")
    md.append("| --- | --- | --- | --- | --- | --- | --- |")
    for i, e in enumerate(top_pos, 1):
        md.append("| %d | %s | %s | %s | %s | %s | %s |" % (
            i, md_cell(e["symbol"]), e["exchange"], pct(e["rate"]), "%g" % e["interval_hours"],
            pct(e["rate_8h"]), "%.2f" % e["annualized_pct"]))
    md.append("")
    md.append("## Lowest funding rates (8h-equivalent)")
    md.append("")
    md.append("| Rank | Symbol | Exchange | Interval rate % | Interval h | 8h-equiv % | Annualised % |")
    md.append("| --- | --- | --- | --- | --- | --- | --- |")
    for i, e in enumerate(top_neg, 1):
        md.append("| %d | %s | %s | %s | %s | %s | %s |" % (
            i, md_cell(e["symbol"]), e["exchange"], pct(e["rate"]), "%g" % e["interval_hours"],
            pct(e["rate_8h"]), "%.2f" % e["annualized_pct"]))
    md.append("")
    md.append("## Largest cross-exchange funding spreads (symbols listed on 2 or more venues)")
    md.append("")
    md.append("| Rank | Symbol | Venues | High venue | High 8h % | Low venue | Low 8h % | Spread 8h % |")
    md.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for i, s in enumerate(top_spread, 1):
        md.append("| %d | %s | %d | %s | %s | %s | %s | %s |" % (
            i, md_cell(s["symbol"]), s["venues"], s["high_exchange"], pct(s["high_8h"]),
            s["low_exchange"], pct(s["low_8h"]), pct(s["spread_8h"])))
    md.append("")
    md.append("Note: a funding reading is a single point-in-time observation. Readings change every funding interval and past readings do not predict future readings. This report lists observed data only and gives no entry or no-entry conclusion.")
    md.append("")
    md_text = "\n".join(md)

    def table_html(headers, rows):
        out = ["<table><thead><tr>"]
        for h in headers:
            out.append("<th>" + html.escape(h) + "</th>")
        out.append("</tr></thead><tbody>")
        for row in rows:
            out.append("<tr>")
            for c in row:
                out.append("<td>" + html.escape(str(c)) + "</td>")
            out.append("</tr>")
        out.append("</tbody></table>")
        return "".join(out)

    status_rows = [[i["exchange"], i["status"], i["count"], i.get("skipped", 0), i["error"] or "-"] for i in infos]
    pos_rows = [[i + 1, e["symbol"], e["exchange"], pct(e["rate"]), "%g" % e["interval_hours"], pct(e["rate_8h"]), "%.2f" % e["annualized_pct"]] for i, e in enumerate(top_pos)]
    neg_rows = [[i + 1, e["symbol"], e["exchange"], pct(e["rate"]), "%g" % e["interval_hours"], pct(e["rate_8h"]), "%.2f" % e["annualized_pct"]] for i, e in enumerate(top_neg)]
    spread_rows = [[i + 1, s["symbol"], s["venues"], s["high_exchange"], pct(s["high_8h"]), s["low_exchange"], pct(s["low_8h"]), pct(s["spread_8h"])] for i, s in enumerate(top_spread)]
    rate_headers = ["Rank", "Symbol", "Exchange", "Interval rate %", "Interval h", "8h-equiv %", "Annualised %"]
    html_text = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Perpetual Funding Rate Radar</title>
<style>
body{font-family:Georgia,serif;background:#0f1420;color:#e8e6df;margin:0;padding:32px;}
h1{font-size:26px;letter-spacing:1px;color:#f2c14e;}
h2{font-size:18px;color:#9fd0ff;margin-top:28px;}
table{border-collapse:collapse;width:100%;margin:10px 0 20px 0;font-size:13px;}
th,td{border:1px solid #33405a;padding:5px 8px;text-align:right;}
th{background:#1b2740;color:#f2c14e;text-align:center;}
td:nth-child(2),td:nth-child(3){text-align:left;}
p{color:#b9c2d0;max-width:900px;line-height:1.5;}
</style></head><body>
<h1>Perpetual Funding Rate Radar</h1>
<p>Generated: __TS__ (read-only public data snapshot). Rates are shown per funding interval and normalised to an 8-hour-equivalent basis. Annualised figures are arithmetic extrapolations of the current reading (8h rate x 3 x 365), not forecasts.</p>
<h2>Source status</h2>
__STATUS__
<h2>Highest funding rates (8h-equivalent)</h2>
__POS__
<h2>Lowest funding rates (8h-equivalent)</h2>
__NEG__
<h2>Largest cross-exchange funding spreads</h2>
__SPREAD__
<p>Note: a funding reading is a single point-in-time observation. Readings change every funding interval and past readings do not predict future readings. This report lists observed data only and gives no entry or no-entry conclusion.</p>
</body></html>
"""
    html_text = (html_text
                 .replace("__TS__", ts)
                 .replace("__STATUS__", table_html(["Exchange", "HTTP status", "Instruments", "Skipped", "Error"], status_rows))
                 .replace("__POS__", table_html(rate_headers, pos_rows))
                 .replace("__NEG__", table_html(rate_headers, neg_rows))
                 .replace("__SPREAD__", table_html(["Rank", "Symbol", "Venues", "High venue", "High 8h %", "Low venue", "Low 8h %", "Spread 8h %"], spread_rows)))
    return md_text, html_text, spreads


def run_snapshot(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    generated_at = datetime.now(timezone.utc)
    all_entries = []
    infos = []
    for fetcher in (fetch_hyperliquid, fetch_binance, fetch_okx):
        entries, info = fetcher()
        all_entries.extend(entries)
        infos.append(info)
        print(info["exchange"], "status", info["status"], "count", info["count"],
              "skipped", info["skipped"], "error", info["error"], flush=True)
    md_text, html_text, spreads = build_reports(all_entries, infos, generated_at)
    with open(os.path.join(out_dir, "funding_radar_report.md"), "w", encoding="utf-8") as f:
        f.write(md_text)
    with open(os.path.join(out_dir, "funding_radar_report.html"), "w", encoding="utf-8") as f:
        f.write(html_text)
    raw = {
        "generated_at": generated_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sources": infos,
        "entries": all_entries,
        "spreads_top": spreads[:TOP_N],
    }
    with open(os.path.join(out_dir, "radar_raw.json"), "w", encoding="utf-8") as f:
        json.dump(raw, f, indent=2)
    print("SNAPSHOT_DONE total_entries", len(all_entries))
    return infos, all_entries


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "snapshot")
    sources, _ = run_snapshot(out)
    sys.exit(1 if all(s["error"] for s in sources) else 0)
