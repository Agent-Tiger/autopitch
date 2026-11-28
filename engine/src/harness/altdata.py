"""Alternative and market-structure data: everything that is not an SEC filing.

Every function here was probed live before being written. Where an endpoint is
fragile (rate-limited, occasionally down, key-gated) the function returns a
dict carrying an "error" key rather than raising, so one dead source never
kills an iteration.

Grouped by what they tell you:

  consensus / expectations   yahoo_estimates, yahoo_quote, nasdaq_short_interest,
                             nasdaq_institutional, nasdaq_earnings_calendar
  what the market pays for   yahoo_options (IV and skew around the catalyst)
  positioning / crowding     finra_short_volume, nasdaq_short_interest, openinsider
  market-implied KPI odds    kalshi_search, kalshi_markets, polymarket_search, manifold_search
  product / adoption         github_repo, github_search, npm_downloads, pypi_downloads,
                             dockerhub_pulls, app_store_lookup, app_store_search,
                             app_store_top_charts, steam_app
  demand / attention         wikipedia_pageviews, hn_search, gdelt_news
  hiring                     job_board (Greenhouse / Lever / Ashby)
  government / legal         usaspending_awards, clinical_trials, openfda_events,
                             senate_lobbying
  macro / trade              bls_series, comtrade
  archaeology                wayback_snapshots
"""
from __future__ import annotations

import csv
import io
import json
import re
import time
from datetime import date, datetime, timedelta
from urllib.parse import quote, quote_plus

import config
from harness.sources import HTTP, FetchBlocked


def _err(name: str, e: Exception) -> dict:
    return {"source": name, "error": f"{type(e).__name__}: {str(e)[:200]}"}


def _drop_partial_months(monthly: dict) -> dict:
    """First and last buckets of a daily series are partial months and read as
    a cliff. Drop them rather than let a chart be built on an artefact."""
    keys = sorted(monthly)
    return {k: monthly[k] for k in keys[1:-1]} if len(keys) > 2 else dict(monthly)


# ===========================================================================
# Yahoo Finance — consensus estimates, targets, ownership, options
# ===========================================================================
_CRUMB: dict[str, str] = {}
_CRUMB_FILE = config.CACHE_DIR / "yahoo_crumb.json"
_CRUMB_TTL_H = 12


def _yahoo_crumb(force: bool = False) -> str:
    """Yahoo gates its richer endpoints on a cookie + crumb pair, and rate
    limits crumb issuance hard. Cache it on disk and reuse."""
    if not force and _CRUMB.get("v"):
        return _CRUMB["v"]
    if not force and _CRUMB_FILE.exists():
        try:
            blob = json.loads(_CRUMB_FILE.read_text(encoding="utf-8"))
            if time.time() - blob.get("t", 0) < _CRUMB_TTL_H * 3600 and blob.get("crumb"):
                for k, v in (blob.get("cookies") or {}).items():
                    HTTP.s.cookies.set(k, v, domain=".yahoo.com")
                _CRUMB["v"] = blob["crumb"]
                return blob["crumb"]
        except Exception:  # noqa: BLE001
            pass
    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    for attempt in range(3):
        try:
            # fc.yahoo.com sets the A3 cookie; finance.yahoo.com sets A1/A1S.
            # The crumb endpoint needs all of them.
            for host in ("fc.yahoo.com", "finance.yahoo.com"):
                HTTP._bootstrapped.discard(host)
            HTTP.bootstrap("https://fc.yahoo.com")
            HTTP.bootstrap("https://finance.yahoo.com/quote/AAPL")
            r = HTTP.get("https://query2.finance.yahoo.com/v1/test/getcrumb", check_robots=False, timeout=20,
                         headers={"Accept": "*/*", "Accept-Language": "en-US,en;q=0.9",
                                  "Referer": "https://finance.yahoo.com/"})
            c = r.text.strip()
            if c and "<" not in c and len(c) < 40 and "Too Many" not in c:
                _CRUMB["v"] = c
                _CRUMB_FILE.write_text(json.dumps(
                    {"crumb": c, "t": time.time(),
                     "cookies": {k: v for k, v in HTTP.s.cookies.items()}}), encoding="utf-8")
                return c
        except Exception:  # noqa: BLE001
            pass
        time.sleep(8 * (attempt + 1))
    return ""


def _raw(node, key="raw"):
    if isinstance(node, dict):
        return node.get(key)
    return node


def yahoo_estimates(ticker: str) -> dict:
    """Analyst consensus: EPS and revenue estimates by quarter and year with
    analyst counts, price targets, recommendation distribution, next earnings
    date, growth estimates. This is the "what is priced in" primary source."""
    crumb = _yahoo_crumb()
    if not crumb:
        return {"source": "yahoo", "error": "could not obtain a Yahoo crumb (rate limited); retry later"}
    mods = ("financialData,earningsTrend,calendarEvents,recommendationTrend,defaultKeyStatistics,"
            "earningsHistory,upgradeDowngradeHistory,indexTrend")
    url = (f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{quote(ticker)}"
           f"?modules={mods}&crumb={quote(crumb)}")
    try:
        d = HTTP.get_json(url, ttl_hours=6, check_robots=False)
    except Exception as e:  # noqa: BLE001
        _CRUMB.pop("v", None)
        return _err("yahoo_estimates", e)
    res = (d.get("quoteSummary", {}).get("result") or [{}])[0]
    fd = res.get("financialData", {}) or {}
    out: dict = {"source": "yahoo/quoteSummary", "ticker": ticker.upper(),
                 "as_of": datetime.utcnow().isoformat(timespec="seconds") + "Z",
                 "price_targets": {
                     "mean": _raw(fd.get("targetMeanPrice")), "median": _raw(fd.get("targetMedianPrice")),
                     "high": _raw(fd.get("targetHighPrice")), "low": _raw(fd.get("targetLowPrice")),
                     "n_analysts": _raw(fd.get("numberOfAnalystOpinions")),
                     "recommendation": fd.get("recommendationKey")},
                 "current": {"price": _raw(fd.get("currentPrice")), "revenue_ttm": _raw(fd.get("totalRevenue")),
                             "gross_margin": _raw(fd.get("grossMargins")), "ebitda_margin": _raw(fd.get("ebitdaMargins")),
                             "op_margin": _raw(fd.get("operatingMargins")), "fcf": _raw(fd.get("freeCashflow")),
                             "cash": _raw(fd.get("totalCash")), "debt": _raw(fd.get("totalDebt")),
                             "rev_growth": _raw(fd.get("revenueGrowth"))}}
    trend = []
    for x in (res.get("earningsTrend", {}) or {}).get("trend", []) or []:
        ee, re_ = x.get("earningsEstimate", {}) or {}, x.get("revenueEstimate", {}) or {}
        trend.append({"period": x.get("period"), "end_date": x.get("endDate"),
                      "eps_avg": _raw(ee.get("avg")), "eps_low": _raw(ee.get("low")), "eps_high": _raw(ee.get("high")),
                      "eps_n_analysts": _raw(ee.get("numberOfAnalysts")), "eps_year_ago": _raw(ee.get("yearAgoEps")),
                      "eps_growth": _raw(x.get("growth")),
                      "rev_avg": _raw(re_.get("avg")), "rev_low": _raw(re_.get("low")), "rev_high": _raw(re_.get("high")),
                      "rev_n_analysts": _raw(re_.get("numberOfAnalysts")), "rev_growth": _raw(re_.get("growth"))})
    out["estimates"] = trend
    out["recommendation_trend"] = (res.get("recommendationTrend", {}) or {}).get("trend", [])
    ce = res.get("calendarEvents", {}) or {}
    out["earnings_dates"] = [x.get("fmt") for x in (ce.get("earnings", {}) or {}).get("earningsDate", []) if isinstance(x, dict)]
    out["ex_dividend"] = _raw((ce.get("exDividendDate") or {}), "fmt")
    ks = res.get("defaultKeyStatistics", {}) or {}
    out["key_stats"] = {k: _raw(ks.get(k)) for k in
                        ("forwardPE", "trailingEps", "forwardEps", "pegRatio", "enterpriseValue",
                         "enterpriseToRevenue", "enterpriseToEbitda", "priceToBook", "beta",
                         "sharesOutstanding", "floatShares", "sharesShort", "sharesShortPriorMonth",
                         "shortRatio", "shortPercentOfFloat", "heldPercentInsiders", "heldPercentInstitutions",
                         "52WeekChange", "SandP52WeekChange") if k in ks}
    hist = []
    for q in (res.get("earningsHistory", {}) or {}).get("history", []) or []:
        hist.append({"quarter": _raw(q.get("quarter"), "fmt"), "eps_actual": _raw(q.get("epsActual")),
                     "eps_estimate": _raw(q.get("epsEstimate")), "surprise_pct": _raw(q.get("surprisePercent"))})
    out["earnings_history"] = hist
    ud = []
    for u in (res.get("upgradeDowngradeHistory", {}) or {}).get("history", [])[:25] or []:
        ts = u.get("epochGradeDate")
        ud.append({"date": datetime.utcfromtimestamp(ts).date().isoformat() if isinstance(ts, (int, float)) else ts,
                   "firm": u.get("firm"), "from": u.get("fromGrade"), "to": u.get("toGrade"), "action": u.get("action")})
    out["rating_changes"] = ud
    return out


def yahoo_quote(ticker: str) -> dict:
    crumb = _yahoo_crumb()
    if not crumb:
        return {"source": "yahoo", "error": "no crumb"}
    try:
        d = HTTP.get_json(f"https://query2.finance.yahoo.com/v7/finance/quote?symbols={quote(ticker)}&crumb={quote(crumb)}",
                          ttl_hours=1, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("yahoo_quote", e)
    r = (d.get("quoteResponse", {}).get("result") or [{}])[0]
    if not r:
        return {"source": "yahoo/quote", "error": f"no quote returned for {ticker!r} - check the symbol"}
    keep = ("symbol", "longName", "regularMarketPrice", "regularMarketChangePercent", "regularMarketTime",
            "marketCap", "sharesOutstanding", "trailingPE", "forwardPE", "priceToBook", "epsTrailingTwelveMonths",
            "epsForward", "averageDailyVolume3Month", "fiftyTwoWeekHigh", "fiftyTwoWeekLow",
            "fiftyTwoWeekHighChangePercent", "bookValue", "dividendYield", "exchange", "fullExchangeName")
    return {"source": "yahoo/quote", **{k: r.get(k) for k in keep if k in r}}


def yahoo_prices(ticker: str, range_: str = "2y", interval: str = "1d") -> dict:
    """Daily OHLCV. Works without a crumb."""
    try:
        d = HTTP.get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(ticker)}"
                          f"?range={range_}&interval={interval}", ttl_hours=6, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("yahoo_prices", e)
    res = (d.get("chart", {}).get("result") or [{}])[0]
    ts = res.get("timestamp") or []
    q = ((res.get("indicators", {}) or {}).get("quote") or [{}])[0]
    rows = [{"date": datetime.utcfromtimestamp(t).date().isoformat(), "close": c, "volume": v}
            for t, c, v in zip(ts, q.get("close") or [], q.get("volume") or []) if c is not None]
    meta = res.get("meta", {}) or {}
    return {"source": "yahoo/chart", "ticker": ticker.upper(), "currency": meta.get("currency"),
            "n": len(rows), "first": rows[0] if rows else None, "last": rows[-1] if rows else None,
            "rows": rows}


def yahoo_options(ticker: str, around_date: str = "") -> dict:
    """Option chain around the catalyst: implied vol and the move the market is
    paying for.

    Two things the naive version got wrong, both of which produced confident
    nonsense: it always took the front weekly (never the expiry that spans the
    catalyst), and it sliced the first 40 strikes, which on a high-priced name
    are the deepest in-the-money ones - the at-the-money strikes that carry the
    information were cut off entirely.
    """
    crumb = _yahoo_crumb()
    suffix = f"?crumb={quote(crumb)}" if crumb else ""
    base = f"https://query2.finance.yahoo.com/v7/finance/options/{quote(ticker)}"
    try:
        d = HTTP.get_json(base + suffix, ttl_hours=6, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("yahoo_options", e)
    res = (d.get("optionChain", {}).get("result") or [{}])[0]
    exp_epochs = res.get("expirationDates") or []
    exps = [datetime.utcfromtimestamp(t).date().isoformat() for t in exp_epochs]

    # Pick the first expiry ON OR AFTER the catalyst, not the front weekly.
    want = None
    if around_date and exp_epochs:
        try:
            target = date.fromisoformat(around_date[:10])
            want = next((e for e, iso in zip(exp_epochs, exps)
                         if date.fromisoformat(iso) >= target), None)
        except ValueError:
            want = None
    if want is not None:
        try:
            d = HTTP.get_json(f"{base}?date={want}" + (f"&crumb={quote(crumb)}" if crumb else ""),
                              ttl_hours=6, check_robots=False)
            res = (d.get("optionChain", {}).get("result") or [{}])[0]
        except Exception:  # noqa: BLE001
            pass

    chains = res.get("options") or []
    chain = chains[0] if chains else {}
    spot = (res.get("quote", {}) or {}).get("regularMarketPrice")

    def side(rows):
        out = []
        for o in rows or []:
            out.append({"strike": o.get("strike"), "last": o.get("lastPrice"), "bid": o.get("bid"),
                        "ask": o.get("ask"), "iv": o.get("impliedVolatility"), "volume": o.get("volume"),
                        "oi": o.get("openInterest"), "itm": o.get("inTheMoney")})
        # Keep the strikes nearest the money - that is where the information is.
        if spot:
            out.sort(key=lambda r: abs((r["strike"] or 0) - spot))
            out = sorted(out[:24], key=lambda r: r["strike"] or 0)
        return out

    calls, puts = side(chain.get("calls")), side(chain.get("puts"))
    ivs = [o["iv"] for o in calls + puts if isinstance(o.get("iv"), (int, float))]
    # Real single-name equity IV runs 20%+ annualised. Anything under 5% means
    # the feed is empty for this ticker, and returning it would let the agent
    # build a confident "the market only prices a 0.8% move" argument out of
    # nothing at all.
    atm_iv = None
    if spot and calls:
        nearest = min(calls, key=lambda r: abs((r["strike"] or 0) - spot))
        atm_iv = nearest.get("iv")
    # Judge the chain on the AT-THE-MONEY vol, which is what gets reported. A
    # single stale deep-OTM contract with a plausible number must not certify a
    # chain of zeros. Real single-name equity IV runs 20%+ annualised; under 5%
    # means the feed is empty for this ticker, and publishing it would let the
    # agent build a confident "the market only prices a 0.8% move" out of nothing.
    if (atm_iv is not None and atm_iv <= 0.05) or (ivs and max(ivs) <= 0.05):
        return {"source": "yahoo/options", "ticker": ticker.upper(),
                "atm_iv_seen": atm_iv, "max_iv_seen": max(ivs) if ivs else None,
                "error": ("implied vols in this chain are implausibly low (ATM %.4f). The option feed is "
                          "empty for this name, not quiet - do NOT derive an option-implied move from it. "
                          "Report that the data was unavailable instead." % (atm_iv or 0.0))}
    expiry_iso = None
    if chain.get("expirationDate"):
        expiry_iso = datetime.utcfromtimestamp(chain["expirationDate"]).date().isoformat()
    implied_move = None
    if atm_iv and expiry_iso:
        try:
            days = max(1, (date.fromisoformat(expiry_iso) - date.today()).days)
            implied_move = round(atm_iv * (days / 365.0) ** 0.5, 4)
        except ValueError:
            pass
    return {"source": "yahoo/options", "ticker": ticker.upper(), "spot": spot,
            "expirations": exps, "expiry": expiry_iso, "atm_iv": atm_iv,
            "implied_move_to_expiry": implied_move,
            "note": "implied_move_to_expiry is a one-standard-deviation move (atm_iv * sqrt(T)), "
                    "i.e. roughly what the market prices for the event",
            "calls": calls, "puts": puts}


# ===========================================================================
# Nasdaq — short interest, institutional ownership, earnings calendar
# ===========================================================================
def _nasdaq(url: str, ttl: float = 12) -> dict:
    return HTTP.get_json(url, ttl_hours=ttl, check_robots=False)


def nasdaq_short_interest(ticker: str) -> dict:
    """Bi-monthly settlement short interest and days-to-cover — the crowding
    question, answered with the exchange's own numbers."""
    try:
        d = _nasdaq(f"https://api.nasdaq.com/api/quote/{quote(ticker.upper())}/short-interest?assetClass=stocks")
    except Exception as e:  # noqa: BLE001
        return _err("nasdaq_short_interest", e)
    rows = ((d.get("data") or {}).get("shortInterestTable") or {}).get("rows") or []
    if not rows:
        return {"source": "nasdaq/short-interest", "ticker": ticker.upper(),
                "error": f"no short-interest rows for {ticker!r} - check the symbol"}
    return {"source": "nasdaq/short-interest", "ticker": ticker.upper(), "rows": rows[:16]}


FINRA_SI = "https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest"


def parse_finra_short_interest(rows: list) -> list[dict]:
    """FINRA consolidated short interest rows -> newest-first, trimmed fields.
    Pure function so it can be tested on a fixture."""
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        out.append({"settlement_date": r.get("settlementDate"),
                    "short_interest": r.get("currentShortPositionQuantity"),
                    "prior_short_interest": r.get("previousShortPositionQuantity"),
                    "change_pct": r.get("changePercent"),
                    "avg_daily_volume": r.get("averageDailyVolumeQuantity"),
                    "days_to_cover": r.get("daysToCoverQuantity"),
                    "market": r.get("marketClassCode")})
    out.sort(key=lambda r: r["settlement_date"] or "", reverse=True)
    return out


def finra_short_interest(ticker: str, months: int = 12) -> dict:
    """Consolidated (all-exchange) short interest from FINRA's public API.

    v2: Nasdaq's endpoint only covers some names and returns nothing for many
    NYSE listings; FINRA's consolidated file covers every exchange-listed US
    stock. The API refuses sorting unless the partition key (settlementDate)
    is filtered, so the request uses a date range and sorts locally."""
    start = (date.today() - timedelta(days=31 * months)).isoformat()
    payload = {"compareFilters": [{"compareType": "EQUAL", "fieldName": "symbolCode",
                                   "fieldValue": ticker.upper()}],
               "dateRangeFilters": [{"fieldName": "settlementDate", "startDate": start,
                                     "endDate": date.today().isoformat()}],
               "limit": 60}
    try:
        rows = HTTP.post_json(FINRA_SI, payload, ttl_hours=24, headers={"Accept": "application/json"})
    except Exception as e:  # noqa: BLE001
        return _err("finra_short_interest", e)
    out = parse_finra_short_interest(rows if isinstance(rows, list) else [])
    if not out:
        return {"source": "finra/consolidatedShortInterest", "ticker": ticker.upper(),
                "error": f"no FINRA short-interest rows for {ticker!r} since {start}"}
    return {"source": "finra/consolidatedShortInterest", "ticker": ticker.upper(),
            "note": "settlement-date short interest across all US exchanges, twice a month; "
                    "published about 8 business days after settlement",
            "rows": out[:24]}


def short_interest(ticker: str) -> dict:
    """Nasdaq first (it carries days-to-cover for its own listings); FINRA when
    Nasdaq is empty or erroring, which is most NYSE names."""
    nq = nasdaq_short_interest(ticker)
    if not nq.get("error"):
        return nq
    fi = finra_short_interest(ticker)
    if not fi.get("error"):
        fi["fallback_from"] = f"nasdaq: {nq.get('error')}"
    return fi


CBOE_OPTS = "https://cdn.cboe.com/api/global/delayed_quotes/options/{t}.json"
_OCC = re.compile(r"^([A-Z.]+?)(\d{6})([CP])(\d{8})$")


def parse_cboe_chain(data: dict, around_date: str = "", today: date | None = None) -> dict:
    """CBOE delayed-quote chain -> expiry spanning the catalyst, ATM IV and the
    one-standard-deviation implied move. Pure function so it can be tested."""
    today = today or date.today()
    d = (data or {}).get("data") or {}
    spot = d.get("current_price") or d.get("close")
    by_exp: dict[str, list] = {}
    for o in d.get("options") or []:
        m = _OCC.match(str(o.get("option") or ""))
        if not m:
            continue
        yymmdd, cp, strike = m.group(2), m.group(3), int(m.group(4)) / 1000.0
        try:
            exp = date(2000 + int(yymmdd[:2]), int(yymmdd[2:4]), int(yymmdd[4:])).isoformat()
        except ValueError:
            continue
        by_exp.setdefault(exp, []).append({"cp": cp, "strike": strike, "iv": o.get("iv"),
                                           "bid": o.get("bid"), "ask": o.get("ask"),
                                           "oi": o.get("open_interest"), "volume": o.get("volume"),
                                           "delta": o.get("delta")})
    exps = sorted(e for e in by_exp if e >= today.isoformat())
    if not exps or not spot:
        return {"source": "cboe/delayed_quotes", "error": "no usable chain (no spot or no future expiries)"}
    pick = exps[0]
    if around_date:
        pick = next((e for e in exps if e >= around_date[:10]), exps[-1])
    rows = by_exp[pick]
    atm = sorted(rows, key=lambda r: abs(r["strike"] - spot))[:4]   # 2 strikes x call/put near the money
    ivs = [r["iv"] for r in atm if isinstance(r.get("iv"), (int, float)) and r["iv"] > 0.05]
    if not ivs:
        return {"source": "cboe/delayed_quotes", "spot": spot, "expiry": pick,
                "error": "at-the-money implied vols missing or implausibly low; do NOT derive an implied move"}
    atm_iv = round(sum(ivs) / len(ivs), 4)
    days = max(1, (date.fromisoformat(pick) - today).days)
    near = sorted(rows, key=lambda r: abs(r["strike"] - spot))[:24]
    return {"source": "cboe/delayed_quotes", "spot": spot, "expirations": exps[:30], "expiry": pick,
            "atm_iv": atm_iv, "implied_move_to_expiry": round(atm_iv * (days / 365.0) ** 0.5, 4),
            "put_call_oi_ratio": (round(sum(r["oi"] or 0 for r in rows if r["cp"] == "P") /
                                        max(1, sum(r["oi"] or 0 for r in rows if r["cp"] == "C")), 3)),
            "note": "implied_move_to_expiry = atm_iv * sqrt(days/365), a one-standard-deviation move; "
                    "quotes are 15-minute delayed",
            "near_money": sorted(near, key=lambda r: (r["strike"], r["cp"]))}


def cboe_options(ticker: str, around_date: str = "") -> dict:
    t = ticker.upper().replace(".", "")
    try:
        d = HTTP.get_json(CBOE_OPTS.format(t=quote(t)), ttl_hours=6, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("cboe_options", e)
    out = parse_cboe_chain(d, around_date)
    out["ticker"] = ticker.upper()
    return out


def options(ticker: str, around_date: str = "") -> dict:
    """Yahoo first; CBOE when Yahoo errors or its IVs are zero (common on
    thinner names, and v1 then had no implied move at all)."""
    y = yahoo_options(ticker, around_date)
    if not y.get("error") and y.get("atm_iv"):
        return y
    c = cboe_options(ticker, around_date)
    if not c.get("error"):
        c["fallback_from"] = f"yahoo: {y.get('error') or 'no atm_iv'}"
        return c
    return {"source": "yahoo+cboe", "ticker": ticker.upper(),
            "error": f"both option feeds failed. yahoo: {y.get('error')}; cboe: {c.get('error')}"}


def nasdaq_institutional(ticker: str) -> dict:
    try:
        d = _nasdaq(f"https://api.nasdaq.com/api/company/{quote(ticker.upper())}/institutional-holdings"
                    f"?limit=25&type=TOTAL&sortColumn=marketValue&sortOrder=DESC")
    except Exception as e:  # noqa: BLE001
        return _err("nasdaq_institutional", e)
    data = d.get("data") or {}
    holders = ((data.get("holdingsTransactions") or {}).get("table") or {}).get("rows") or []
    return {"source": "nasdaq/institutional", "ticker": ticker.upper(),
            "summary": data.get("ownershipSummary"),
            "activity": data.get("activePositions"),
            "top_holders": holders[:20]}


def nasdaq_earnings_calendar(day: str) -> dict:
    """Every company reporting on a given date (YYYY-MM-DD) — for finding the
    catalyst cluster your name sits in."""
    try:
        d = _nasdaq(f"https://api.nasdaq.com/api/calendar/earnings?date={day}", ttl=24)
    except Exception as e:  # noqa: BLE001
        return _err("nasdaq_earnings_calendar", e)
    rows = (d.get("data") or {}).get("rows") or []
    return {"source": "nasdaq/earnings-calendar", "date": day, "n": len(rows),
            "rows": [{k: r.get(k) for k in ("symbol", "name", "time", "epsForecast", "noOfEsts", "marketCap")}
                     for r in rows[:120]]}


def openinsider(ticker: str) -> dict:
    """Aggregated Form 4 open-market activity in one HTML table (fast read of
    what EDGAR Form 4 says one filing at a time)."""
    from harness.sources import html_to_text
    try:
        r = HTTP.get(f"http://openinsider.com/screener?s={quote(ticker.upper())}&o=&pl=&ph=&ll=&lh=&fd=730"
                     f"&td=0&sic1=-1&cnt=100", check_robots=False)
        txt = html_to_text(r.text)
    except Exception as e:  # noqa: BLE001
        return _err("openinsider", e)
    return {"source": "openinsider", "ticker": ticker.upper(), "text": txt[:20000]}


# ===========================================================================
# FINRA — daily short-sale volume (off-exchange), per symbol
# ===========================================================================
def finra_short_volume(ticker: str, days: int = 30) -> dict:
    """Daily short volume as a share of total reported volume. A rising short
    ratio into a catalyst is positioning evidence nobody in a student
    competition has."""
    out, missing = [], 0
    d = date.today()
    while len(out) < days and missing < 12:
        d -= timedelta(days=1)
        if d.weekday() >= 5:
            continue
        url = f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{d.strftime('%Y%m%d')}.txt"
        try:
            txt = HTTP.get_text(url, ttl_hours=24 * 30, check_robots=False)
        except Exception:  # noqa: BLE001
            missing += 1
            continue
        for line in txt.splitlines()[1:]:
            parts = line.split("|")
            if len(parts) >= 5 and parts[1].upper() == ticker.upper():
                try:
                    sv, tv = float(parts[2]), float(parts[4])
                    out.append({"date": d.isoformat(), "offexchange_short_volume": sv,
                                "offexchange_total_volume": tv,
                                "offexchange_short_pct": round(100 * sv / tv, 2) if tv else None})
                except ValueError:
                    pass
                break
    out.sort(key=lambda r: r["date"])
    avg = (round(sum(r["offexchange_short_pct"] for r in out if r["offexchange_short_pct"]) / max(1, len(out)), 2)
           if out else None)
    return {"source": "finra/regsho-daily", "ticker": ticker.upper(), "n_days": len(out),
            "avg_offexchange_short_pct": avg,
            "warning": ("OFF-EXCHANGE (TRF) volume only - roughly 40-60% of the tape, much of it market-maker "
                        "hedging rather than directional shorting. A reading near 50% is NORMAL and does NOT "
                        "mean the stock is 50% shorted. Use the TREND; cite exchange short interest "
                        "(market_data what=short_interest) for the level."),
            "rows": out}


# ===========================================================================
# Prediction markets — market-implied odds on company KPIs and events
# ===========================================================================
KALSHI = "https://api.elections.kalshi.com"


def kalshi_search(query: str, limit: int = 20) -> dict:
    """Search Kalshi for markets about a company. Kalshi lists per-company KPI
    series (headcount, deliveries, customer counts, average fare) and
    earnings-call mention markets — a market-implied distribution on the exact
    operating metric a pitch forecasts."""
    try:
        d = HTTP.get_json(f"{KALSHI}/v1/search/series?query={quote_plus(query)}&limit={limit}",
                          ttl_hours=6, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("kalshi_search", e)
    toks = [t for t in query.lower().split() if len(t) > 2]
    rows, offtopic = [], 0
    for c in d.get("current_page", []):
        blob = " ".join(str(c.get(k) or "") for k in
                        ("series_ticker", "series_title", "event_title", "event_subtitle")).lower()
        row = {"series_ticker": c.get("series_ticker"), "series_title": c.get("series_title"),
               "event_ticker": c.get("event_ticker"), "event_title": c.get("event_title"),
               "event_subtitle": c.get("event_subtitle"), "recent_volume": c.get("recent_volume")}
        # Kalshi's search returns loosely-related markets (a semiconductor name
        # came back with NHL contracts). Keep only rows that actually mention
        # the query, so noise is never handed over as market evidence.
        if not toks or any(t in blob for t in toks):
            rows.append(row)
        else:
            offtopic += 1
    return {"source": "kalshi/search", "query": query, "total": d.get("total_results_count"),
            "n_relevant": len(rows), "n_dropped_offtopic": offtopic,
            "note": "no prediction market found for this company" if not rows else "",
            "results": rows}


def _kalshi_price(m: dict) -> dict:
    def f(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return None
    return {"ticker": m.get("ticker"), "title": m.get("yes_sub_title") or m.get("title"),
            "yes_bid": f(m.get("yes_bid_dollars")), "yes_ask": f(m.get("yes_ask_dollars")),
            "last": f(m.get("last_price_dollars")), "previous": f(m.get("previous_price_dollars")),
            "volume": f(m.get("volume_fp")), "open_interest": f(m.get("open_interest_fp")),
            "liquidity": f(m.get("liquidity_dollars")), "floor_strike": m.get("floor_strike"),
            "close_time": m.get("close_time"), "status": m.get("status"), "rules": m.get("rules_primary")}


def kalshi_markets(series_ticker: str, limit: int = 40) -> dict:
    """The strike ladder and prices for a Kalshi series. Prices are in dollars
    = implied probability; the ladder gives you the market's distribution."""
    try:
        d = HTTP.get_json(f"{KALSHI}/trade-api/v2/markets?series_ticker={quote(series_ticker)}&limit={limit}",
                          ttl_hours=3, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("kalshi_markets", e)
    mk = [_kalshi_price(m) for m in d.get("markets", [])]
    mk.sort(key=lambda r: (r["floor_strike"] is None, r["floor_strike"] or 0))
    # A settled market's "price" is its outcome, not a probability, so it must
    # never be quoted as market-implied odds. And liquidity is judged on volume
    # alone: `last` comes back as 0.0 rather than None, so testing it for None
    # marked every untraded strike as traded - the exact failure this field
    # existed to prevent.
    live = [m for m in mk if (m.get("status") or "").lower() in ("active", "open", "")]
    settled = [m for m in mk if m not in live]
    traded = [m for m in live if (m["volume"] or 0) > 0]
    if live and not traded:
        warn = ("NO live market in this ladder has traded. The quoted bid/ask are market-maker postings, "
                "not evidence of anyone's belief - do not cite them as implied probabilities.")
    elif settled:
        warn = "Settled markets are listed separately; their prices are OUTCOMES, not probabilities."
    else:
        warn = ""
    return {"source": "kalshi/markets", "series_ticker": series_ticker,
            "n_live": len(live), "n_settled": len(settled), "n_live_with_volume": len(traded),
            "warning": warn, "live_markets": live, "settled_markets": settled}


def kalshi_market(ticker: str) -> dict:
    try:
        d = HTTP.get_json(f"{KALSHI}/trade-api/v2/markets/{quote(ticker)}", ttl_hours=3, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("kalshi_market", e)
    return {"source": "kalshi/market", **_kalshi_price(d.get("market", {}))}


def polymarket_search(query: str, limit: int = 10) -> dict:
    try:
        d = HTTP.get_json(f"https://gamma-api.polymarket.com/public-search?q={quote_plus(query)}"
                          f"&limit_per_type={limit}", ttl_hours=6, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("polymarket_search", e)
    ev = []
    for e in (d.get("events") or [])[:limit]:
        ms = []
        for m in (e.get("markets") or [])[:6]:
            ms.append({"question": m.get("question"), "outcomes": m.get("outcomes"),
                       "prices": m.get("outcomePrices"), "volume": m.get("volume"),
                       "liquidity": m.get("liquidity"), "end": m.get("endDate")})
        ev.append({"title": e.get("title"), "slug": e.get("slug"), "volume": e.get("volume"), "markets": ms})
    return {"source": "polymarket", "query": query, "events": ev}


def manifold_search(query: str, limit: int = 10) -> dict:
    try:
        d = HTTP.get_json(f"https://api.manifold.markets/v0/search-markets?term={quote_plus(query)}&limit={limit}",
                          ttl_hours=6, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("manifold_search", e)
    return {"source": "manifold", "query": query,
            "markets": [{"question": m.get("question"),
                         "prob": m.get("probability", m.get("p", m.get("lastProb"))), "volume": m.get("volume"),
                         "close": m.get("closeTime"), "url": m.get("url")} for m in (d if isinstance(d, list) else [])]}


# ===========================================================================
# Product / adoption — the TMT-specific KPI proxies
# ===========================================================================
def github_repo(full_name: str) -> dict:
    try:
        d = HTTP.get_json(f"https://api.github.com/repos/{full_name}", ttl_hours=12, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("github_repo", e)
    return {"source": "github", "full_name": d.get("full_name"), "stars": d.get("stargazers_count"),
            "forks": d.get("forks_count"), "open_issues": d.get("open_issues_count"),
            "watchers": d.get("subscribers_count"), "pushed_at": d.get("pushed_at"),
            "created_at": d.get("created_at"), "language": d.get("language"), "archived": d.get("archived")}


def github_search(query: str, limit: int = 8) -> dict:
    try:
        d = HTTP.get_json(f"https://api.github.com/search/repositories?q={quote_plus(query)}&sort=stars&per_page={limit}",
                          ttl_hours=12, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("github_search", e)
    return {"source": "github/search", "total": d.get("total_count"),
            "repos": [{"full_name": r.get("full_name"), "stars": r.get("stargazers_count"),
                       "pushed_at": r.get("pushed_at"), "description": (r.get("description") or "")[:120]}
                      for r in d.get("items", [])]}


def npm_downloads(package: str, period: str = "last-year") -> dict:
    try:
        d = HTTP.get_json(f"https://api.npmjs.org/downloads/range/{period}/{quote(package, safe='@/')}",
                          ttl_hours=24, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("npm_downloads", e)
    rows = d.get("downloads", [])
    monthly: dict[str, int] = {}
    for r in rows:
        monthly[r["day"][:7]] = monthly.get(r["day"][:7], 0) + r["downloads"]
    monthly = _drop_partial_months(monthly)
    return {"source": "npm", "package": package, "n_days": len(rows),
            "note": "partial first/last months dropped", "monthly": monthly}


def pypi_downloads(package: str) -> dict:
    recent = overall = None
    for attempt in range(3):
        try:
            recent = HTTP.get_json(f"https://pypistats.org/api/packages/{quote(package)}/recent",
                                   ttl_hours=24, check_robots=False)
            overall = HTTP.get_json(f"https://pypistats.org/api/packages/{quote(package)}/overall",
                                    ttl_hours=24, check_robots=False)
            break
        except Exception as e:  # noqa: BLE001
            if attempt == 2:
                return _err("pypi_downloads", e)
            time.sleep(5 * (attempt + 1))
    monthly: dict[str, int] = {}
    for r in overall.get("data", []):
        if r.get("category") == "with_mirrors":
            monthly[r["date"][:7]] = monthly.get(r["date"][:7], 0) + r["downloads"]
    monthly = _drop_partial_months(monthly)
    return {"source": "pypistats", "package": package, "recent": recent.get("data"),
            "note": "pypistats retains ~180 days; partial first/last months dropped", "monthly": monthly}


def dockerhub_pulls(repo: str) -> dict:
    try:
        d = HTTP.get_json(f"https://hub.docker.com/v2/repositories/{repo}/", ttl_hours=12, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("dockerhub_pulls", e)
    return {"source": "dockerhub", "repo": repo, "pull_count": d.get("pull_count"),
            "star_count": d.get("star_count"), "last_updated": d.get("last_updated")}


def app_store_search(term: str, country: str = "us", limit: int = 5) -> dict:
    try:
        d = HTTP.get_json(f"https://itunes.apple.com/search?term={quote_plus(term)}&entity=software"
                          f"&country={country}&limit={limit}", ttl_hours=24, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("app_store_search", e)
    return {"source": "itunes/search", "term": term,
            "apps": [{"id": a.get("trackId"), "name": a.get("trackName"), "seller": a.get("sellerName"),
                      "rating": a.get("averageUserRating"), "rating_count": a.get("userRatingCount"),
                      "price": a.get("price"), "version": a.get("version"),
                      "updated": a.get("currentVersionReleaseDate")} for a in d.get("results", [])]}


def app_store_lookup(app_id: int | str, country: str = "us") -> dict:
    """Rating count is a public, monotonically-increasing install proxy. Snapshot
    it over time (or via Wayback) and you have an adoption series."""
    try:
        d = HTTP.get_json(f"https://itunes.apple.com/lookup?id={app_id}&country={country}",
                          ttl_hours=12, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("app_store_lookup", e)
    a = (d.get("results") or [{}])[0]
    keep = ("trackId", "trackName", "sellerName", "averageUserRating", "userRatingCount",
            "averageUserRatingForCurrentVersion", "userRatingCountForCurrentVersion", "price",
            "version", "currentVersionReleaseDate", "releaseNotes", "genres")
    return {"source": "itunes/lookup", **{k: a.get(k) for k in keep if k in a}}


def app_store_top_charts(country: str = "us", kind: str = "top-free", limit: int = 50, genre: str = "") -> dict:
    g = f"/{genre}" if genre else ""
    try:
        d = HTTP.get_json(f"https://rss.marketingtools.apple.com/api/v2/{country}/apps/{kind}{g}/{limit}/apps.json",
                          ttl_hours=12, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("app_store_top_charts", e)
    feed = d.get("feed", {})
    return {"source": "apple/rss", "title": feed.get("title"), "updated": feed.get("updated"),
            "apps": [{"rank": i + 1, "name": a.get("name"), "artist": a.get("artistName")}
                     for i, a in enumerate(feed.get("results", []))]}


def steam_app(appid: int | str) -> dict:
    try:
        d = HTTP.get_json(f"https://store.steampowered.com/api/appdetails?appids={appid}",
                          ttl_hours=24, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("steam_app", e)
    body = (d.get(str(appid)) or {}).get("data", {})
    return {"source": "steam", "name": body.get("name"), "release": body.get("release_date"),
            "price": body.get("price_overview"), "recommendations": body.get("recommendations"),
            "metacritic": body.get("metacritic"), "developers": body.get("developers")}


# ===========================================================================
# Demand / attention
# ===========================================================================
def wikipedia_pageviews(article: str, months: int = 24) -> dict:
    end = date.today().replace(day=1)
    start = (end - timedelta(days=31 * months)).replace(day=1)
    url = (f"https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/"
           f"{quote(article, safe='')}/monthly/{start.strftime('%Y%m%d')}00/{end.strftime('%Y%m%d')}00")
    try:
        d = HTTP.get_json(url, ttl_hours=24, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("wikipedia_pageviews", e)
    rows = [{"month": i["timestamp"][:6], "views": i["views"]} for i in d.get("items", [])]
    # The current month is partial and reads as a collapse; drop it.
    this_month = date.today().strftime("%Y%m")
    rows = [r for r in rows if r["month"] != this_month]
    if len(rows) < max(3, int(months * 0.5)):
        return {"source": "wikimedia/pageviews", "article": article, "rows": rows,
                "error": f"only {len(rows)} months returned for article {article!r} - the title is probably "
                         "wrong (Wikipedia titles are case- and disambiguation-sensitive). Verify the exact "
                         "article name before using this."}
    return {"source": "wikimedia/pageviews", "article": article,
            "note": "current (incomplete) month excluded", "rows": rows}


def hn_search(query: str, limit: int = 20, days: int = 365) -> dict:
    since = int(time.time()) - days * 86400
    try:
        d = HTTP.get_json(f"https://hn.algolia.com/api/v1/search?query={quote_plus(query)}"
                          f"&tags=story&numericFilters=created_at_i>{since}&hitsPerPage={limit}",
                          ttl_hours=6, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("hn_search", e)
    return {"source": "hn/algolia", "query": query, "n_hits": d.get("nbHits"),
            "stories": [{"title": h.get("title"), "points": h.get("points"), "comments": h.get("num_comments"),
                         "date": (h.get("created_at") or "")[:10], "url": h.get("url"),
                         "hn_url": f"https://news.ycombinator.com/item?id={h.get('objectID')}"}
                        for h in d.get("hits", [])]}


def gdelt_news(query: str, n: int = 25, days: int = 90) -> dict:
    url = (f"https://api.gdeltproject.org/api/v2/doc/doc?query={quote_plus(query)}&mode=artlist"
           f"&maxrecords={min(n, 75)}&format=json&timespan={days}d&sort=datedesc")
    try:
        d = HTTP.get_json(url, ttl_hours=6, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("gdelt_news", e)
    return {"source": "gdelt", "query": query,
            "articles": [{"title": a.get("title"), "url": a.get("url"), "domain": a.get("domain"),
                          "seendate": a.get("seendate")} for a in d.get("articles", [])[:n]]}


# ===========================================================================
# Hiring — headcount intent by function and geography
# ===========================================================================
def job_board(company_slug: str, provider: str = "greenhouse") -> dict:
    """Public ATS job boards. Greenhouse and Lever expose full listings as JSON;
    counting openings by department and location over time is a direct read on
    where management is spending, well before it shows up in opex."""
    try:
        if provider == "greenhouse":
            # /jobs carries no department; /departments carries the mapping.
            dep = HTTP.get_json(f"https://boards-api.greenhouse.io/v1/boards/{quote(company_slug)}/departments",
                                ttl_hours=12, check_robots=False)
            jobs = []
            for dept in dep.get("departments", []):
                for j in dept.get("jobs", []):
                    jobs.append({"title": j.get("title"), "location": (j.get("location") or {}).get("name"),
                                 "updated_at": j.get("updated_at"), "department": dept.get("name")})
            if not jobs:
                d = HTTP.get_json(f"https://boards-api.greenhouse.io/v1/boards/{quote(company_slug)}/jobs",
                                  ttl_hours=12, check_robots=False)
                jobs = [{"title": j.get("title"), "location": (j.get("location") or {}).get("name"),
                         "updated_at": j.get("updated_at"), "department": None} for j in d.get("jobs", [])]
        elif provider == "lever":
            d = HTTP.get_json(f"https://api.lever.co/v0/postings/{quote(company_slug)}?mode=json",
                              ttl_hours=12, check_robots=False)
            jobs = [{"title": j.get("text"), "location": (j.get("categories") or {}).get("location"),
                     "department": (j.get("categories") or {}).get("team"),
                     "updated_at": j.get("createdAt")} for j in (d if isinstance(d, list) else [])]
        elif provider == "ashby":
            d = HTTP.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{quote(company_slug)}",
                              ttl_hours=12, check_robots=False)
            jobs = [{"title": j.get("title"), "location": j.get("location"),
                     "department": j.get("department"), "updated_at": j.get("publishedAt")}
                    for j in d.get("jobs", [])]
        else:
            return {"error": f"unknown provider {provider}; use greenhouse | lever | ashby"}
    except Exception as e:  # noqa: BLE001
        return _err(f"job_board/{provider}", e)
    by_dept: dict[str, int] = {}
    by_loc: dict[str, int] = {}
    for j in jobs:
        by_dept[j.get("department") or "?"] = by_dept.get(j.get("department") or "?", 0) + 1
        by_loc[j.get("location") or "?"] = by_loc.get(j.get("location") or "?", 0) + 1
    return {"source": f"{provider}/job-board", "company": company_slug, "n_openings": len(jobs),
            "by_department": dict(sorted(by_dept.items(), key=lambda kv: -kv[1])),
            "by_location": dict(sorted(by_loc.items(), key=lambda kv: -kv[1])[:25]),
            "jobs": jobs[:120]}


# ===========================================================================
# Government / legal
# ===========================================================================
def usaspending_awards(recipient: str, start: str = "", end: str = "", limit: int = 30) -> dict:
    """Federal contract and grant awards by recipient name. For any company with
    a government end-market this is a revenue series the street models from
    press releases."""
    start = start or (date.today() - timedelta(days=730)).isoformat()
    end = end or date.today().isoformat()
    # recipient_search_text matches the awardee. `keywords` matched award
    # DESCRIPTIONS, so a reseller's contract came back as the company's own.
    payload = {"filters": {"recipient_search_text": [recipient], "award_type_codes": ["A", "B", "C", "D"],
                           "time_period": [{"start_date": start, "end_date": end}]},
               "fields": ["Award ID", "Recipient Name", "Award Amount", "Awarding Agency",
                          "Awarding Sub Agency", "Start Date", "End Date", "Description"],
               "sort": "Award Amount", "order": "desc", "limit": limit, "page": 1}
    try:
        d = HTTP.post_json("https://api.usaspending.gov/api/v2/search/spending_by_award/", payload)
    except Exception as e:  # noqa: BLE001
        return _err("usaspending", e)
    rows = d.get("results", [])
    total = sum(r.get("Award Amount") or 0 for r in rows)
    return {"source": "usaspending", "recipient": recipient, "window": [start, end],
            "n": len(rows), "sum_of_returned_awards_usd": total,
            "note": ("top %d awards by amount only - NOT total federal revenue, and check each "
                     "Recipient Name really is the company" % limit),
            "awards": rows}


def clinical_trials(sponsor: str, limit: int = 20) -> dict:
    try:
        d = HTTP.get_json(f"https://clinicaltrials.gov/api/v2/studies?query.spons={quote_plus(sponsor)}"
                          f"&pageSize={limit}&sort=LastUpdatePostDate:desc", ttl_hours=24, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("clinical_trials", e)
    out = []
    for s in d.get("studies", []):
        p = s.get("protocolSection", {})
        out.append({"nct": p.get("identificationModule", {}).get("nctId"),
                    "title": (p.get("identificationModule", {}).get("briefTitle") or "")[:120],
                    "status": p.get("statusModule", {}).get("overallStatus"),
                    "phase": p.get("designModule", {}).get("phases"),
                    "completion": (p.get("statusModule", {}).get("primaryCompletionDateStruct") or {}).get("date")})
    return {"source": "clinicaltrials.gov", "sponsor": sponsor, "studies": out}


def openfda_events(query: str, endpoint: str = "drug/event", limit: int = 5) -> dict:
    try:
        d = HTTP.get_json(f"https://api.fda.gov/{endpoint}.json?search={quote_plus(query)}&limit={limit}",
                          ttl_hours=24, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("openfda", e)
    return {"source": "openfda", "endpoint": endpoint, "total": (d.get("meta") or {}).get("results", {}).get("total"),
            "n_returned": len(d.get("results", []))}


def senate_lobbying(client: str, limit: int = 20) -> dict:
    try:
        d = HTTP.get_json(f"https://lda.senate.gov/api/v1/filings/?client_name={quote_plus(client)}"
                          f"&page_size={limit}&ordering=-dt_posted", ttl_hours=24, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("senate_lobbying", e)
    rows = [{"period": f.get("filing_period_display"), "year": f.get("filing_year"),
             "amount": f.get("income") or f.get("expenses"), "registrant": (f.get("registrant") or {}).get("name"),
             "issues": [x.get("general_issue_code_display") for x in (f.get("lobbying_activities") or [])][:6]}
            for f in d.get("results", [])]
    return {"source": "senate/lda", "client": client, "count": d.get("count"), "filings": rows}


# ===========================================================================
# Macro / trade
# ===========================================================================
def bls_series(series_id: str, start_year: int | None = None, end_year: int | None = None) -> dict:
    """BLS public API v1 (no key). Employment, CPI, PPI, earnings by industry —
    e.g. CES5051200001 is software-publisher employment."""
    y2 = end_year or date.today().year
    y1 = start_year or (y2 - 5)
    try:
        d = HTTP.get_json(f"https://api.bls.gov/publicAPI/v1/timeseries/data/{quote(series_id)}"
                          f"?startyear={y1}&endyear={y2}", ttl_hours=24 * 7, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("bls", e)
    series = (d.get("Results", {}).get("series") or [{}])[0]
    rows = [{"period": f"{x['year']}-{x['periodName']}", "value": x.get("value")}
            for x in reversed(series.get("data", []))]
    if not rows:
        return {"source": "bls", "series_id": series_id,
                "error": f"no observations for series {series_id!r} - check the series id"}
    return {"source": "bls", "series_id": series_id, "status": d.get("status"), "rows": rows}


def comtrade(reporter: int = 842, period: str = "2024", hs_code: str = "8471", flow: str = "M") -> dict:
    """UN Comtrade preview: import/export volumes by HS code. Hardware supply
    chains, semis, devices."""
    try:
        d = HTTP.get_json(f"https://comtradeapi.un.org/public/v1/preview/C/A/HS?reporterCode={reporter}"
                          f"&period={period}&cmdCode={hs_code}&flowCode={flow}", ttl_hours=24 * 7, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return _err("comtrade", e)
    rows = [{"partner": r.get("partnerDesc"), "value_usd": r.get("primaryValue"), "qty": r.get("qty")}
            for r in d.get("data", [])[:40]]
    return {"source": "un/comtrade", "reporter": reporter, "period": period, "hs": hs_code, "flow": flow, "rows": rows}


def fred_series(series_id: str) -> dict:
    """FRED. Uses the API when FRED_API_KEY is set, else the public CSV export."""
    try:
        if config.FRED_API_KEY:
            d = HTTP.get_json(f"https://api.stlouisfed.org/fred/series/observations?series_id={quote(series_id)}"
                              f"&api_key={config.FRED_API_KEY}&file_type=json", ttl_hours=24, check_robots=False)
            rows = [{"date": o["date"], "value": o["value"]} for o in d.get("observations", [])][-60:]
        else:
            txt = HTTP.get_text(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={quote(series_id)}",
                                ttl_hours=24, check_robots=False)
            rows = [{"date": r[0], "value": r[1]} for r in list(csv.reader(io.StringIO(txt)))[1:]][-60:]
    except Exception as e:  # noqa: BLE001
        return _err("fred", e)
    return {"source": "fred", "series_id": series_id, "rows": rows}


# ===========================================================================
# Archaeology
# ===========================================================================
def wayback_snapshots(url: str, from_year: int | None = None, limit: int = 40) -> dict:
    """CDX index of every archived snapshot of a URL. Pricing-page and
    product-page archaeology: when did the price change, when did a SKU appear."""
    frm = f"&from={from_year}" if from_year else ""
    # A NEGATIVE limit asks CDX for the most recent n captures. A positive one
    # returns the oldest, which made pricing archaeology come back with 2014
    # pages and never reach the present.
    cdx = (f"https://web.archive.org/cdx/search/cdx?url={quote_plus(url)}&output=json"
           f"&limit=-{abs(limit)}&collapse=digest{frm}")
    rows, last_err = None, None
    for attempt in range(3):          # the Internet Archive 503s intermittently
        try:
            rows = json.loads(HTTP.get_text(cdx, ttl_hours=24, check_robots=False))
            break
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(3 * (attempt + 1))
    if rows is None:
        return _err("wayback_cdx", last_err or RuntimeError("no response from the Internet Archive"))
    if not rows or len(rows) < 2:
        return {"source": "wayback/cdx", "url": url, "snapshots": []}
    hdr = rows[0]
    out = []
    for r in rows[1:]:
        d = dict(zip(hdr, r))
        ts = d.get("timestamp", "")
        out.append({"timestamp": ts, "date": f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}", "status": d.get("statuscode"),
                    "snapshot_url": f"https://web.archive.org/web/{ts}/{d.get('original', url)}"})
    out.sort(key=lambda r: r["timestamp"], reverse=True)
    return {"source": "wayback/cdx", "url": url, "n": len(out),
            "note": "newest first; fetch_url a snapshot_url to cite what the page said on that date",
            "snapshots": out}


# ===========================================================================
# Registry, for the tool layer and the screen bundle
# ===========================================================================
REGISTRY = {
    "yahoo_estimates": yahoo_estimates, "yahoo_quote": yahoo_quote, "yahoo_prices": yahoo_prices,
    "yahoo_options": yahoo_options, "nasdaq_short_interest": nasdaq_short_interest,
    "nasdaq_institutional": nasdaq_institutional, "nasdaq_earnings_calendar": nasdaq_earnings_calendar,
    "openinsider": openinsider, "finra_short_volume": finra_short_volume,
    "kalshi_search": kalshi_search, "kalshi_markets": kalshi_markets, "kalshi_market": kalshi_market,
    "polymarket_search": polymarket_search, "manifold_search": manifold_search,
    "github_repo": github_repo, "github_search": github_search, "npm_downloads": npm_downloads,
    "pypi_downloads": pypi_downloads, "dockerhub_pulls": dockerhub_pulls,
    "app_store_search": app_store_search, "app_store_lookup": app_store_lookup,
    "app_store_top_charts": app_store_top_charts, "steam_app": steam_app,
    "wikipedia_pageviews": wikipedia_pageviews, "hn_search": hn_search, "gdelt_news": gdelt_news,
    "job_board": job_board, "usaspending_awards": usaspending_awards, "clinical_trials": clinical_trials,
    "openfda_events": openfda_events, "senate_lobbying": senate_lobbying,
    "bls_series": bls_series, "comtrade": comtrade, "fred_series": fred_series,
    "wayback_snapshots": wayback_snapshots,
}
