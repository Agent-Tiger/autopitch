"""Stage 2 — deep research on one ticker, autoresearch style.

  python research.py TICKER [--branches 3] [--iters 30] [--budget 400] [--skip-base] [--only-branch k]

Phases:
  A  base load     — a sequence of focused read-everything tasks, each in a fresh context, each writing notes
  B  divergence    — the agent proposes N candidate theses (long and short); the judge picks the top K
  C  loop          — per branch: build v1, then iterate one move at a time; each version is gated, verified,
                     red-teamed, and judged pairwise against the current best; keep or revert
  D  tournament    — the branches' best versions compete; the winner is rendered into best/
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import config
import deepdive
from harness import sources as S
from harness.judge import verify, red_team, pairwise, absolute, tournament, total, reusable_verdicts
from harness.cli_backend import make_llm
from harness.llm import CostMeter, is_concession
from harness.schema import hard_gates, gates_passed, all_claims, render_memo, render_deck_outline, SKIP_PREVERIFY
from harness.tools import build_tools
from harness.workspace import Workspace, Branch

# Exit code for "stopped by infrastructure, resumable" (EX_TEMPFAIL). autopitch.py
# retries the same experiment instead of recording it as a failed idea.
EXIT_INFRA = 75
INFRA_ABORTED = [False]

TERSE_NOTES = """

# NOTE STYLE (token budget)
Write `write_note` content and `finish_task` summaries in terse telegraphic style, like a lab notebook: fragments, no filler or pleasantries, no restating the task, symbols and numbers over sentences, short words. Keep every number, date, unit, source_id, offset and verbatim quote EXACT and complete; never shorten a source_id or a quoted passage; do not drop negative results or caveats (say them in fewer words). Tables beat paragraphs. Do not repeat what is already in another note: cite it by note name. This applies ONLY to notes and summaries: the pitch fields and memo you submit with write_pitch stay in clear, full sentences for a human reader, and your own reasoning is unaffected.
"""


def _mandate_block() -> str:
    M = config.MANDATE
    band = (f"${(M.mcap_min_usd or 0) / 1e9:.1f}B" + (f" to ${M.mcap_max_usd / 1e9:.0f}B" if M.mcap_max_usd else " and up"))
    lines = [f"\n\n## Mandate for this run: {M.label} (`{M.name}`)",
             f"- Horizon: {M.horizon_months} months by default; the gate accepts {M.horizon_min}-{M.horizon_max}.",
             f"- Market cap band: {band}.",
             f"- Directions allowed: {', '.join(M.directions)}.",
             f"- Bear-case probability at least {M.min_bear_probability:.0%}; reward/risk (net prob-weighted return / "
             f"bear loss) at least {M.min_reward_risk:.2f}.",
             ("- Probability-weighted return floor: " + (f"{M.min_expected_return:.0%} net of carry. This is a filter "
              "on ideas, not a number to reach: if the honest odds do not clear it, say so and submit the honest "
              "version." if M.min_expected_return is not None else "none.")),
             f"- Memo word cap: {M.memo_max_words or 'none'}."]
    if M.extra_rules:
        lines.append(f"- {M.extra_rules}")
    return "\n".join(lines) + "\n"


def _read_with_addendum(path):
    return path.read_text(encoding="utf-8") + _mandate_block()

PROGRAM = _read_with_addendum(config.ROOT / "program.md")

# ---------------------------------------------------------------------------
# Phase A — base-load tasks. Each is one fresh-context agent run that ends
# with finish_task after writing the named notes.
# ---------------------------------------------------------------------------
BASE_TASKS = [
    ("business_and_kpi_tree", 6,
     "TASK: Load the business. Call company_profile first. Fetch the latest 10-K (edgar_filings forms=['10-K'], then "
     "edgar_fetch). Read Item 1, Item 1A, Item 7 and the segment note in full (page with read_source / search_source — "
     "do not skim). Pull the historical series for revenue, segment revenue, gross profit, operating income, capex, "
     "share count with xbrl_concepts / xbrl_series. Then fetch the PRIOR year's 10-K and diff the risk factors and "
     "MD&A language.\n"
     "Write notes: `business` (what it sells, to whom, how it makes money, the 3-5 variables that move the stock), "
     "`kpi_tree` (revenue = units x price x mix by segment, with the historical numbers and source_ids/offsets), "
     "`risk_factor_diff` (what was added, removed, reworded vs the prior 10-K and what that signals). Then finish_task."),
    ("recent_quarters", 8,   # v2: 4 -> 8 web uses, for the transcript searches
     "TASK: The last eight quarters. List 10-Qs and 8-Ks (item 2.02 = earnings). For each of the last 4 10-Qs fetch "
     "and read MD&A and the segment note; for each of the last 8 earnings 8-Ks use edgar_exhibits to find EX-99.1 "
     "and fetch it. Check company_profile for user-supplied transcripts already in the cache and read them. Then "
     "get the last 4 earnings-call TRANSCRIPTS: web_search '<company> Q<n> <year> earnings call transcript' and "
     "fetch_url a free public copy (fool.com call transcripts, the company's IR site, or an 8-K exhibit with "
     "prepared remarks); skip any result behind a login. In each, record the analyst Q&A: which analysts asked, "
     "what they pushed on, and which questions management deflected. Build "
     "a quarter-by-quarter table of the KPIs from `kpi_tree` (use run_python to assemble it and write it into the "
     "note). Capture guidance history: what was guided, what was delivered, revisions.\n"
     "Write notes: `recent_quarters` (the table, with source_ids), `guidance` (guide vs actual by quarter, current "
     "guidance verbatim with source_id), `analyst_qa` (per call: the top analyst questions, the answer in one line, "
     "and a DEFLECTED flag; this is the sell-side's live debate, and a thesis must say where it sits in it). "
     "Then finish_task."),
    ("language_diff", 3,
     "TASK: Management's language over time. Using the cached earnings releases / transcripts / 10-Q MD&As from the "
     "last eight quarters (list_sources), track: phrases that appeared, disappeared, or changed; hedging words; "
     "what management stopped talking about; metrics they added or dropped from disclosure; tone on each key "
     "variable in `kpi_tree`. Quote verbatim with source_ids.\n"
     "Write note: `language_diff`. Then finish_task."),
    ("priced_in", 10,
     "TASK: What is priced in, precisely. Call `consensus` first — it gives per-quarter and per-year EPS and "
     "revenue estimates with analyst counts and high/low ranges, price targets, the buy/hold/sell distribution "
     "and how it has moved, the next earnings date, forward multiples, and recent rating changes by firm; it "
     "returns a source_id, so every consensus number you later quote is citable. Then `market_data what=quote` "
     "for price and cap, and the latest 10-Q cover for shares, debt and cash; compute EV and the multiples on "
     "trailing and forward numbers. Then `market_data what=options` — what size of move does the option market "
     "price into the next print? Then run a reverse DCF with run_python: hold the discount rate and terminal "
     "assumptions fixed and solve for the growth/margin path today's price requires. If `consensus` is rate "
     "limited, retry once, then fall back to guidance plus public analyst commentary found with web_search and "
     "fetched with fetch_url.\n"
     "Write note: `priced_in` (price + source_id, cap, EV, multiples vs own history and peers, the full consensus "
     "table with source_id, option-implied move, reverse-DCF result, and one paragraph naming the belief the "
     "market is holding). Then finish_task."),
    ("market_structure", 6,
     "TASK: Positioning and market-implied odds. `market_data` for short_interest (exchange bi-monthly, "
     "days-to-cover), institutional (ownership %, top holders, recent position changes), short_volume (FINRA "
     "daily off-exchange short share — is it trending into the catalyst?), and insiders. Then "
     "`prediction_markets` on the company name and on its key KPI words; if Kalshi lists a series for this "
     "company or its metric, pull the ladder with `kalshi_ladder` and write down the market-implied distribution "
     "and where it sits versus the sell-side estimate from `priced_in`. Note volume and open interest — a price "
     "with no volume is not evidence.\n"
     "Write note: `market_structure` (crowding, positioning trend, market-implied odds vs consensus, and any gap "
     "between them that could be a thesis). Then finish_task."),
    ("alt_data", 12,
     "TASK: Build the evidence a filing will not give you. Pick the 3-5 alternative series that actually bear on "
     "this company's key variable from `kpi_tree`, and gather them:\n"
     "- `hiring` on the company's ATS slug (find it by fetching the careers page), and on the closest "
     "competitor's — openings by department and location, and what that says about where spend is going\n"
     "- `product_adoption` where relevant: GitHub for developer tools, npm/PyPI/Docker for packages the company "
     "publishes, App Store rating counts and chart ranks for consumer apps, Steam for games\n"
     "- `wayback_history` on the pricing page, the product page and the careers page; fetch two or three "
     "snapshots and diff them — when did price, packaging or headcount intent change?\n"
     "- `public_datasets`: federal_awards if it sells to government, lobbying for what it is fighting for, "
     "bls/trade/fred for the industry series, wikipedia/hn for attention\n"
     "Then use run_python over what you cached to assemble at least one ORIGINAL series or reconciliation — "
     "something nobody has put together — and state the method, window and gaps.\n"
     "Write note: `alt_data` (each series: what it measures, source_id, the numbers, what it implies, and how it "
     "could be wrong). Then finish_task."),
    ("incentives_and_insiders", 3,
     "TASK: Incentives, insiders, holders. Fetch the latest DEF 14A: what is management paid on (metrics, weights, "
     "targets), what changed vs last year, equity ownership. insider_transactions for 24 months: who bought/sold, "
     "at what prices, vs the current price. List SC 13D / 13G / 13F-related filings (edgar_filings forms=['SC 13D',"
     "'SC 13G','SC 13D/A','SC 13G/A']) and note concentrated holders and any activists. Buybacks vs dilution from "
     "the 10-K/10-Q.\n"
     "Write note: `incentives_and_insiders`. Then finish_task."),
    ("competitors_and_channel", 10,
     "TASK: Read the other side of the market. From `business` and `kpi_tree`, identify 2-4 public competitors and, "
     "where they exist, 1-2 public customers or suppliers whose filings would disclose the same KPI or end-market. "
     "Resolve their tickers (use web_search if needed), fetch their latest 10-K (Item 1/7) and last 10-Q MD&A via "
     "edgar_fetch (any sec.gov URL works). Also run edgar_fulltext on the company's exact name in quotes with "
     "exclude_self=true (forms 10-K, 10-Q, 8-K, last 2 years): every OTHER filer that names it is a customer, "
     "supplier, partner or rival disclosing the relationship. Extract every statement about the shared market, pricing, share, "
     "capacity, demand, and the target company by name. Reconcile fiscal calendars and segment definitions "
     "explicitly before comparing numbers.\n"
     "Write note: `competitors` (who, what they said, the reconciled comparison table, where the stories "
     "disagree). Then finish_task."),
    ("events_and_undigested", 12,
     "TASK: Events and undigested information. List every 8-K in the last 18 months with item codes; fetch and read "
     "the ones that are not routine earnings (items 1.01, 1.02, 2.01, 2.03, 2.05, 2.06, 3.02, 5.02, 7.01, 8.01). "
     "Use web_search for the last 90 days of news, short reports, lawsuits, regulatory actions, product changes, "
     "pricing changes, management changes, index changes, capital-markets events; fetch_url the ones that matter "
     "so they are citable. Use wayback on the company's pricing/product pages for 12 and 24 months ago. Look for "
     "the thing the market has not fully digested: an event too recent to be in the numbers, a disclosure change, "
     "a contract, a subsidiary, a reclassification.\n"
     "Write note: `events` (timeline with sources; a ranked list of 'undigested' items and why each could matter). "
     "Then finish_task."),
    ("debate_map", 10,
     "TASK: Map the debate and the lenses. Read ALL notes (list_notes / read_note — especially priced_in, "
     "market_structure and alt_data). Use web_search to find how the "
     "bull and bear cases are publicly argued (long-form write-ups, short reports, public analyst commentary, "
     "conference commentary, industry press); fetch_url anything you will cite. Then apply the creative lenses "
     "in program.md section 5 one by one and record what each yields for THIS company, including datasets you "
     "could build with run_python from cached sources or public data (be concrete: source, method, what it "
     "would show).\n"
     "Write notes: `debate_map` (bull case as argued, bear case as argued, what is genuinely unresolved, where "
     "public information is undigested, where a variant view could live — long and short), `datasets` (the "
     "buildable datasets, ranked by how much they would move a judge). Then finish_task."),
]

_RANK_SCHEMA = {
    "type": "object",
    "properties": {
        "ranked": {"type": "array", "items": {
            "type": "object",
            "properties": {"index": {"type": "integer"}, "ceiling": {"type": "number"},
                           "feasibility": {"type": "number"}, "non_consensus": {"type": "number"},
                           "why": {"type": "string"}, "biggest_risk_to_pitch": {"type": "string"}},
            "required": ["index", "ceiling", "feasibility", "non_consensus", "why", "biggest_risk_to_pitch"],
            "additionalProperties": False}},
        "selection_note": {"type": "string"},
    },
    "required": ["ranked", "selection_note"], "additionalProperties": False,
}

# Each divergence run gets a different mandate, so the candidate pool is several
# independent samples rather than twelve variations from one context.
DIVERGENCE_MANDATES = [
    ("open", "No constraint. Propose the best theses you can, long and short."),
    ("short_only", "SHORT ONLY. Every thesis must be a short with a forcing event inside the horizon. "
                   "Structural decline or a rich multiple is not a thesis — name what breaks, and when."),
    # v2: v1's bam profile ran open/contradict/alt_data_only with no direction
    # mandate and still ranked 9 of 11 ideas short. A long needs its own forced
    # sample to compete (config.PROFILES["bam"] now includes it).
    ("long_only", "LONG ONLY. Every thesis must be a long where a specific consensus NUMBER (an estimate, a "
                  "margin, a unit count) is too low, with a dated event that forces the revision. 'Cheap' or "
                  "'quality compounder' is not a thesis — name the number, the street's figure, and yours."),
    ("alt_data_only", "Every thesis must turn on evidence from OUTSIDE the filings: the alt_data and "
                      "market_structure notes, prediction markets, hiring, product adoption, pricing "
                      "archaeology, government data. If a thesis could be written from the 10-K alone, it does "
                      "not qualify."),
    # Point72 / deep-dive mandates (10-07): the pitch wants one business insight with several independent
    # supports on the same side, so candidates are proposed as STACKS.
    ("stack_short", "SHORT STACK. Each thesis is a headline insight about how the business really works plus two or three "
                    "INDEPENDENT supporting theses on different kinds of evidence (a filing reconciliation, a registry or "
                    "regulator dataset, a competitor disclosure, a built dataset). Put the headline in `thesis`, and the "
                    "supports, with their own variable and date, inside `evidence_plan`. Name the Street number it overturns."),
    ("stack_long", "LONG STACK. Each thesis is a headline insight about how the business really works plus two or three "
                   "INDEPENDENT supporting theses on different kinds of evidence. Put the headline in `thesis`, and the "
                   "supports, with their own variable and date, inside `evidence_plan`. Name the Street number it overturns, "
                   "and why the market's bear case on this name is wrong or already priced."),
    ("business_insight", "Every thesis must be a conclusion about what the business REALLY IS or how its profits and cash flow "
                         "are really made (unit economics, a hidden dependency between segments, what a disclosed metric hides), "
                         "not an estimate beat or miss. For example: a company viewed as e-commerce that is really a logistics "
                         "business with different unit economics. State the 'it is really X, not Y' sentence first."),
    ("contradict", "Contradict the house view. Read the screen result and the debate_map, then propose theses "
                   "that take the OPPOSITE side of what those documents conclude, or that argue the whole debate "
                   "is mis-framed and the stock turns on a variable nobody is discussing."),
]

_RANK_SYSTEM = _read_with_addendum(config.ROOT / "rubric.md") + """

# Task
You are choosing which candidate theses are worth a full research budget.

Score each candidate on what it would be worth to a PM once researched: how differentiated the view is, how well
the key variable can actually be evidenced, and how much the answer moves the numbers. A high-variance idea is
fine when its key variable is checkable (the loop kills a collapse cheaply), but an idea whose evidence cannot be
assembled from public sources is worth little however exciting it sounds.

Score separately:
- `ceiling` (0-100): quality of the finished pitch in the world where this thesis is right and checkable.
- `feasibility` (0-100): can the key variable actually be evidenced from public sources in this harness?
- `non_consensus` (0-100): how far from what a sell-side note already says. Restatements score near zero
  no matter how well argued.

Penalize hard: theses that are the sell-side view in different words; theses whose key variable is an unknowable
macro call; theses with no dated event inside the mandate's horizon; shorts (or longs) on a name that already moved
hard on the same news, unless the thesis says what the move still has not priced.

Measure `non_consensus` against consensus NUMBERS (the EPS/revenue/KPI estimates in priced_in), not against
ratings or tone. A short is not contrarian because the street rates the stock a buy, and a long is not consensus
because it agrees with a rating: the question is whether the thesis says a specific estimate is wrong, by how much,
and why the street's model misses it. Direction itself earns nothing — score a long and a short on identical
terms. Where `analyst_qa` shows the sell-side already asking about the thesis's variable on calls, that variable
is a live debate, not undigested information: say so in `why` and score non_consensus lower.

Rank ALL candidates best-first by your judgment, weighting non_consensus, ceiling and feasibility about equally."""

# v2: prior-art check. In v1 only the red team, three iterations and a lot of
# budget in, discovered that a thesis had already been published (a short
# report, a Substack post, a downgrade on the exact variable). This cheap pass
# runs right after ranking on the top few candidates, before any branch is
# funded, and demotes the ones the world already has.
_PRIOR_ART_SCHEMA = {
    "type": "object",
    "properties": {"checks": {"type": "array", "items": {
        "type": "object",
        "properties": {"index": {"type": "integer"},
                       "verdict": {"type": "string", "enum": ["novel", "partly_published", "already_published"]},
                       "evidence": {"type": "string"},
                       "urls": {"type": "array", "items": {"type": "string"}}},
        "required": ["index", "verdict", "evidence", "urls"], "additionalProperties": False}}},
    "required": ["checks"], "additionalProperties": False,
}
_PRIOR_ART_SYSTEM = """You check whether stock-pitch theses are already public. For each candidate, search the web for
the same thesis on the same company: activist or short-seller reports, Substack / blog / Value Investors Club
write-ups, sell-side upgrades or downgrades that name the same variable, financial-press articles, and conference
Q&A. Two searches per candidate is usually enough.

Verdicts:
- already_published: a public source makes the same call on the same variable (same direction, same mechanism).
- partly_published: the variable is discussed publicly but the direction, magnitude or timing here differs.
- novel: nothing public makes this argument.
Put the strongest match in `evidence` (who, when, what they argued) and its URL in `urls`. Do not guess: if a
search finds nothing, say novel. Do not open pages behind a login."""


def _prior_art(ws: Workspace, llm, theses: list[dict], order: list[int], n: int) -> dict[int, dict]:
    """Returns {candidate index: check}. Never raises: a failed check leaves
    the ranking as it was."""
    top = order[:n]
    if not top or not config.PRIOR_ART_CHECK:
        return {}
    listing = "\n\n".join(f"### CANDIDATE {i}\n[{theses[i].get('direction')}] {theses[i].get('thesis')}\n"
                          f"key variable: {theses[i].get('key_variable')}" for i in top)
    try:
        run = llm.run_agent(model=config.CHEAP_MODEL, system=_PRIOR_ART_SYSTEM, tools=[],
                            user=f"COMPANY: {ws.ticker}   TODAY: {date.today().isoformat()}\n\n{listing}",
                            effort="medium", max_turns=2 * len(top) + 4, web_search_uses=2 * len(top) + 2,
                            json_schema=_PRIOR_ART_SCHEMA, label="prior_art")
        got = next((p for p in run.payloads if isinstance(p, dict) and "checks" in p), {"checks": []})
    except Exception as e:  # noqa: BLE001
        ws.log(f"[diverge] prior-art check failed ({type(e).__name__}); ranking unchanged")
        return {}
    return {c["index"]: c for c in got.get("checks", []) if c.get("index") in top}


def run_wave(fn, items: list) -> list:
    """Run `fn` over `items`, PARALLEL_CALLS at a time, results in order.

    v2 (10-01): the first item starts alone and the rest wait config.STAGGER_S
    seconds. A prompt-cache entry only exists once the first response has
    begun, so agents launched at the same instant each WRITE the shared prefix
    (tool list + system prompt, 15k+ tokens) instead of one writing it and the
    others reading it at a tenth of the price (Claude Code docs, prompt
    caching; measured here: the first three agents of a wave wrote the prefix,
    the next five read it)."""
    workers = max(1, config.PARALLEL_CALLS)
    if len(items) < 2 or workers < 2 or config.STAGGER_S <= 0:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            return list(ex.map(fn, items))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        first = ex.submit(fn, items[0])
        time.sleep(config.STAGGER_S)
        rest = [ex.submit(fn, it) for it in items[1:]]
        return [first.result()] + [f.result() for f in rest]


# Base tasks that read other base notes run last; everything else is
# independent and runs PARALLEL_CALLS at a time (HISTORY §11).
BASE_LAST = {"debate_map"}


def phase_base(ws: Workspace, llm, cik: int, skip_existing: bool = True,
               only: list[str] | None = None, budget: float | None = None) -> None:
    todo = []
    for name, web_uses, prompt in BASE_TASKS:
        if only is not None and name not in only:
            ws.log(f"[base] {name}: not in this profile, skipping")
            continue
        if skip_existing and (ws.root / "notes" / f".done_{name}").exists():
            ws.log(f"[base] {name}: done earlier, skipping")
            continue
        todo.append((name, web_uses, prompt))

    def _task(item) -> bool | None:
        name, web_uses, prompt = item
        if budget is not None and llm.meter.usd >= budget:
            ws.log(f"[base] budget ${budget:.0f} reached; not starting {name}")
            return None                 # skipped on budget: not a failure
        ws.log(f"[base] {name}: starting (cost so far ${llm.meter.usd:.2f})")
        tools = build_tools(ws, None, cik, mode="base")
        user = (f"TICKER: {ws.ticker}   TODAY: {date.today().isoformat()}\n"
                f"EXISTING NOTES: {[n['name'] for n in ws.list_notes()]}\n\n{prompt}")
        try:
            run = llm.run_agent(model=config.BASE_MODEL, system=PROGRAM, user=user, tools=tools,
                                effort=config.BASE_EFFORT, max_turns=config.BASE_TASK_MAX_TURNS,
                                max_input_tokens=config.ITER_MAX_INPUT_TOKENS, web_search_uses=web_uses,
                                mcp={"ticker": ws.ticker, "mode": "base", "tag": name}, label=f"base:{name}")
        except Exception as e:  # noqa: BLE001
            ws.log(f"[base] {name}: FAILED {type(e).__name__}: {str(e)[:220]}")
            ws.heartbeat(phase="base", task=name, last_error=f"{type(e).__name__}: {str(e)[:160]}")
            return False
        summ = next((p.get("summary") for p in run.payloads if isinstance(p, dict) and "summary" in p), "")
        ws.log(f"[base] {name}: {run.stop_reason} after {run.turns} turns, {run.tool_calls} payloads, "
               f"${run.cost_usd:.2f}. {summ[:300]}")
        (ws.root / "notes" / f".done_{name}").write_text(
            json.dumps({"stop": run.stop_reason, "turns": run.turns, "cost": run.cost_usd, "summary": summ}),
            encoding="utf-8")
        return True

    for wave in ([t for t in todo if t[0] not in BASE_LAST], [t for t in todo if t[0] in BASE_LAST]):
        if not wave:
            continue
        ok = run_wave(_task, wave)
        if len(wave) >= 2 and ok.count(False) == len(wave):
            # Every task in a wave failing is an outage, not research. Stop so
            # the run resumes cleanly (finished tasks are marked done).
            raise RuntimeError(f"base load aborted: all {len(wave)} tasks in a wave failed. "
                               "Fix the cause and re-run the same command to resume.")


def _street_position(ticker: str) -> str:
    """Price vs the sell-side's targets and ratings, so the ranker can see when
    a 'contrarian' long is on the same side as a street 40% above spot."""
    try:
        from harness import altdata as A
        est = A.yahoo_estimates(ticker)
        px = S.last_price(ticker).get("price")
        pt = est.get("price_targets") or {}
        mean = pt.get("mean") or pt.get("targetMeanPrice")
        gap = f"{(float(mean) / float(px) - 1) * 100:+.0f}%" if (mean and px) else "n/a"
        return (f"price {px}; price targets {json.dumps(pt, default=str)[:300]}; mean target vs price {gap}; "
                f"recommendation trend {json.dumps(est.get('recommendation_trend'), default=str)[:300]}. "
                "A long when the mean target is far above spot, or a short when it is far below, is ON the "
                "consensus side: score non_consensus accordingly unless the variant is magnitude or timing.")
    except Exception as e:  # noqa: BLE001
        return f"unavailable ({type(e).__name__})"


def phase_diverge(ws: Workspace, llm, cik: int, k: int,
                  mandates: list[str] | None = None, budget: float | None = None) -> list[dict]:
    existing = ws.get_json("theses")
    if existing and existing.get("selected"):
        ws.log("[diverge] theses.json exists with a selection; reusing")
        return existing["selected"]
    tools = build_tools(ws, None, cik, mode="diverge")
    per_run = max(4, config.N_CANDIDATE_THESES // 2)
    theses: list[dict] = []
    runs = [m for m in DIVERGENCE_MANDATES if mandates is None or m[0] in mandates]
    if "short" not in config.MANDATE.directions:
        runs = [m for m in runs if "short" not in m[0]]
    if "long" not in config.MANDATE.directions:
        runs = [m for m in runs if "long" not in m[0]]
    infra = 0
    # Resume any mandates already completed in an earlier attempt.
    prior = ws.get_json("theses_partial") or {}
    partial_done = set(prior.get("done_mandates") or [])
    if prior.get("theses"):
        theses.extend(prior["theses"])
        ws.log(f"[diverge] resuming with {len(theses)} theses from mandates {sorted(partial_done)}")
    lock = threading.Lock()

    def _mandate(item) -> None:
        name, mandate = item
        if name in partial_done:
            ws.log(f"[diverge:{name}] already done in an earlier attempt, skipping")
            return
        ws.heartbeat(phase="diverge", mandate=name, n_theses=len(theses))
        ws.log(f"[diverge:{name}] starting (pool {len(theses)}, cost ${llm.meter.usd:.2f})")
        if budget is not None and llm.meter.usd >= budget:
            ws.log(f"[diverge] budget reached; not starting {name}")
            return
        user = (f"TICKER: {ws.ticker}   TODAY: {date.today().isoformat()}\n"
                f"NOTES AVAILABLE: {[n['name'] for n in ws.list_notes()]}\n\n"
                f"MANDATE FOR THIS RUN: {mandate}\n\n"
                f"TASK: Read the notes you need (debate_map, priced_in, market_structure, alt_data, events, "
                f"competitors). Then propose at least {per_run} candidate theses via propose_theses, all obeying "
                f"the mandate above. Each thesis turns on ONE nameable variable that public information can speak "
                f"to; each has a hard catalyst with a date inside the next {config.MANDATE.horizon_months} months "
                f"(directions allowed by the mandate: {', '.join(config.MANDATE.directions)}); each states why the mispricing "
                f"exists in one clause. Where a Kalshi ladder or the option-implied move disagrees with the "
                f"sell-side estimate, that gap is a candidate thesis in itself. Be genuinely creative, but every "
                f"thesis must turn on a variable you could evidence. Check the stock's recent move (priced_in, "
                f"events): a thesis on news the stock already reacted to must say what is still unpriced. "
                f"Do not pad with obvious ideas.")
        try:
            run = llm.run_agent(model=config.AGENT_MODEL, system=PROGRAM, user=user, tools=tools,
                                effort=config.DIVERGE_EFFORT, max_turns=config.BASE_TASK_MAX_TURNS,
                                web_search_uses=6, mcp={"ticker": ws.ticker, "mode": "diverge", "tag": name},
                                label=f"diverge:{name}")
        except Exception as e:  # noqa: BLE001
            ws.log(f"[diverge:{name}] failed: {type(e).__name__}: {str(e)[:200]}")
            return
        got = next((p["theses"] for p in reversed(run.payloads) if isinstance(p, dict) and "theses" in p), None) or []
        for t in got:
            t["mandate"] = name
        # Checkpoint after every mandate, under a lock: mandates run in parallel.
        with lock:
            theses.extend(got)
            partial_done.add(name)
            ws.put_json("theses_partial", {"done_mandates": sorted(partial_done), "theses": theses})
        ws.log(f"[diverge:{name}] +{len(got)} theses (${run.cost_usd:.2f}); pool now {len(theses)}")

    run_wave(_mandate, runs)
    if not theses:
        raise RuntimeError("divergence produced no theses across all mandates")
    ws.log(f"[diverge] {len(theses)} candidates from {len(runs)} independent runs; ranking")
    listing = "\n\n".join(f"### CANDIDATE {i}\n{json.dumps(t, indent=1)}" for i, t in enumerate(theses))
    notes_ctx = ""
    for n in ("priced_in", "debate_map", "events"):
        try:
            notes_ctx += f"\n\n## note: {n}\n" + ws.read_note(n)[:12000]
        except FileNotFoundError:
            pass
    rank = llm.json(model=config.JUDGE_MODEL, system=_RANK_SYSTEM, effort=config.RANK_EFFORT, schema=_RANK_SCHEMA,
                    user=f"TICKER {ws.ticker}\n\n# WHERE THE SELL-SIDE ALREADY IS\n{_street_position(ws.ticker)}\n\n"
                         f"# CANDIDATES\n{listing}\n\n# CONTEXT (analyst's notes){notes_ctx}", label="rank")
    # Diversity is enforced here, not requested in prose: take the ranked list
    # in order but refuse a candidate that duplicates an already-selected
    # direction+key-variable pair, so three flavours of one margin thesis
    # cannot occupy every branch. Relax the rule only if it would leave
    # branches empty.
    order = [r["index"] for r in rank["ranked"] if 0 <= r["index"] < len(theses)]
    dirs = [str(t.get("direction")) for t in theses]
    ws.log(f"[diverge] pool directions: " + ", ".join(f"{d}={dirs.count(d)}" for d in sorted(set(dirs)))
           + f"; ranker top {k}: " + ", ".join(dirs[i] for i in order[:k]))
    checks = _prior_art(ws, llm, theses, order, k + config.PRIOR_ART_EXTRA)
    if checks:
        # Stable demotion: already_published goes behind everything checked
        # and unchecked; partly_published drops behind the novel ones only.
        rank_of = {"novel": 0, "partly_published": 1, "already_published": 2}
        order = sorted(order, key=lambda i: rank_of.get((checks.get(i) or {}).get("verdict"), 0))
        for i, c in checks.items():
            theses[i]["prior_art"] = c
            ws.log(f"[diverge] prior art #{i}: {c['verdict']} - {c['evidence'][:160]}")

    def _sig(t: dict) -> tuple:
        words = {w for w in (t.get("key_variable") or "").lower().split() if len(w) > 4}
        return (t.get("direction"), frozenset(sorted(words)[:4]))   # sorted: set order varies per process

    selected, taken_sigs, taken_dirs = [], [], set()
    for idx in order:
        if len(selected) >= k:
            break
        t = theses[idx]
        sig = _sig(t)
        if any(sig[0] == s[0] and sig[1] and s[1] and len(sig[1] & s[1]) >= 2 for s in taken_sigs):
            continue                                  # same direction, same variable
        if len(selected) == k - 1 and len(taken_dirs) == 1 and t.get("direction") in taken_dirs:
            continue                                  # keep the last slot for the other side
        selected.append({"index": idx, "branch": len(selected), **t})
        taken_sigs.append(sig)
        taken_dirs.add(t.get("direction"))
    for idx in order:                                  # backfill if the rules were too strict
        if len(selected) >= k:
            break
        if idx not in [s["index"] for s in selected]:
            selected.append({"index": idx, "branch": len(selected), **theses[idx]})
    ws.put_json("theses", {"theses": theses, "ranking": rank, "selected": selected})
    for s in selected:
        ws.log(f"[diverge] branch {s['branch']}: [{s['direction']}] {s['thesis'][:140]}")
    return selected


# ---------------------------------------------------------------------------
# Phase C — the loop
# ---------------------------------------------------------------------------
def _state(branch: Branch) -> dict:
    p = branch.dir / "state.json"
    if not p.exists():
        return {"best_it": None, "it": 0, "real": 0, "discards": 0, "infra_errors": 0}
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:                     # truncated by a power loss
        st = {}
    # `it` numbers history folders and only ever rises. `real` counts
    # iterations that produced a judged outcome, and is what --iters caps: a
    # crash or a laptop sleep used to burn an iteration slot, so a 3-iteration
    # run on GTLB delivered exactly one real iteration.
    return {"best_it": st.get("best_it"), "it": st.get("it", 0), "real": st.get("real", st.get("it", 0)),
            "discards": st.get("discards", 0), "infra_errors": st.get("infra_errors", 0),
            "pre_accept_fails": st.get("pre_accept_fails", 0), "extra_granted": st.get("extra_granted", False),
            "conceded": st.get("conceded", False)}


def _save_state(branch: Branch, st: dict) -> None:
    from harness.workspace import write_atomic
    write_atomic(branch.dir / "state.json", json.dumps(st, indent=1))


_RED_TEAM_KEEP = ("one_line", "severity", "kill_shot", "is_it_actually_consensus", "what_would_kill_it",
                  "strongest_counterarguments", "weakest_claims", "contradicting_evidence", "missing_evidence",
                  "unanswerable_questions", "base_rate_objection", "writer_rebuttal")


def eval_essentials(last: dict) -> dict:
    """What the writer needs from the last evaluation, not all of it.

    v1 pasted the whole summary (up to 40k characters: every passing gate,
    every partial verdict, the full red-team JSON) into each iteration prompt,
    and that prefix is re-sent on every turn of the agent. Passing gates and
    the legwork list carry no instruction; drop them."""
    # v2 (10-01): the writer is shown WHAT the judge found weak, not the dimension
    # scores or the reasons list. Showing scores invites writing to the judge
    # (audit gap, 09-29); the weakness sentence is content, not a target.
    jv = last.get("verdict") or {}
    out: dict = {"iteration": last.get("iteration"),
                 "kept": jv.get("keep"), "judge_weakness": jv.get("weakness_new"), "why": jv.get("why")}
    gates = last.get("gates") or {}
    out["failed_gates"] = {k: v.get("why") for k, v in gates.items() if not v.get("pass")}
    v = last.get("verify") or {}
    out["verify"] = {"summary": v.get("summary"), "struck": (v.get("struck") or [])[:25]}
    rt = last.get("red_team") or {}
    out["red_team"] = {k: rt[k] for k in _RED_TEAM_KEEP if k in rt}
    for k in ("strongest_counterarguments", "weakest_claims", "contradicting_evidence", "missing_evidence"):
        if isinstance(out["red_team"].get(k), list):
            out["red_team"][k] = out["red_team"][k][:6]
    return out


_REBUTTAL_SYSTEM = """You are the analyst who wrote this pitch, in the Q&A. A judge has asked the question below.
Answer it in at most 150 words, using ONLY evidence already in the pitch (cite its claim numbers or source_ids).
You may not introduce new facts. If the pitch cannot answer it, say so plainly and name what evidence would; an
honest "we have not tested that" beats a confident answer with nothing behind it."""


def writer_rebuttal(pitch: dict | None, attack: dict | None, llm) -> str:
    """One short answer to the red team's kill shot. Never raises."""
    ks = (attack or {}).get("kill_shot") or {}
    if not pitch or not ks.get("question"):
        return ""
    try:
        return llm.text(model=config.CHEAP_MODEL, system=_REBUTTAL_SYSTEM, effort="medium", label="rebuttal",
                        user=f"# PITCH\n{render_memo(pitch)}\n\n# QUESTION\n{ks['question']}\n\n"
                             f"# WHY THE JUDGE THINKS IT KILLS THE PITCH\n{ks.get('why_it_kills', '')}").strip()[:1500]
    except Exception:  # noqa: BLE001
        return ""


def _iteration_prompt(ws: Workspace, branch: Branch, thesis: dict, st: dict, last: dict | None, budget_left: float) -> str:
    parts = [f"TICKER: {ws.ticker}   BRANCH: {branch.name}   ITERATION: {st['it'] + 1}   TODAY: {date.today().isoformat()}",
             f"BUDGET REMAINING FOR THIS TICKER: ${budget_left:,.0f}",
             f"THESIS TO PURSUE (from divergence):\n{json.dumps(thesis, indent=1)}",
             f"NOTES: {[n['name'] for n in ws.list_notes()]}   SOURCES IN CACHE: {len(ws.sources.manifest)}"]
    best = branch.pitch() if st["best_it"] is not None else None
    if best is None:
        parts.append("There is no accepted version yet. Build v1: read the notes you need, gather any evidence still "
                     "missing for THIS thesis, write model.csv with write_model, then submit the full pitch with "
                     "write_pitch. Make v1 complete — every field, every claim cited and quoted — so the gates pass.")
    else:
        parts.append(f"CURRENT BEST (iteration {st['best_it']}, compact JSON):\n"
                     f"{json.dumps(best, separators=(',', ':'), ensure_ascii=False)[:70000]}")
        mc = branch.model_csv() or ""
        parts.append(f"CURRENT model.csv (first 4000 chars):\n{mc[:4000]}")
    if last:
        ks = ((last.get("red_team") or {}).get("kill_shot") or {})
        if ks.get("question"):
            parts.append("KILL SHOT FROM THE LAST RED TEAM (answer it with NEW cited evidence this iteration; if the "
                         "evidence does not exist or cuts against you, CONCEDE: put it in the risks, lower the "
                         "probabilities and size to what you now believe, and say so):\nQ: "
                         f"{ks['question']}\nWhy it kills: "
                         f"{ks.get('why_it_kills', '')}\nEvidence that would answer it: "
                         f"{ks.get('evidence_that_would_answer_it', '')}")
        parts.append("LAST ATTEMPT'S EVALUATION (essentials):\n" + json.dumps(eval_essentials(last), separators=(',', ':'), ensure_ascii=False)[:20000])
    parts.append("RESULTS LOG (tail):\n" + branch.results_tail())
    parts.append("Now pick ONE move from program.md section 7 that addresses the biggest weakness named above, execute "
                 "it with real evidence, then write_model (if the model changed) and write_pitch. State the move in "
                 "your final text before calling write_pitch, as: MOVE: <one line>.")
    parts.append("If your honest conclusion is that this trade does not work, so that submitting would mean "
                 "tuning the odds to pass a gate, do not call write_pitch. Start your final text with CONCEDE: and "
                 "give the reason, the numbers you now believe, and the evidence.")
    return "\n\n".join(parts)


def evaluate_version(ws: Workspace, branch: Branch, it: int, pitch: dict, llm, st: dict,
                     cik: int) -> tuple[str, dict]:
    """Gates -> verify -> gates on survivors -> red team -> pairwise vs best. Returns (status, summary)."""
    cache = ws.sources
    model_csv = branch.model_csv()
    try:
        shares = S.EDGAR.shares_outstanding(cik)[0]
    except Exception:  # noqa: BLE001  (selection already checked market cap; a lookup outage must not fail a pitch)
        shares = None
    try:
        live = S.last_price(ws.ticker).get("price")
    except Exception:  # noqa: BLE001  (no live quote: the age check still applies)
        live = None
    qmc = S.quote_market_cap(ws.ticker)
    kind_of = lambda sid: (cache.meta(sid) or {}).get("kind")  # noqa: E731
    gates = hard_gates(pitch, cache.has, model_csv, shares_outstanding=shares, live_price=live, cache_kind=kind_of,
                       quote_mcap=qmc)
    summary: dict = {"iteration": it, "gates": {k: {"pass": v[0], "why": v[1]} for k, v in gates.items()}}
    if not gates["schema_valid"][0]:
        return "invalid", summary
    # v2 (10-01): a pitch that already fails a claim-independent gate is not
    # fact-checked. v1 paid for a full verification (about $1) and then threw
    # the version away on e.g. expected_return_min. write_pitch now catches
    # these in the writer's session; this is the backstop.
    pre_failed = [k for k, v in gates.items() if not v[0] and k not in SKIP_PREVERIFY]
    if pre_failed:
        summary["verdict"] = {"keep": False, "why": f"hard gates failed before verification: {pre_failed}"}
        return "gate_fail", summary

    best_it = st.get("best_it")
    best_pitch = bv = None
    if best_it is not None:
        best_pitch = json.loads((branch.dir / "history" / f"iter_{best_it:03d}" / "pitch.json").read_text(encoding="utf-8"))
        best_v = branch.get_eval("verify", best_it)
        from harness.judge import VerifyReport
        bv = VerifyReport(**{k: best_v[k] for k in ("verdicts", "n_claims", "n_supported", "n_partial", "n_struck")}) if best_v else None

    # Claims unchanged since the incumbent keep its verdict; only new or edited
    # claims are sent to the verifier.
    vrep = verify(pitch, cache, llm, reuse=reusable_verdicts(best_pitch, bv))
    branch.put_eval("verify", it, vrep.as_dict())
    surviving = vrep.surviving(all_claims(pitch))
    gates2 = hard_gates(pitch, cache.has, model_csv, surviving_claims=surviving, shares_outstanding=shares,
                        live_price=live, cache_kind=kind_of, quote_mcap=qmc)
    struck_frac = vrep.n_struck / max(1, vrep.n_claims)
    gates2["claims_verified"] = (struck_frac <= 0.30, f"{vrep.n_struck}/{vrep.n_claims} claims struck by verifier (need <=30%)")
    # PARTIAL survives, so a pitch of mostly-partial claims could pass on
    # vibes. Estimates and judgments score PARTIAL by construction, so the
    # supported share is measured on FACT claims only (2026 audit: a #1 pitch
    # passed with 43% of all claims supported, most of them estimates).
    claims_all = all_claims(pitch)
    fact_idx = {i for i, c in enumerate(claims_all) if c.get("kind") == "fact"}
    fact_sup = sum(1 for v in vrep.verdicts if v["index"] in fact_idx and v["verdict"] == "SUPPORTED")
    n_fact = max(1, len(fact_idx))
    gates2["claims_supported"] = (fact_sup / n_fact >= 0.60,
                                  f"{fact_sup}/{len(fact_idx)} FACT claims fully supported (need >=60%); "
                                  f"{vrep.n_supported}/{vrep.n_claims} of all claims")
    summary["gates"] = {k: {"pass": v[0], "why": v[1]} for k, v in gates2.items()}
    summary["verify"] = {"summary": vrep.summary(),
                         "struck": [{"index": v["index"], "statement": all_claims(pitch)[v["index"]]["statement"][:160],
                                     "reason": v["reason"][:220]} for v in vrep.verdicts
                                    if v["verdict"] in ("UNSUPPORTED", "NOT_FOUND")],
                         "partial": [{"index": v["index"], "reason": v["reason"][:160]} for v in vrep.verdicts
                                     if v["verdict"] == "PARTIAL"]}
    failed = [k for k, v in gates2.items() if not v[0]]

    if failed:
        # Attacking a pitch that already failed a deterministic gate buys
        # nothing and costs two agentic red-team runs.
        summary["verdict"] = {"keep": False, "why": f"hard gates failed: {failed}"}
        return "gate_fail", summary

    atk_tools = build_tools(ws, branch, cik, mode="attack")
    atk_mcp = {"ticker": ws.ticker, "mode": "attack", "branch": branch.name, "tag": "new"}
    # Attack the challenger and (freshly) the incumbent at the same time.
    # Reusing the incumbent's old attack would defend it with a stale
    # adversary - a bias that locks in whatever version was accepted first.
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_new = ex.submit(red_team, pitch, vrep, llm, tools=atk_tools, mcp=atk_mcp)
        f_inc = (ex.submit(red_team, best_pitch, bv or vrep, llm, tools=atk_tools, mcp={**atk_mcp, "tag": "incumbent"})
                 if best_pitch is not None else None)
        attack = f_new.result()
        best_a = f_inc.result() if f_inc else None
    # v2: the writer answers the kill shot once, from its own pitch, before the
    # judge sees the pair - the equivalent of the Q&A round. Both sides get it.
    if config.WRITER_REBUTTAL:
        with ThreadPoolExecutor(max_workers=2) as ex:
            r_new = ex.submit(writer_rebuttal, pitch, attack, llm)
            r_inc = ex.submit(writer_rebuttal, best_pitch, best_a, llm) if best_a else None
            if r_new.result():
                attack["writer_rebuttal"] = r_new.result()
            if r_inc and r_inc.result():
                best_a["writer_rebuttal"] = r_inc.result()
    branch.put_eval("attack", it, attack)
    summary["red_team"] = attack

    if best_it is None:
        sc = absolute(pitch, vrep, attack, llm)
        branch.put_eval("absolute", it, sc)
        summary["verdict"] = {"keep": True, "why": "first version to pass all gates", "absolute": sc}
        summary["score_new"] = sc.get("total")
        return "keep", summary

    branch.put_eval("attack_incumbent", it, best_a)
    pw = pairwise(pitch, best_pitch, vrep, bv, attack, best_a, llm, cache_new=ws.sources, cache_best=ws.sources)
    branch.put_eval("pairwise", it, pw)
    summary["verdict"] = {"keep": pw["keep"], "confidence": pw["confidence"], "reasons": pw["reasons"],
                          "split_decision": pw.get("split_decision"), "weakness_new": pw["weakness_new"],
                          "scores_new": pw["scores_new"], "scores_best": pw["scores_best"]}
    summary["score_new"] = total(pw["scores_new"])
    summary["score_best"] = total(pw["scores_best"])
    return ("keep" if pw["keep"] else "discard"), summary


def phase_loop(ws: Workspace, llm, cik: int, thesis: dict, branch: Branch, iters: int, budget: float,
               patience: int | None = None) -> None:
    patience = patience or config.PATIENCE
    st = _state(branch)
    # A run killed mid-iteration leaves the abandoned challenger in pitch.json
    # (MCP write_pitch wrote it directly). Without this, the next iteration
    # would present a never-accepted version as "CURRENT BEST".
    if st["best_it"] is not None:
        branch.restore(st["best_it"])
    # A resume after an infra abort starts with a fresh error allowance;
    # otherwise one more hiccup would abort again immediately.
    st["infra_errors"] = 0
    last = (branch.dir / "eval" / "last_summary.json")
    last_summary = json.loads(last.read_text(encoding="utf-8")) if last.exists() else None
    while True:
        if st.get("conceded"):
            ws.log(f"[loop {branch.name}] writer conceded this thesis; branch closed")
            break
        if st["real"] >= iters + (1 if st.get("extra_granted") else 0):
            # One extra revision when the accepted version still carries a
            # severe red-team attack: the red team is the strongest stage, and
            # stopping right after it found the defect wastes what it found.
            sev = ((last_summary or {}).get("red_team") or {}).get("severity")
            if (not st.get("extra_granted") and st["best_it"] is not None and isinstance(sev, (int, float))
                    and sev >= 7 and llm.meter.usd < budget * 0.85):
                st["extra_granted"] = True
                _save_state(branch, st)
                ws.log(f"[loop {branch.name}] red-team severity {sev}: one extra revision to answer the kill shot")
                continue
            break
        if llm.meter.usd >= budget:
            ws.log(f"[loop {branch.name}] budget ${budget:.0f} reached; stopping")
            break
        if st["discards"] >= patience:
            ws.log(f"[loop {branch.name}] {patience} consecutive discards; stopping (converged)")
            break
        if llm.meter.calls >= config.MAX_INVOCATIONS_PER_TICKER:
            ws.log(f"[loop {branch.name}] invocation cap {config.MAX_INVOCATIONS_PER_TICKER} reached; stopping")
            break
        it = st["it"] + 1
        ws.log(f"[loop {branch.name}] iteration {it} (best={st['best_it']}, cost ${llm.meter.usd:.2f}, "
               f"{llm.meter.calls} calls)")
        ws.heartbeat(phase="loop", branch=branch.name, iter=it, best_it=st["best_it"],
                     cost_usd=round(llm.meter.usd, 2), invocations=llm.meter.calls, last_error=None)
        tools = build_tools(ws, branch, cik, mode="loop")
        user = _iteration_prompt(ws, branch, thesis, st, last_summary, budget - llm.meter.usd)
        try:
            run = llm.run_agent(model=config.AGENT_MODEL, system=PROGRAM, user=user, tools=tools,
                                effort=config.AGENT_EFFORT, max_turns=config.ITER_MAX_TURNS,
                                max_input_tokens=config.ITER_MAX_INPUT_TOKENS, web_search_uses=8,
                                budget_usd=max(20.0, (budget - llm.meter.usd) * 0.6),
                                mcp={"ticker": ws.ticker, "mode": "loop", "branch": branch.name})
            # infra_errors is reset only once an iteration is actually judged
            # (keep/discard below). Resetting here let evaluation failures
            # repeat forever, since each one followed a successful agent call.
        except Exception as e:  # noqa: BLE001
            # An exhausted plan, a timeout or a dead MCP server is NOT evidence
            # that the research converged. Counting these as discards would let
            # PATIENCE fake convergence and end the night silently.
            st["infra_errors"] = st.get("infra_errors", 0) + 1
            ws.log(f"[loop {branch.name}] INFRA ERROR {st['infra_errors']}/3: {type(e).__name__}: {str(e)[:220]}")
            st["it"] = it; _save_state(branch, st)
            branch.log_result(iter=it, status="infra_error", note=f"{type(e).__name__}: {str(e)[:120]}",
                              cost_usd_cum=round(llm.meter.usd, 2))
            if st["best_it"] is not None:
                branch.restore(st["best_it"])   # keep pitch.json and model.csv in step
            ws.heartbeat(phase="loop", branch=branch.name, iter=it,
                         last_error=f"{type(e).__name__}: {str(e)[:160]}")
            if st["infra_errors"] >= 3:
                ws.log(f"[loop {branch.name}] 3 consecutive infrastructure errors — aborting this branch. "
                       "This is NOT convergence: check the plan limit, then re-run to resume.")
                INFRA_ABORTED[0] = True
                return
            continue
        move = ""
        for line in (run.final_text or "").splitlines():
            if line.strip().upper().startswith("MOVE:"):
                move = line.split(":", 1)[1].strip()[:140]
        submitted = next((p["pitch"] for p in reversed(run.payloads) if isinstance(p, dict) and "pitch" in p), None)
        if submitted is None and is_concession(run.final_text):
            if st["best_it"] is not None:
                branch.restore(st["best_it"])
            st["it"] = it; st["real"] += 1; st["infra_errors"] = 0; st["conceded"] = True; _save_state(branch, st)
            (branch.dir / "concession.md").write_text(run.final_text, encoding="utf-8")
            branch.log_result(iter=it, status="conceded", move=move, note="writer declined to submit",
                              cost_usd_cum=round(llm.meter.usd, 2))
            ws.log(f"[loop {branch.name}] iteration {it}: CONCEDED - the writer will not stand behind this trade "
                   f"(see {branch.dir / 'concession.md'})")
            continue
        if submitted is None:
            ws.log(f"[loop {branch.name}] no write_pitch this iteration ({run.stop_reason}); counts as a discard")
            if st["best_it"] is not None:
                branch.restore(st["best_it"])
            st["it"] = it; st["real"] += 1; st["discards"] += 1; st["infra_errors"] = 0; _save_state(branch, st)
            branch.log_result(iter=it, status="no_submit", move=move, note=run.stop_reason,
                              cost_usd_cum=round(llm.meter.usd, 2))
            continue

        branch.snapshot(it)
        try:
            status, summary = evaluate_version(ws, branch, it, submitted, llm, st, cik)
        except Exception as e:  # noqa: BLE001
            ws.log(f"[loop {branch.name}] evaluation error: {type(e).__name__}: {e}\n{traceback.format_exc()[-800:]}")
            status, summary = "error", {"error": f"{type(e).__name__}: {e}"}
        summary["agent_cost_usd"] = round(run.cost_usd, 2)
        summary["move"] = move
        last.write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
        last_summary = summary

        gates_failed = ",".join(k for k, v in summary.get("gates", {}).items() if not v["pass"])
        commit = ""
        if status == "keep":
            st["best_it"] = it; st["discards"] = 0; st["real"] += 1; st["infra_errors"] = 0
            commit = branch.keep(it, move or "keep")
        elif status == "error":
            # The evaluation itself broke (a judge timeout, a machine sleep):
            # the challenger was never judged, so this is neither a discard
            # that counts toward convergence nor a used iteration.
            st["infra_errors"] = st.get("infra_errors", 0) + 1
            if st["best_it"] is not None:
                branch.restore(st["best_it"])
        elif st["best_it"] is None and status in ("gate_fail", "invalid") and st.get("pre_accept_fails", 0) < 2:
            # Nothing accepted yet and v1 only failed a deterministic gate: the
            # agent gets the gate reasons and another try without spending a
            # judged round or counting toward convergence (quick/bam patience
            # is 2, so two formatting slips used to kill a whole idea).
            st["pre_accept_fails"] = st.get("pre_accept_fails", 0) + 1; st["infra_errors"] = 0
        else:
            st["discards"] += 1; st["real"] += 1; st["infra_errors"] = 0
            if st["best_it"] is not None:
                branch.restore(st["best_it"])
        st["it"] = it
        _save_state(branch, st)
        if status == "error" and st["infra_errors"] >= 3:
            ws.log(f"[loop {branch.name}] 3 consecutive evaluation/infrastructure errors — aborting this branch.")
            INFRA_ABORTED[0] = True
            return
        branch.log_result(iter=it, commit=commit, status=status, gates_failed=gates_failed,
                          verify=summary.get("verify", {}).get("summary", ""),
                          redteam_severity=summary.get("red_team", {}).get("severity", ""),
                          judge_conf=summary.get("verdict", {}).get("confidence", ""),
                          score_new=summary.get("score_new", ""), score_best=summary.get("score_best", ""),
                          cost_usd_cum=round(llm.meter.usd, 2), move=move,
                          note=(summary.get("verdict", {}).get("why") or summary.get("verdict", {}).get("weakness_new") or "")[:140])
        ws.log(f"[loop {branch.name}] iteration {it}: {status.upper()} "
               f"(gates_failed={gates_failed or '-'}; {summary.get('verify', {}).get('summary', '')}; "
               f"severity={summary.get('red_team', {}).get('severity', '?')}; score={summary.get('score_new', '')})")


# ---------------------------------------------------------------------------
# Phase D — tournament and output
# ---------------------------------------------------------------------------
def _adopt_thesis(ws: Workspace, idx: int) -> dict:
    """Add divergence candidate `idx` to the selection as a new branch (or
    return its existing branch if it was already adopted)."""
    d = ws.get_json("theses") or {}
    pool = d.get("theses") or []
    if not 0 <= idx < len(pool):
        raise SystemExit(f"--thesis {idx}: {ws.ticker} has {len(pool)} candidates (0..{len(pool) - 1})")
    sel = d.setdefault("selected", [])
    for s in sel:
        if s.get("index") == idx:
            return s
    s = dict(pool[idx])
    s["index"] = idx
    s["branch"] = max((x["branch"] for x in sel), default=-1) + 1
    sel.append(s)
    ws.put_json("theses", d)
    ws.log(f"[thesis {idx}] adopted as branch {s['branch']}: [{s.get('direction')}] {str(s.get('thesis', ''))[:120]}")
    return s


def write_outputs(ws: Workspace, b: Branch, best_it: int, out) -> None:
    """Render one branch's accepted iteration into a human-readable folder:
    pitch.json, model.csv, memo.md, deck_outline.md, legwork.md, attack.json.
    Used for the per-ticker winner (best/) and for every idea on its own
    (branches/<n>/best/), so an idea that loses on its own ticker is still
    readable and can still compete across tickers."""
    out.mkdir(parents=True, exist_ok=True)
    hist = b.dir / "history" / f"iter_{best_it:03d}"
    pitch = json.loads((hist / "pitch.json").read_text(encoding="utf-8"))
    (out / "pitch.json").write_text(json.dumps(pitch, indent=1, ensure_ascii=False), encoding="utf-8")
    if (hist / "model.csv").exists():
        (out / "model.csv").write_text((hist / "model.csv").read_text(encoding="utf-8"), encoding="utf-8")
    (out / "memo.md").write_text(render_memo(pitch, ws.sources.meta), encoding="utf-8")
    (out / "deck_outline.md").write_text(render_deck_outline(pitch), encoding="utf-8")
    atk = b.get_eval("attack", best_it) or {}
    legwork = ["# Legwork residual — what a human should go ask", ""]
    for l in pitch.get("legwork_residual", []):
        legwork.append(f"- **{l['variable']}** — {l['who_sees_it_first']} — ask: {l['question']}")
    for l in atk.get("legwork_needed", []):
        legwork.append(f"- (red team) **{l['variable']}** — {l['who_sees_it_first']} — ask: {l['question']}")
    (out / "legwork.md").write_text("\n".join(legwork), encoding="utf-8")
    (out / "attack.json").write_text(json.dumps(atk, indent=1), encoding="utf-8")
    (out / "memo_full.md").write_text(render_memo(pitch, ws.sources.meta, full=True), encoding="utf-8")
    # One machine-readable summary per accepted idea: what the web app and the
    # ranking read, so nothing downstream re-derives numbers its own way.
    from harness.schema import scenario_math
    ver = b.get_eval("verify", best_it) or {}
    last = {}
    try:
        last = json.loads((b.dir / "eval" / "last_summary.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
    summary = {
        "ticker": pitch.get("ticker"), "company": pitch.get("company"), "direction": pitch.get("direction"),
        "branch": b.name, "iteration": best_it, "as_of": pitch.get("as_of"), "price": pitch.get("price"),
        "target_price": pitch.get("target_price"), "horizon_months": pitch.get("horizon_months"),
        "thesis_title": pitch.get("thesis_title"), "thesis_sentence": pitch.get("thesis_sentence"),
        "scenarios": {k: {"price": v.get("price"), "probability": v.get("probability")}
                      for k, v in (pitch.get("scenarios") or {}).items()},
        "returns": scenario_math(pitch),
        "catalysts": [{"date": c.get("date"), "event": c.get("event"), "hard": c.get("hard"),
                       "tests": c.get("tests", "")} for c in pitch.get("catalysts", [])],
        "verify": {k: ver.get(k) for k in ("n_claims", "n_supported", "n_partial", "n_struck")},
        "red_team": {"severity": atk.get("severity"), "one_line": atk.get("one_line"),
                     "kill_shot": (atk.get("kill_shot") or {}).get("question")},
        "gates": (last.get("gates") if last.get("iteration") == best_it else None),
        "mandate": config.MANDATE.name,
    }
    conc = b.dir / "concession.md"
    summary["conceded"] = conc.exists()
    if conc.exists():
        note = ("> **WITHDRAWN BY ITS OWN WRITER. Do not act on this memo.** A later revision concluded the trade "
                "does not work. The reasons follow, then the superseded memo.\n\n"
                + conc.read_text(encoding="utf-8") + "\n\n---\n\n")
        for name in ("memo.md", "memo_full.md"):
            (out / name).write_text(note + (out / name).read_text(encoding="utf-8"), encoding="utf-8")
        summary["thesis_title"] = "[Withdrawn] " + str(summary.get("thesis_title") or "")
    (out / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False, default=str), encoding="utf-8")


def phase_final(ws: Workspace, llm, selected: list[dict]) -> None:
    from harness.judge import VerifyReport
    entries = []
    for s in selected:
        b = ws.branch(s["branch"])
        st = _state(b)
        if st["best_it"] is None:
            continue
        pitch = json.loads((b.dir / "history" / f"iter_{st['best_it']:03d}" / "pitch.json").read_text(encoding="utf-8"))
        v = b.get_eval("verify", st["best_it"])
        vr = VerifyReport(**{k: v[k] for k in ("verdicts", "n_claims", "n_supported", "n_partial", "n_struck")}) if v else None
        entries.append({"name": f"branch{b.name}", "branch": b.name, "best_it": st["best_it"], "pitch": pitch,
                        "verify": vr, "attack": b.get_eval("attack", st["best_it"])})
    if not entries:
        ws.log("[final] no branch produced an accepted pitch")
        return
    if len(entries) == 1:
        ranking, log = [{"name": entries[0]["name"], "points": 1, "mean_scores": {}, "total": 0}], []
    else:
        ranking, log = tournament(entries, llm)
    ws.put_json("tournament", {"ranking": ranking, "log": log})
    win = next(e for e in entries if e["name"] == ranking[0]["name"])
    out = ws.root / "best"
    write_outputs(ws, ws.branch(win["branch"]), win["best_it"], out)
    ws.log(f"[final] winner {win['name']} (iteration {win['best_it']}); ranking: "
           + ", ".join(f"{r['name']}={r['points']}" for r in ranking))
    ws.log(f"[final] outputs in {out}")


# ---------------------------------------------------------------------------
def _keep_awake(on: bool = True) -> None:
    """Hold the machine awake for the length of the run (Windows only).

    Subprocess timeouts are wall-clock and keep counting through a suspend, so
    a laptop that sleeps for longer than CLI_TIMEOUT_S kills whatever agent
    call is in flight. That is exactly how a finished iteration-3 pitch was
    thrown away: the machine slept, the red-team call came back as a 30-minute
    timeout, and a better pitch was discarded without ever being judged.
    The display is held on too. On a Modern Standby laptop (S0 Low Power Idle,
    like the author's), ES_SYSTEM_REQUIRED alone does NOT stop idle standby: the
    display times out, the machine enters standby, and the run freezes. On
    2026-09-28 that froze AMKR's first round at 00:12 until Windows Update
    rebooted at 07:19 and killed it. ES_DISPLAY_REQUIRED keeps the display on,
    which is what blocks idle standby here. Dim the screen rather than let it
    time out.

    This blocks IDLE sleep only. Closing the lid or pressing the power button
    still enters Modern Standby; that case is handled by the backend's
    awake-time timeout (see ClaudeCLI._communicate), not here.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ES_CONTINUOUS = 0x80000000
        ES_SYSTEM_REQUIRED = 0x00000001
        ES_DISPLAY_REQUIRED = 0x00000002
        flags = (ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED) if on else ES_CONTINUOUS
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:  # noqa: BLE001 - never let a power hint end a run
        pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("ticker")
    ap.add_argument("--profile", default=config.DEFAULT_PROFILE, choices=sorted(config.PROFILES),
                    help="quick (sweep many names) | standard | deep (the survivor)")
    ap.add_argument("--branches", type=int, default=None)
    ap.add_argument("--iters", type=int, default=None)
    ap.add_argument("--budget", type=float, default=None)
    ap.add_argument("--skip-base", action="store_true", help="skip base tasks even if not marked done")
    ap.add_argument("--only-branch", type=int, default=None)
    ap.add_argument("--final-only", action="store_true")
    ap.add_argument("--thesis", type=int, default=None,
                    help="develop divergence candidate N (index into theses.json) as its own branch - "
                         "how a second idea, e.g. the other side, gets built on an already-researched ticker")
    ap.add_argument("--terse-notes", action="store_true", help="telegraphic notes (fewer tokens)")
    a = ap.parse_args()

    prof = config.PROFILES[a.profile]
    a.branches = a.branches if a.branches is not None else prof["branches"]
    a.iters = a.iters if a.iters is not None else prof["iters"]
    a.budget = a.budget if a.budget is not None else prof["budget"]
    patience = prof["patience"]
    program = PROGRAM + (TERSE_NOTES if (prof.get("terse_notes") or a.terse_notes) else "")

    ws = Workspace(a.ticker)
    try:
        cik = S.EDGAR.resolve(ws.ticker)["cik"]
    except Exception as e:  # noqa: BLE001
        print(f"{ws.ticker}: not found as an SEC filer ({type(e).__name__}: {e}). The engine needs a US 10-K filer.",
              file=sys.stderr)
        sys.exit(2)
    ws.put_json("run_meta", {"ticker": ws.ticker, "profile": a.profile, "mandate": config.MANDATE.as_dict(),
                             "budget": a.budget, "branches": a.branches, "iters": a.iters,
                             "started": time.strftime("%Y-%m-%dT%H:%M:%S")})
    globals()["PROGRAM"] = program      # one process = one run; the phase functions read the module global
    meter = CostMeter()
    prior = ws.get_json("cost") or {}
    meter.usd = float(prior.get("usd", 0.0))     # a resume must not re-arm the budget from zero
    meter.calls = int(prior.get("calls", 0))
    start_usd = meter.usd   # per-process budget base; retries are capped by autopitch (MAX_RETRIES)
    if meter.usd:
        ws.log(f"[cost] resuming with ${meter.usd:.2f} and {meter.calls} invocations already spent")
    meter.on_change = lambda: ws.put_json("cost", meter.snapshot())
    llm = make_llm(meter, ws.log)
    llm.context = {"ticker": ws.ticker}
    t0 = time.time()
    # Give the agents what the funnel already learned about this name. The
    # contradict mandate is told to "read the screen result"; it used to find
    # nothing because nobody copied it into the workspace.
    for src, key in ((config.DATA_DIR / "screen" / f"{ws.ticker}.json", "screen"),
                     (config.DATA_DIR / "funnel" / "cards" / f"{ws.ticker}.json", "funnel_card")):
        if src.exists() and ws.get_json(key) is None:
            ws.put_json(key, json.loads(src.read_text(encoding="utf-8")))
    ws.log(f"=== research {ws.ticker} (cik {cik}) profile={a.profile} budget=${a.budget:.0f} branches={a.branches} iters={a.iters} patience={prof['patience']} ===")

    import atexit

    _keep_awake(True)

    def _summary():
        _keep_awake(False)
        ws.log(f"=== exit after {(time.time() - t0) / 60:.1f} min; cost ${meter.usd:.2f}; "
               f"{meter.calls} invocations; {meter.snapshot()} ===")
        ws.heartbeat(phase="exited", cost_usd=round(meter.usd, 2), invocations=meter.calls,
                     elapsed_min=round((time.time() - t0) / 60, 1))
        ws.put_json("cost", meter.snapshot())
    atexit.register(_summary)

    if a.final_only:
        sel = (ws.get_json("theses") or {}).get("selected", [])
        phase_final(ws, llm, sel)
        return

    S.ingest_transcripts(ws.ticker, ws.sources)
    if not a.skip_base:
        # Budgets are measured from THIS process's start: cost.json accumulates
        # across ideas on one ticker (GTLB carried $29 into its second idea,
        # past the whole base budget, and the run died before doing anything).
        try:
            phase_base(ws, llm, cik, only=prof["base_tasks"], budget=start_usd + a.budget * 0.45)
        except RuntimeError as e:
            # A whole wave failing is an outage (network, plan, MCP), not a
            # bad idea: exit resumable so autopitch retries instead of
            # counting a crash (AGX and RBA were lost this way on 09-29).
            ws.log(f"[base] {e}; exit {EXIT_INFRA} so autopitch retries")
            sys.exit(EXIT_INFRA)
    if prof.get("deep"):
        try:
            deepdive.phase_deepdive(ws, llm, cik, PROGRAM, run_wave, budget=start_usd + a.budget * 0.5)
        except RuntimeError as e:
            ws.log(f"[deep] {e}; exit {EXIT_INFRA} so the run can resume")
            sys.exit(EXIT_INFRA)
    if prof.get("data_only"):
        # Notes profile: the deliverable is the research notes, not a pitch.
        ws.log("[notes] research notes finished; no divergence or pitch phases run (profile 'notes')")
        ws.heartbeat(phase="done", cost_usd=round(meter.usd, 2))
        return
    # Diverging off a half-empty notes directory spends the whole loop budget on
    # a thesis built from nothing.
    wanted = [t[0] for t in BASE_TASKS if prof["base_tasks"] is None or t[0] in prof["base_tasks"]]
    done = [t for t in wanted if (ws.root / "notes" / f".done_{t}").exists()]
    if not a.skip_base and len(done) < max(2, int(len(wanted) * 0.6)):
        ws.log(f"base load incomplete: {len(done)}/{len(wanted)} tasks finished {sorted(done)}. "
               "Diverging off thin notes would waste the loop budget, so stopping here. "
               "Re-run the same command - finished tasks are skipped (--skip-base overrides).")
        sys.exit(EXIT_INFRA)
    try:
        selected = phase_diverge(ws, llm, cik, a.branches, mandates=prof["mandates"], budget=start_usd + a.budget * 0.65)
    except RuntimeError as e:
        ws.log(f"[diverge] {e}; exit {EXIT_INFRA} so autopitch retries")
        sys.exit(EXIT_INFRA)
    if a.thesis is not None:
        # One idea, one branch. The ticker's notes and candidate pool already
        # exist; this develops a candidate the ranker did not pick. Cross-idea
        # ranking belongs to autopitch.py, so no per-ticker tournament here.
        sel_now = (ws.get_json("theses") or {}).get("selected", [])
        if len(sel_now) >= prof["branches"] and all(x.get("index") != a.thesis for x in sel_now):
            ws.log(f"[thesis {a.thesis}] skipped: {len(sel_now)} branches already selected (profile cap {prof['branches']})")
            return
        s = _adopt_thesis(ws, a.thesis)
        b = ws.branch(s["branch"])
        phase_loop(ws, llm, cik, s, b, a.iters, llm.meter.usd + a.budget * 0.5, patience=patience)
        if INFRA_ABORTED[0]:
            ws.log(f"[thesis {a.thesis}] stopped by infrastructure errors; exit {EXIT_INFRA} so autopitch retries")
            sys.exit(EXIT_INFRA)
        st = _state(b)
        if st["best_it"] is not None:
            write_outputs(ws, b, st["best_it"], b.dir / "best")
            ws.log(f"[thesis {a.thesis}] branch {b.name} accepted iteration {st['best_it']}; outputs in {b.dir / 'best'}")
        else:
            ws.log(f"[thesis {a.thesis}] branch {b.name} produced no accepted pitch")
        return
    def _run_branches(sel, iters):
        n_run = len([s for s in sel if a.only_branch is None or s["branch"] == a.only_branch])
        for i, s in enumerate(sel):
            if a.only_branch is not None and s["branch"] != a.only_branch:
                continue
            # Give each branch its own slice measured from where it starts, so
            # branch 0 cannot eat the whole ticker budget and starve the rest.
            slice_end = llm.meter.usd + max(10.0, (start_usd + a.budget - llm.meter.usd) / max(1, n_run - i))
            ws.heartbeat(phase="loop", branch=s["branch"], cost_usd=round(llm.meter.usd, 2))
            b = ws.branch(s["branch"])
            phase_loop(ws, llm, cik, s, b, iters, slice_end, patience=patience)
            st = _state(b)
            if st["best_it"] is not None:
                write_outputs(ws, b, st["best_it"], b.dir / "best")

    halving = prof.get("halving")
    if halving and len(selected) > halving["keep"]:
        # Successive halving (10-07): every branch gets `first` judged rounds, only the best `keep` continue.
        # Eight judged rounds instead of sixteen for 4 branches x 4 rounds.
        _run_branches(selected, halving["first"])

        def _score(s):
            b = ws.branch(s["branch"])
            st = _state(b)
            if st["best_it"] is None:
                return -1.0
            try:
                import csv as _csv
                with (b.dir / "results.tsv").open(encoding="utf-8", newline="") as f:
                    rows = [r for r in _csv.DictReader(f, delimiter="\t") if r.get("iter") == str(st["best_it"])]
                return float(rows[-1].get("score_new") or 0) if rows else 0.0
            except Exception:  # noqa: BLE001
                return 0.0
        ranked = sorted(selected, key=_score, reverse=True)
        keep = ranked[:halving["keep"]]
        ws.log("[halving] scores after the first round: " + ", ".join(f"branch{s['branch']}={_score(s):.1f}" for s in ranked)
               + f"; continuing {[s['branch'] for s in keep]}")
        _run_branches(keep, a.iters)
    else:
        _run_branches(selected, a.iters)
    if INFRA_ABORTED[0]:
        ws.log(f"a branch stopped on infrastructure errors; skipping the tournament, exit {EXIT_INFRA} so autopitch retries")
        sys.exit(EXIT_INFRA)
    if a.only_branch is not None:
        ws.log(f"[only-branch {a.only_branch}] done; skipping the tournament and package (run --final-only, then --package-only, after all branches finish)")
        return
    ws.heartbeat(phase="tournament", cost_usd=round(llm.meter.usd, 2))
    phase_final(ws, llm, selected)
    ws.heartbeat(phase="done", cost_usd=round(llm.meter.usd, 2))


if __name__ == "__main__":
    main()
