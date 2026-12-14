#!/usr/bin/env python3
"""Append new trading days to the public dataset (daily update).

Fetches official TWSE/TPEx reports for weekdays after meta.latestDate,
appends them to data/public/history/*.json, refreshes stocks/market/events,
and updates meta.json. Designed for GitHub Actions: it only needs the
committed public data plus the new days' raw reports.

Exit codes: 0 = done (with or without new data), 2 = official site
unhealthy, retry later. Partial days are never appended.
"""

from __future__ import annotations

import gzip
import json
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backfill_history import datasets_for  # noqa: E402
from normalize import CODE_RE, integer, load_gz, num, signed_change, streak, table_rows  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "backfill"
VALIDATION = ROOT / "data" / "raw" / "validation"
OUT = ROOT / "data" / "public"
HISTORY = OUT / "history"
USER_AGENT = "tw-stock-radar-update/0.1 (personal research)"

SNAPSHOTS = [
    ("twse_monthly_revenue.json", "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"),
    ("tpex_monthly_revenue.json", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O"),
    ("twse_exright_forecast.json", "https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL"),
    ("tpex_exright_prepost.json", "https://www.tpex.org.tw/openapi/v1/tpex_exright_prepost"),
    ("twse_notice.json", "https://openapi.twse.com.tw/v1/announcement/notice"),
    ("tpex_warning.json", "https://www.tpex.org.tw/openapi/v1/tpex_trading_warning_information"),
    ("twse_punish.json", "https://openapi.twse.com.tw/v1/announcement/punish"),
    ("tpex_disposal.json", "https://www.tpex.org.tw/openapi/v1/tpex_disposal_information"),
]


def fetch(url: str) -> tuple[int, bytes]:
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()
    except Exception as error:  # noqa: BLE001
        return 0, f"{type(error).__name__}: {error}".encode()


def fetch_day(d: date) -> str:
    """Fetch all 8 datasets for one day. Return ok/holiday/paused."""
    folder = RAW / d.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    for host in ("twse", "tpex"):
        for name, url in datasets_for(host, d):
            path = folder / f"{name}.json.gz"
            marker = folder / f"{name}.nodata"
            if path.exists() or marker.exists():
                continue
            result = None
            for attempt in range(4):
                if attempt:
                    time.sleep([0, 10, 30, 60][attempt])
                status, body = fetch(url)
                if status in (403, 429):
                    print(f"{d} {name}: HTTP {status}, stopping")
                    return "paused"
                if status == 200:
                    try:
                        data = json.loads(body.decode("utf-8-sig"))
                    except Exception:
                        data = None
                    if data is not None:
                        rows = 0
                        if isinstance(data.get("data"), list):
                            rows = len(data["data"])
                        elif isinstance(data.get("tables"), list):
                            rows = max((len(t["data"]) for t in data["tables"]
                                        if isinstance(t, dict) and isinstance(t.get("data"), list)),
                                       default=0)
                        stat = str(data.get("stat", "")).lower()
                        if rows > 0 and stat in ("ok", ""):
                            path.write_bytes(gzip.compress(body, compresslevel=6))
                            result = "ok"
                            break
                        if rows == 0 or stat not in ("ok", ""):
                            marker.write_text(stat + "\n", encoding="utf-8")
                            result = "holiday"
                            break
            if result is None:
                print(f"{d} {name}: server/network errors, pausing")
                return "paused"
            if result == "holiday" and name in ("twse_mi_index", "tpex_daily_quotes"):
                return "holiday"
            time.sleep(2.5)
    return "ok"


def parse_day(d: date):
    folder = RAW / d.isoformat()
    insti, margin, valuation, quotes = {}, {}, {}, {}
    taiex = None

    path = folder / "twse_t86.json.gz"
    if path.exists():
        for row in load_gz(path).get("data", []):
            insti[str(row[0]).strip()] = (integer(row[4]), integer(row[10]),
                                          integer(row[11]), integer(row[18]))
    path = folder / "tpex_insti.json.gz"
    if path.exists():
        for row in table_rows(load_gz(path)):
            insti[str(row[0]).strip()] = (integer(row[10]), integer(row[13]),
                                          integer(row[22]), integer(row[23]))
    path = folder / "twse_margin.json.gz"
    if path.exists():
        for row in table_rows(load_gz(path), title_contains="融資融券彙總"):
            margin[str(row[0]).strip()] = (integer(row[6]), integer(row[5]), integer(row[12]))
    path = folder / "tpex_margin.json.gz"
    if path.exists():
        for row in table_rows(load_gz(path)):
            margin[str(row[0]).strip()] = (integer(row[6]), integer(row[2]), integer(row[14]))
    path = folder / "twse_bwibbu.json.gz"
    if path.exists():
        for row in load_gz(path).get("data", []):
            valuation[str(row[0]).strip()] = (num(row[5]), num(row[3]), num(row[6]))
    path = folder / "tpex_valuation.json.gz"
    if path.exists():
        for row in table_rows(load_gz(path)):
            valuation[str(row[0]).strip()] = (num(row[2]), num(row[5]), num(row[6]))

    path = folder / "twse_mi_index.json.gz"
    if path.exists():
        data = load_gz(path)
        for row in table_rows(data, title_contains="價格指數(臺灣證券交易所)"):
            if str(row[0]).strip() == "發行量加權股價指數":
                taiex = {"date": d.isoformat(), "close": num(row[1]),
                         "changePct": num(row[4])}
        for row in table_rows(data, title_contains="每日收盤行情"):
            code = str(row[0]).strip()
            if CODE_RE.match(code):
                quotes[code] = {
                    "name": str(row[1]).strip(), "market": "TWSE",
                    "open": num(row[5]), "high": num(row[6]), "low": num(row[7]),
                    "close": num(row[8]), "change": signed_change(row[9], row[10]),
                    "volume": integer(row[2]), "value": integer(row[4])}
    path = folder / "tpex_daily_quotes.json.gz"
    if path.exists():
        for row in table_rows(load_gz(path), title_contains="上櫃股票行情"):
            code = str(row[0]).strip()
            if CODE_RE.match(code):
                quotes[code] = {
                    "name": str(row[1]).strip(), "market": "TPEx",
                    "open": num(row[4]), "high": num(row[5]), "low": num(row[6]),
                    "close": num(row[2]), "change": num(row[3]),
                    "volume": integer(row[8]), "value": integer(row[9])}
    return quotes, insti, margin, valuation, taiex


def refresh_snapshots() -> None:
    VALIDATION.mkdir(parents=True, exist_ok=True)
    for filename, url in SNAPSHOTS:
        status, body = fetch(url)
        if status == 200:
            try:
                json.loads(body.decode("utf-8-sig"))
                (VALIDATION / filename).write_bytes(body)
            except Exception:
                pass
        time.sleep(1.5)


def main() -> int:
    meta = json.loads((OUT / "meta.json").read_text(encoding="utf-8"))
    latest = date.fromisoformat(meta["latestDate"])
    today = datetime.now(ZoneInfo("Asia/Taipei")).date()
    candidates = []
    d = latest + timedelta(days=1)
    while d <= today and len(candidates) < 10:
        if d.weekday() < 5:
            candidates.append(d)
        d += timedelta(days=1)
    if not candidates:
        print("already up to date")
        return 0

    added = []
    last = None
    for d in candidates:
        result = fetch_day(d)
        print(d, result)
        if result == "paused":
            return 2
        if result == "ok":
            added.append(d)
            last = parse_day(d)
    if not added:
        print("no new trading days")
        return 0

    # Append history for each added day.
    for d in added:
        quotes, insti, _, _, taiex = parse_day(d)
        for code, q in quotes.items():
            path = HISTORY / f"{code}.json"
            if path.exists():
                entry = json.loads(path.read_text(encoding="utf-8"))
            else:
                entry = {"code": code, "name": q["name"], "market": q["market"],
                         "dates": [], "open": [], "high": [], "low": [], "close": [],
                         "volume": [], "value": [], "foreign": [], "trust": [],
                         "dealer": [], "total": []}
            if entry["dates"] and entry["dates"][-1] >= d.isoformat():
                continue
            flow = insti.get(code, (None, None, None, None))
            entry["name"] = q["name"]
            entry["dates"].append(d.isoformat())
            for key in ("open", "high", "low", "close", "volume", "value"):
                entry[key].append(q[key])
            entry["foreign"].append(flow[0])
            entry["trust"].append(flow[1])
            entry["dealer"].append(flow[2])
            entry["total"].append(flow[3])
            # Keep the most recent 300 trading days in the public files.
            for key in ("dates", "open", "high", "low", "close", "volume",
                        "value", "foreign", "trust", "dealer", "total"):
                entry[key] = entry[key][-300:]
            path.write_text(json.dumps(entry, ensure_ascii=False,
                                       separators=(",", ":")), encoding="utf-8")
        if taiex:
            market = json.loads((OUT / "market.json").read_text(encoding="utf-8"))
            if not market["taiex"] or market["taiex"][-1]["date"] < d.isoformat():
                market["taiex"].append(taiex)
                market["taiex"] = market["taiex"][-300:]
                (OUT / "market.json").write_text(json.dumps(
                    market, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # Rebuild the latest snapshot from history + last day's margin/valuation.
    refresh_snapshots()
    quotes, insti, margin, valuation, _ = last
    revenue = {}
    for filename in ("twse_monthly_revenue.json", "tpex_monthly_revenue.json"):
        path = VALIDATION / filename
        if path.exists():
            for row in json.loads(path.read_text(encoding="utf-8")):
                revenue[str(row.get("公司代號", "")).strip()] = {
                    "revenueMonth": str(row.get("資料年月", "")),
                    "revenue": integer(row.get("營業收入-當月營收")),
                    "revenueYoY": num(row.get("營業收入-去年同月增減(%)")),
                    "revenueMoM": num(row.get("營業收入-上月比較增減(%)")),
                    "industry": str(row.get("產業別", "")).strip()}

    stocks = []
    for code, q in quotes.items():
        entry = json.loads((HISTORY / f"{code}.json").read_text(encoding="utf-8"))
        closes = [c for c in entry["close"] if c is not None]
        volumes = [v for v in entry["volume"] if v is not None]
        close, change = q["close"], q["change"]
        change_pct = round(change / (close - change) * 100, 2) \
            if close is not None and change is not None and close - change else None
        def ma(days):
            return round(statistics.fmean(closes[-days:]), 2) if len(closes) >= days else None
        m = margin.get(code) or (None, None, None)
        v = valuation.get(code) or (None, None, None)
        stocks.append({
            "code": code, "name": q["name"], "market": q["market"],
            "close": close, "change": change, "changePct": change_pct,
            "volume": q["volume"], "value": q["value"],
            "pe": v[0], "yield": v[1], "pb": v[2],
            "foreign": entry["foreign"][-1], "trust": entry["trust"][-1],
            "dealer": entry["dealer"][-1], "total": entry["total"][-1],
            "instiStreak": streak(entry["total"]),
            "insti5": sum(x or 0 for x in entry["total"][-5:]),
            "marginBalance": m[0],
            "marginChange": m[0] - m[1] if m[0] is not None and m[1] is not None else None,
            "shortBalance": m[2],
            "ma5": ma(5), "ma20": ma(20), "ma60": ma(60),
            "volRatio": round(volumes[-1] / statistics.fmean(volumes[-21:-1]), 2)
                if len(volumes) >= 21 and statistics.fmean(volumes[-21:-1]) else None,
            "ret20": round((closes[-1] / closes[-21] - 1) * 100, 2)
                if len(closes) >= 21 and closes[-21] else None,
            "high250": max(closes[-250:]) if closes else None,
            "low250": min(closes[-250:]) if closes else None,
            **revenue.get(code, {}),
        })
    stocks.sort(key=lambda s: (s["value"] or 0), reverse=True)
    (OUT / "stocks.json").write_text(json.dumps(
        stocks, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # Events from refreshed snapshots.
    def load_validation(name):
        path = VALIDATION / name
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    events = {"exDividend": [], "attention": [], "disposition": []}
    for row in load_validation("twse_exright_forecast.json"):
        events["exDividend"].append({"market": "TWSE", "code": str(row.get("Code", "")).strip(),
            "name": str(row.get("Name", "")).strip(), "date": str(row.get("Date", "")),
            "cashDividend": num(row.get("CashDividend"))})
    for row in load_validation("tpex_exright_prepost.json"):
        events["exDividend"].append({"market": "TPEx",
            "code": str(row.get("SecuritiesCompanyCode", "")).strip(),
            "name": str(row.get("CompanyName", "")).strip(),
            "date": str(row.get("ExRrightsExDividendDate", "")),
            "cashDividend": num(row.get("CashDividend"))})
    for row in load_validation("twse_notice.json"):
        events["attention"].append({"market": "TWSE", "code": str(row.get("Code", "")).strip(),
            "name": str(row.get("Name", "")).strip(),
            "info": str(row.get("TradingInfoForAttention", "")).strip()})
    for row in load_validation("tpex_warning.json"):
        events["attention"].append({"market": "TPEx",
            "code": str(row.get("SecuritiesCompanyCode", "")).strip(),
            "name": str(row.get("CompanyName", "")).strip(),
            "info": str(row.get("TradingInformation", "")).strip()})
    for row in load_validation("twse_punish.json"):
        events["disposition"].append({"market": "TWSE", "code": str(row.get("Code", "")).strip(),
            "name": str(row.get("Name", "")).strip(),
            "period": str(row.get("DispositionPeriod", "")).strip()})
    for row in load_validation("tpex_disposal.json"):
        events["disposition"].append({"market": "TPEx",
            "code": str(row.get("SecuritiesCompanyCode", "")).strip(),
            "name": str(row.get("CompanyName", "")).strip(),
            "period": str(row.get("DispositionPeriod", "")).strip()})
    (OUT / "events.json").write_text(json.dumps(
        events, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    meta["latestDate"] = added[-1].isoformat()
    meta["tradingDays"] = min(meta.get("tradingDays", 250) + len(added), 300)
    meta["stockCount"] = len(stocks)
    meta["generatedAt"] = datetime.now(timezone.utc).isoformat()
    (OUT / "meta.json").write_text(json.dumps(
        meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"updated to {meta['latestDate']} (+{len(added)} trading days)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
