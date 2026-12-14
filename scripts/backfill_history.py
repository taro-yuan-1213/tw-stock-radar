#!/usr/bin/env python3
"""Backfill ~250 trading days of TWSE/TPEx official daily reports.

Design:
- One thread per host (TWSE, TPEx); requests to the same host are sequential
  with a polite delay. Hosts run in parallel with each other.
- Raw responses are stored gzipped under data/raw/backfill/YYYY-MM-DD/.
- Every completed dataset is recorded in data/raw/backfill/manifest.jsonl.
- Re-running resumes: existing valid files are skipped.
- HTTP 403/429 stops that host immediately (no bypass attempts).
- Transient 5xx/network errors retry up to 3 times with backoff.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import threading
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "data" / "raw" / "backfill"
RAW_DIR.mkdir(parents=True, exist_ok=True)
MANIFEST = RAW_DIR / "manifest.jsonl"
PROGRESS = RAW_DIR / "progress.json"

END_DATE = date(2026, 12, 11)  # latest trading day verified on 2026-12-14
TARGET_TRADING_DAYS = 250
MAX_WEEKDAYS = 300
DELAY_SECONDS = 2.5
USER_AGENT = "tw-stock-radar-backfill/0.1 (personal research)"

manifest_lock = threading.Lock()
progress: dict = {}
progress_lock = threading.Lock()


def roc(d: date) -> str:
    return f"{d.year - 1911}/{d.month:02d}/{d.day:02d}"


def datasets_for(host: str, d: date) -> list[tuple[str, str]]:
    ymd = d.strftime("%Y%m%d")
    slash = d.strftime("%Y/%m/%d")
    if host == "twse":
        return [
            ("twse_mi_index", f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={ymd}&type=ALLBUT0999&response=json"),
            ("twse_t86", f"https://www.twse.com.tw/rwd/zh/fund/T86?date={ymd}&selectType=ALLBUT0999&response=json"),
            ("twse_margin", f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date={ymd}&selectType=ALL&response=json"),
            ("twse_bwibbu", f"https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d?date={ymd}&selectType=ALL&response=json"),
        ]
    return [
        ("tpex_daily_quotes", f"https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date={slash}&response=json"),
        ("tpex_insti", f"https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php?l=zh-tw&o=json&se=EW&t=D&d={roc(d)}&s=0,asc"),
        ("tpex_margin", f"https://www.tpex.org.tw/web/stock/margin_trading/margin_balance/margin_bal_result.php?l=zh-tw&o=json&d={roc(d)}&s=0,asc,0"),
        ("tpex_valuation", f"https://www.tpex.org.tw/www/zh-tw/afterTrading/peQryDate?date={slash}&response=json"),
    ]


def main_rows(data: object) -> int:
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        if isinstance(data.get("data"), list):
            return len(data["data"])
        if isinstance(data.get("tables"), list):
            return max(
                (len(t["data"]) for t in data["tables"] if isinstance(t, dict) and isinstance(t.get("data"), list)),
                default=0,
            )
    return 0


def record(entry: dict) -> None:
    with manifest_lock:
        with MANIFEST.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def set_progress(host: str, **fields: object) -> None:
    with progress_lock:
        progress.setdefault(host, {}).update(fields)
        progress[host]["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        PROGRESS.write_text(json.dumps(progress, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class HostStopped(Exception):
    pass


def fetch(url: str) -> tuple[int, bytes]:
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": USER_AGENT}
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()
    except Exception as error:  # noqa: BLE001
        return 0, f"{type(error).__name__}: {error}".encode()


def fetch_dataset(host: str, name: str, url: str, d: date) -> tuple[str, bool]:
    """Return (result, fetched). Result is 'ok', 'holiday', or 'failed'.

    fetched=False means a valid cached file was reused, so no polite delay
    is needed. Raise HostStopped on 403/429.
    """
    path = RAW_DIR / d.isoformat() / f"{name}.json.gz"
    nodata_marker = RAW_DIR / d.isoformat() / f"{name}.nodata"
    if nodata_marker.exists():
        return "holiday", False
    if path.exists() and path.stat().st_size > 0:
        try:
            data = json.loads(gzip.decompress(path.read_bytes()))
            if main_rows(data) > 0:
                return "ok", False
        except Exception:
            pass  # corrupt/partial file: refetch

    server_error = False
    for attempt in range(1, 5):
        if attempt > 1:
            time.sleep([0, 10, 30, 60][attempt - 1])
        status, body = fetch(url)
        if status in (403, 429):
            record({"host": host, "dataset": name, "date": d.isoformat(),
                    "status": status, "result": "stopped-rate-limit"})
            raise HostStopped(f"{host} HTTP {status} on {name} {d}")
        if status == 200:
            try:
                data = json.loads(body.decode("utf-8-sig"))
            except Exception:
                data = None
            if data is not None:
                rows = main_rows(data)
                stat = str(data.get("stat", "")).lower() if isinstance(data, dict) else ""
                resp_date = str(data.get("date", "")) if isinstance(data, dict) else ""
                if rows > 0 and stat in ("ok", "") and (not resp_date or resp_date == d.strftime("%Y%m%d")):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = path.with_suffix(".tmp")
                    tmp.write_bytes(gzip.compress(body, compresslevel=6))
                    tmp.rename(path)
                    record({"host": host, "dataset": name, "date": d.isoformat(),
                            "status": status, "result": "ok", "rows": rows,
                            "bytes": len(body),
                            "sha256": hashlib.sha256(body).hexdigest()})
                    return "ok", True
                if rows == 0 or stat not in ("ok", ""):
                    nodata_marker.parent.mkdir(parents=True, exist_ok=True)
                    nodata_marker.write_text(stat + "\n", encoding="utf-8")
                    record({"host": host, "dataset": name, "date": d.isoformat(),
                            "status": status, "result": "no-data", "stat": stat, "rows": rows})
                    return "holiday", True
        if status == 0 or status >= 500:
            server_error = True
        record({"host": host, "dataset": name, "date": d.isoformat(),
                "status": status, "result": "retry", "attempt": attempt})
    if server_error:
        # Official site/network is unhealthy. Pause this host instead of
        # burning through dates; the monitor resumes from checkpoint later.
        record({"host": host, "dataset": name, "date": d.isoformat(), "result": "paused"})
        return "paused", True
    record({"host": host, "dataset": name, "date": d.isoformat(), "result": "failed"})
    return "failed", True


def run_host(host: str) -> None:
    trading_days = 0
    failures: list[str] = []
    d = END_DATE
    weekdays_seen = 0
    try:
        while trading_days < TARGET_TRADING_DAYS and weekdays_seen < MAX_WEEKDAYS:
            if d.weekday() < 5:
                weekdays_seen += 1
                datasets = datasets_for(host, d)
                first_name, first_url = datasets[0]
                result, fetched = fetch_dataset(host, first_name, first_url, d)
                if fetched:
                    time.sleep(DELAY_SECONDS)
                if result == "ok":
                    trading_days += 1
                    for name, url in datasets[1:]:
                        r, fetched = fetch_dataset(host, name, url, d)
                        if r == "paused":
                            set_progress(host, tradingDays=trading_days,
                                         currentDate=d.isoformat(),
                                         failures=failures, state="paused")
                            print(f"[{host}] paused at {d} {name}: server/network errors",
                                  flush=True)
                            return
                        if r != "ok":
                            failures.append(f"{d} {name}: {r}")
                        if fetched:
                            time.sleep(DELAY_SECONDS)
                elif result == "paused":
                    set_progress(host, tradingDays=trading_days, currentDate=d.isoformat(),
                                 failures=failures, state="paused")
                    print(f"[{host}] paused at {d}: server/network errors; "
                          f"trading days {trading_days}/{TARGET_TRADING_DAYS}", flush=True)
                    return
                elif result == "failed":
                    failures.append(f"{d} {first_name}: failed")
                set_progress(host, tradingDays=trading_days, currentDate=d.isoformat(),
                             failures=failures[-20:], state="running")
                print(f"[{host}] {d} -> {result}; trading days {trading_days}/{TARGET_TRADING_DAYS}",
                      flush=True)
            d -= timedelta(days=1)
        set_progress(host, tradingDays=trading_days, state="done", failures=failures)
        print(f"[{host}] done: {trading_days} trading days, {len(failures)} failures", flush=True)
    except HostStopped as error:
        set_progress(host, tradingDays=trading_days, state="stopped", error=str(error),
                     failures=failures)
        print(f"[{host}] STOPPED: {error}", flush=True)


def main() -> None:
    threads = [threading.Thread(target=run_host, args=(host,), name=host)
               for host in ("twse", "tpex")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    print("backfill finished", flush=True)


if __name__ == "__main__":
    main()
