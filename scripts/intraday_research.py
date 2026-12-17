#!/usr/bin/env python3
"""Intraday (day-trading) strategy research on 5-minute bars.

Data: Yahoo Finance 5m bars (~60 trading days) for the 80 most liquid
stocks, cached under data/raw/ (private, never committed or redistributed).
Only aggregate statistics are written to data/public/intraday.json.

Rules: signals use completed bars only, entry at next bar open, exit at
close or intraday stop/take-profit. Cost 0.635% round trip (fees, day-trade
tax, slippage estimate). Research only, not investment advice.
"""

from __future__ import annotations

import datetime
import json
import statistics
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "data" / "public"
CACHE = ROOT / "data" / "raw" / "intraday_cache.json"
OUT = PUBLIC / "intraday.json"
COST = 0.00635
TZ = datetime.timezone(datetime.timedelta(hours=8))


def fetch(code: str, market: str) -> dict:
    suffix = ".TW" if market == "TWSE" else ".TWO"
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{code}{suffix}"
           "?interval=5m&range=60d")
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.loads(response.read())
    result = data["chart"]["result"][0]
    quote = result["indicators"]["quote"][0]
    days: dict[str, list] = {}
    for ts, o, h, l, c, v in zip(result["timestamp"], quote["open"],
                                  quote["high"], quote["low"],
                                  quote["close"], quote["volume"]):
        if None in (o, h, l, c):
            continue
        dt = datetime.datetime.fromtimestamp(ts, TZ)
        days.setdefault(dt.date().isoformat(), []).append(
            [dt.hour * 60 + dt.minute, o, h, l, c, v or 0])
    return days


def load_data() -> dict:
    stocks = json.loads((PUBLIC / "stocks.json").read_text(encoding="utf-8"))
    universe = [s for s in stocks
                if s["value"] and s["close"] and s["close"] >= 10][:80]
    cache = {}
    if CACHE.exists():
        cache = json.loads(CACHE.read_text(encoding="utf-8"))
    today = datetime.datetime.now(TZ).date().isoformat()
    if cache.get("_fetched") != today:
        cache = {"_fetched": today}
        for s in universe:
            try:
                cache[s["code"]] = fetch(s["code"], s["market"])
            except Exception as error:  # noqa: BLE001
                print("fetch failed", s["code"], type(error).__name__)
            time.sleep(0.4)
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(cache), encoding="utf-8")
    return {s["code"]: (s, cache[s["code"]])
            for s in universe if s["code"] in cache}


def summarize(daily: dict[str, list[float]]) -> dict | None:
    series = [statistics.fmean(v) for _, v in sorted(daily.items())]
    if not series:
        return None
    equity = peak = 1.0
    max_dd = 0.0
    for w in series:
        equity *= 1 + w
        peak = max(peak, equity)
        max_dd = min(max_dd, equity / peak - 1)
    return {
        "days": len(series),
        "trades": sum(len(v) for v in daily.values()),
        "avgDaily": round(statistics.fmean(series) * 100, 2),
        "winRate": round(sum(w > 0 for w in series) / len(series) * 100),
        "worstDay": round(min(series) * 100, 1),
        "cumulative": round((equity - 1) * 100, 1),
        "maxDrawdown": round(max_dd * 100, 1),
    }


def exit_return(bars, entry_idx, entry, direction, stop=None, take=None):
    """direction +1 long / -1 short. Stop/take as fractions."""
    for b in bars[entry_idx:]:
        if direction > 0:
            if stop and b[3] <= entry * (1 - stop):
                return -stop - COST
            if take and b[2] >= entry * (1 + take):
                return take - COST
        else:
            if stop and b[2] >= entry * (1 + stop):
                return -stop - COST
            if take and b[3] <= entry * (1 - take):
                return take - COST
    return direction * (bars[-1][4] / entry - 1) - COST


def orb(bars, prev, minutes=30, direction=1, stop=None, take=None):
    open_t = bars[0][0]
    rng = [b for b in bars if b[0] < open_t + minutes]
    rest = [b for b in bars if b[0] >= open_t + minutes]
    hi = max(b[2] for b in rng)
    lo = min(b[3] for b in rng)
    for i, b in enumerate(rest):
        triggered = b[4] > hi if direction > 0 else b[4] < lo
        if triggered and i + 1 < len(rest):
            entry = rest[i + 1][1]
            strength = b[4] / hi - 1 if direction > 0 else lo / b[4] - 1
            return strength, exit_return(rest, i + 1, entry, direction, stop, take)
    return None


def vwap_momentum(bars, prev, stop=None, take=None):
    cum_pv = cum_v = 0.0
    for i, b in enumerate(bars):
        cum_pv += (b[2] + b[3] + b[4]) / 3 * b[5]
        cum_v += b[5]
        if b[0] >= 600:
            vwap = cum_pv / cum_v if cum_v else None
            if vwap and b[4] > vwap and b[4] / bars[0][1] - 1 > 0.005 \
                    and i + 1 < len(bars):
                return exit_return(bars, i + 1, bars[i + 1][1], 1, stop, take)
            return None
    return None


def gap_fade_short(bars, prev, stop=None, take=None):
    prev_close = prev[0]
    if bars[0][1] / prev_close - 1 <= 0.02:
        return None
    for i, b in enumerate(bars):
        if b[0] >= 570:
            if b[4] < bars[0][1] and i + 1 < len(bars):
                return exit_return(bars, i + 1, bars[i + 1][1], -1, stop, take)
            return None
    return None


def main() -> None:
    data = load_data()
    market = json.loads((PUBLIC / "market.json").read_text(encoding="utf-8"))["taiex"]
    closes = [x["close"] for x in market]
    regime = {}
    for i, x in enumerate(market):
        if i >= 59:
            regime[x["date"]] = x["close"] >= statistics.fmean(closes[i - 59:i + 1])

    history = {code: json.loads((PUBLIC / "history" / f"{code}.json")
                                 .read_text(encoding="utf-8")) for code in data}

    def prev(code, date):
        h = history[code]
        idx = [i for i, d in enumerate(h["dates"]) if d < date]
        if not idx:
            return None
        i = idx[-1]
        return h["close"][i], h["high"][i]

    # Collect per-strategy trades: {name: {date: [(strength, ret)]}}
    variants = {
        "ORB30 突破做多": lambda b, p: orb(b, p, 30, 1),
        "ORB30 突破做多＋停損2%": lambda b, p: orb(b, p, 30, 1, stop=0.02),
        "ORB30 突破做多＋停損2%停利3%": lambda b, p: orb(b, p, 30, 1, 0.02, 0.03),
        "ORB30 跌破做空": lambda b, p: orb(b, p, 30, -1),
        "VWAP 動能做多": lambda b, p: (0, vwap_momentum(b, p)),
        "VWAP 動能＋停損2%": lambda b, p: (0, vwap_momentum(b, p, stop=0.02)),
        "跳空跌破開盤放空": lambda b, p: (0, gap_fade_short(b, p)),
        "跳空放空＋停損2%": lambda b, p: (0, gap_fade_short(b, p, stop=0.02)),
        "跳空放空＋停損3%停利3%": lambda b, p: (0, gap_fade_short(b, p, 0.03, 0.03)),
    }
    trades = {name: {} for name in variants}
    all_dates = set()
    for code, (_, days) in data.items():
        for date, bars in days.items():
            if len(bars) < 40:
                continue
            p = prev(code, date)
            if not p:
                continue
            all_dates.add(date)
            for name, fn in variants.items():
                result = fn(bars, p)
                if result and result[1] is not None:
                    trades[name].setdefault(date, []).append(result)

    results = []
    for name, by_date in trades.items():
        for scope, keep in (("全部", lambda d: True),
                            ("指數≥MA60", lambda d: regime.get(d) is True),
                            ("指數<MA60", lambda d: regime.get(d) is False)):
            daily = {d: [r for _, r in rows]
                     for d, rows in by_date.items() if keep(d)}
            summary = summarize(daily)
            if summary:
                results.append({"strategy": name, "scope": scope, **summary})
        # Top-5 by breakout strength per day (ORB variants only).
        if name.startswith("ORB30 突破"):
            daily = {d: [r for _, r in sorted(rows, reverse=True)[:5]]
                     for d, rows in by_date.items()}
            summary = summarize(daily)
            if summary:
                results.append({"strategy": name, "scope": "每日相對強勢Top5",
                                **summary})

    dates = sorted(all_dates)
    OUT.write_text(json.dumps({
        "generatedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "period": [dates[0], dates[-1]], "days": len(dates),
        "universe": len(data), "costPct": COST * 100,
        "results": results,
    }, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    for r in results:
        print(f"{r['strategy']:26s} {r['scope']:14s} 天數{r['days']:3d} "
              f"交易{r['trades']:5d} 平均日{r['avgDaily']:6.2f}% "
              f"勝率{r['winRate']:3d}% 最差{r['worstDay']:6.1f}% "
              f"累積{r['cumulative']:7.1f}% 回撤{r['maxDrawdown']:6.1f}%")


if __name__ == "__main__":
    main()
