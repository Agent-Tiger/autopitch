"""Stage 1 — the screen. Cheap per ticker, broad by design.

  python screen.py [--tickers AAA,BBB] [--limit 300] [--workers 4] [--min-float 2e8] [--max-float 2e10]

For each ticker the harness assembles a compact public-evidence bundle (10-K
Items 1/1A/7 excerpts, the last two earnings releases, twelve months of 8-K
item codes, insider summary, revenue frames, price stats if a provider is
configured) and one Opus call — with a few web searches — answers a fixed form:
which archetype if any, what is undigested, the central debate, why a
mispricing would exist, candidate angles long and short, six 1-5 scores.

Output: data/shortlist.tsv (sorted by composite) and data/screen/<TICKER>.json.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date

import config
from harness import altdata as A
from harness import sources as S
from harness import universe as U
from harness.cli_backend import make_llm
from harness.llm import CostMeter

SCREEN_DIR = config.DATA_DIR / "screen"
SCREEN_CACHE = S.SourceCache(config.SHARED_DIR / "screen_cache")

SCREEN_SCHEMA = {
    "type": "object",
    "properties": {
        "ticker": {"type": "string"},
        "one_line_what_it_does": {"type": "string"},
        "archetypes": {"type": "array", "items": {"type": "string", "enum": [
            "corporate_event", "narrative_dislocation", "cycle_position", "orphaned", "undigested_information", "none"]}},
        "undigested": {"type": "array", "items": {
            "type": "object",
            "properties": {"item": {"type": "string"}, "why_it_matters": {"type": "string"}, "where_seen": {"type": "string"}},
            "required": ["item", "why_it_matters", "where_seen"], "additionalProperties": False}},
        "central_debate": {"type": "string"},
        "why_mispricing_would_exist": {"type": "string"},
        "candidate_angles": {"type": "array", "items": {
            "type": "object",
            "properties": {"direction": {"type": "string", "enum": ["long", "short"]}, "angle": {"type": "string"},
                           "key_variable": {"type": "string"}, "public_evidence_available": {"type": "string"},
                           "catalyst": {"type": "string"}, "catalyst_date": {"type": "string"},
                           "contrarian_score": {"type": "integer"}},
            "required": ["direction", "angle", "key_variable", "public_evidence_available", "catalyst", "catalyst_date",
                         "contrarian_score"], "additionalProperties": False}},
        "scores": {"type": "object", "properties": {
            "undigested_information": {"type": "integer"}, "live_debate": {"type": "integer"},
            "evidence_gettable": {"type": "integer"}, "hard_catalyst": {"type": "integer"},
            "model_fit": {"type": "integer"}, "uncrowded": {"type": "integer"}},
            "required": ["undigested_information", "live_debate", "evidence_gettable", "hard_catalyst", "model_fit", "uncrowded"],
            "additionalProperties": False},
        "calendar": {"type": "object", "properties": {
            "next_earnings_estimate": {"type": "string"},
            "other_dated_events": {"type": "array", "items": {"type": "string"}}},
            "required": ["next_earnings_estimate", "other_dated_events"], "additionalProperties": False},
        "verdict": {"type": "string", "enum": ["pursue", "maybe", "skip"]},
        "rationale": {"type": "string"},
    },
    "required": ["ticker", "one_line_what_it_does", "archetypes", "undigested", "central_debate",
                 "why_mispricing_would_exist", "candidate_angles", "scores", "calendar", "verdict", "rationale"],
    "additionalProperties": False,
}

SCREEN_SYSTEM = """You are triaging tickers for a stock-pitch research program. You get a public-evidence bundle for one
company and may run a few web searches for the last 90 days of news. Decide whether this name could support a
well-founded, non-consensus, heavily researched pitch with a dated catalyst inside the horizon and an asymmetric, honestly-estimated risk/reward.

What makes a name pitchable (from studying ~30 winning pitches):
- Something has happened or is happening that the price has not fully digested: an acquisition, spin, CEO change,
  restructuring, a disclosure or segment change, a contract, a regulatory event, a large drawdown on a checkable
  story, a cycle turn, an index or ownership change, a business that is simply under-covered.
- The variable the stock turns on is OBSERVABLE from public information (filings of the company and its
  competitors/customers, government or industry data, public pricing, insider filings, digital exhaust) - not an
  unknowable macro variable.
- A hard, dated catalyst inside the horizon tests the view.
- The thesis driver can be the most visible variable in a simple model (<=3 revenue drivers is ideal).
- Room to say something a judge has not already read in a sell-side note; a name where the obvious debate is
  already resolved scores low even if it is easy to research.

The bundle may include CONSENSUS (analyst EPS/revenue estimates, price targets, buy-hold-sell distribution,
next earnings date, earnings-surprise history, recent rating changes), POSITIONING (exchange short interest,
days-to-cover, institutional ownership), and PREDICTION MARKETS (Kalshi series on this company's KPIs). Use them:
a name where 24 analysts cluster tightly and the stock sits at the mean target is crowded; a name where the
estimate range is wide, short interest is high and moving, or a KPI prediction market disagrees with the
sell-side, is where a variant view can live. Say explicitly what consensus expects and where a differentiated
view could sit.

Score 1-5 on each of the six dimensions. Propose 2-4 candidate angles (long AND short where credible), each with the
single variable it turns on. List concretely what looks undigested and where you saw it. Verdict: pursue / maybe /
skip. Be blunt; most names should be 'skip' or 'maybe'. Do not invent facts; if the bundle is thin, say so."""

WEIGHTS = {"undigested_information": 0.30, "evidence_gettable": 0.20, "hard_catalyst": 0.20,
           "uncrowded": 0.15, "model_fit": 0.10, "live_debate": 0.05}


def composite(scores: dict) -> float:
    return round(100 * sum(WEIGHTS[k] * (scores.get(k, 0) - 1) / 4 for k in WEIGHTS), 1)


def bundle(ticker: str, cik: int) -> str:
    e = S.EDGAR
    parts = [f"TICKER {ticker}  CIK {cik}  TODAY {date.today().isoformat()}"]
    try:
        parts.append("PROFILE: " + json.dumps(e.profile(cik)))
    except Exception as ex:  # noqa: BLE001
        parts.append(f"PROFILE: unavailable ({ex})")
    try:
        parts.append("MARKET CAP / FLOAT: " + json.dumps(S.market_cap(ticker, cik)))
    except Exception as ex:  # noqa: BLE001
        parts.append(f"MARKET CAP: unavailable ({ex})")
    # 10-K excerpts
    try:
        tenk = e.filings(cik, forms=["10-K"], limit=1)
        if tenk:
            sid, text, meta = e.fetch_filing(tenk[0], SCREEN_CACHE)
            secs = S.slice_10k(text)
            parts.append(f"10-K filed {tenk[0].filed} ({meta['url']})")
            parts.append("ITEM 1 (excerpt):\n" + secs.get("1", text[:12000])[:12000])
            parts.append("ITEM 1A (excerpt):\n" + secs.get("1a", "")[:7000])
            parts.append("ITEM 7 (excerpt):\n" + secs.get("7", "")[:10000])
    except Exception as ex:  # noqa: BLE001
        parts.append(f"10-K: unavailable ({ex})")
    # earnings releases
    try:
        eks = [f for f in e.filings(cik, forms=["8-K"], limit=30) if "2.02" in (f.items or "")][:2]
        for f in eks:
            urls = e.exhibit_urls(f, "ex99")
            if urls:
                sid, text, meta = S.fetch_url(urls[0], SCREEN_CACHE, kind="edgar:8-K", title=f"earnings release {f.filed}")
                parts.append(f"EARNINGS RELEASE filed {f.filed} ({urls[0]}):\n{text[:7000]}")
    except Exception as ex:  # noqa: BLE001
        parts.append(f"EARNINGS RELEASES: unavailable ({ex})")
    # 8-K items
    try:
        since = (date.today().replace(year=date.today().year - 1)).isoformat()
        eight = e.filings(cik, forms=["8-K", "8-K/A"], limit=60, since=since)
        parts.append("8-K ITEMS (12 months): " + "; ".join(f"{f.filed} [{f.items}]" for f in eight))
        others = e.filings(cik, forms=["SC 13D", "SC 13D/A", "SC 13G", "SC 13G/A", "S-1", "S-3", "424B4", "424B5",
                                        "DEFA14A", "DEFM14A", "10-K/A", "10-Q/A", "NT 10-K", "NT 10-Q"], limit=30, since=since)
        if others:
            parts.append("OTHER NOTABLE FILINGS (12 months): " + "; ".join(f"{f.filed} {f.form}" for f in others))
    except Exception as ex:  # noqa: BLE001
        parts.append(f"8-K list: unavailable ({ex})")
    # insiders
    try:
        parts.append("INSIDERS (6 months): " + json.dumps(S.summarize_insiders(e.insider_transactions(cik, months=6, limit=25))))
    except Exception as ex:  # noqa: BLE001
        parts.append(f"INSIDERS: unavailable ({ex})")
    # revenue frames
    try:
        concept, rows = e.revenue_series(cik)
        parts.append(f"REVENUE FRAMES ({concept}): " + json.dumps([(r['frame'], r['val']) for r in rows[-10:]]))
    except Exception as ex:  # noqa: BLE001
        parts.append(f"REVENUE: unavailable ({ex})")
    # prices
    try:
        px = A.yahoo_prices(ticker, "2y")
        rows = px.get("rows") or []
        if rows:
            bench = (A.yahoo_prices("SPY", "2y").get("rows") or [])
            parts.append("PRICE STATS: " + json.dumps(S.price_stats(rows, bench)))
        else:
            parts.append("PRICE STATS: unavailable " + str(px.get("error", "")))
    except Exception as ex:  # noqa: BLE001
        parts.append(f"PRICE STATS: unavailable ({ex})")
    # what the street expects
    try:
        est = A.yahoo_estimates(ticker)
        if est.get("error"):
            parts.append("CONSENSUS: unavailable (" + str(est["error"])[:120] + ")")
        else:
            parts.append("CONSENSUS: " + json.dumps({k: est.get(k) for k in
                         ("price_targets", "estimates", "recommendation_trend", "earnings_dates",
                          "key_stats", "earnings_history", "rating_changes")}, default=str)[:9000])
    except Exception as ex:  # noqa: BLE001
        parts.append(f"CONSENSUS: unavailable ({ex})")
    # positioning
    try:
        si = A.nasdaq_short_interest(ticker)
        inst = A.nasdaq_institutional(ticker)
        parts.append("POSITIONING: short_interest=" + json.dumps(si.get("rows", [])[:4])
                     + " | institutional=" + json.dumps(inst.get("summary"), default=str)[:600])
    except Exception as ex:  # noqa: BLE001
        parts.append(f"POSITIONING: unavailable ({ex})")
    # market-implied odds on this company's KPIs
    try:
        company = (e.profile(cik).get("name") or ticker).split()[0]
        k = A.kalshi_search(company, limit=10)
        if k.get("results"):
            parts.append("PREDICTION MARKETS (Kalshi): " + json.dumps(k["results"][:8]))
    except Exception as ex:  # noqa: BLE001
        parts.append(f"PREDICTION MARKETS: unavailable ({ex})")
    return "\n\n".join(parts)


def _extract(run) -> dict | None:
    """The CLI backend puts validated structured output in run.payloads; the
    API backend returns prose. Accept either."""
    for p in run.payloads:
        if isinstance(p, dict) and "verdict" in p and "scores" in p:
            return p
    text = run.final_text or ""
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            return None
    return None


def screen_one(row: dict, llm) -> dict:
    t, cik = row["ticker"], int(row["cik"])
    out_path = SCREEN_DIR / f"{t}.json"
    if out_path.exists():
        return json.loads(out_path.read_text(encoding="utf-8"))
    b = bundle(t, cik)
    run = llm.run_agent(model=config.SCREEN_MODEL, system=SCREEN_SYSTEM, user=b, tools=[], effort=config.SCREEN_EFFORT, label=f"screen:{t}",
                        max_turns=6, web_search_uses=4, json_schema=SCREEN_SCHEMA,
                        budget_usd=config.SCREEN_BUDGET_USD_PER_TICKER)
    data = _extract(run)
    if data is None:
        # Structured output can come back empty when the turn ends on a tool
        # result; ask for the JSON in prose instead.
        user = b + "\n\nRespond with ONLY a JSON object matching this schema:\n" + json.dumps(SCREEN_SCHEMA)
        run = llm.run_agent(model=config.SCREEN_MODEL, system=SCREEN_SYSTEM, user=user, tools=[],
                            effort=config.SCREEN_EFFORT, max_turns=6, web_search_uses=0,
                            budget_usd=config.SCREEN_BUDGET_USD_PER_TICKER)
        data = _extract(run)
    if data is None:
        raise RuntimeError(f"screen returned no JSON (stop={run.stop_reason}; "
                           f"text={(run.final_text or '')[:200]!r})")
    data["ticker"] = t
    data["composite"] = composite(data.get("scores", {}))
    data["cost_usd"] = round(run.cost_usd, 3)
    data["universe_row"] = row
    out_path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    return data


FIELDS = ["ticker", "name", "public_float_usd", "verdict", "composite", "archetypes", "one_line", "central_debate",
          "top_angle", "next_earnings", "cost_usd"]


def write_shortlist(results: list[dict]) -> None:
    rows = []
    for d in results:
        angles = sorted(d.get("candidate_angles", []), key=lambda a: -a.get("contrarian_score", 0))
        top = angles[0] if angles else {}
        rows.append({"ticker": d["ticker"], "name": d.get("universe_row", {}).get("name", ""),
                     "public_float_usd": d.get("universe_row", {}).get("public_float_usd", ""),
                     "verdict": d.get("verdict"), "composite": d.get("composite"),
                     "archetypes": ",".join(d.get("archetypes", [])), "one_line": d.get("one_line_what_it_does", "")[:160],
                     "central_debate": d.get("central_debate", "")[:200],
                     "top_angle": (f"[{top.get('direction')}] {top.get('angle', '')}"[:200] if top else ""),
                     "next_earnings": d.get("calendar", {}).get("next_earnings_estimate", ""), "cost_usd": d.get("cost_usd")})
    order = {"pursue": 0, "maybe": 1, "skip": 2}
    rows.sort(key=lambda r: (order.get(r["verdict"], 3), -(r["composite"] or 0)))
    config.SHORTLIST_TSV.parent.mkdir(parents=True, exist_ok=True)
    with config.SHORTLIST_TSV.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, delimiter="\t")
        w.writeheader()
        w.writerows(rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tickers", default="", help="comma-separated; default = universe.tsv")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--min-float", type=float, default=None)
    ap.add_argument("--max-float", type=float, default=None)
    a = ap.parse_args()
    SCREEN_DIR.mkdir(parents=True, exist_ok=True)

    if a.tickers:
        rows = []
        for t in [x.strip().upper() for x in a.tickers.split(",") if x.strip()]:
            d = S.EDGAR.resolve(t)
            rows.append({"ticker": t, "cik": d["cik"], "name": d.get("name", ""), "public_float_usd": ""})
    else:
        rows = U.load()
        if a.min_float is not None:
            rows = [r for r in rows if r["public_float_usd"] >= a.min_float]
        if a.max_float is not None:
            rows = [r for r in rows if r["public_float_usd"] <= a.max_float]
    if a.limit:
        rows = rows[:a.limit]

    meter = CostMeter()
    llm = make_llm(meter, print)
    print(f"[screen] {len(rows)} tickers, {a.workers} workers")
    results, t0 = [], time.time()
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(screen_one, r, llm): r for r in rows}
        for i, fut in enumerate(as_completed(futs), 1):
            r = futs[fut]
            try:
                d = fut.result()
                results.append(d)
                print(f"[screen] {i}/{len(rows)} {r['ticker']}: {d['verdict']} {d['composite']} "
                      f"{','.join(d.get('archetypes', []))} (${meter.usd:.2f} cum)")
            except Exception as e:  # noqa: BLE001
                print(f"[screen] {r['ticker']}: FAILED {type(e).__name__}: {e}")
                traceback.print_exc(limit=2)
            if i % 10 == 0:
                write_shortlist(results)
    # include earlier runs already on disk
    seen = {d["ticker"] for d in results}
    for p in SCREEN_DIR.glob("*.json"):
        if p.stem not in seen:
            try:
                results.append(json.loads(p.read_text(encoding="utf-8")))
            except json.JSONDecodeError:
                pass
    write_shortlist(results)
    print(f"[screen] done: {len(results)} results in {(time.time() - t0) / 60:.1f} min, ${meter.usd:.2f}; "
          f"shortlist at {config.SHORTLIST_TSV}")


if __name__ == "__main__":
    main()
