#!/usr/bin/env python3
"""Normalize raw TWSE/TPEx backfill snapshots into public static JSON.

Input:  data/raw/backfill/YYYY-MM-DD/*.json.gz (private, not committed)
Output: data/public/{meta,market,stocks,events}.json and
        data/public/history/{code}.json (committed, served by GitHub Pages)

Only necessary public fields are emitted. Company-profile personal/contact
fields are never read here.
"""

from __future__ import annotations

import gzip
import json
import re
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "backfill"
VALIDATION = ROOT / "data" / "raw" / "validation"
OUT = ROOT / "data" / "public"
HISTORY_OUT = OUT / "history"

CODE_RE = re.compile(r"^(\d{4}|00\d{3}[A-Z]?|00\d{4}[A-Z]?)$")


def num(value: object) -> float | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "").replace("%", "")
    if text in ("", "--", "-", "X", "除權息"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def integer(value: object) -> int | None:
    result = num(value)
    return int(result) if result is not None else None


def load_gz(path: Path) -> dict:
    return json.loads(gzip.decompress(path.read_bytes()))


def table_rows(data: dict, *, title_contains: str | None = None,
               fields_start: str | None = None) -> list[list]:
    for table in data.get("tables", []):
        if not isinstance(table, dict) or not table.get("data"):
            continue
        if title_contains and title_contains not in str(table.get("title", "")):
            continue
        if fields_start and not (table.get("fields") or [""])[0].startswith(fields_start):
            continue
        return table["data"]
    return []


def signed_change(sign_html: object, diff: object) -> float | None:
    value = num(diff)
    if value is None:
        return None
    sign = str(sign_html)
    if "green" in sign or sign.strip() == "-":
        return -abs(value)
    return abs(value)


def streak(values: list[int | None]) -> int:
    """Consecutive same-sign days ending at the latest value."""
    if not values or not values[-1]:
        return 0
    sign = 1 if values[-1] > 0 else -1
    count = 0
    for value in reversed(values):
        if value and (value > 0) == (sign > 0):
            count += 1
        else:
            break
    return sign * count


def main() -> None:
    dates = sorted(p.name for p in RAW.iterdir()
                   if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.name))
    if not dates:
        raise SystemExit("no backfill data found")

    history: dict[str, dict] = {}
    latest: dict[str, dict] = {}
    taiex: list[dict] = []

    def stock(code: str, name: str, market: str) -> dict:
        entry = history.setdefault(code, {
            "code": code, "name": name.strip(), "market": market,
            "dates": [], "open": [], "high": [], "low": [], "close": [],
            "volume": [], "value": [], "foreign": [], "trust": [],
            "dealer": [], "total": [],
        })
        if name.strip():
            entry["name"] = name.strip()
        return entry

    for date in dates:
        folder = RAW / date
        insti: dict[str, tuple] = {}
        margin: dict[str, tuple] = {}
        valuation: dict[str, tuple] = {}

        # --- institutional flow ---
        path = folder / "twse_t86.json.gz"
        if path.exists():
            for row in load_gz(path).get("data", []):
                code = str(row[0]).strip()
                # foreign (excl. foreign dealers) idx4, trust idx10,
                # dealer total idx11, grand total idx18
                insti[code] = (integer(row[4]), integer(row[10]),
                               integer(row[11]), integer(row[18]))
        path = folder / "tpex_insti.json.gz"
        if path.exists():
            for row in table_rows(load_gz(path)):
                code = str(row[0]).strip()
                # foreign total net idx10, trust net idx13,
                # dealer net idx22, grand total idx23
                insti[code] = (integer(row[10]), integer(row[13]),
                               integer(row[22]), integer(row[23]))

        # --- margin ---
        path = folder / "twse_margin.json.gz"
        if path.exists():
            rows = table_rows(load_gz(path), title_contains="融資融券彙總")
            for row in rows:
                code = str(row[0]).strip()
                margin[code] = (integer(row[6]), integer(row[5]), integer(row[12]))
        path = folder / "tpex_margin.json.gz"
        if path.exists():
            for row in table_rows(load_gz(path)):
                code = str(row[0]).strip()
                margin[code] = (integer(row[6]), integer(row[2]), integer(row[14]))

        # --- valuation ---
        path = folder / "twse_bwibbu.json.gz"
        if path.exists():
            for row in load_gz(path).get("data", []):
                code = str(row[0]).strip()
                valuation[code] = (num(row[5]), num(row[3]), num(row[6]))
        path = folder / "tpex_valuation.json.gz"
        if path.exists():
            for row in table_rows(load_gz(path)):
                code = str(row[0]).strip()
                valuation[code] = (num(row[2]), num(row[5]), num(row[6]))

        # --- quotes: TWSE ---
        path = folder / "twse_mi_index.json.gz"
        if path.exists():
            data = load_gz(path)
            for row in table_rows(data, title_contains="價格指數(臺灣證券交易所)"):
                if str(row[0]).strip() == "發行量加權股價指數":
                    taiex.append({"date": date, "close": num(row[1]),
                                  "changePct": num(row[4])})
            for row in table_rows(data, title_contains="每日收盤行情"):
                code = str(row[0]).strip()
                if not CODE_RE.match(code):
                    continue
                entry = stock(code, str(row[1]), "TWSE")
                close = num(row[8])
                change = signed_change(row[9], row[10])
                flow = insti.get(code, (None, None, None, None))
                entry["dates"].append(date)
                entry["open"].append(num(row[5]))
                entry["high"].append(num(row[6]))
                entry["low"].append(num(row[7]))
                entry["close"].append(close)
                entry["volume"].append(integer(row[2]))
                entry["value"].append(integer(row[4]))
                entry["foreign"].append(flow[0])
                entry["trust"].append(flow[1])
                entry["dealer"].append(flow[2])
                entry["total"].append(flow[3])
                latest[code] = {
                    "code": code, "name": entry["name"], "market": "TWSE",
                    "close": close, "change": change,
                    "volume": integer(row[2]), "value": integer(row[4]),
                    "margin": margin.get(code), "valuation": valuation.get(code),
                }

        # --- quotes: TPEx ---
        path = folder / "tpex_daily_quotes.json.gz"
        if path.exists():
            for row in table_rows(load_gz(path), title_contains="上櫃股票行情"):
                code = str(row[0]).strip()
                if not CODE_RE.match(code):
                    continue
                entry = stock(code, str(row[1]), "TPEx")
                close = num(row[2])
                change = num(row[3])
                flow = insti.get(code, (None, None, None, None))
                entry["dates"].append(date)
                entry["open"].append(num(row[4]))
                entry["high"].append(num(row[5]))
                entry["low"].append(num(row[6]))
                entry["close"].append(close)
                entry["volume"].append(integer(row[8]))
                entry["value"].append(integer(row[9]))
                entry["foreign"].append(flow[0])
                entry["trust"].append(flow[1])
                entry["dealer"].append(flow[2])
                entry["total"].append(flow[3])
                latest[code] = {
                    "code": code, "name": entry["name"], "market": "TPEx",
                    "close": close, "change": change,
                    "volume": integer(row[8]), "value": integer(row[9]),
                    "margin": margin.get(code), "valuation": valuation.get(code),
                }

    # --- monthly revenue + events from latest validation snapshots ---
    revenue: dict[str, dict] = {}
    for filename in ("twse_monthly_revenue.json", "tpex_monthly_revenue.json"):
        path = VALIDATION / filename
        if path.exists():
            for row in json.loads(path.read_text(encoding="utf-8")):
                code = str(row.get("公司代號", "")).strip()
                revenue[code] = {
                    "revenueMonth": str(row.get("資料年月", "")),
                    "revenue": integer(row.get("營業收入-當月營收")),
                    "revenueYoY": num(row.get("營業收入-去年同月增減(%)")),
                    "revenueMoM": num(row.get("營業收入-上月比較增減(%)")),
                    "industry": str(row.get("產業別", "")).strip(),
                }

    events: dict[str, list] = {"exDividend": [], "attention": [], "disposition": []}
    def load_validation(name: str) -> list:
        path = VALIDATION / name
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []

    for row in load_validation("twse_exright_forecast.json"):
        events["exDividend"].append({
            "market": "TWSE", "code": str(row.get("Code", "")).strip(),
            "name": str(row.get("Name", "")).strip(), "date": str(row.get("Date", "")),
            "cashDividend": num(row.get("CashDividend"))})
    for row in load_validation("tpex_exright_prepost.json"):
        events["exDividend"].append({
            "market": "TPEx", "code": str(row.get("SecuritiesCompanyCode", "")).strip(),
            "name": str(row.get("CompanyName", "")).strip(),
            "date": str(row.get("ExRrightsExDividendDate", "")),
            "cashDividend": num(row.get("CashDividend"))})
    for row in load_validation("twse_notice.json"):
        events["attention"].append({
            "market": "TWSE", "code": str(row.get("Code", "")).strip(),
            "name": str(row.get("Name", "")).strip(),
            "info": str(row.get("TradingInfoForAttention", "")).strip()})
    for row in load_validation("tpex_warning.json"):
        events["attention"].append({
            "market": "TPEx", "code": str(row.get("SecuritiesCompanyCode", "")).strip(),
            "name": str(row.get("CompanyName", "")).strip(),
            "info": str(row.get("TradingInformation", "")).strip()})
    for row in load_validation("twse_punish.json"):
        events["disposition"].append({
            "market": "TWSE", "code": str(row.get("Code", "")).strip(),
            "name": str(row.get("Name", "")).strip(),
            "period": str(row.get("DispositionPeriod", "")).strip()})
    for row in load_validation("tpex_disposal.json"):
        events["disposition"].append({
            "market": "TPEx", "code": str(row.get("SecuritiesCompanyCode", "")).strip(),
            "name": str(row.get("CompanyName", "")).strip(),
            "period": str(row.get("DispositionPeriod", "")).strip()})

    # --- write outputs ---
    HISTORY_OUT.mkdir(parents=True, exist_ok=True)
    stocks = []
    for code, snap in latest.items():
        entry = history[code]
        if not entry["dates"] or entry["dates"][-1] != dates[-1]:
            continue  # delisted / not traded on latest day: history only
        closes = [c for c in entry["close"] if c is not None]
        volumes = [v for v in entry["volume"] if v is not None]
        close, change = snap["close"], snap["change"]
        change_pct = None
        if close is not None and change is not None and close - change:
            change_pct = round(change / (close - change) * 100, 2)
        def ma(days: int) -> float | None:
            return round(statistics.fmean(closes[-days:]), 2) if len(closes) >= days else None
        vol_ratio = None
        if len(volumes) >= 21 and statistics.fmean(volumes[-21:-1]):
            vol_ratio = round(volumes[-1] / statistics.fmean(volumes[-21:-1]), 2)
        margin = snap["margin"] or (None, None, None)
        valuation = snap["valuation"] or (None, None, None)
        record = {
            "code": code, "name": snap["name"], "market": snap["market"],
            "close": close, "change": change, "changePct": change_pct,
            "volume": snap["volume"], "value": snap["value"],
            "pe": valuation[0], "yield": valuation[1], "pb": valuation[2],
            "foreign": entry["foreign"][-1], "trust": entry["trust"][-1],
            "dealer": entry["dealer"][-1], "total": entry["total"][-1],
            "instiStreak": streak(entry["total"]),
            "insti5": sum(v or 0 for v in entry["total"][-5:]),
            "marginBalance": margin[0],
            "marginChange": (margin[0] - margin[1])
                if margin[0] is not None and margin[1] is not None else None,
            "shortBalance": margin[2],
            "ma5": ma(5), "ma20": ma(20), "ma60": ma(60),
            "volRatio": vol_ratio,
            "ret20": round((closes[-1] / closes[-21] - 1) * 100, 2)
                if len(closes) >= 21 and closes[-21] else None,
            "high250": max(closes) if closes else None,
            "low250": min(closes) if closes else None,
            **revenue.get(code, {}),
        }
        stocks.append(record)
        (HISTORY_OUT / f"{code}.json").write_text(
            json.dumps(entry, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8")

    stocks.sort(key=lambda s: (s["value"] or 0), reverse=True)
    generated = datetime.now(timezone.utc).isoformat()
    (OUT / "meta.json").write_text(json.dumps({
        "generatedAt": generated, "latestDate": dates[-1],
        "firstDate": dates[0], "tradingDays": len(taiex),
        "stockCount": len(stocks),
        "source": "TWSE / TPEx official after-hours reports",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "stocks.json").write_text(
        json.dumps(stocks, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8")
    (OUT / "market.json").write_text(json.dumps(
        {"taiex": taiex}, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8")
    (OUT / "events.json").write_text(json.dumps(
        events, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"dates {dates[0]}..{dates[-1]} ({len(dates)}), stocks {len(stocks)}, "
          f"taiex points {len(taiex)}")


if __name__ == "__main__":
    main()
