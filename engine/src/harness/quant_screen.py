"""Stage 0 - the free quantitative screen. No LLM calls.

  python -m harness.quant_screen [--limit N] [--tickers A,B] [--workers 6]

Runs over the universe and produces three scores per name:

  composite    "is there a live, under-resolved debate here?" - the street
               disagrees with itself (estimate and target dispersion), the tape
               moved hard, something non-routine happened, revisions and price
               disagree, coverage is thin. Direction-agnostic; it decides which
               names get the paid LLM screen.
  long_setup   evidence pointing up: positive revision breadth, price lagging
               upward revisions, cheap on EV/EBITDA and FCF yield within the run,
               insider buying in size.
  short_setup  evidence pointing down: negative revision breadth, price ahead of
               falling estimates, expensive, insider selling - discounted when
               the stock has ALREADY fallen hard (the 2026 audit: the old screen
               surfaced names after a crash and the loop then shorted them).

Names below the liquidity floor (config.MIN_ADV_USD average daily dollar
volume) are ineligible. Every feature is None when its source did not return
it; nothing is invented. Scores are cross-sectional percentile ranks over the
names in the run, so a --tickers subset ranks against itself only. The weights
are hand-set priors, not fitted to returns: there is no backtest yet.

Outputs (run directory):
  quant_screen.tsv             ranked summary
  quant_screen.json            full rows
and per-ticker features in the shared cache (reused if < 24h old).
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import threading
import time
import traceback
from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from urllib.parse import quote

import config
from harness import altdata as A
from harness import sources as S
from harness import universe as U
from harness.sources import EDGAR, HTTP

QS_DIR = config.SHARED_DIR / "quant_screen"
QS_TSV = config.DATA_DIR / "quant_screen.tsv"
QS_JSON = config.DATA_DIR / "quant_screen.json"
CACHE_MAX_AGE_H = 24.0
VERSION = 3

# 8-K items that are routine for every issuer and carry no special signal.
ROUTINE_8K_ITEMS = {"2.02", "7.01", "9.01", "5.07"}
# Non-routine items worth naming in a flag (deals, impairments, restatements,
# auditor changes, delisting notices, material agreements).
MATERIAL_8K_ITEMS = {"1.01", "1.02", "1.03", "1.05", "2.01", "2.03", "2.04", "2.05", "2.06",
                     "3.01", "3.03", "4.01", "4.02", "5.01"}

# Score a component gets when its inputs are missing: a mild penalty (below the
# 0.5 median), never zero, so a data gap does not bury an otherwise live name.
MISSING_PCTILE = 0.4

# Composite weights. Each component is a 0-1 score (percentile rank, or a rule
# for event-type signals); the composite is the weighted mean.
WEIGHTS = {
    # Street disagrees with itself on next-FY EPS: the classic "debate exists" tell.
    "eps_dispersion": 0.10,
    # Same for next-FY revenue; rarer and more telling because revenue is easier to model.
    "rev_dispersion": 0.05,
    # Price targets spread wide relative to the mean: no agreed valuation anchor.
    "target_dispersion": 0.05,
    # Large move vs SPY over 3m/12m or a deep drawdown: something happened that may be mis-digested.
    "dislocation": 0.09,
    # Big abnormal return and/or volume spike on the last earnings print: a fresh, possibly over-reacted event.
    "earnings_reaction": 0.08,
    # Short interest rising vs the prior reading: positioning is moving, a debate is forming.
    "short_interest_rising": 0.05,
    # Non-routine 8-K items in the last 90 days (deals, exec changes, impairments): undigested corporate events.
    "nonroutine_8k": 0.08,
    # Open-market insider buying, weighted by dollars and number of buyers.
    "insider_buying": 0.07,
    # Fewer covering analysts: under-coverage is where incomplete information survives longest.
    "under_coverage": 0.06,
    # Estimates in motion (size of the 90-day revision) and breadth of revisions (up vs down analysts).
    "eps_revision_abs": 0.05,
    "revision_breadth_abs": 0.07,
    # Estimates moving one way while the stock moves the other: the market is not believing the numbers.
    "revision_price_divergence": 0.10,
    # Valuation at an extreme of the run (very cheap or very expensive on EV/EBITDA and FCF yield).
    "valuation_extreme": 0.08,
    # Recent upgrades / downgrades / initiations: the sell-side is re-forming its view.
    "rating_activity": 0.03,
    # Short interest level (% float / days to cover): an existing crowded case to argue with or against.
    "short_interest_level": 0.04,
}
assert abs(sum(WEIGHTS.values()) - 1.0) < 1e-9


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _num(x):
    """Finite float or None."""
    if x is None or isinstance(x, bool):
        return None
    try:
        v = float(str(x).replace(",", "")) if isinstance(x, str) else float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _r(x, nd=4):
    return None if x is None else round(x, nd)


def _yahoo_symbol(t: str) -> str:
    return t.upper().replace(".", "-")


def _nasdaq_symbol(t: str) -> str:
    return t.upper().replace("-", ".")


def _raw_quote_summary(ticker: str) -> dict:
    """The raw quoteSummary blob behind A.yahoo_estimates, read back from the
    HTTP disk cache (same URL, so normally no extra request). yahoo_estimates
    drops epsTrend/epsRevisions and truncates the rating history; both are
    needed here."""
    crumb = A._yahoo_crumb()  # noqa: SLF001
    if not crumb:
        return {}
    mods = ("financialData,earningsTrend,calendarEvents,recommendationTrend,defaultKeyStatistics,"
            "earningsHistory,upgradeDowngradeHistory,indexTrend")
    url = (f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{quote(ticker)}"
           f"?modules={mods}&crumb={quote(crumb)}")
    try:
        d = HTTP.get_json(url, ttl_hours=6, check_robots=False)
    except Exception:  # noqa: BLE001
        return {}
    return (d.get("quoteSummary", {}).get("result") or [{}])[0] or {}


def _rv(node):
    return _num(node.get("raw")) if isinstance(node, dict) else _num(node)


# ---------------------------------------------------------------------------
# feature groups - each fills `f` and appends to `errs`, never raises
# ---------------------------------------------------------------------------
def _estimates_features(t: str, f: dict, errs: list, today: date) -> None:
    ys = _yahoo_symbol(t)
    est = A.yahoo_estimates(ys)
    if est.get("error"):
        errs.append(f"yahoo_estimates: {est['error']}")
        return
    pt = est.get("price_targets") or {}
    price = _num((est.get("current") or {}).get("price"))
    mean, hi, lo = _num(pt.get("mean")), _num(pt.get("high")), _num(pt.get("low"))
    f["analyst_count"] = _num(pt.get("n_analysts"))
    if mean and price:
        f["target_gap"] = _r(mean / price - 1)
    if mean and hi is not None and lo is not None and (f["analyst_count"] or 0) >= 2:
        f["target_dispersion"] = _r((hi - lo) / abs(mean))

    trend = {x.get("period"): x for x in est.get("estimates") or []}
    fy = trend.get("+1y") if (trend.get("+1y") or {}).get("eps_avg") is not None else trend.get("0y")
    if fy:
        f["est_period"] = fy.get("period")
        m, h, l_, n = (_num(fy.get("eps_avg")), _num(fy.get("eps_high")), _num(fy.get("eps_low")),
                       _num(fy.get("eps_n_analysts")))
        if m is not None and h is not None and l_ is not None and (n or 0) >= 3:
            # Floor the denominator: (high-low)/|mean| explodes for near-zero EPS
            # and would rank every breakeven company as "maximum debate".
            f["eps_dispersion"] = _r((h - l_) / max(abs(m), 0.5))
        m, h, l_, n = (_num(fy.get("rev_avg")), _num(fy.get("rev_high")), _num(fy.get("rev_low")),
                       _num(fy.get("rev_n_analysts")))
        if m and h is not None and l_ is not None and (n or 0) >= 3:
            f["rev_dispersion"] = _r((h - l_) / abs(m))
        if f.get("analyst_count") is None:
            f["analyst_count"] = _num(fy.get("eps_n_analysts"))

    rt = next((x for x in est.get("recommendation_trend") or [] if x.get("period") == "0m"), None)
    if rt:
        b = (_num(rt.get("strongBuy")) or 0) + (_num(rt.get("buy")) or 0)
        h = _num(rt.get("hold")) or 0
        s = (_num(rt.get("sell")) or 0) + (_num(rt.get("strongSell")) or 0)
        tot = b + h + s
        if tot:
            f["rating_buy_pct"], f["rating_hold_pct"], f["rating_sell_pct"] = _r(b / tot, 3), _r(h / tot, 3), _r(s / tot, 3)

    fut = sorted(d for d in est.get("earnings_dates") or [] if d and d >= today.isoformat())
    if fut:
        try:
            f["next_earnings"] = fut[0]
            f["days_to_next_earnings"] = (date.fromisoformat(fut[0][:10]) - today).days
        except ValueError:
            pass

    ks = est.get("key_stats") or {}
    cur = est.get("current") or {}
    ev_e = _num(ks.get("enterpriseToEbitda"))
    f["ev_ebitda"] = _r(ev_e, 2) if ev_e is not None and 0 < ev_e < 200 else None
    f["forward_pe"] = _r(_num(ks.get("forwardPE")), 2)
    fcf = _num(cur.get("fcf"))
    sh_out, px_now = _num(ks.get("sharesOutstanding")), _num(cur.get("price"))
    if fcf is not None and sh_out and px_now:
        f["fcf_yield"] = _r(fcf / (sh_out * px_now))
    spf = _num(ks.get("shortPercentOfFloat"))
    f["si_pct_float"] = _r(spf)
    f["days_to_cover"] = _num(ks.get("shortRatio"))
    sh, shp = _num(ks.get("sharesShort")), _num(ks.get("sharesShortPriorMonth"))
    if sh is not None and shp:
        f["si_change"] = _r(sh / shp - 1)
        f["si_change_src"] = "yahoo_vs_prior_month"

    # Fields yahoo_estimates drops: EPS trend (revisions) and the full rating history.
    raw = _raw_quote_summary(ys)
    if not raw:
        errs.append("yahoo raw quoteSummary unavailable (no revision trend / rating history)")
        return
    for x in (raw.get("earningsTrend") or {}).get("trend") or []:
        if x.get("period") != f.get("est_period"):
            continue
        et = x.get("epsTrend") or {}
        cur, d30, d90 = _rv(et.get("current")), _rv(et.get("30daysAgo")), _rv(et.get("90daysAgo"))
        if cur is not None and d30:
            f["eps_revision_30d"] = _r(cur / d30 - 1) if abs(d30) > 0.05 else None
        if cur is not None and d90:
            f["eps_revision_90d"] = _r(cur / d90 - 1) if abs(d90) > 0.05 else None
        er = x.get("epsRevisions") or {}
        f["eps_revisions_up_30d"] = _rv(er.get("upLast30days"))
        f["eps_revisions_down_30d"] = _rv(er.get("downLast30days"))
        upn, dnn = f["eps_revisions_up_30d"], f["eps_revisions_down_30d"]
        if upn is not None and dnn is not None and (f.get("analyst_count") or 0) >= 3:
            f["revision_breadth"] = _r((upn - dnn) / max(1.0, f["analyst_count"]), 3)
    cutoff = time.time() - 90 * 86400
    up = down = init = notes = 0
    hist = (raw.get("upgradeDowngradeHistory") or {}).get("history") or []
    for u in hist:
        ts = u.get("epochGradeDate")
        if not isinstance(ts, (int, float)) or ts < cutoff:
            continue
        a = (u.get("action") or "").lower()
        if a == "up":
            up += 1
        elif a == "down":
            down += 1
        elif a == "init":
            init += 1
        else:
            notes += 1
    if hist:
        f["upgrades_90d"], f["downgrades_90d"], f["initiations_90d"] = up, down, init
        f["rating_changes_90d"] = up + down + init
        f["target_notes_90d"] = notes


def _short_interest_features(t: str, f: dict, errs: list) -> None:
    """Nasdaq exchange short interest (Nasdaq-listed names only); Yahoo key
    stats, filled in _estimates_features, are the fallback for NYSE names."""
    si = A.nasdaq_short_interest(_nasdaq_symbol(t))
    rows = si.get("rows") or []
    if si.get("error") or len(rows) < 2:
        return
    cur, prev = _num(rows[0].get("interest")), _num(rows[1].get("interest"))
    if cur is not None and prev:
        f["si_change"] = _r(cur / prev - 1)
        f["si_change_src"] = f"nasdaq {rows[1].get('settlementDate')} -> {rows[0].get('settlementDate')}"
    if len(rows) >= 7:
        old = _num(rows[6].get("interest"))
        if cur is not None and old:
            f["si_change_3m"] = _r(cur / old - 1)
    dtc = _num(rows[0].get("daysToCover"))
    if dtc is not None:
        f["days_to_cover"] = _r(dtc, 2)
    f["si_shares"] = cur


def _price_features(t: str, f: dict, errs: list, spy_rows: list, cik: int) -> None:
    px = A.yahoo_prices(_yahoo_symbol(t), "2y")
    rows = px.get("rows") or []
    if px.get("error") or len(rows) < 30:
        errs.append(f"yahoo_prices: {px.get('error') or f'only {len(rows)} rows'}")
        return
    st = S.price_stats(rows, spy_rows)
    for k in ("ret_1m", "ret_3m", "ret_12m"):
        f[k] = st.get(k)
    f["drawdown_52w"] = st.get("drawdown_from_52w_high")
    if st.get("ret_12m") is not None and st.get("ret_1m") is not None:
        f["mom_12_1"] = _r((1 + st["ret_12m"]) / (1 + st["ret_1m"]) - 1)
    vols = [r.get("volume") or 0 for r in rows[-63:]]
    closes = [r["close"] for r in rows[-63:]]
    if vols and closes:
        f["adv_usd"] = round(sum(v * c for v, c in zip(vols, closes)) / len(vols))
    f["rel_3m_vs_spy"] = st.get("rel_3m_vs_bench")
    f["rel_12m_vs_spy"] = st.get("rel_12m_vs_bench")
    spy = {r["date"]: r["close"] for r in spy_rows}
    if len(rows) > 21 and rows[-22]["date"] in spy and rows[-1]["date"] in spy:
        f["rel_1m_vs_spy"] = _r((rows[-1]["close"] / rows[-22]["close"])
                                / (spy[rows[-1]["date"]] / spy[rows[-22]["date"]]) - 1)

    # Earnings-day reaction: 8-K item 2.02 filing dates, two-day window
    # (close before the filing day -> close the day after) so both pre-open
    # and after-close releases are captured; abnormal = vs SPY over the same window.
    try:
        eks = [x for x in EDGAR.filings(cik, forms=["8-K"], limit=80,
                                        since=(date.today() - timedelta(days=400)).isoformat())
               if "2.02" in (x.items or "").split(",")]
    except Exception as e:  # noqa: BLE001
        errs.append(f"8-K 2.02 dates: {type(e).__name__}: {e}")
        return
    dates = [r["date"] for r in rows]
    reactions = []
    for fl in eks[:4]:
        i = bisect_left(dates, fl.filed)
        if i < 22 or i + 1 >= len(rows):
            continue
        p0, p1 = rows[i - 1], rows[i + 1]
        if p0["date"] not in spy or p1["date"] not in spy:
            continue
        abn = (p1["close"] / p0["close"]) / (spy[p1["date"]] / spy[p0["date"]]) - 1
        base = [r["volume"] for r in rows[i - 21:i - 1] if r.get("volume")]
        med = statistics.median(base) if base else None
        vm = (max(rows[i].get("volume") or 0, rows[i + 1].get("volume") or 0) / med) if med else None
        reactions.append({"filed": fl.filed, "abn": abn, "vol_mult": vm})
    if reactions:
        last = reactions[0]
        f["last_earnings_8k"] = last["filed"]
        f["earnings_abn_return"] = _r(last["abn"])
        f["earnings_vol_multiple"] = _r(last["vol_mult"], 2)
        f["max_abs_earnings_abn_4q"] = _r(max(abs(x["abn"]) for x in reactions))
        f["days_since_last_earnings"] = (date.today() - date.fromisoformat(last["filed"])).days
    if eks and f.get("days_to_next_earnings") is None:
        # Yahoo had no future date: estimate one quarter after the last
        # 2.02 filing. Kept in its own field; only the catalyst score uses it.
        nxt = date.fromisoformat(eks[0].filed) + timedelta(days=91)
        while nxt < date.today():
            nxt += timedelta(days=91)
        f["days_to_next_earnings_est"] = (nxt - date.today()).days


def _edgar_features(cik: int, f: dict, errs: list) -> None:
    since = (date.today() - timedelta(days=90)).isoformat()
    try:
        eks = EDGAR.filings(cik, forms=["8-K", "8-K/A"], limit=60, since=since)
        items = []
        for x in eks:
            items += [i.strip() for i in (x.items or "").split(",") if i.strip()]
        nonroutine = [i for i in items if i not in ROUTINE_8K_ITEMS]
        f["nonroutine_8k_items_90d"] = len(nonroutine)
        f["nonroutine_8k_item_list"] = sorted(set(nonroutine))
        f["material_8k_items_90d"] = sorted({i for i in nonroutine if i in MATERIAL_8K_ITEMS})
    except Exception as e:  # noqa: BLE001
        errs.append(f"8-K items: {type(e).__name__}: {e}")
    try:
        tx = EDGAR.insider_transactions(cik, months=6, limit=40)
        good = [r for r in tx if not r.get("error")]
        if tx and not good:
            errs.append("insider Form 4s: every fetch failed")
        else:
            s = S.summarize_insiders(good)
            f["insider_buys_6m"] = s["n_open_market_buys"]
            f["insider_buy_usd_6m"] = s["usd_bought"]
            f["insider_buyers_6m"] = len(s["buyers"])
            f["insider_sells_6m"] = s["n_open_market_sells"]
            f["insider_sell_usd_6m"] = s["usd_sold"]
    except Exception as e:  # noqa: BLE001
        errs.append(f"insider Form 4s: {type(e).__name__}: {e}")


FEATURE_KEYS = [
    "mcap_usd", "analyst_count", "eps_dispersion", "rev_dispersion", "est_period",
    "eps_revision_30d", "eps_revision_90d", "eps_revisions_up_30d", "eps_revisions_down_30d",
    "target_gap", "target_dispersion", "rating_buy_pct", "rating_hold_pct", "rating_sell_pct",
    "rating_changes_90d", "upgrades_90d", "downgrades_90d", "initiations_90d", "target_notes_90d",
    "si_pct_float", "days_to_cover", "si_change", "si_change_3m", "si_change_src", "si_shares",
    "ret_1m", "ret_3m", "ret_12m", "rel_1m_vs_spy", "rel_3m_vs_spy", "rel_12m_vs_spy", "drawdown_52w",
    "last_earnings_8k", "earnings_abn_return", "earnings_vol_multiple", "max_abs_earnings_abn_4q",
    "days_since_last_earnings", "nonroutine_8k_items_90d", "nonroutine_8k_item_list", "material_8k_items_90d",
    "insider_buys_6m", "insider_buy_usd_6m", "insider_buyers_6m", "insider_sells_6m", "insider_sell_usd_6m",
    "next_earnings", "days_to_next_earnings", "days_to_next_earnings_est",
    "ev_ebitda", "forward_pe", "fcf_yield", "revision_breadth", "mom_12_1", "adv_usd",
]
# Descriptive fields that are not signals (not counted in "features returned").
_META_FEATURES = {"est_period", "si_change_src", "last_earnings_8k", "next_earnings"}


# ---------------------------------------------------------------------------
# per ticker
# ---------------------------------------------------------------------------
_ELIG_LOCK = threading.Lock()


def _cache_path(t: str):
    return QS_DIR / f"{t.upper().replace('/', '_')}.json"


def _load_cached(t: str) -> dict | None:
    p = _cache_path(t)
    if not p.exists() or (time.time() - p.stat().st_mtime) > CACHE_MAX_AGE_H * 3600:
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return d if d.get("version") == VERSION else None


def _write_cached(t: str, d: dict) -> None:
    from harness.workspace import write_atomic
    write_atomic(_cache_path(t), json.dumps(d, indent=1, default=str))


def compute_one(row: dict, spy_rows: list) -> dict:
    """Raw features for one universe row. Returns a dict with 'eligible' False
    for names outside the BAM band; ('lookup failed' names are not cached so a
    rerun retries them)."""
    t = row["ticker"].upper()
    cached = _load_cached(t)
    if cached:
        cached["from_cache"] = True
        return cached
    t0 = time.time()
    cik = int(row["cik"])
    # Warm the disk caches eligible() reads, outside the lock, so the locked
    # section is parsing, not network. The lock exists because eligible()
    # does a read-modify-write of one JSON file.
    try:
        EDGAR.submissions(cik)
        EDGAR.companyfacts(cik)
        A.yahoo_prices(t, "5d")
    except Exception:  # noqa: BLE001
        pass
    with _ELIG_LOCK:
        ok, why, mcap = U.eligible(t, cik, buffer=config.MCAP_SELECT_BUFFER)
    base = {"version": VERSION, "ticker": t, "cik": cik, "name": row.get("name"), "sic": row.get("sic"),
            "sic_desc": row.get("sic_desc"), "eligible": ok, "eligibility": why,
            "computed_at": datetime.now().isoformat(timespec="seconds")}
    if not ok:
        base["elapsed_s"] = round(time.time() - t0, 1)
        if not why.startswith("lookup failed"):
            _write_cached(t, base)
        return base
    f: dict = {k: None for k in FEATURE_KEYS}
    f["mcap_usd"] = _num(mcap)
    errs: list[str] = []
    today = date.today()
    for fn, args in ((_estimates_features, (t, f, errs, today)),
                     (_short_interest_features, (t, f, errs)),
                     (_price_features, (t, f, errs, spy_rows, cik)),
                     (_edgar_features, (cik, f, errs))):
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{fn.__name__}: {type(e).__name__}: {e}")
    adv = f.get("adv_usd")
    if adv is not None and adv < config.MIN_ADV_USD:
        base.update({"eligible": False, "eligibility": f"illiquid: average daily dollar volume ${adv / 1e6:.1f}M "
                                                       f"< ${config.MIN_ADV_USD / 1e6:.0f}M"})
    base.update({"features": f, "errors": errs, "elapsed_s": round(time.time() - t0, 1)})
    _write_cached(t, base)
    return base


# ---------------------------------------------------------------------------
# scoring
# ---------------------------------------------------------------------------
def _pct(values: dict, reverse: bool = False) -> dict:
    """Mid-rank percentile in [0, 1] among non-null values; None stays None."""
    xs = sorted(v for v in values.values() if v is not None)
    n = len(xs)
    out = {}
    for k, v in values.items():
        if v is None or n == 0:
            out[k] = None
            continue
        lo, hi = bisect_left(xs, v), bisect_right(xs, v)
        p = 0.5 if n == 1 else (lo + (hi - lo - 1) / 2) / (n - 1)
        out[k] = 1 - p if reverse else p
    return out


def _event_score(values: dict) -> dict:
    """For sparse event counts: None -> None, 0 -> 0, positives -> 0.5..1 by rank among positives."""
    pos = _pct({k: v for k, v in values.items() if v})
    return {k: (None if v is None else (0.0 if not v else 0.5 + 0.5 * pos[k])) for k, v in values.items()}


def _abs(x):
    return None if x is None else abs(x)


def score(rows: list[dict]) -> list[dict]:
    """Adds pctiles{}, composite and flags[] in place; returns rows sorted by composite."""
    F = {r["ticker"]: r["features"] for r in rows}

    def col(fn):
        return {t: fn(f) for t, f in F.items()}

    P = {
        "eps_dispersion": _pct(col(lambda f: f.get("eps_dispersion"))),
        "rev_dispersion": _pct(col(lambda f: f.get("rev_dispersion"))),
        "target_dispersion": _pct(col(lambda f: f.get("target_dispersion"))),
        "revision_breadth_abs": _pct(col(lambda f: _abs(f.get("revision_breadth")))),
        "short_interest_rising": _pct(col(lambda f: f.get("si_change"))),
        "under_coverage": _pct(col(lambda f: f.get("analyst_count")), reverse=True),
        "eps_revision_abs": _pct(col(lambda f: _abs(f.get("eps_revision_90d")))),
        "rating_activity": _pct(col(lambda f: f.get("rating_changes_90d"))),
        "nonroutine_8k": _event_score(col(lambda f: f.get("nonroutine_8k_items_90d"))),
    }
    si_pf = _pct(col(lambda f: f.get("si_pct_float")))
    dtc = _pct(col(lambda f: f.get("days_to_cover")))
    P["short_interest_level"] = {t: (si_pf[t] if si_pf[t] is not None else dtc[t]) for t in F}
    r3 = _pct(col(lambda f: _abs(f.get("rel_3m_vs_spy"))))
    r12 = _pct(col(lambda f: _abs(f.get("rel_12m_vs_spy"))))
    dd = _pct(col(lambda f: None if f.get("drawdown_52w") is None else -f["drawdown_52w"]))
    P["dislocation"] = {t: max((x for x in (r3[t], r12[t], dd[t]) if x is not None), default=None) for t in F}
    ea = _pct(col(lambda f: _abs(f.get("earnings_abn_return"))))
    ev = _pct(col(lambda f: f.get("earnings_vol_multiple")))
    P["earnings_reaction"] = {t: (None if ea[t] is None and ev[t] is None
                                  else 0.65 * (ea[t] or 0) + 0.35 * (ev[t] or 0)) for t in F}
    ins = _event_score(col(lambda f: f.get("insider_buy_usd_6m")))
    # Two buyers of $5k each is not a signal; two or more buyers with real money is.
    P["insider_buying"] = {t: (1.0 if (F[t].get("insider_buyers_6m") or 0) >= 2
                                and (F[t].get("insider_buy_usd_6m") or 0) >= 250_000 else ins[t]) for t in F}
    cheap_ev = _pct(col(lambda f: f.get("ev_ebitda")), reverse=True)
    cheap_fcf = _pct(col(lambda f: f.get("fcf_yield")))
    cheap = {t: (None if cheap_ev[t] is None and cheap_fcf[t] is None
                 else statistics.mean(x for x in (cheap_ev[t], cheap_fcf[t]) if x is not None)) for t in F}
    P["valuation_extreme"] = {t: (None if cheap[t] is None else abs(cheap[t] - 0.5) * 2) for t in F}
    rv = _pct(col(lambda f: _abs(f.get("eps_revision_90d"))))
    rp = _pct(col(lambda f: _abs(f.get("rel_3m_vs_spy"))))
    div = {}
    for t, f in F.items():
        a, b = f.get("eps_revision_90d"), f.get("rel_3m_vs_spy")
        if a is None or b is None:
            div[t] = None
        else:
            div[t] = min(rv[t], rp[t]) if (a > 0 > b or a < 0 < b) else 0.0
    P["revision_price_divergence"] = div
    # Directional setups. Each is a mean of the available directional signals.
    breadth = _pct(col(lambda f: f.get("revision_breadth")))
    rev90 = _pct(col(lambda f: f.get("eps_revision_90d")))
    mom = _pct(col(lambda f: f.get("mom_12_1")))
    sell_usd = _pct(col(lambda f: f.get("insider_sell_usd_6m")))
    setups = {}
    for t, f in F.items():
        a, b = f.get("eps_revision_90d"), f.get("rel_3m_vs_spy")
        lag_up = (1.0 if (a is not None and b is not None and a > 0 and b < 0) else 0.0) if a is not None and b is not None else None
        lag_dn = (1.0 if (a is not None and b is not None and a < 0 and b > 0) else 0.0) if a is not None and b is not None else None
        # Momentum keeps its usual sign (12-1 momentum is a positive factor);
        # the setups are evidence, not a contrarian bet against the tape.
        longs = [x for x in (breadth[t], rev90[t], cheap[t], P["insider_buying"][t], lag_up, mom[t]) if x is not None]
        shorts = [x for x in ((1 - breadth[t]) if breadth[t] is not None else None,
                              (1 - rev90[t]) if rev90[t] is not None else None,
                              (1 - cheap[t]) if cheap[t] is not None else None,
                              sell_usd[t], lag_dn,
                              (1 - mom[t]) if mom[t] is not None else None) if x is not None]
        ls = statistics.mean(longs) if len(longs) >= 2 else None
        ss = statistics.mean(shorts) if len(shorts) >= 2 else None
        dd = f.get("drawdown_52w")
        if ss is not None and dd is not None and dd <= -0.35:
            ss *= 0.6        # the easy short already happened
        setups[t] = (ls, ss)

    wsum = sum(WEIGHTS.values())
    for r in rows:
        t = r["ticker"]
        r["pctiles"] = {k: _r(P[k][t], 3) for k in WEIGHTS}
        r["composite"] = round(sum(w * (P[k][t] if P[k][t] is not None else MISSING_PCTILE)
                                   for k, w in WEIGHTS.items()) / wsum, 4)
        ls, ss = setups[t]
        r["long_setup"], r["short_setup"] = _r(ls, 3), _r(ss, 3)
        r["lean"] = (None if ls is None or ss is None else "long" if ls - ss >= 0.1 else "short" if ss - ls >= 0.1
                     else "balanced")
        r["flags"] = _flags(r["features"], r["pctiles"])
    rows.sort(key=lambda r: -r["composite"])
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    return rows


def _pc(x):
    return f"{x * 100:+.0f}%"


def _flags(f: dict, p: dict) -> list[str]:
    """Machine-readable reasons, most informative first."""
    out = []
    ea, vm = f.get("earnings_abn_return"), f.get("earnings_vol_multiple")
    if ea is not None and (abs(ea) >= 0.08 or (vm or 0) >= 3):
        out.append(f"earnings_reaction_{_pc(ea)}_{vm or 0:.1f}x_vol")
    mat = f.get("material_8k_items_90d") or []
    if mat:
        out.append("8k_item_" + "_".join(mat) + "_last90d")
    elif (f.get("nonroutine_8k_items_90d") or 0) >= 2:
        out.append("8k_nonroutine_" + "_".join(f.get("nonroutine_8k_item_list") or []) + "_last90d")
    if (f.get("insider_buyers_6m") or 0) >= 2:
        out.append(f"insider_buy_cluster_{f['insider_buyers_6m']}buyers_${(f.get('insider_buy_usd_6m') or 0) / 1e6:.1f}M")
    elif (f.get("insider_buys_6m") or 0) >= 1:
        out.append(f"insider_buy_${(f.get('insider_buy_usd_6m') or 0) / 1e6:.2f}M")
    for key, name in (("eps_dispersion", "eps_dispersion"), ("rev_dispersion", "rev_dispersion"),
                      ("target_dispersion", "target_dispersion")):
        if (p.get(key) or 0) >= 0.9:
            out.append(f"{name}_top_decile_{f.get(key):.2f}")
    dd, r3, r12 = f.get("drawdown_52w"), f.get("rel_3m_vs_spy"), f.get("rel_12m_vs_spy")
    if dd is not None and dd <= -0.35:
        out.append(f"drawdown_{_pc(dd)}_from_52w_high")
    if r3 is not None and abs(r3) >= 0.25:
        out.append(f"rel_3m_{_pc(r3)}_vs_spy")
    if r12 is not None and abs(r12) >= 0.4:
        out.append(f"rel_12m_{_pc(r12)}_vs_spy")
    sc = f.get("si_change")
    if sc is not None and sc >= 0.2:
        out.append(f"short_interest_up_{_pc(sc)}_vs_prior")
    if (f.get("si_pct_float") or 0) >= 0.1:
        out.append(f"short_interest_{f['si_pct_float'] * 100:.0f}pct_float")
    rev, rel = f.get("eps_revision_90d"), f.get("rel_3m_vs_spy")
    if rev is not None and rel is not None and abs(rev) >= 0.03 and abs(rel) >= 0.1 and (rev > 0) != (rel > 0):
        out.append(f"estimates_{'up' if rev > 0 else 'down'}_{_pc(rev)}_price_{'down' if rel < 0 else 'up'}_{_pc(rel)}")
    tg = f.get("target_gap")
    if tg is not None and (tg <= -0.05 or tg >= 0.5):
        out.append(f"target_gap_{_pc(tg)}")
    n = f.get("analyst_count")
    if n is not None and n <= 6:
        out.append(f"under_covered_{int(n)}_analysts")
    if (f.get("downgrades_90d") or 0) >= 2:
        out.append(f"downgrades_{f['downgrades_90d']}_last90d")
    if (f.get("upgrades_90d") or 0) >= 2:
        out.append(f"upgrades_{f['upgrades_90d']}_last90d")
    if (f.get("rating_sell_pct") or 0) >= 0.2:
        out.append(f"sell_ratings_{f['rating_sell_pct'] * 100:.0f}pct")
    d = f.get("days_to_next_earnings")
    if d is not None and d <= 45:
        out.append(f"earnings_in_{d}d")
    rb = f.get("revision_breadth")
    if rb is not None and abs(rb) >= 0.3:
        out.append(f"revision_breadth_{'up' if rb > 0 else 'down'}_{abs(rb):.2f}")
    if dd is not None and dd <= -0.35 and (f.get("max_abs_earnings_abn_4q") or 0) >= 0.15:
        out.append("already_moved_on_news")
    ev = f.get("ev_ebitda")
    if ev is not None:
        out.append(f"ev_ebitda_{ev:.1f}x")
    return out


# ---------------------------------------------------------------------------
# run / save / CLI
# ---------------------------------------------------------------------------
def n_features(f: dict) -> int:
    return sum(1 for k, v in f.items() if k not in _META_FEATURES and v is not None)


def run(tickers: list[dict] | None = None, workers: int = 6, log=print) -> list[dict]:
    """Screen `tickers` (universe rows with at least ticker and cik; default the
    whole universe). Returns eligible rows sorted by composite, descending."""
    universe = tickers if tickers is not None else U.load()
    QS_DIR.mkdir(parents=True, exist_ok=True)
    # Prime shared state once, single-threaded: the Yahoo crumb (not
    # thread-safe to acquire) and the SPY benchmark series.
    A._yahoo_crumb()  # noqa: SLF001
    spy = A.yahoo_prices("SPY", "2y")
    spy_rows = spy.get("rows") or []
    if not spy_rows:
        log(f"[quant] WARNING: no SPY series ({spy.get('error')}); relative returns will be None")
    t0 = time.time()
    results, failed, inelig = [], [], []
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = {ex.submit(compute_one, r, spy_rows): r for r in universe}
        for fut in as_completed(futs):
            row = futs[fut]
            done += 1
            try:
                d = fut.result()
            except Exception as e:  # noqa: BLE001
                failed.append(row["ticker"])
                log(f"[quant] {row['ticker']}: FAILED {type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}")
                continue
            if not d.get("eligible"):
                inelig.append(d["ticker"])
                log(f"[quant] {done}/{len(universe)} {d['ticker']}: ineligible ({d.get('eligibility')})")
                continue
            results.append(d)
            src = "cache" if d.get("from_cache") else f"{d.get('elapsed_s')}s"
            log(f"[quant] {done}/{len(universe)} {d['ticker']}: {n_features(d['features'])} features ({src})"
                + (f"; errors: {'; '.join(d['errors'])[:200]}" if d.get("errors") else ""))
    log(f"[quant] {len(results)} scored, {len(inelig)} ineligible, {len(failed)} failed "
        f"in {time.time() - t0:.0f}s")
    rows = [{"ticker": d["ticker"], "cik": d["cik"], "name": d.get("name"), "sic": d.get("sic"),
             "sic_desc": d.get("sic_desc"), "features": d["features"], "errors": d.get("errors") or []}
            for d in results]
    return score(rows) if rows else []


def save(rows: list[dict]) -> None:
    from harness.workspace import write_atomic
    lines = ["\t".join(["rank", "ticker", "name", "sic_desc", "mcap_usd", "composite", "long_setup", "short_setup",
                        "lean", "top_flags"])]
    for r in rows:
        m = r["features"].get("mcap_usd")
        lines.append("\t".join(str(x) for x in (
            r.get("rank", ""), r["ticker"], (r.get("name") or "").replace("\t", " "),
            (r.get("sic_desc") or "").replace("\t", " "), "" if m is None else round(m),
            r["composite"], r.get("long_setup", ""), r.get("short_setup", ""), r.get("lean", ""),
            ", ".join(r["flags"][:5]))))
    write_atomic(QS_TSV, "\n".join(lines) + "\n")
    write_atomic(QS_JSON, json.dumps({"generated_at": datetime.now().isoformat(timespec="seconds"),
                                      "weights": WEIGHTS, "missing_pctile": MISSING_PCTILE,
                                      "rows": rows}, indent=1, default=str))


def main() -> None:
    ap = argparse.ArgumentParser(description="Stage-0 free quantitative screen (no LLM).")
    ap.add_argument("--limit", type=int, default=0, help="only the first N universe rows")
    ap.add_argument("--tickers", default="", help="comma-separated tickers (looked up in the universe, else EDGAR)")
    ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args()
    uni = U.load() if config.UNIVERSE_TSV.exists() else []
    if a.tickers:
        by_t = {r["ticker"].upper(): r for r in uni}
        sel = []
        for t in [x.strip().upper() for x in a.tickers.split(",") if x.strip()]:
            if t in by_t:
                sel.append(by_t[t])
            else:
                try:
                    d = EDGAR.resolve(t)
                    sel.append({"ticker": t, "cik": d["cik"], "name": d.get("name"), "sic": "", "sic_desc": ""})
                except KeyError:
                    print(f"[quant] {t}: not in the SEC ticker file; skipped")
        uni = sel
    if a.limit:
        uni = uni[:a.limit]
    rows = run(uni, workers=a.workers)
    save(rows)
    print(f"[quant] wrote {QS_TSV} and {QS_JSON} ({len(rows)} rows)")
    for r in rows[:25]:
        print(f"{r['rank']:>3} {r['ticker']:<6} {r['composite']:.3f}  {', '.join(r['flags'][:4])}")


if __name__ == "__main__":
    main()
