#!/usr/bin/env python3
"""Weekly stock-selection strategy research backtest.

Method (v0, 2026-12-14):
- Universe: listed/OTC common stocks + ETFs with >=120 days history,
  close >= NT$10, 20-day average traded value >= NT$50M.
- Signals computed at day t close; buy at t+1 open, sell at t+6 open
  (5 trading days held). Round-trip cost 0.585% deducted.
- Rebalance every 5 trading days, equal weight Top N.
- Raw (unadjusted) prices; ex-dividend gaps are a known limitation.

Iteration 1 (2026-12-15): market-regime filter.
- Regime at signal day t: TAIEX close vs its 60-day moving average,
  plus breadth (advancers share that day; share of stocks above
  their own MA60). All computed from data up to t only.
- Variants per strategy: always invested / cash when regime off /
  half exposure when regime off. Cash weeks earn 0%.

Output: data/public/research.json for research.html.
This is research tooling, not investment advice.
"""

from __future__ import annotations

import bisect
import json
import statistics
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HISTORY = ROOT / "data" / "public" / "history"
OUT = ROOT / "data" / "public" / "research.json"
COST = 0.00585


def features(h: dict, i: int) -> dict | None:
    c, v, val, tot = h["close"], h["volume"], h["value"], h["total"]
    if i < 60 or not c[i] or c[i] < 10:
        return None
    if any(x is None for x in c[i - 60:i + 1]):
        return None
    avgval = statistics.fmean([x for x in val[i - 19:i + 1] if x])
    if avgval < 50_000_000:
        return None
    ma20 = statistics.fmean(c[i - 19:i + 1])
    ma60 = statistics.fmean(c[i - 59:i + 1])
    vol_base = statistics.fmean([x for x in v[i - 20:i] if x])
    insti5 = sum(x or 0 for x in tot[i - 4:i + 1])
    streak = 0
    for x in reversed(tot[:i + 1]):
        if x and x > 0:
            streak += 1
        else:
            break
    fwd = None
    if i + 6 < len(c) and h["open"][i + 1] and h["open"][i + 6]:
        fwd = h["open"][i + 6] / h["open"][i + 1] - 1 - COST
    return {
        "code": h["code"], "name": h["name"], "market": h["market"],
        "close": c[i],
        "ret5": c[i] / c[i - 5] - 1, "ret20": c[i] / c[i - 20] - 1,
        "ret60": c[i] / c[i - 60] - 1,
        "volratio": (v[i] / vol_base) if v[i] and vol_base else 0,
        "insti_ratio": insti5 * c[i] / (avgval * 5) if avgval else 0,
        "streak": streak, "above60": c[i] / ma60 - 1,
        "ma_align": ma20 / ma60 - 1,
        "near_high": c[i] / max(c[i - 59:i + 1]),
        "fwd": fwd,
    }


STRATEGIES = {
    "短動能 ret5": lambda r, z: z["ret5"][r["code"]],
    "動能 ret20": lambda r, z: z["ret20"][r["code"]],
    "突破接近60日高": lambda r, z: r["near_high"],
    "均線多頭": lambda r, z: z["ma_align"][r["code"]] + z["above60"][r["code"]],
    "法人連買": lambda r, z: r["streak"],
    "法人買超強度": lambda r, z: z["insti_ratio"][r["code"]],
    "量比": lambda r, z: z["volratio"][r["code"]],
    "複合:動能+量+法人": lambda r, z: z["ret20"][r["code"]] + z["volratio"][r["code"]] + z["insti_ratio"][r["code"]],
    "反轉:跌深": lambda r, z: -z["ret20"][r["code"]],
}
ZKEYS = ("ret5", "ret20", "volratio", "insti_ratio", "ma_align", "above60")


def zscores(rows: list[dict]) -> dict:
    result = {}
    for key in ZKEYS:
        vals = [r[key] for r in rows]
        mean = statistics.fmean(vals)
        sd = statistics.pstdev(vals) or 1
        result[key] = {r["code"]: (r[key] - mean) / sd for r in rows}
    return result


def summarize(weekly: list[float]) -> dict:
    equity = peak = 1.0
    max_dd = 0.0
    for w in weekly:
        equity *= 1 + w
        peak = max(peak, equity)
        max_dd = min(max_dd, equity / peak - 1)
    return {
        "avgWeekly": round(statistics.fmean(weekly) * 100, 2),
        "medianWeekly": round(statistics.median(weekly) * 100, 2),
        "winRate": round(sum(w > 0 for w in weekly) / len(weekly) * 100),
        "weeksOver10": sum(w > 0.1 for w in weekly),
        "weeksOver20": sum(w > 0.2 for w in weekly),
        "worstWeek": round(min(weekly) * 100, 1),
        "cumulative": round((equity - 1) * 100, 1),
        "maxDrawdown": round(max_dd * 100, 1),
    }


def regime_series(stocks: list[dict], dates: list[str]) -> list[dict]:
    """Market regime at each signal date, using data up to that date only."""
    taiex = json.loads((ROOT / "data" / "public" / "market.json")
                       .read_text(encoding="utf-8"))["taiex"]
    tdates = [x["date"] for x in taiex]
    tclose = [x["close"] for x in taiex]
    out = []
    for d in dates:
        i = bisect.bisect_left(tdates, d)
        assert i < len(tdates) and tdates[i] == d, f"no TAIEX for {d}"
        ma60 = statistics.fmean(tclose[i - 59:i + 1])
        ma20 = statistics.fmean(tclose[i - 19:i + 1])
        adv = tot = above = atot = 0
        for h in stocks:
            j = bisect.bisect_left(h["dates"], d)
            if j >= len(h["dates"]) or h["dates"][j] != d or j == 0:
                continue
            c = h["close"]
            if c[j] and c[j - 1]:
                tot += 1
                adv += c[j] > c[j - 1]
            if j >= 59 and all(x for x in c[j - 59:j + 1]):
                atot += 1
                above += c[j] > statistics.fmean(c[j - 59:j + 1])
        out.append({
            "date": d, "taiex": tclose[i],
            "vsMa60": round((tclose[i] / ma60 - 1) * 100, 2),
            "vsMa20": round((tclose[i] / ma20 - 1) * 100, 2),
            "advancersPct": round(adv / tot * 100, 1) if tot else None,
            "aboveMa60Pct": round(above / atot * 100, 1) if atot else None,
            "on": tclose[i] > ma60,
        })
    return out


def main() -> None:
    stocks = []
    for path in HISTORY.glob("*.json"):
        h = json.loads(path.read_text(encoding="utf-8"))
        if len(h["dates"]) >= 120:
            stocks.append(h)
    ref = next(h for h in stocks if h["code"] == "2330")
    rebalance = list(range(60, len(ref["dates"]) - 6, 5))

    by_date = []
    for ri in rebalance:
        d = ref["dates"][ri]
        rows = []
        for h in stocks:
            i = bisect.bisect_left(h["dates"], d)
            if i < len(h["dates"]) and h["dates"][i] == d:
                f = features(h, i)
                if f and f["fwd"] is not None:
                    rows.append(f)
        by_date.append((d, rows))

    # Weekly return series per strategy / TopN (reused by regime analysis).
    series = {}
    for name, fn in STRATEGIES.items():
        ranked = []
        for _, rows in by_date:
            z = zscores(rows)
            ranked.append(sorted(rows, key=lambda r: fn(r, z), reverse=True))
        for topn in (1, 3, 5, 10):
            series[(name, topn)] = [
                statistics.fmean(p["fwd"] for p in picks[:topn])
                for picks in ranked]
    results = [{"strategy": name, "topN": topn, **summarize(weekly)}
               for (name, topn), weekly in series.items()]
    bench_weekly = [statistics.fmean(r["fwd"] for r in rows)
                    for _, rows in by_date]
    benchmark = summarize(bench_weekly)

    # --- Iteration 1: market-regime filter (TAIEX vs MA60) ---
    regimes = regime_series(stocks, [d for d, _ in by_date])
    on = [r["on"] for r in regimes]

    def split(weekly: list[float]) -> dict:
        return {
            "on": {"weeks": sum(on), **summarize(
                [w for w, m in zip(weekly, on) if m])},
            "off": {"weeks": len(on) - sum(on), **summarize(
                [w for w, m in zip(weekly, on) if not m])},
        }

    filtered = []
    for (name, topn), weekly in series.items():
        for mode, adj in (
                ("all", weekly),
                ("cashWhenOff", [w if m else 0.0
                                 for w, m in zip(weekly, on)]),
                ("halfWhenOff", [w if m else w / 2
                                 for w, m in zip(weekly, on)])):
            filtered.append({"strategy": name, "topN": topn, "mode": mode,
                             **summarize(adj)})
    # Breadth check: does advancers share / above-MA60 share split returns?
    breadth = {}
    for key in ("advancersPct", "aboveMa60Pct"):
        mask = [r[key] is not None and r[key] >= 50 for r in regimes]
        breadth[key] = {
            "weeksHigh": sum(mask), "weeksLow": len(mask) - sum(mask),
            "benchmarkHigh": summarize(
                [w for w, m in zip(bench_weekly, mask) if m]),
            "benchmarkLow": summarize(
                [w for w, m in zip(bench_weekly, mask) if not m]),
        }
    regime = {
        "weeksOn": sum(on), "weeksOff": len(on) - sum(on),
        "benchmarkSplit": split(bench_weekly),
        "splitTop5": {name: split(series[(name, 5)]) for name in STRATEGIES},
        "filtered": filtered,
        "breadth": breadth,
        "history": regimes,
    }

    # Current candidates from the two most promising signals (research only).
    latest_date = ref["dates"][-1]
    rows = []
    for h in stocks:
        i = bisect.bisect_left(h["dates"], latest_date)
        if i < len(h["dates"]) and h["dates"][i] == latest_date:
            f = features(h, i)
            if f:
                rows.append(f)
    z = zscores(rows)
    candidates = {}
    for name in ("短動能 ret5", "突破接近60日高", "均線多頭"):
        fn = STRATEGIES[name]
        picks = sorted(rows, key=lambda r: fn(r, z), reverse=True)[:10]
        candidates[name] = [{
            "code": p["code"], "name": p["name"], "market": p["market"],
            "close": p["close"], "ret5": round(p["ret5"] * 100, 1),
            "ret20": round(p["ret20"] * 100, 1),
            "nearHigh": round(p["near_high"] * 100, 1),
            "volRatio": round(p["volratio"], 2), "streak": p["streak"],
        } for p in picks]

    regime["current"] = regime_series(stocks, [latest_date])[0]

    OUT.write_text(json.dumps({
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "latestDate": latest_date,
        "period": [ref["dates"][rebalance[0]], ref["dates"][rebalance[-1]]],
        "weeks": len(by_date),
        "avgCandidates": round(statistics.fmean(len(r) for _, r in by_date)),
        "costPct": COST * 100,
        "benchmark": benchmark,
        "results": results,
        "regime": regime,
        "candidates": candidates,
    }, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"weeks={len(by_date)} period={ref['dates'][rebalance[0]]}..{ref['dates'][rebalance[-1]]}")


if __name__ == "__main__":
    main()
