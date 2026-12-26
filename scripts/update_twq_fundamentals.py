#!/usr/bin/env python3
"""TWQ phase-3 fundamentals: monthly-revenue history + quarterly statements.

Sources (official, verified 2026-12-26):
- Monthly revenue history: MOPS static monthly files
  https://mopsov.twse.com.tw/nas/t21/{sii,otc}/t21sc03_{rocYear}_{month}_0.html
  (Big5 HTML, one file per market per month; revenue in NT$ thousands).
  Latest announced month is detected via TWSE OpenAPI t187ap05_L.
  Note: a month's revenue is announced by the 10th of the following month,
  so the series must not be treated as known during the revenue month.
- Quarterly statements: TWSE OpenAPI t187ap06_L_{ci,basi,bd,fh,ins,mim}
  (income) + t187ap07_L_* (balance sheet), TPEx equivalents
  mopsfin_t187ap06_O_* / mopsfin_t187ap07_O_*. Only the latest quarter is
  published; Q1-Q3 figures are year-to-date cumulative, Q4 is full year.

Writes data/public/twq-fundamentals.json. The published JSON doubles as the
accumulation store: each run reads the previous file, fetches only missing
revenue months (first run backfills 24) and refetches statements only when
the quarter changes, so daily runs are cheap and unchanged data is not
rewritten. Raw responses stay under data/raw/twq/ (private, never
committed). Failures keep previous data and record the error; HTTP 403/429
stops that source. Exit code is always 0.
"""

from __future__ import annotations

import gzip
import html as html_mod
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from normalize import integer, num  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "twq"
OUT = ROOT / "data" / "public" / "twq-fundamentals.json"
USER_AGENT = "tw-stock-radar-update/0.1 (personal research)"
MONTHS_KEPT = 24


def fetch(name: str, url: str, timeout: int = 60, attempts: int = 3) -> bytes:
    last = None
    for attempt in range(attempts):
        if attempt:
            time.sleep([0, 10, 30][attempt])
        request = urllib.request.Request(
            url, headers={"Accept": "application/json,text/html",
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


def month_range(end_roc: int, end_month: int, count: int) -> list[str]:
    """['2024-12', ..., '2026-11'] ending at ROC year/month, oldest first."""
    total = (end_roc + 1911) * 12 + (end_month - 1)
    out = []
    for t in range(total - count + 1, total + 1):
        out.append(f"{t // 12}-{t % 12 + 1:02d}")
    return out


def parse_mops_revenue(body: bytes) -> dict[str, list]:
    """code -> [revenue(千元), momPct, yoyPct] from one MOPS monthly file."""
    text = body.decode("big5", errors="replace")
    stocks = {}
    for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S | re.I):
        cells = [html_mod.unescape(re.sub(r"<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>",
                                     row_html, re.S | re.I)]
        if len(cells) < 7 or not re.fullmatch(r"\d{4,6}[A-Z]?", cells[0]):
            continue
        rev = integer(cells[2])
        if rev is None:
            continue
        stocks[cells[0]] = [rev, num(cells[5]), num(cells[6])]
    return stocks


def revenue_history(previous: dict) -> dict:
    rows = fetch_json("twse_t187ap05",
                      "https://openapi.twse.com.tw/v1/opendata/t187ap05_L")
    if not rows:
        raise RuntimeError("t187ap05_L empty")
    ym = str(rows[0]["資料年月"])  # e.g. 11511
    months = month_range(int(ym[:3]), int(ym[3:]), MONTHS_KEPT)
    prev_months = previous.get("months", [])
    prev_stocks = previous.get("stocks", {})
    # Reuse already-stored months; fetch only the missing ones.
    series: dict[str, dict[str, list]] = {}
    for code, entry in prev_stocks.items():
        for i, m in enumerate(prev_months):
            if m in months and entry["rev"][i] is not None:
                series.setdefault(code, {})[m] = [entry["rev"][i],
                                                  entry["mom"][i],
                                                  entry["yoy"][i]]
    have = {m for per in series.values() for m in per}
    missing = [m for m in months if m not in have]
    errors = []
    for m in missing:
        roc, mon = int(m[:4]) - 1911, int(m[5:])
        for market in ("sii", "otc"):
            try:
                body = fetch(f"mops_rev_{market}_{roc}_{mon}",
                             "https://mopsov.twse.com.tw/nas/t21/"
                             f"{market}/t21sc03_{roc}_{mon}_0.html")
                parsed = parse_mops_revenue(body)
                if len(parsed) < 100:
                    raise RuntimeError(f"only {len(parsed)} rows parsed")
                for code, values in parsed.items():
                    series.setdefault(code, {})[m] = values
                print("revenue", m, market, len(parsed))
            except Exception as error:  # noqa: BLE001
                errors.append(f"{m} {market}: {error}")
                print("revenue", m, market, "FAILED", error)
    stocks = {}
    for code, per in series.items():
        stocks[code] = {
            "rev": [per.get(m, [None])[0] for m in months],
            "mom": [round(per[m][1], 2) if m in per and per[m][1] is not None
                    else None for m in months],
            "yoy": [round(per[m][2], 2) if m in per and per[m][2] is not None
                    else None for m in months],
        }
    latest_count = sum(1 for s in stocks.values() if s["rev"][-1] is not None)
    result = {
        "latestMonth": months[-1], "months": months, "count": latest_count,
        "source": "MOPS 公開資訊觀測站月營收彙總（上市 sii／上櫃 otc）",
        "note": "營收單位千元；當月營收於次月 10 日前公告，序列供查詢，"
                "回測使用時須以公告時點為準，避免未來函數",
        "stocks": stocks,
    }
    if errors:
        result["errors"] = errors
    return result


# Income-statement field candidates per industry type (first match wins).
INCOME_FIELDS = {
    "revenue": ["營業收入", "收益", "收入"],
    "grossProfit": ["營業毛利（毛損）淨額", "營業毛利（毛損）"],
    "operatingIncome": ["營業利益（損失）", "營業利益"],
    "pretaxIncome": ["稅前淨利（淨損）", "繼續營業單位稅前淨利（淨損）",
                     "繼續營業單位稅前損益", "繼續營業單位稅前純益（純損）"],
    "netIncome": ["本期淨利（淨損）", "本期純益（純損）",
                  "繼續營業單位本期淨利（淨損）",
                  "繼續營業單位本期稅後淨利（淨損）",
                  "繼續營業單位本期純益（純損）"],
    "eps": ["基本每股盈餘（元）"],
}
BALANCE_FIELDS = {
    "totalAssets": ["資產總計", "資產總額"],
    "totalLiabilities": ["負債總計", "負債總額"],
    "totalEquity": ["權益總計", "權益總額"],
    "bookValuePerShare": ["每股參考淨值"],
}
INDUSTRIES = ["ci", "basi", "bd", "fh", "ins", "mim"]


def pick(row: dict, candidates: list[str]):
    for key in candidates:
        if key in row and str(row[key]).strip() not in ("", "--", "-"):
            return num(row[key])
    return None


def quarter_label(row: dict) -> str:
    year = row.get("年度") or row.get("Year")
    season = row.get("季別") or row.get("Season")
    return f"{int(year) + 1911}Q{season}"


def financials(previous: dict) -> dict:
    # Detect current quarter cheaply from the general-industry endpoint.
    probe = fetch_json("twse_t187ap06_ci",
                       "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci")
    if not probe:
        raise RuntimeError("t187ap06_L_ci empty")
    quarter = quarter_label(probe[0])
    if previous.get("quarter") == quarter and previous.get("stocks"):
        print("financials unchanged", quarter)
        return previous
    stocks: dict[str, dict] = {}
    errors = []

    def absorb(rows, fields):
        for row in rows:
            code = str(row.get("公司代號") or
                       row.get("SecuritiesCompanyCode") or "").strip()
            if not code:
                continue
            entry = stocks.setdefault(code, {})
            for out_key, candidates in fields.items():
                value = pick(row, candidates)
                if value is not None:
                    entry[out_key] = value

    absorb(probe, INCOME_FIELDS)
    for ind in INDUSTRIES:
        for kind, fields in (("06", INCOME_FIELDS), ("07", BALANCE_FIELDS)):
            for market, url in (
                    ("twse", "https://openapi.twse.com.tw/v1/opendata/"
                             f"t187ap{kind}_L_{ind}"),
                    ("tpex", "https://www.tpex.org.tw/openapi/v1/"
                             f"mopsfin_t187ap{kind}_O_{ind}")):
                if ind == "ci" and kind == "06" and market == "twse":
                    continue  # probe already absorbed
                try:
                    rows = fetch_json(f"{market}_t187ap{kind}_{ind}", url)
                    absorb(rows, fields)
                    print("financials", market, kind, ind, len(rows))
                except Exception as error:  # noqa: BLE001
                    errors.append(f"{market} t187ap{kind}_{ind}: {error}")
                    print("financials", market, kind, ind, "FAILED", error)
    stocks = {c: s for c, s in stocks.items() if s}
    result = {
        "quarter": quarter, "count": len(stocks),
        "source": "TWSE／TPEx OpenAPI 綜合損益表 t187ap06＋資產負債表 t187ap07"
                  "（一般業／銀行／證券期貨／金控／保險／異業）",
        "note": "金額單位千元；Q1-Q3 為年初至該季累計數，Q4 為全年數；"
                "金融業無營業收入/毛利科目，以淨收益等對應欄位呈現，缺漏為 —",
        "stocks": stocks,
    }
    if errors:
        result["errors"] = errors
    return result


def main() -> int:
    previous = {}
    if OUT.exists():
        try:
            previous = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            previous = {}
    out = {"generatedAt": previous.get("generatedAt")}
    changed = False
    for key, job in (("monthlyRevenue", revenue_history),
                     ("quarterlyFinancials", financials)):
        try:
            result = job(previous.get(key, {}))
            result["status"] = "正常"
        except Exception as error:  # noqa: BLE001
            print(key, "FAILED", error)
            if key in previous:
                result = dict(previous[key])
                result["status"] = "沿用上次"
                result["error"] = str(error)
            else:
                result = {"status": "未接", "error": str(error)}
        out[key] = result
        if result != previous.get(key):
            changed = True
    if not changed and OUT.exists():
        print("fundamentals unchanged, not rewriting")
        return 0
    out["generatedAt"] = datetime.now(timezone.utc).isoformat()
    OUT.write_text(json.dumps(out, ensure_ascii=False,
                              separators=(",", ":")), encoding="utf-8")
    print("wrote", OUT, OUT.stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
