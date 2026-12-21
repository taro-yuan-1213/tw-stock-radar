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

Iteration 2 (2026-12-16): exit rules and holding-period sensitivity.
- Stop-loss / take-profit as resting orders during the 5-day hold:
  checked against each holding day's low/high; gap-through exits at
  that day's open, otherwise at the trigger level. If both trigger
  the same day the stop is assumed first (conservative). Assumes the
  exit is executable; limit-down-locked days would make real stops
  worse than simulated. Early exit leaves cash for the rest of week.
- Holding 3/5/10 trading days on the same weekly signal cohorts.
  10-day cohorts overlap, so only per-cohort statistics are reported
  (no compounded cumulative) for that horizon.
- Paper tracking: each run's candidate lists are kept as a cohort
  (signal date = latest data date) and marked to market on later
  runs; entry is the next trading day's open, planned exit the open
  5 trading days after entry. Research observation only.

Iteration 4 (2026-12-18): parameter robustness, segmented validation,
and the gap-up entry filter proposed in iteration 3.
- Regime-filter window MA20/60/120 compared on the common sample
  where MA120 exists (earlier weeks excluded for all windows).
- Sample split into first/second half; momentum lookback 3/5/10/20/60;
  transaction cost x1/x2/x3. All on Top 5 focus strategies.
- Gap filter: entry-day gap = open(t+1)/close(t)-1. Variants skip
  the slot (cash) or delay entry to t+2 open (exit still t+6 open)
  when the gap exceeds +3/+5/+7%. Plus pooled gap buckets over all
  candidates to check the mechanism, not just the Top 5 outcome.

Iteration 5 (2026-12-19): margin/short factors, monthly-revenue
availability, and position sizing.
- Margin/short balances come from the private raw backfill
  (data/raw/backfill, official TWSE/TPEx reports, never committed);
  only aggregate statistics are published. If the raw data is absent
  (e.g. GitHub Actions), the previous factorStudy block is preserved.
  Signal-day balances are published after that day's close, before
  the t+1 open entry; a 1-day-lagged variant is checked too.
- Factors: margin balance change 5/20d, short balance change 5d,
  short/margin ratio, margin balance vs 20d average volume.
  Pooled quintiles, standalone Top 5, overlays on the focus
  strategies, and a minimum-short-balance sensitivity (small-base
  percentage changes are a known artifact source).
- Monthly revenue: only the latest month's snapshot is available
  from the official open APIs (no point-in-time history), so no
  honest backtest is possible; a descriptive cross-section of the
  current candidates vs the universe is reported instead. Revenue
  for month M is due by the 10th of M+1, so any future factor must
  only use months whose deadline has passed at the signal date.
- Position sizing on Top 5 (with the MA60 filter): equal weight,
  inverse-volatility weights (20d return stdev), volatility-target
  exposure scaling (cap 100%, rest cash), Top 3 / Top 10.

Iteration 6 (2026-12-20): pre-final consolidation. No new factor or
parameter search (iterations 1-5 already covered the regime filter,
exits, day trading, robustness, margin/short, revenue availability
and sizing; 2026-12-20 is a weekend with data through 2026-12-18).
The consolidation block re-states the two formal-simulation
candidate strategies on one comparable basis (full sample with the
MA60 cash filter, invested-week-only split, sample halves, triple
cost) so the 2026-12-21 final delivery can fix the simulation
rules without re-deriving numbers, and lists the operational
details the final rules must pin down (signal weekday anchor vs
the Monday settlement, unfilled limit-up/down handling).

Output: data/public/research.json for research.html.
This is research tooling, not investment advice.
"""

from __future__ import annotations

import bisect
import gzip
import json
import re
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
        "_h": h, "_i": i,
        "code": h["code"], "name": h["name"], "market": h["market"],
        "close": c[i],
        "ret3": c[i] / c[i - 3] - 1,
        "ret5": c[i] / c[i - 5] - 1, "ret10": c[i] / c[i - 10] - 1,
        "ret20": c[i] / c[i - 20] - 1,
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
ZKEYS = ("ret3", "ret5", "ret10", "ret20", "ret60",
         "volratio", "insti_ratio", "ma_align", "above60")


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


def path_return(row: dict, hold: int = 5, stop: float | None = None,
                take: float | None = None) -> float | None:
    """Return from buying at t+1 open, holding `hold` trading days.

    Optional stop-loss / take-profit fractions (e.g. -0.08 / +0.15)
    act as resting orders checked against each holding day's low/high.
    Gap-through exits at that day's open; otherwise at the trigger
    level. Stop wins ties within a day. Cost deducted once.
    """
    h, i = row["_h"], row["_i"]
    o, hi, lo = h["open"], h["high"], h["low"]
    if i + 1 + hold >= len(o) or not o[i + 1]:
        return None
    entry = o[i + 1]
    for d in range(i + 1, i + 1 + hold):
        if not (o[d] and hi[d] and lo[d]):
            return None
        if stop is not None and lo[d] <= entry * (1 + stop):
            return min(o[d], entry * (1 + stop)) / entry - 1 - COST
        if take is not None and hi[d] >= entry * (1 + take):
            return max(o[d], entry * (1 + take)) / entry - 1 - COST
    if not o[i + 1 + hold]:
        return None
    return o[i + 1 + hold] / entry - 1 - COST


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
        ma120 = (statistics.fmean(tclose[i - 119:i + 1])
                 if i >= 119 else None)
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
            "vsMa120": (round((tclose[i] / ma120 - 1) * 100, 2)
                        if ma120 else None),
            "on20": tclose[i] > ma20,
            "on120": (tclose[i] > ma120) if ma120 else None,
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
    ranked_by_strategy = {}
    for name, fn in STRATEGIES.items():
        ranked = []
        for _, rows in by_date:
            z = zscores(rows)
            ranked.append(sorted(rows, key=lambda r: fn(r, z), reverse=True))
        ranked_by_strategy[name] = ranked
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

    # --- Iteration 2: stop-loss / take-profit and holding period ---
    focus = ("短動能 ret5", "動能 ret20", "突破接近60日高", "均線多頭")
    exit_variants = [
        ("無停損停利", None, None), ("停損 -5%", -0.05, None),
        ("停損 -8%", -0.08, None), ("停損 -10%", -0.10, None),
        ("停利 +10%", None, 0.10), ("停利 +15%", None, 0.15),
        ("停利 +20%", None, 0.20), ("停損-8%＋停利+15%", -0.08, 0.15),
        ("停損-5%＋停利+10%", -0.05, 0.10),
    ]

    def cohort_series(name: str, topn: int, **kw) -> list[float]:
        out = []
        for picks in ranked_by_strategy[name]:
            rets = [path_return(p, **kw) for p in picks[:topn]]
            rets = [r for r in rets if r is not None]
            out.append(statistics.fmean(rets) if rets else 0.0)
        return out

    exit_study = []
    for name in focus:
        for topn in (1, 5):
            for label, stop, take in exit_variants:
                weekly = cohort_series(name, topn, hold=5,
                                       stop=stop, take=take)
                exit_study.append({"strategy": name, "topN": topn,
                                   "variant": label, "mode": "all",
                                   **summarize(weekly)})
                exit_study.append({
                    "strategy": name, "topN": topn, "variant": label,
                    "mode": "cashWhenOff",
                    **summarize([w if m else 0.0
                                 for w, m in zip(weekly, on)])})

    holding_study = []
    for name in focus:
        for topn in (1, 5):
            for hold in (3, 5, 10):
                cohorts = []
                for picks in ranked_by_strategy[name]:
                    rets = [path_return(p, hold=hold)
                            for p in picks[:topn]]
                    rets = [r for r in rets if r is not None]
                    if rets:
                        cohorts.append(statistics.fmean(rets))
                stats = summarize(cohorts)
                if hold > 5:  # overlapping cohorts: no compounding claim
                    stats["cumulative"] = None
                    stats["maxDrawdown"] = None
                holding_study.append({"strategy": name, "topN": topn,
                                      "holdDays": hold,
                                      "cohorts": len(cohorts), **stats})

    # --- Iteration 4: robustness, segmentation, gap filter ---
    dates = [d for d, _ in by_date]
    focus5 = {name: series[(name, 5)] for name in focus}
    focus5["對照組（全候選等權）"] = bench_weekly

    # MA-window sensitivity on the common sample where MA120 exists.
    common = [k for k, r in enumerate(regimes) if r["on120"] is not None]
    ma_masks = {
        "無濾網": [True] * len(common),
        "MA20": [regimes[k]["on20"] for k in common],
        "MA60": [regimes[k]["on"] for k in common],
        "MA120": [regimes[k]["on120"] for k in common],
    }
    ma_filter = []
    for name, weekly in focus5.items():
        sub = [weekly[k] for k in common]
        for label, mask in ma_masks.items():
            adj = [w if m else 0.0 for w, m in zip(sub, mask)]
            ma_filter.append({
                "strategy": name, "filter": label,
                "weeks": len(common), "weeksOff": len(common) - sum(mask),
                **summarize(adj)})

    # First/second half of the sample (no parameter chosen on either).
    mid = len(dates) // 2
    halves = []
    for name, weekly in focus5.items():
        for half, idx in ((1, range(0, mid)), (2, range(mid, len(dates)))):
            idx = list(idx)
            for mode in ("all", "cashWhenOff"):
                adj = [weekly[k] if mode == "all" or on[k] else 0.0
                       for k in idx]
                halves.append({
                    "strategy": name, "half": half, "mode": mode,
                    "weeks": len(idx), "weeksOff": sum(not on[k] for k in idx),
                    "period": [dates[idx[0]], dates[idx[-1]]],
                    **summarize(adj)})

    # Momentum lookback sensitivity (Top 5, z-scored ranking).
    lookback = []
    for key in ("ret3", "ret5", "ret10", "ret20", "ret60"):
        weekly = []
        for _, rows in by_date:
            z = zscores(rows)
            picks = sorted(rows, key=lambda r: z[key][r["code"]],
                           reverse=True)[:5]
            weekly.append(statistics.fmean(p["fwd"] for p in picks))
        for mode in ("all", "cashWhenOff"):
            adj = [w if mode == "all" or m else 0.0
                   for w, m in zip(weekly, on)]
            lookback.append({"lookback": key, "mode": mode,
                             **summarize(adj)})

    # Cost sensitivity: fwd already deducts 1x cost; subtract the rest
    # only in invested weeks.
    cost_study = []
    for name in focus:
        weekly = series[(name, 5)]
        for mult in (1, 2, 3):
            for mode in ("all", "cashWhenOff"):
                adj = [(w - (mult - 1) * COST)
                       if mode == "all" or m else 0.0
                       for w, m in zip(weekly, on)]
                cost_study.append({"strategy": name, "costMult": mult,
                                   "mode": mode, **summarize(adj)})

    # Gap-up entry filter on Top 5 slots (skip = cash slot, delay =
    # enter t+2 open, exit still t+6 open).
    def gap_slot_return(row: dict, thr: float, action: str) -> float:
        h, i = row["_h"], row["_i"]
        gap = h["open"][i + 1] / h["close"][i] - 1
        if gap <= thr:
            return row["fwd"]
        if action == "skip":
            return 0.0
        if i + 6 < len(h["open"]) and h["open"][i + 2] and h["open"][i + 6]:
            return h["open"][i + 6] / h["open"][i + 2] - 1 - COST
        return 0.0

    gap_study = []
    for name in focus:
        variants = [("基準（照常進場）", None, None)]
        for thr in (0.03, 0.05, 0.07):
            variants.append((f"跳空>{thr:.0%} 放棄", thr, "skip"))
            variants.append((f"跳空>{thr:.0%} 延後1日", thr, "delay"))
        for label, thr, action in variants:
            weekly, triggered = [], 0
            for picks in ranked_by_strategy[name]:
                slots = []
                for p in picks[:5]:
                    if thr is None:
                        slots.append(p["fwd"])
                    else:
                        gap = (p["_h"]["open"][p["_i"] + 1]
                               / p["_h"]["close"][p["_i"]] - 1)
                        triggered += gap > thr
                        slots.append(gap_slot_return(p, thr, action))
                weekly.append(statistics.fmean(slots))
            for mode in ("all", "cashWhenOff"):
                adj = [w if mode == "all" or m else 0.0
                       for w, m in zip(weekly, on)]
                gap_study.append({
                    "strategy": name, "variant": label, "mode": mode,
                    "triggeredSlots": triggered,
                    "totalSlots": len(by_date) * 5, **summarize(adj)})

    # Mechanism check: pooled entry-day gap buckets over all candidates.
    buckets = [("≤0%", None, 0.0), ("0～3%", 0.0, 0.03),
               ("3～5%", 0.03, 0.05), ("5～7%", 0.05, 0.07),
               (">7%", 0.07, None)]
    gap_buckets = []
    pooled = [(r["_h"]["open"][r["_i"] + 1] / r["_h"]["close"][r["_i"]] - 1,
               r["fwd"]) for _, rows in by_date for r in rows]
    for label, lo, hi in buckets:
        vals = [f for g, f in pooled
                if (lo is None or g > lo) and (hi is None or g <= hi)]
        gap_buckets.append({
            "bucket": label, "count": len(vals),
            "avgFwd": round(statistics.fmean(vals) * 100, 2),
            "medianFwd": round(statistics.median(vals) * 100, 2),
            "winRate": round(sum(v > 0 for v in vals) / len(vals) * 100)})

    robustness = {
        "maFilter": ma_filter,
        "maFilterPeriod": [dates[common[0]], dates[common[-1]]],
        "maFilterWeeks": len(common),
        "halves": halves,
        "lookback": lookback,
        "cost": cost_study,
        "gapStudy": gap_study,
        "gapBuckets": gap_buckets,
    }

    # --- Iteration 5: margin/short factors and position sizing ---
    def load_margin() -> dict:
        """code -> {date: (margin balance lots, short balance lots)}."""
        raw = ROOT / "data" / "raw" / "backfill"
        out: dict = {}
        if not raw.exists():
            return out

        def integer(x):
            try:
                return int(str(x).replace(",", "").strip())
            except (TypeError, ValueError):
                return None

        for folder in sorted(raw.iterdir()):
            if not (folder.is_dir()
                    and re.fullmatch(r"\d{4}-\d{2}-\d{2}", folder.name)):
                continue
            for fname, mi, si, title in (
                    ("twse_margin.json.gz", 6, 12, "融資融券彙總"),
                    ("tpex_margin.json.gz", 6, 14, None)):
                path = folder / fname
                if not path.exists():
                    continue
                data = json.loads(gzip.decompress(path.read_bytes()))
                for table in data.get("tables", []):
                    if title and title not in str(table.get("title", "")):
                        continue
                    for row in table.get("data", []):
                        out.setdefault(str(row[0]).strip(), {})[folder.name] = (
                            integer(row[mi]), integer(row[si]))
                    break
        return out

    margin = load_margin()
    factor_study = None
    if margin:
        for _, rows in by_date:
            for r in rows:
                h, i = r["_h"], r["_i"]
                ms = margin.get(r["code"], {})

                def bal(idx, ms=ms, h=h):
                    return ms.get(h["dates"][idx], (None, None))

                m0, s0 = bal(i)
                m5, s5 = bal(i - 5)
                m20, _ = bal(i - 20)
                m1, _ = bal(i - 1)
                m6, _ = bal(i - 6)
                r["mgn_chg5"] = m0 / m5 - 1 if m0 is not None and m5 else None
                r["mgn_chg20"] = (m0 / m20 - 1
                                  if m0 is not None and m20 else None)
                r["mgn_chg5_lag1"] = (m1 / m6 - 1
                                      if m1 is not None and m6 else None)
                r["short_chg5"] = s0 / s5 - 1 if s0 is not None and s5 else None
                r["short_ratio"] = s0 / m0 if s0 is not None and m0 else None
                r["short_bal"] = s0
                avgvol = statistics.fmean(
                    [x for x in h["volume"][i - 19:i + 1] if x])
                r["mgn_to_vol"] = (m0 * 1000 / avgvol
                                   if m0 is not None and avgvol else None)
                rets = [h["close"][j] / h["close"][j - 1] - 1
                        for j in range(i - 19, i + 1)
                        if h["close"][j] and h["close"][j - 1]]
                r["vol20"] = (statistics.pstdev(rets)
                              if len(rets) >= 15 else None)

        factors = [("mgn_chg5", "融資餘額5日增減率"),
                   ("mgn_chg20", "融資餘額20日增減率"),
                   ("short_chg5", "融券餘額5日增減率"),
                   ("short_ratio", "券資比"),
                   ("mgn_to_vol", "融資餘額／20日均量")]

        def both_modes(weekly):
            return {mode: summarize(
                [w if mode == "all" or m else 0.0
                 for w, m in zip(weekly, on)])
                for mode in ("all", "cashWhenOff")}

        quintiles = []
        for key, label in factors:
            pooled = sorted((r[key], r["fwd"]) for _, rows in by_date
                            for r in rows if r.get(key) is not None)
            n = len(pooled)
            buckets = []
            for q in range(5):
                vals = [f for _, f in pooled[q * n // 5:(q + 1) * n // 5]]
                buckets.append({
                    "quintile": q + 1, "count": len(vals),
                    "avgFwd": round(statistics.fmean(vals) * 100, 2),
                    "winRate": round(
                        sum(v > 0 for v in vals) / len(vals) * 100)})
            quintiles.append({"factor": key, "label": label,
                              "buckets": buckets})

        standalone = []
        for key, label in factors:
            for rev, direction in ((True, "高"), (False, "低")):
                weekly = []
                for _, rows in by_date:
                    cand = [r for r in rows if r.get(key) is not None]
                    picks = sorted(cand, key=lambda r: r[key],
                                   reverse=rev)[:5]
                    weekly.append(statistics.fmean(p["fwd"] for p in picks))
                for mode, stats in both_modes(weekly).items():
                    standalone.append({"factor": key, "label": label,
                                       "direction": direction, "mode": mode,
                                       **stats})

        # Small-base check: short % change from a tiny balance is noise.
        short_sensitivity = []
        for min_bal in (0, 100, 500, 1000):
            weekly = []
            for _, rows in by_date:
                cand = [r for r in rows if r.get("short_chg5") is not None
                        and (r["short_bal"] or 0) >= min_bal]
                picks = sorted(cand, key=lambda r: r["short_chg5"],
                               reverse=True)[:5]
                weekly.append(statistics.fmean(p["fwd"] for p in picks))
            for mode, stats in both_modes(weekly).items():
                short_sensitivity.append({"minShortBal": min_bal,
                                          "mode": mode, **stats})

        def factor_z(rows, key, min_short_bal=0):
            vals = [r[key] for r in rows if r.get(key) is not None]
            mean = statistics.fmean(vals)
            sd = statistics.pstdev(vals) or 1
            return {r["code"]: ((r[key] - mean) / sd
                                if r.get(key) is not None
                                and (r.get("short_bal") or 0) >= min_short_bal
                                else 0.0) for r in rows}

        overlay = []
        for name in ("短動能 ret5", "均線多頭"):
            fn = STRATEGIES[name]
            variants = {"基準 Top 5": [statistics.fmean(
                p["fwd"] for p in picks[:5])
                for picks in ranked_by_strategy[name]]}
            weekly = []
            for (_, rows), picks in zip(by_date, ranked_by_strategy[name]):
                vals = sorted(r["mgn_chg5"] for r in rows
                              if r.get("mgn_chg5") is not None)
                thr = vals[int(len(vals) * 0.75)] if vals else 9e9
                kept = [p for p in picks if p.get("mgn_chg5") is None
                        or p["mgn_chg5"] <= thr][:5]
                weekly.append(statistics.fmean(p["fwd"] for p in kept))
            variants["排除融資增幅前25%"] = weekly
            for label, key, weight, min_bal in (
                    ("複合 -0.5×融資增幅z", "mgn_chg5", -0.5, 0),
                    ("複合 -0.5×融資增幅z（落後1日）", "mgn_chg5_lag1", -0.5, 0),
                    ("複合 +0.5×融券增幅z", "short_chg5", 0.5, 0),
                    ("複合 +0.5×融券增幅z（餘額≥500張）",
                     "short_chg5", 0.5, 500)):
                weekly = []
                for _, rows in by_date:
                    z = zscores(rows)
                    zm = factor_z(rows, key, min_bal)
                    picks = sorted(
                        rows, key=lambda r: fn(r, z) + weight * zm[r["code"]],
                        reverse=True)[:5]
                    weekly.append(statistics.fmean(p["fwd"] for p in picks))
                variants[label] = weekly
            for label, weekly in variants.items():
                for mode, stats in both_modes(weekly).items():
                    overlay.append({"strategy": name, "variant": label,
                                    "mode": mode, **stats})

        sizing = []
        for name in ("短動能 ret5", "均線多頭", "動能 ret20"):
            ranked = ranked_by_strategy[name]
            variants = {}
            variants["等權 Top 5"] = (
                [statistics.fmean(p["fwd"] for p in picks[:5])
                 for picks in ranked], 1.0)
            weekly = []
            for picks in ranked:
                ps = picks[:5]
                w = [1 / (p["vol20"] or 0.03) for p in ps]
                total = sum(w)
                weekly.append(sum(wi / total * p["fwd"]
                                  for wi, p in zip(w, ps)))
            variants["波動度倒數加權 Top 5"] = (weekly, 1.0)
            for target in (0.03, 0.04, 0.05):
                weekly, exposures = [], []
                for picks in ranked:
                    ps = picks[:5]
                    est = (statistics.fmean(p["vol20"] or 0.03 for p in ps)
                           * 5 ** 0.5 * 0.75)
                    exposure = min(1.0, target / est)
                    exposures.append(exposure)
                    weekly.append(exposure
                                  * statistics.fmean(p["fwd"] for p in ps))
                variants[f"波動目標 {target:.0%}（上限100%）"] = (
                    weekly, round(statistics.fmean(exposures), 2))
            for topn in (3, 10):
                variants[f"等權 Top {topn}"] = (
                    [statistics.fmean(p["fwd"] for p in picks[:topn])
                     for picks in ranked], 1.0)
            for label, (weekly, avg_exposure) in variants.items():
                sizing.append({"strategy": name, "variant": label,
                               "avgExposure": avg_exposure,
                               **both_modes(weekly)["cashWhenOff"]})

        total_obs = sum(len(rows) for _, rows in by_date)
        factor_study = {
            "marginCodes": len(margin),
            "coverage": {key: sum(1 for _, rows in by_date for r in rows
                                  if r.get(key) is not None)
                         for key, _ in factors},
            "totalObs": total_obs,
            "quintiles": quintiles,
            "standalone": standalone,
            "shortSensitivity": short_sensitivity,
            "overlay": overlay,
            "sizing": sizing,
        }
    elif OUT.exists():
        # Raw margin data unavailable (e.g. CI): keep the last study.
        factor_study = json.loads(
            OUT.read_text(encoding="utf-8")).get("factorStudy")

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

    # Monthly revenue: latest-month snapshot only (no point-in-time
    # history), so descriptive cross-section only, no backtest claim.
    if factor_study is not None:
        snap = {s["code"]: s for s in json.loads(
            (ROOT / "data" / "public" / "stocks.json")
            .read_text(encoding="utf-8"))}
        yoy = [snap[r["code"]]["revenueYoY"] for r in rows
               if snap.get(r["code"], {}).get("revenueYoY") is not None]
        months = [snap[r["code"]].get("revenueMonth") for r in rows
                  if snap.get(r["code"], {}).get("revenueMonth")]
        factor_study["revenue"] = {
            "month": max(set(months), key=months.count) if months else None,
            "universe": len(rows), "withYoY": len(yoy),
            "medianYoY": round(statistics.median(yoy), 1) if yoy else None,
            "sharePositive": (round(sum(v > 0 for v in yoy)
                                    / len(yoy) * 100) if yoy else None),
            "shareOver20": (round(sum(v > 20 for v in yoy)
                                  / len(yoy) * 100) if yoy else None),
            "candidatesYoY": {
                name: [{"code": p["code"], "name": p["name"],
                        "yoy": (round(snap[p["code"]]["revenueYoY"], 1)
                                if snap.get(p["code"], {})
                                .get("revenueYoY") is not None else None)}
                       for p in picks[:10]]
                for name, picks in candidates.items()},
        }

    regime["current"] = regime_series(stocks, [latest_date])[0]

    # Paper tracking of candidate cohorts (research observation only).
    by_code = {h["code"]: h for h in stocks}
    cohorts: list[dict] = []
    if OUT.exists():
        prev = json.loads(OUT.read_text(encoding="utf-8"))
        cohorts = prev.get("paperTracking", [])
        prev_date = prev.get("latestDate")
        if (prev_date and prev_date != latest_date
                and prev.get("candidates")
                and not any(c["signalDate"] == prev_date for c in cohorts)):
            cohorts.append({
                "signalDate": prev_date,
                "strategies": {name: [{"code": p["code"], "name": p["name"]}
                                      for p in picks[:5]]
                               for name, picks in prev["candidates"].items()},
            })
    if not any(c["signalDate"] == latest_date for c in cohorts):
        cohorts.append({
            "signalDate": latest_date,
            "strategies": {name: [{"code": p["code"], "name": p["name"]}
                                  for p in picks[:5]]
                           for name, picks in candidates.items()},
        })
    for cohort in cohorts:
        for picks in cohort["strategies"].values():
            for p in picks:
                h = by_code.get(p["code"])
                p.update(entryDate=None, entry=None, mark=None,
                         retPct=None, status="待進場")
                if not h:
                    continue
                j = bisect.bisect_right(h["dates"], cohort["signalDate"])
                if j >= len(h["dates"]) or not h["open"][j]:
                    continue
                p["entryDate"], p["entry"] = h["dates"][j], h["open"][j]
                if j + 5 < len(h["dates"]) and h["open"][j + 5]:
                    p["mark"] = h["open"][j + 5]
                    p["status"] = "已結束（持有5日）"
                else:
                    p["mark"] = h["close"][-1]
                    p["status"] = f"持有中（第{len(h['dates']) - j}日）"
                if p["mark"]:
                    p["retPct"] = round(
                        (p["mark"] / p["entry"] - 1 - COST) * 100, 2)
        cohort["avgRetTop5"] = {
            name: (round(statistics.fmean(
                [p["retPct"] for p in picks if p["retPct"] is not None]), 2)
                if any(p["retPct"] is not None for p in picks) else None)
            for name, picks in cohort["strategies"].items()}

    # --- Iteration 6: pre-final consolidation (no new parameters) ---
    # One comparable table for the two formal-simulation candidates:
    # full sample with MA60 cash filter, invested weeks only, halves,
    # and triple cost. Cash weeks count as 0% in the full-sample row,
    # which depresses median/win rate; the invested-only split is the
    # honest per-trade expectancy.
    consolidation = {
        "date": "2026-12-21",
        "status": "最終交付（研究結案）",
        "weeks": len(by_date), "weeksOn": sum(on),
        "weeksOff": len(on) - sum(on),
        "strategies": [],
        # Final simulation rules fixed 2026-12-21; the weekly paper
        # portfolio schedule follows these verbatim and must not
        # change them after the fact.
        "finalRules": [
            "訊號錨點：每週最後一個交易日（通常週五）收盤選股，次一"
            "交易日（通常週一）開盤進場，持有 5 個交易日，再下一個"
            "週一開盤出場、當晚 21:00 結算。回測訊號錨定週一，模擬"
            "錨點提前一個交易日以對齊週一結算；持有結構相同，"
            "錨點差異未經回測驗證，事後不得更改。",
            "漲停鎖死買不到：該檔部位留現金、不遞補；跌停鎖死賣不掉："
            "順延至下一個可成交開盤出場並在交易明細註記。回測假設"
            "開盤必成交，此為未回測的執行假設。",
            "股票池含 ETF，與回測一致（上市櫃普通股與 ETF、收盤 "
            "≥10 元、20 日均成交金額 ≥5,000 萬、近 61 日收盤完整）。",
            "兩策略分開模擬：短動能 ret5 Top 5 與均線多頭 Top 5，"
            "等權各 20%，訊號日加權指數低於 MA60 整週持有現金，"
            "無停損停利／跳空／融資濾網，來回成本 0.585%，"
            "現金收益計 0%。各策略假設資金 NT$1,000,000、起始淨值 "
            "100，2026-12-21 21:00 啟動，首個訊號日 2026-12-25。",
        ],
    }
    for name in ("短動能 ret5", "均線多頭"):
        full = next(r for r in filtered if r["strategy"] == name
                    and r["topN"] == 5 and r["mode"] == "cashWhenOff")
        invested = regime["splitTop5"][name]["on"]
        half_rows = [r for r in halves if r["strategy"] == name
                     and r["mode"] == "cashWhenOff"]
        triple = next(r for r in cost_study if r["strategy"] == name
                      and r["costMult"] == 3
                      and r["mode"] == "cashWhenOff")
        consolidation["strategies"].append({
            "strategy": name, "topN": 5, "mode": "cashWhenOff",
            "full": {k: full[k] for k in (
                "avgWeekly", "medianWeekly", "winRate", "weeksOver10",
                "weeksOver20", "worstWeek", "cumulative",
                "maxDrawdown")},
            "investedOnly": invested,
            "halvesAvgWeekly": [r["avgWeekly"] for r in half_rows],
            "tripleCostAvgWeekly": triple["avgWeekly"],
        })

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
        "exitStudy": exit_study,
        "holdingStudy": holding_study,
        "robustness": robustness,
        "factorStudy": factor_study,
        "candidates": candidates,
        "paperTracking": cohorts,
        "consolidation": consolidation,
    }, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"weeks={len(by_date)} period={ref['dates'][rebalance[0]]}..{ref['dates'][rebalance[-1]]}")


if __name__ == "__main__":
    main()
