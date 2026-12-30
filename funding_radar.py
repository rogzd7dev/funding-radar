#!/usr/bin/env python3
"""Multi-exchange perpetual funding rate radar (M41).

Pure Python standard library, zero dependencies, read-only public APIs:
  - Hyperliquid: POST https://api.hyperliquid.xyz/info (metaAndAssetCtxs)
  - Binance:     GET  https://fapi.binance.com/fapi/v1/premiumIndex
                 GET  https://fapi.binance.com/fapi/v1/fundingInfo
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
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

HL_API = "https://api.hyperliquid.xyz/info"
BN_PREMIUM = "https://fapi.binance.com/fapi/v1/premiumIndex"
BN_FUNDING_INFO = "https://fapi.binance.com/fapi/v1/fundingInfo"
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
    info = {"exchange": "Hyperliquid", "status": None, "count": 0, "error": None}
    try:
        status, data = post_json(HL_API, {"type": "metaAndAssetCtxs"})
        info["status"] = status
        meta, ctxs = data[0], data[1]
        out = []
        for item, ctx in zip(meta["universe"], ctxs):
            if ctx is None or "funding" not in ctx:
                continue
            out.append(entry("Hyperliquid", item["name"], ctx["funding"], 1))
        info["count"] = len(out)
        return out, info
    except Exception as exc:  # recorded verbatim, never hidden
        info["error"] = repr(exc)
        return [], info


def fetch_binance(get_json=None):
    get_json = get_json or http_get_json
    info = {"exchange": "Binance", "status": None, "count": 0, "error": None}
    try:
        status, data = get_json(BN_PREMIUM)
        info["status"] = status
        intervals = {}
        try:
            _, finfo = get_json(BN_FUNDING_INFO)
            for row in finfo:
                intervals[row["symbol"]] = row.get("fundingIntervalHours", 8)
        except Exception:
            intervals = {}
        out = []
        for row in data:
            sym = row["symbol"]
            if not sym.endswith("USDT") or "_" in sym:
                continue
            base = sym[: -len("USDT")]
            out.append(entry("Binance", base, row["lastFundingRate"], intervals.get(sym, 8)))
        info["count"] = len(out)
        return out, info
    except Exception as exc:
        info["error"] = repr(exc)
        return [], info


def fetch_okx(get_json=None, sleep_s=0.21, max_instruments=None):
    get_json = get_json or http_get_json
    info = {"exchange": "OKX", "status": None, "count": 0, "error": None,
            "instrument_errors": 0}
    try:
        status, inst = get_json(OKX_BASE + "/instruments?instType=SWAP")
        info["status"] = status
        ids = [
            d["instId"]
            for d in inst.get("data", [])
            if d.get("state") == "live" and d["instId"].endswith("-USDT-SWAP")
        ]
        if max_instruments:
            ids = ids[:max_instruments]
        out = []
        for inst_id in ids:
            try:
                _, fr = get_json(OKX_BASE + "/funding-rate?instId=" + inst_id)
                rows = fr.get("data", [])
                if not rows:
                    info["instrument_errors"] += 1
                    continue
                r = rows[0]
                ft = int(r["fundingTime"])
                nft = int(r["nextFundingTime"])
                interval_h = (nft - ft) / 3600000.0
                if interval_h <= 0:
                    interval_h = 8.0
                base = inst_id[: -len("-USDT-SWAP")]
                out.append(entry("OKX", base, r["fundingRate"], interval_h))
            except Exception:
                info["instrument_errors"] += 1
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


def has_cjk(text):
    return any(0x4E00 <= ord(ch) <= 0x9FFF for ch in text)


def check_compliance(text):
    problems = []
    if chr(36) in text:
        problems.append("dollar sign present")
    if has_cjk(text):
        problems.append("CJK characters present")
    return problems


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
    md.append("| Exchange | HTTP status | Instruments | Error |")
    md.append("| --- | --- | --- | --- |")
    for info in infos:
        err = info["error"] if info["error"] else "-"
        md.append("| %s | %s | %d | %s |" % (info["exchange"], info["status"], info["count"], err))
    md.append("")
    md.append("## Highest funding rates (8h-equivalent)")
    md.append("")
    md.append("| Rank | Symbol | Exchange | Interval rate % | Interval h | 8h-equiv % | Annualised % |")
    md.append("| --- | --- | --- | --- | --- | --- | --- |")
    for i, e in enumerate(top_pos, 1):
        md.append("| %d | %s | %s | %s | %s | %s | %s |" % (
            i, e["symbol"], e["exchange"], pct(e["rate"]), "%g" % e["interval_hours"],
            pct(e["rate_8h"]), pct(e["annualized_pct"], 2)))
    md.append("")
    md.append("## Lowest funding rates (8h-equivalent)")
    md.append("")
    md.append("| Rank | Symbol | Exchange | Interval rate % | Interval h | 8h-equiv % | Annualised % |")
    md.append("| --- | --- | --- | --- | --- | --- | --- |")
    for i, e in enumerate(top_neg, 1):
        md.append("| %d | %s | %s | %s | %s | %s | %s |" % (
            i, e["symbol"], e["exchange"], pct(e["rate"]), "%g" % e["interval_hours"],
            pct(e["rate_8h"]), pct(e["annualized_pct"], 2)))
    md.append("")
    md.append("## Largest cross-exchange funding spreads (symbols listed on 2 or more venues)")
    md.append("")
    md.append("| Rank | Symbol | Venues | High venue | High 8h % | Low venue | Low 8h % | Spread 8h % |")
    md.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for i, s in enumerate(top_spread, 1):
        md.append("| %d | %s | %d | %s | %s | %s | %s | %s |" % (
            i, s["symbol"], s["venues"], s["high_exchange"], pct(s["high_8h"]),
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

    status_rows = [[i["exchange"], i["status"], i["count"], i["error"] or "-"] for i in infos]
    pos_rows = [[i + 1, e["symbol"], e["exchange"], pct(e["rate"]), "%g" % e["interval_hours"], pct(e["rate_8h"]), pct(e["annualized_pct"], 2)] for i, e in enumerate(top_pos)]
    neg_rows = [[i + 1, e["symbol"], e["exchange"], pct(e["rate"]), "%g" % e["interval_hours"], pct(e["rate_8h"]), pct(e["annualized_pct"], 2)] for i, e in enumerate(top_neg)]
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
                 .replace("__STATUS__", table_html(["Exchange", "HTTP status", "Instruments", "Error"], status_rows))
                 .replace("__POS__", table_html(rate_headers, pos_rows))
                 .replace("__NEG__", table_html(rate_headers, neg_rows))
                 .replace("__SPREAD__", table_html(["Rank", "Symbol", "Venues", "High venue", "High 8h %", "Low venue", "Low 8h %", "Spread 8h %"], spread_rows)))
    for text, name in ((md_text, "markdown"), (html_text, "html")):
        problems = check_compliance(text)
        if problems:
            raise ValueError("compliance check failed for " + name + ": " + "; ".join(problems))
    if "http://" in html_text or "https://" in html_text or "<a " in html_text or "src=" in html_text:
        raise ValueError("html contains an external reference")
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
              "error", info["error"], flush=True)
    md_text, html_text, spreads = build_reports(all_entries, infos, generated_at)
    with open(os.path.join(out_dir, "funding_radar_report.md"), "w") as f:
        f.write(md_text)
    with open(os.path.join(out_dir, "funding_radar_report.html"), "w") as f:
        f.write(html_text)
    raw = {
        "generated_at": generated_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sources": infos,
        "entries": all_entries,
        "spreads_top": spreads[:TOP_N],
    }
    with open(os.path.join(out_dir, "radar_raw.json"), "w") as f:
        json.dump(raw, f, indent=2)
    print("SNAPSHOT_DONE total_entries", len(all_entries))
    return infos, all_entries


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "snapshot")
    run_snapshot(out)
