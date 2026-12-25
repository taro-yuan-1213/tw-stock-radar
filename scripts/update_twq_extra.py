#!/usr/bin/env python3
"""TWQ phase-2 extra categories: foreign holding, SBL balance, day trading,
TDCC shareholding dispersion, TX futures, futures institutional open interest.

Sources (all official, verified 2026-12-26):
- TWSE MI_QFIIS / TWT93U / TWTB4U (date-parameterised JSON reports)
- TPEx insti/qfii, margin/sbl (date-parameterised), openapi
  tpex_intraday_trading_statistics (market-level day trading only)
- TDCC opendata getOD.ashx?id=1-5 (weekly dispersion CSV, latest week)
- TAIFEX openapi DailyMarketReportFut and
  MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsBytheDate
  (latest trading day only)

Writes data/public/twq-extra.json with per-category latestDate/count/source/
summary plus compact per-stock fields for the query page. Raw responses are
kept under data/raw/twq/ (private, never committed). A failed category keeps
its previous data and records the error; HTTP 403/429 stops that source.
Exit code is always 0 so it never blocks the daily update or deployment.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from normalize import integer, num  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "twq"
OUT = ROOT / "data" / "public" / "twq-extra.json"
USER_AGENT = "tw-stock-radar-update/0.1 (personal research)"


def fetch(name: str, url: str, timeout: int = 60, attempts: int = 3) -> bytes:
    """Fetch with bounded retries; raise on 403/429 or repeated failure."""
    last = None
    for attempt in range(attempts):
        if attempt:
            time.sleep([0, 10, 30][attempt])
        request = urllib.request.Request(
            url, headers={"Accept": "application/json",
                          "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read()
            RAW.mkdir(parents=True, exist_ok=True)
            (RAW / f"{name}.gz").write_bytes(gzip.compress(body, compresslevel=6))
            time.sleep(2.0)
            return body
        except urllib.error.HTTPError as error:
            if error.code in (403, 429):
                raise RuntimeError(f"HTTP {error.code}, source stopped") from error
            last = error
        except Exception as error:  # noqa: BLE001
            last = error
    raise RuntimeError(f"fetch failed: {type(last).__name__}: {last}")


def fetch_json(name: str, url: str):
    return json.loads(fetch(name, url).decode("utf-8-sig"))


def roc_to_iso(value: str) -> str:
    """1151224 or 115/12/24 -> 2026-12-24."""
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    if len(digits) == 7:
        return f"{int(digits[:3]) + 1911}-{digits[3:5]}-{digits[5:]}"
    return str(value)


def ymd_to_iso(value: str) -> str:
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
    return str(value)


def pct_num(value) -> float | None:
    return num(str(value).replace("%", "")) if value is not None else None


def foreign_holding(day: date) -> dict:
    stocks = {}
    ymd = day.strftime("%Y%m%d")
    data = fetch_json("twse_qfiis",
                      "https://www.twse.com.tw/rwd/zh/fund/MI_QFIIS"
                      f"?date={ymd}&selectType=ALLBUT0999&response=json")
    if str(data.get("stat", "")).lower() != "ok" or not data.get("data"):
        raise RuntimeError(f"TWSE MI_QFIIS stat={data.get('stat')}")
    for row in data["data"]:
        stocks[str(row[0]).strip()] = {"ratio": num(row[7]),
                                       "shares": integer(row[5])}
    twse_count = len(stocks)
    data = fetch_json("tpex_qfii",
                      "https://www.tpex.org.tw/www/zh-tw/insti/qfii"
                      f"?date={day:%Y/%m/%d}&response=json")
    tables = data.get("tables") or []
    if not tables or not tables[0].get("data"):
        raise RuntimeError("TPEx qfii empty")
    for row in tables[0]["data"]:
        stocks[str(row[1]).strip()] = {"ratio": pct_num(row[7]),
                                       "shares": integer(row[5])}
    top = max(stocks.items(), key=lambda kv: kv[1]["ratio"] or 0)
    return {"latestDate": day.isoformat(), "count": len(stocks),
            "source": "TWSE MI_QFIIS／TPEx 僑外資持股排行",
            "summary": {"twse": twse_count, "tpex": len(stocks) - twse_count,
                        "topCode": top[0], "topRatio": top[1]["ratio"]},
            "stocks": stocks}


def sbl_balance(day: date) -> dict:
    stocks = {}
    ymd = day.strftime("%Y%m%d")
    data = fetch_json("twse_twt93u",
                      "https://www.twse.com.tw/rwd/zh/marginTrading/TWT93U"
                      f"?date={ymd}&response=json")
    if str(data.get("stat", "")).lower() != "ok" or not data.get("data"):
        raise RuntimeError(f"TWSE TWT93U stat={data.get('stat')}")
    # Fields: 融券 group idx2-7, 借券賣出 group idx8-13 (當日餘額 idx12).
    for row in data["data"]:
        stocks[str(row[0]).strip()] = {"balance": integer(row[12]),
                                       "shortBalance": integer(row[6])}
    twse_count = len(stocks)
    data = fetch_json("tpex_sbl",
                      "https://www.tpex.org.tw/www/zh-tw/margin/sbl"
                      f"?date={day:%Y/%m/%d}&response=json")
    tables = data.get("tables") or []
    if not tables or not tables[0].get("data"):
        raise RuntimeError("TPEx sbl empty")
    for row in tables[0]["data"]:
        stocks[str(row[0]).strip()] = {"balance": integer(row[12]),
                                       "shortBalance": integer(row[6])}
    total = sum(s["balance"] or 0 for s in stocks.values())
    return {"latestDate": day.isoformat(), "count": len(stocks),
            "source": "TWSE TWT93U／TPEx 信用額度總量管制餘額表",
            "summary": {"twse": twse_count, "tpex": len(stocks) - twse_count,
                        "totalBalanceShares": total},
            "stocks": stocks}


def day_trading(day: date) -> dict:
    ymd = day.strftime("%Y%m%d")
    data = fetch_json("twse_twtb4u",
                      "https://www.twse.com.tw/rwd/zh/dayTrading/TWTB4U"
                      f"?date={ymd}&selectType=All&response=json")
    tables = data.get("tables") or []
    if len(tables) < 2 or not tables[1].get("data"):
        raise RuntimeError(f"TWSE TWTB4U stat={data.get('stat')}")
    market = tables[0]["data"][0]
    stocks = {}
    for row in tables[1]["data"]:
        stocks[str(row[0]).strip()] = {"volume": integer(row[3]),
                                       "buyValue": integer(row[4]),
                                       "sellValue": integer(row[5])}
    summary = {"twseVolume": integer(market[0]),
               "twseVolumePct": num(market[1]),
               "twseBuyValue": integer(market[2]),
               "twseBuyValuePct": num(market[3])}
    note = "上市個股當沖量值；上櫃僅市場彙總（官方 OpenAPI 無個股明細）"
    try:
        rows = fetch_json(
            "tpex_daytrade",
            "https://www.tpex.org.tw/openapi/v1/tpex_intraday_trading_statistics")
        latest = max(rows, key=lambda r: str(r.get("Date", "")))
        summary["tpexDate"] = roc_to_iso(latest["Date"])
        summary["tpexVolume"] = integer(latest.get("DayTradingVolume"))
        summary["tpexVolumePct"] = pct_num(latest.get("DayTradingVolumeOfTheMarket"))
        summary["tpexBuyValue"] = integer(latest.get("DayTradingValueOfBuys"))
        summary["tpexBuyValuePct"] = pct_num(latest.get("DayTradingValueOfBuyOfTheMarket"))
    except Exception as error:  # noqa: BLE001
        note += f"；上櫃彙總本次抓取失敗（{error}）"
    return {"latestDate": day.isoformat(), "count": len(stocks),
            "source": "TWSE TWTB4U／TPEx 現股當沖交易統計",
            "summary": summary, "note": note, "stocks": stocks}


def tdcc_dispersion() -> dict:
    body = fetch("tdcc_1_5", "https://opendata.tdcc.com.tw/getOD.ashx?id=1-5",
                 timeout=120, attempts=2)
    rows = list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"))))
    if not rows:
        raise RuntimeError("TDCC empty")
    latest = max(r["資料日期"] for r in rows)
    stocks = {}
    for row in rows:
        if row["資料日期"] != latest:
            continue
        code = row["證券代號"].strip()
        level = row["持股分級"].strip()
        entry = stocks.setdefault(code, {"holders": None, "bigHolderPct": None})
        if level == "17":  # 合計
            entry["holders"] = integer(row["人數"])
        elif level == "15":  # 1,000,001 股以上（千張大戶）
            entry["bigHolderPct"] = num(row["占集保庫存數比例%"])
    stocks = {c: s for c, s in stocks.items() if s["holders"] is not None}
    return {"latestDate": ymd_to_iso(latest), "count": len(stocks),
            "source": "TDCC 集保戶股權分散表（每週）",
            "summary": {"rows": len(rows)},
            "note": "bigHolderPct 為持股分級 15（千張以上）占集保庫存比例",
            "stocks": stocks}


def tx_futures() -> dict:
    rows = fetch_json("taifex_fut",
                      "https://openapi.taifex.com.tw/v1/DailyMarketReportFut")
    tx = [r for r in rows if r.get("Contract") == "TX"
          and r.get("TradingSession") == "一般"
          and "/" not in str(r.get("ContractMonth(Week)", ""))]
    if not tx:
        raise RuntimeError("TAIFEX TX empty")
    contracts = [{"month": r["ContractMonth(Week)"], "open": num(r["Open"]),
                  "high": num(r["High"]), "low": num(r["Low"]),
                  "last": num(r["Last"]), "change": num(r["Change"]),
                  "changePct": pct_num(r["%"]), "volume": integer(r["Volume"]),
                  "settlement": num(r["SettlementPrice"]),
                  "openInterest": integer(r["OpenInterest"])}
                 for r in sorted(tx, key=lambda r: r["ContractMonth(Week)"])]
    return {"latestDate": ymd_to_iso(tx[0]["Date"]), "count": len(contracts),
            "source": "TAIFEX OpenAPI 期貨每日交易行情（一般交易時段）",
            "summary": {"frontMonth": contracts[0]["month"],
                        "frontLast": contracts[0]["last"],
                        "frontVolume": contracts[0]["volume"],
                        "frontOpenInterest": contracts[0]["openInterest"]},
            "contracts": contracts}


def futures_oi() -> dict:
    rows = fetch_json(
        "taifex_oi",
        "https://openapi.taifex.com.tw/v1/"
        "MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsBytheDate")
    tx = [r for r in rows if r.get("ContractCode") == "臺股期貨"]
    if not tx:
        raise RuntimeError("TAIFEX institutional OI empty")
    items = [{"item": r["Item"],
              "oiLong": integer(r["OpenInterest(Long)"]),
              "oiShort": integer(r["OpenInterest(Short)"]),
              "oiNet": integer(r["OpenInterest(Net)"]),
              "tradeNet": integer(r["TradingVolume(Net)"])} for r in tx]
    foreign = next((i for i in items if "外資" in i["item"]), {})
    return {"latestDate": ymd_to_iso(tx[0]["Date"]), "count": len(items),
            "source": "TAIFEX OpenAPI 三大法人期貨交易與未平倉（臺股期貨）",
            "summary": {"foreignOiNet": foreign.get("oiNet")},
            "items": items}


def main() -> int:
    meta = json.loads((ROOT / "data" / "public" / "meta.json")
                      .read_text(encoding="utf-8"))
    day = date.fromisoformat(meta["latestDate"])
    previous = {}
    if OUT.exists():
        try:
            previous = json.loads(OUT.read_text(encoding="utf-8")) \
                .get("categories", {})
        except Exception:  # noqa: BLE001
            previous = {}
    jobs = [("foreignHolding", lambda: foreign_holding(day)),
            ("sbl", lambda: sbl_balance(day)),
            ("dayTrading", lambda: day_trading(day)),
            ("tdcc", tdcc_dispersion),
            ("txFutures", tx_futures),
            ("futuresOI", futures_oi)]
    categories = {}
    for key, job in jobs:
        try:
            result = job()
            result["status"] = "正常"
            categories[key] = result
            print(key, "ok", result["latestDate"], result["count"])
        except Exception as error:  # noqa: BLE001
            print(key, "FAILED", error)
            if key in previous:
                kept = dict(previous[key])
                kept["status"] = "沿用上次"
                kept["error"] = str(error)
                categories[key] = kept
            else:
                categories[key] = {"status": "未接", "error": str(error)}
    OUT.write_text(json.dumps(
        {"generatedAt": datetime.now(timezone.utc).isoformat(),
         "categories": categories}, ensure_ascii=False,
         separators=(",", ":")), encoding="utf-8")
    print("wrote", OUT, OUT.stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
