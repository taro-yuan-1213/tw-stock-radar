#!/usr/bin/env python3
"""Validate TWSE/TPEx official data endpoints for the Taiwan stock radar.

Fetches each endpoint once, saves the raw response for inspection, and prints
a compact summary (status, row count, fields, date values, sample symbols).
It does not print full datasets or personal data from company profiles.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "data" / "raw" / "validation"
RAW_DIR.mkdir(parents=True, exist_ok=True)

ENDPOINTS = [
    # TWSE (listed)
    ("twse_stock_day_all", "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"),
    ("twse_bwibbu_all", "https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL"),
    ("twse_mi_margn", "https://openapi.twse.com.tw/v1/exchangeReport/MI_MARGN"),
    ("twse_mi_index", "https://openapi.twse.com.tw/v1/exchangeReport/MI_INDEX"),
    ("twse_monthly_revenue", "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"),
    ("twse_company_profile", "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"),
    # TPEx (OTC)
    ("tpex_daily_close", "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"),
    ("tpex_peratio", "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis"),
    ("tpex_margin_balance", "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_margin_balance"),
    ("tpex_3insti_daily", "https://www.tpex.org.tw/openapi/v1/tpex_3insti_daily_trading"),
    ("tpex_monthly_revenue", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O"),
    ("tpex_company_profile", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"),
    # TWSE website report for listed institutional flow (not in OpenAPI)
    (
        "twse_t86_20261211",
        "https://www.twse.com.tw/rwd/zh/fund/T86?date=20261211&selectType=ALLBUT0999&response=json",
    ),
]

DATE_KEYS = ("Date", "date", "日期", "資料日期", "出表日期", "年月")
CODE_KEYS = ("Code", "SecuritiesCompanyCode", "公司代號", "證券代號", "股票代號")
NAME_KEYS = ("Name", "CompanyName", "公司名稱", "證券名稱", "股票名稱")
SAMPLE_SYMBOLS = {"2330", "2317", "2454", "6488", "5347", "8069"}


def fetch(url: str) -> tuple[int, bytes, str]:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "tw-stock-radar-validation/0.1 (personal research)",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read(), response.headers.get_content_type()
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers.get_content_type() if error.headers else ""
    except Exception as error:  # noqa: BLE001 - report any fetch failure compactly
        return 0, f"{type(error).__name__}: {error}".encode(), ""


def summarize(name: str, url: str, status: int, body: bytes, content_type: str) -> dict:
    result: dict = {
        "name": name,
        "url": url,
        "status": status,
        "contentType": content_type,
        "bytes": len(body),
    }
    try:
        data = json.loads(body.decode("utf-8-sig"))
    except Exception:
        result["parse"] = "not-json"
        result["preview"] = body[:200].decode("utf-8", "replace")
        return result

    result["parse"] = "json"
    rows = None
    if isinstance(data, list):
        rows = data
        result["topLevel"] = "list"
    elif isinstance(data, dict):
        result["topLevel"] = "dict"
        result["topLevelKeys"] = list(data.keys())[:20]
        # TWSE website reports commonly use data/fields/stat
        for key in ("data", "aaData"):
            if isinstance(data.get(key), list):
                rows = data[key]
                result["rowsKey"] = key
                break
        if "stat" in data:
            result["stat"] = data["stat"]
        if "title" in data:
            result["title"] = data["title"]
        if "date" in data:
            result["reportDate"] = data["date"]
        if isinstance(data.get("fields"), list):
            result["fields"] = data["fields"]

    if rows is None:
        return result

    result["rows"] = len(rows)
    if rows and isinstance(rows[0], dict):
        fields = list(rows[0].keys())
        result["fields"] = fields
        for key in DATE_KEYS:
            if key in fields:
                values = Counter(str(row.get(key)) for row in rows)
                result["dateField"] = key
                result["dateValues"] = values.most_common(5)
                break
        code_key = next((key for key in CODE_KEYS if key in fields), None)
        name_key = next((key for key in NAME_KEYS if key in fields), None)
        if code_key:
            result["codeField"] = code_key
            samples = []
            for row in rows:
                if str(row.get(code_key)).strip() in SAMPLE_SYMBOLS:
                    sample = {"code": str(row.get(code_key)).strip()}
                    if name_key:
                        sample["name"] = row.get(name_key)
                    samples.append(sample)
            result["samples"] = samples
            codes = [str(row.get(code_key)).strip() for row in rows]
            result["uniqueCodes"] = len(set(codes))
            result["duplicateCodes"] = len(codes) - len(set(codes))
    elif rows and isinstance(rows[0], list):
        result["rowWidth"] = len(rows[0])
        samples = [row[:3] for row in rows if row and str(row[0]).strip() in SAMPLE_SYMBOLS]
        result["samples"] = samples
    return result


def main() -> None:
    summaries = []
    for index, (name, url) in enumerate(ENDPOINTS):
        if index:
            time.sleep(1.2)  # be polite; official endpoints are rate-sensitive
        status, body, content_type = fetch(url)
        (RAW_DIR / f"{name}.json").write_bytes(body)
        summary = summarize(name, url, status, body, content_type)
        summaries.append(summary)
        print(
            f"{name}: status={status} bytes={len(body)} "
            f"rows={summary.get('rows', '-')} parse={summary.get('parse')}"
        )

    report_path = ROOT / "docs" / "source-validation.json"
    report_path.write_text(
        json.dumps(summaries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"\nWrote {report_path}")


if __name__ == "__main__":
    main()
