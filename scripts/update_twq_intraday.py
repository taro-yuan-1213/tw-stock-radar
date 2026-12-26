#!/usr/bin/env python3
"""TWQ phase-4 post-market high-frequency aggregates.

Sources (verified 2026-12-26, see twq-phase4-assessment.md):
- Futures 1-min bars: TAIFEX OpenAPI TimeAndSalesData (the data.gov.tw
  dataset 20668 "每日期貨每筆成交資料", OGDL-Taiwan-1.0; attribution to
  臺灣期貨交易所 is mandatory). Latest calendar span only, so history
  accumulates from the implementation date; no backfill.
  TX/MTX/TMF near-month contracts are synthesised into 1-minute bars.
  Dates are calendar dates as provided; night session is split at
  midnight (evening / after-midnight segments are labelled).
- Index 5-second card: TWSE OpenAPI MI_5MINS post-market cumulative
  bid/ask/trade statistics (no index value; never presented as a live
  index). Down-sampled to 1-minute points for storage.

Writes data/public/twq-intraday.json (rolling 250 days). Filtered raw
ticks are kept under data/raw/twq/ (private, never committed). A failed
category keeps its previous data and records the error; HTTP 403/429
stops that source. Exit code is always 0.
"""

from __future__ import annotations

import gzip
import json
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "twq"
OUT = ROOT / "data" / "public" / "twq-intraday.json"
META = ROOT / "data" / "public" / "meta.json"
USER_AGENT = "tw-stock-radar-update/0.1 (personal research)"
PRODUCTS = ("TX", "MTX", "TMF")
KEEP_DAYS = 250
ATTRIBUTION = ("資料來源：臺灣期貨交易所「每日期貨每筆成交資料」"
               "（政府資料開放平臺），依政府資料開放授權條款第1版使用")


def fetch(name: str, url: str, timeout: int = 240, attempts: int = 2,
          save_raw: bool = True) -> bytes:
    last = None
    for attempt in range(attempts):
        if attempt:
            time.sleep(20)
        request = urllib.request.Request(
            url, headers={"Accept": "application/json",
                          "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read()
            if save_raw:
                RAW.mkdir(parents=True, exist_ok=True)
                (RAW / f"{name}.gz").write_bytes(
                    gzip.compress(body, compresslevel=6))
            time.sleep(2.0)
            return body
        except urllib.error.HTTPError as error:
            if error.code in (403, 429):
                raise RuntimeError(f"HTTP {error.code}, source stopped") from error
            last = error
        except Exception as error:  # noqa: BLE001
            last = error
    raise RuntimeError(f"fetch failed: {type(last).__name__}: {last}")


def session_of(hhmmss: str) -> str | None:
    """D=day 08:45-13:45, N=night evening 15:00-23:59, A=after midnight."""
    if "084500" <= hhmmss <= "134500":
        return "D"
    if hhmmss >= "150000":
        return "N"
    if hhmmss <= "050000":
        return "A"
    return None


def build_futures(rows: list[dict]) -> dict:
    """Group ticks by calendar date -> product near-month 1-min bars."""
    by_date: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        if row.get("ProductCode") in PRODUCTS and row.get("TradePrice"):
            by_date[row["Date"]].append(row)
    days = {}
    for raw_date, ticks in sorted(by_date.items()):
        iso = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:]}"
        products = {}
        for product in PRODUCTS:
            own = [t for t in ticks if t["ProductCode"] == product]
            if not own:
                continue
            # Near month: earliest monthly contract with real volume
            # (weekly/spread codes contain letters or '/' beyond YYYYMM).
            volumes = Counter()
            for tick in own:
                month = tick["ContractMonth(Week)"]
                if len(month) == 6 and month.isdigit():
                    volumes[month] += float(tick["Volume(Buy+Sell)"] or 0)
            if not volumes:
                continue
            peak = max(volumes.values())
            contract = min(m for m, v in volumes.items() if v >= 0.05 * peak)
            bars: dict[tuple[str, str], list] = {}
            tick_count = 0
            for tick in own:
                if tick["ContractMonth(Week)"] != contract:
                    continue
                session = session_of(tick["TimeOfTrades"])
                if session is None:
                    continue
                price = float(tick["TradePrice"])
                volume = float(tick["Volume(Buy+Sell)"] or 0) / 2
                key = (session, tick["TimeOfTrades"][:4])
                bar = bars.get(key)
                if bar is None:
                    bars[key] = [session, key[1], price, price, price, price,
                                 volume]
                else:
                    bar[3] = max(bar[3], price)
                    bar[4] = min(bar[4], price)
                    bar[5] = price
                    bar[6] += volume
                tick_count += 1
            ordered = sorted(bars.values(),
                             key=lambda b: ("AND".index(b[0]), b[1]))
            for bar in ordered:
                bar[6] = int(bar[6]) if float(bar[6]).is_integer() else bar[6]
            products[product] = {"contract": contract, "ticks": tick_count,
                                 "bars": ordered}
        if products:
            days[iso] = {"date": iso, "products": products}
    return days


def build_index_stats(rows: list[dict], trading_date: str) -> dict:
    """Down-sample cumulative 5-second statistics to 1-minute points."""
    points = []
    for row in rows:
        if not row["Time"].endswith("00"):
            continue
        def num(key):
            value = row.get(key, "")
            return int(value) if str(value).strip().lstrip("-").isdigit() else None
        points.append([row["Time"][:4], num("AccBidOrders"),
                       num("AccAskOrders"), num("AccTransaction"),
                       num("AccTradeVolume"), num("AccTradeValue")])
    final = rows[-1] if rows else {}
    return {
        "date": trading_date,
        "rawPoints": len(rows),
        "points": points,
        "finalTradeVolume": final.get("AccTradeVolume"),
        "finalTradeValueMillion": final.get("AccTradeValue"),
    }


def merge_futures_days(existing: list[dict], new_days: dict) -> list[dict]:
    """Union bars per date/product; same bar keeps the larger-volume version
    (a partial in-session snapshot must not overwrite completed bars)."""
    merged = {day["date"]: day for day in existing}
    for iso, day in new_days.items():
        old = merged.get(iso)
        if old is None:
            merged[iso] = day
            continue
        for product, data in day["products"].items():
            current = old["products"].get(product)
            if current is None or current["contract"] != data["contract"]:
                if current is None:
                    old["products"][product] = data
                continue
            bars = {(b[0], b[1]): b for b in current["bars"]}
            for bar in data["bars"]:
                key = (bar[0], bar[1])
                if key not in bars or bar[6] >= bars[key][6]:
                    bars[key] = bar
            current["bars"] = sorted(
                bars.values(), key=lambda b: ("AND".index(b[0]), b[1]))
            current["ticks"] = max(current["ticks"], data["ticks"])
    return [merged[d] for d in sorted(merged)][-KEEP_DAYS:]


def merge_days(existing: list[dict], new_days: dict, key_count) -> list[dict]:
    merged = {day["date"]: day for day in existing}
    for iso, day in new_days.items():
        old = merged.get(iso)
        # Keep the more complete version (a partial evening snapshot must
        # not overwrite a completed date).
        if old is None or key_count(day) >= key_count(old):
            merged[iso] = day
    return [merged[d] for d in sorted(merged)][-KEEP_DAYS:]


def main() -> int:
    previous = {}
    if OUT.exists():
        try:
            previous = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            previous = {}
    result = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "attribution": ATTRIBUTION,
        "license": "政府資料開放授權條款-第1版 (OGDL-Taiwan-1.0)",
        "accumulationNote": ("期貨 1 分 K 與盤後 5 秒統計自 2026-12-26 起"
                             "逐日累積，官方免費來源僅提供最新一日，不回補歷史"),
        "futures1m": previous.get("futures1m", {"status": "未接", "days": []}),
        "index5s": previous.get("index5s", {"status": "未接", "days": []}),
    }

    try:
        body = fetch("time_and_sales_latest",
                     "https://openapi.taifex.com.tw/v1/TimeAndSalesData",
                     save_raw=False)
        rows = json.loads(body)
        filtered = [r for r in rows if r.get("ProductCode") in PRODUCTS]
        RAW.mkdir(parents=True, exist_ok=True)
        (RAW / "time_and_sales_tx_mtx_tmf.gz").write_bytes(gzip.compress(
            json.dumps(filtered, ensure_ascii=False).encode(), compresslevel=6))
        new_days = build_futures(rows)
        if not new_days:
            raise RuntimeError("no TX/MTX/TMF ticks in response")
        days = merge_futures_days(result["futures1m"].get("days", []), new_days)
        total_bars = sum(len(p["bars"]) for d in days
                         for p in d["products"].values())
        result["futures1m"] = {
            "status": "正常",
            "source": "TAIFEX OpenAPI TimeAndSalesData（OGDL 逐筆合成）",
            "latestDate": days[-1]["date"],
            "accumulationStart": days[0]["date"],
            "dayCount": len(days),
            "totalBars": total_bars,
            "days": days,
        }
    except Exception as error:  # noqa: BLE001
        result["futures1m"]["error"] = str(error)
        if result["futures1m"].get("days"):
            result["futures1m"]["status"] = "沿用上次"
        print(f"futures1m failed: {error}", file=sys.stderr)

    try:
        meta = json.loads(META.read_text(encoding="utf-8"))
        trading_date = meta["latestDate"]
        body = fetch("mi_5mins_latest",
                     "https://openapi.twse.com.tw/v1/exchangeReport/MI_5MINS")
        rows = json.loads(body)
        if len(rows) < 1000:
            raise RuntimeError(f"MI_5MINS rows too few: {len(rows)}")
        day = build_index_stats(rows, trading_date)
        days = merge_days(result["index5s"].get("days", []),
                          {trading_date: day},
                          lambda d: d.get("rawPoints", 0))
        result["index5s"] = {
            "status": "正常",
            "source": "TWSE OpenAPI MI_5MINS 每5秒委託成交統計（盤後彙總，無指數值）",
            "latestDate": days[-1]["date"],
            "accumulationStart": days[0]["date"],
            "dayCount": len(days),
            "totalRawPoints": sum(d["rawPoints"] for d in days),
            "days": days,
        }
    except Exception as error:  # noqa: BLE001
        result["index5s"]["error"] = str(error)
        if result["index5s"].get("days"):
            result["index5s"]["status"] = "沿用上次"
        print(f"index5s failed: {error}", file=sys.stderr)

    OUT.write_text(json.dumps(result, ensure_ascii=False,
                              separators=(",", ":")), encoding="utf-8")
    print("futures1m:", result["futures1m"].get("status"),
          result["futures1m"].get("latestDate"),
          result["futures1m"].get("totalBars"), "bars")
    print("index5s:", result["index5s"].get("status"),
          result["index5s"].get("latestDate"),
          result["index5s"].get("totalRawPoints"), "raw points")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
