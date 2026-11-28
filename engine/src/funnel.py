"""The funnel: screen wide and cheap, research only the survivors.

    python funnel.py                  # run every stage that is not already done today
    python funnel.py --stage 0        # only the free quantitative screen
    python funnel.py --report         # print data/funnel/report.md

Why (HISTORY §11): the loop used to pick whatever a random batch of 10 names
screened "pursue" and spend ~3 Pro windows on each. Reference systems that
find good ideas (AI co-scientist, scaled autoresearch, successive halving)
generate many cheap candidates, rank them by tournament, and deepen only the
top few. Stages:

  0. quant   free, no LLM: harness/quant_screen over the whole universe
             (dispersion, dislocation, earnings reaction, short interest,
             8-Ks, insider buying, coverage, catalyst). Top N0 go on.
  1. triage  Sonnet 5.5, 10 names per call, compact quant evidence + web
             search: a 0-100 "a strong pitch could live here" score and a
             one-line hypothesis. Top N1 go on.
  2. cards   Sonnet 5.5 full screen (screen.py's evidence bundle and form):
             undigested items, central debate, candidate angles with the
             variable and catalyst, verdict. One card per name.
  3. rank    group tournament over cards: groups of up to 8, shuffled 3
             times, each group ranked by BOTH Opus and Sonnet (two model
             families, so neither's taste decides alone); Borda points,
             near-duplicate theses merged. Top K become the research queue.

Outputs, all kept for later review:
  data/funnel/stage1.json, cards/<T>.json, tournament.jsonl, queue.json,
  report.md (the human-readable record of how every name was found or cut).
"""
from __future__ import annotations

import argparse
import json
import random
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

import config
from harness import quant_screen as Q
from harness import sources as S
from harness import universe as U
from harness.cli_backend import make_llm
from harness.llm import CostMeter
from harness.workspace import write_atomic

FUNNEL_DIR = config.DATA_DIR / "funnel"
CARDS_DIR = FUNNEL_DIR / "cards"
STAGE1 = FUNNEL_DIR / "stage1.json"
TOURNAMENT = FUNNEL_DIR / "tournament.jsonl"
QUEUE = FUNNEL_DIR / "queue.json"
REPORT = FUNNEL_DIR / "report.md"
LOG = FUNNEL_DIR / "funnel.log"

N0 = 80        # quant survivors sent to triage
N1 = 16        # triage survivors that get a full card
K = 6          # cards that enter the deep-research queue
GROUP = 8
SHUFFLES = 3

_log_lock = threading.Lock()


def log(msg: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    FUNNEL_DIR.mkdir(parents=True, exist_ok=True)
    with _log_lock, LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _fresh(path, max_age_h: float = 24.0) -> bool:
    if not path.exists():
        return False
    return (datetime.now().timestamp() - path.stat().st_mtime) / 3600 <= max_age_h


# ---------------------------------------------------------------------------
# Stage 0
# ---------------------------------------------------------------------------
def stage0(force: bool = False) -> list[dict]:
    if not force and _fresh(Q.QS_JSON):
        rows = json.loads(Q.QS_JSON.read_text(encoding="utf-8"))
        rows = rows.get("rows", rows) if isinstance(rows, dict) else rows
        log(f"[stage0] reusing today's quant screen: {len(rows)} eligible names")
        return rows
    log("[stage0] quant screen over the universe (no LLM; ~30 min cold)")
    rows = Q.run(workers=6, log=log)
    Q.save(rows)
    log(f"[stage0] {len(rows)} eligible names ranked; top {N0} go to triage")
    return rows


# ---------------------------------------------------------------------------
# Stage 1
# ---------------------------------------------------------------------------
_TRIAGE_SCHEMA = {
    "type": "object",
    "properties": {"names": {"type": "array", "items": {
        "type": "object",
        "properties": {"ticker": {"type": "string"},
                       "score": {"type": "integer", "description": "0-100: how likely a strong, differentiated pitch lives here"},
                       "hypothesis": {"type": "string", "description": "the one variant view you would test, one sentence"},
                       "direction": {"type": "string", "enum": ["long", "short", "either"]},
                       "why_not": {"type": "string", "description": "the main reason it might be a dead end"}},
        "required": ["ticker", "score", "hypothesis", "direction", "why_not"], "additionalProperties": False}}},
    "required": ["names"], "additionalProperties": False,
}

_TRIAGE_SYSTEM = f"""You triage stocks for a fundamental long/short equity analyst (mandate: {config.MANDATE.label};
horizon about {config.MANDATE.horizon_months} months; directions {", ".join(config.MANDATE.directions)}). The PM rewards variant,
independent thinking; depth and uniqueness of research; honest risk/reward; modeling implications versus Wall
Street consensus; and ideas that teach them something they did not already know. Research uses public
information only, and the analyst will do real primary research (calls, channel checks) on the names chosen.

You get compact quantitative evidence for up to 10 names (estimate and target dispersion, revisions, price
dislocation, the last earnings-day reaction, short interest, non-routine 8-Ks, insider buying, analyst count,
days to the next earnings). You may run a few web searches for recent news. Score each 0-100 for how likely a
WINNING pitch lives there. Reward: a live, specific disagreement the numbers show; something recent and
non-routine the market may not have digested; a variable checkable from public data or a phone call; a dated
catalyst inside the horizon; thin or lazy coverage. Penalize: mega-debated names where every PM already has a view,
macro-only stories, names where the only story is "cheap", and names that already moved hard on the Be calibrated across calls: 50 is an ordinary name,
80+ is rare. Never invent facts."""


def _qs_brief(r: dict) -> dict:
    f = r.get("features") or {}
    keep = ("mcap_usd", "analyst_count", "eps_dispersion", "rev_dispersion", "eps_revision_90d", "target_gap",
            "target_dispersion", "rating_buy_pct", "rating_changes_90d", "si_pct_float", "si_change_3m",
            "ret_3m", "ret_12m", "rel_12m_vs_spy", "drawdown_52w", "last_earnings_8k", "earnings_abn_return",
            "earnings_vol_multiple", "days_to_next_earnings")
    return {"ticker": r["ticker"], "name": r.get("name"), "industry": r.get("sic_desc"),
            "quant_composite": r.get("composite"), "flags": (r.get("flags") or [])[:8],
            **{k: (round(v, 3) if isinstance(v, float) else v) for k, v in f.items() if k in keep}}


def stage1(rows: list[dict], llm) -> list[dict]:
    if _fresh(STAGE1):
        got = json.loads(STAGE1.read_text(encoding="utf-8"))
        log(f"[stage1] reusing today's triage: {len(got)} names scored")
        return got
    top = rows[:N0]
    rnd = random.Random(date.today().toordinal())
    order = top[:]
    rnd.shuffle(order)                  # batches mix quant ranks, so a batch is not "the top 10" vs "the bottom 10"
    batches = [order[i:i + 10] for i in range(0, len(order), 10)]
    log(f"[stage1] triage {len(top)} names in {len(batches)} Sonnet calls")

    def _one(batch):
        user = (f"TODAY {date.today().isoformat()}\n\n" + json.dumps([_qs_brief(r) for r in batch], indent=1)
                + "\n\nScore every name above.")
        try:
            res = llm.json(model=config.SCREEN_MODEL, system=_TRIAGE_SYSTEM, user=user, schema=_TRIAGE_SCHEMA,
                           effort=config.SCREEN_EFFORT, label="funnel:triage")
            return res.get("names", [])
        except Exception as e:  # noqa: BLE001
            log(f"[stage1] batch failed: {type(e).__name__}: {str(e)[:200]}")
            return []

    with ThreadPoolExecutor(max_workers=config.PARALLEL_CALLS) as ex:
        results = [x for part in ex.map(_one, batches) for x in part]
    by_t = {r["ticker"]: r for r in top}
    out = []
    for x in results:
        t = str(x.get("ticker", "")).upper()
        if t in by_t:
            out.append({**x, "ticker": t, "quant_composite": by_t[t].get("composite"),
                        "flags": by_t[t].get("flags", [])})
    out.sort(key=lambda x: -x.get("score", 0))
    write_atomic(STAGE1, json.dumps(out, indent=1, ensure_ascii=False))
    log(f"[stage1] scored {len(out)}/{len(top)}; top: " + ", ".join(f"{x['ticker']} {x['score']}" for x in out[:N1]))
    return out


# ---------------------------------------------------------------------------
# Stage 2
# ---------------------------------------------------------------------------
def stage2(tri: list[dict], rows: list[dict], llm) -> list[dict]:
    import screen as SC
    CARDS_DIR.mkdir(parents=True, exist_ok=True)
    by_t = {r["ticker"]: r for r in rows}
    picks = [x["ticker"] for x in tri[:N1]]
    log(f"[stage2] cards for {len(picks)} names: {', '.join(picks)}")

    def _card(t):
        path = CARDS_DIR / f"{t}.json"
        if _fresh(path, 72):
            return json.loads(path.read_text(encoding="utf-8"))
        r = by_t.get(t) or {"ticker": t, "cik": S.EDGAR.resolve(t)["cik"]}
        try:
            d = SC.screen_one({"ticker": t, "cik": r["cik"], "name": r.get("name", ""),
                               "public_float_usd": ""}, llm)
        except Exception as e:  # noqa: BLE001
            log(f"[stage2] {t}: card failed: {type(e).__name__}: {str(e)[:200]}")
            return None
        tri_row = next((x for x in tri if x["ticker"] == t), {})
        card = {**d, "quant": _qs_brief(r) if r.get("features") else {}, "triage": tri_row,
                "made_at": datetime.now().isoformat(timespec="seconds")}
        write_atomic(path, json.dumps(card, indent=1, ensure_ascii=False))
        log(f"[stage2] {t}: {d.get('verdict')} composite {d.get('composite')}")
        return card

    with ThreadPoolExecutor(max_workers=config.PARALLEL_CALLS) as ex:
        cards = [c for c in ex.map(_card, picks) if c]
    return cards


# ---------------------------------------------------------------------------
# Stage 3
# ---------------------------------------------------------------------------
_RANK_SCHEMA = {
    "type": "object",
    "properties": {"ranking": {"type": "array", "items": {"type": "string"},
                               "description": "tickers, best first; every ticker exactly once"},
                   "duplicates": {"type": "array", "items": {"type": "array", "items": {"type": "string"}},
                                  "description": "groups of tickers whose best angles are the same idea"},
                   "reasons": {"type": "array", "items": {"type": "string"}}},
    "required": ["ranking", "duplicates", "reasons"], "additionalProperties": False,
}


def _card_text(c: dict) -> str:
    angles = sorted(c.get("candidate_angles", []), key=lambda a: -a.get("contrarian_score", 0))[:3]
    return json.dumps({"ticker": c.get("ticker"), "what_it_does": c.get("one_line_what_it_does"),
                       "central_debate": c.get("central_debate"),
                       "undigested": c.get("undigested", [])[:4],
                       "why_mispricing_would_exist": c.get("why_mispricing_would_exist"),
                       "angles": angles, "calendar": c.get("calendar"),
                       "screen_scores": c.get("scores"), "quant": c.get("quant")}, indent=1, ensure_ascii=False)


def stage3(cards: list[dict], llm) -> list[dict]:
    rubric = (config.ROOT / "rubric.md").read_text(encoding="utf-8")
    system = (rubric + "\n\n# Task\nYou are choosing which of these CANDIDATE IDEAS (screening cards, not finished "
              "pitches) an analyst should spend two weeks of primary research on. Rank them by "
              "the ceiling of the best pitch each could become: variant and non-obvious, evidence gettable from "
              "public data and phone calls, a dated catalyst inside the horizon, asymmetric risk/reward. Penalize the most-debated "
              "names and angles that are the sell-side view restated. Flag near-duplicate ideas.")
    rnd = random.Random(date.today().toordinal() + 1)
    points: dict[str, float] = {c["ticker"]: 0.0 for c in cards}
    dups: list[list[str]] = []
    jobs = []
    for s in range(SHUFFLES):
        order = cards[:]
        rnd.shuffle(order)
        groups = [order[i:i + GROUP] for i in range(0, len(order), GROUP)]
        for g in groups:
            for model in (config.JUDGE_MODEL, config.JUDGE_MODEL_ALT):
                jobs.append((s, model, g))
    log(f"[stage3] group tournament: {len(jobs)} judge calls over {len(cards)} cards")

    def _judge(job):
        s, model, g = job
        user = "\n\n".join(f"### CARD {c['ticker']}\n{_card_text(c)}" for c in g)
        try:
            res = llm.json(model=model, system=system, user=user, schema=_RANK_SCHEMA, effort=config.JUDGE_EFFORT,
                           label=f"funnel:rank:{model}")
        except Exception as e:  # noqa: BLE001
            log(f"[stage3] judge call failed ({model}): {type(e).__name__}: {str(e)[:160]}")
            return None
        return {"shuffle": s, "model": model, "group": [c["ticker"] for c in g], **res}

    with ThreadPoolExecutor(max_workers=config.PARALLEL_CALLS) as ex:
        results = [r for r in ex.map(_judge, jobs) if r]
    with TOURNAMENT.open("a", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), **r}, ensure_ascii=False) + "\n")
    return finalize(cards, results)


def rebuild_queue() -> list[dict]:
    """Re-derive queue.json from the stored tournament results and cards, with
    no model calls (used after changing the queue rules)."""
    results = [json.loads(line) for line in TOURNAMENT.read_text(encoding="utf-8").splitlines() if line.strip()]
    tickers = {t for r in results for t in r["group"]}
    cards = [json.loads((CARDS_DIR / f"{t}.json").read_text(encoding="utf-8")) for t in sorted(tickers)
             if (CARDS_DIR / f"{t}.json").exists()]
    return finalize(cards, results)


def finalize(cards: list[dict], results: list[dict]) -> list[dict]:
    points: dict[str, float] = {c["ticker"]: 0.0 for c in cards}
    dups: list[list[str]] = []
    for r in results:
        grp = [t for t in r["group"] if t in points]
        ranking = [t for t in r.get("ranking", []) if t in grp]
        ranking += [t for t in grp if t not in ranking]          # an omitted ticker ranks last
        n = len(grp)
        for i, t in enumerate(ranking):
            points[t] += (n - 1 - i) / max(1, n - 1)            # Borda, normalized per group size
        dups.extend([d for d in r.get("duplicates", []) if len(d) > 1])
    appearances = {t: sum(1 for r in results if t in r["group"]) for t in points}
    score = {t: points[t] / max(1, appearances[t]) for t in points}
    ranked = sorted(cards, key=lambda c: -score[c["ticker"]])
    # Cards are one per ticker, so a "duplicate" the judges flag is a similar
    # THEME on a different company (e.g. five power/data-centre contractors).
    # Dropping those threw away SEZL/PSN/AGX, which tied or beat VSH (09-29).
    # Themes are recorded, never used to drop a name; a theme only spreads the
    # queue: a second member of a theme waits behind the next unthemed name.
    themes = [sorted({t for t in g if t in score}) for g in dups]
    themes = [g for g in themes if len(g) > 1]
    theme_of = {}
    for g in themes:
        for t in g:
            theme_of.setdefault(t, "+".join(g))
    first, later, seen_theme = [], [], set()
    for c in ranked:
        th = theme_of.get(c["ticker"])
        (later if th and th in seen_theme else first).append(c)
        if th:
            seen_theme.add(th)
    ranked = first + later
    dropped: set[str] = set()
    queue = ranked[:K]
    out = [{"ticker": c["ticker"], "funnel_score": round(score[c["ticker"]], 3),
            "best_angle": (sorted(c.get("candidate_angles", []), key=lambda a: -a.get("contrarian_score", 0)) or [{}])[0],
            "triage": c.get("triage", {}).get("hypothesis")} for c in queue]
    write_atomic(QUEUE, json.dumps({"made_at": datetime.now().isoformat(timespec="seconds"), "queue": out,
                                    "all_scores": {t: round(v, 3) for t, v in sorted(score.items(), key=lambda kv: -kv[1])},
                                    "research_order": [c["ticker"] for c in ranked],
                                    "themes": themes, "merged_duplicates": sorted(dropped)},
                                   indent=1, ensure_ascii=False))
    log("[stage3] research queue: " + ", ".join(f"{x['ticker']} {x['funnel_score']}" for x in out))
    return out


# ---------------------------------------------------------------------------
def write_report(rows: list[dict] | None = None) -> None:
    """data/funnel/report.md: how every surviving name was found or cut."""
    L = [f"# Funnel report — {datetime.now():%Y-%m-%d %H:%M}", ""]
    if rows is None and Q.QS_JSON.exists():
        rows = json.loads(Q.QS_JSON.read_text(encoding="utf-8"))
        rows = rows.get("rows", rows) if isinstance(rows, dict) else rows
    if rows:
        L += [f"## Stage 0 — quant screen: {len(rows)} eligible names (top {N0} shown)", "",
              "| # | Ticker | Name | Composite | Flags |", "|---|---|---|---|---|"]
        for i, r in enumerate(rows[:N0], 1):
            L.append(f"| {i} | {r['ticker']} | {str(r.get('name', ''))[:30]} | {r.get('composite')} | "
                     f"{'; '.join((r.get('flags') or [])[:4])} |")
    if STAGE1.exists():
        tri = json.loads(STAGE1.read_text(encoding="utf-8"))
        L += ["", f"## Stage 1 — triage (Sonnet): {len(tri)} scored, top {N1} get cards", "",
              "| Ticker | Score | Dir | Hypothesis | Why not |", "|---|---|---|---|---|"]
        for x in tri:
            L.append(f"| {x['ticker']} | {x.get('score')} | {x.get('direction')} | "
                     f"{str(x.get('hypothesis', '')).replace('|', '/')[:160]} | {str(x.get('why_not', '')).replace('|', '/')[:100]} |")
    if QUEUE.exists():
        q = json.loads(QUEUE.read_text(encoding="utf-8"))
        L += ["", "## Stage 3 — tournament (Opus + Sonnet, Borda over shuffled groups)", "",
              "All scores: " + ", ".join(f"{t} {v}" for t, v in q.get("all_scores", {}).items()),
              "", f"Merged duplicates: {', '.join(q.get('merged_duplicates', [])) or 'none'}", "",
              "### Research queue", ""]
        for x in q.get("queue", []):
            a = x.get("best_angle") or {}
            L.append(f"- **{x['ticker']}** ({x['funnel_score']}): [{a.get('direction')}] {a.get('angle', '')} "
                     f"— variable: {a.get('key_variable', '')}; catalyst: {a.get('catalyst', '')} {a.get('catalyst_date', '')}")
    write_atomic(REPORT, "\n".join(L) + "\n")


def queue() -> list[dict]:
    if not QUEUE.exists():
        return []
    return json.loads(QUEUE.read_text(encoding="utf-8")).get("queue", [])


def next_candidates(exclude: set[str]) -> list[str]:
    """Tickers in funnel order, best first: the queue, then every other card by
    tournament score. autopitch takes the first one it hasn't researched."""
    if not QUEUE.exists():
        return []
    q = json.loads(QUEUE.read_text(encoding="utf-8"))
    order = [x["ticker"] for x in q.get("queue", [])] + list(q.get("research_order") or q.get("all_scores", {}))
    merged: set[str] = set()      # no longer drops names (see stage3)
    seen, out = set(), []
    for t in order:
        if t in seen or t in exclude or t in merged:
            continue
        seen.add(t)
        out.append(t)
    return out


def extend(llm, exclude: set[str]) -> list[dict]:
    """The current cards are used up: card the next N1 triage names that have
    no card yet, and re-run the tournament over them plus any unresearched
    cards left. Stage 0/1 are reused for the day."""
    rows = stage0()
    tri = stage1(rows, llm)
    fresh = [x for x in tri if not (CARDS_DIR / f"{x['ticker']}.json").exists() and x["ticker"] not in exclude][:N1]
    if not fresh:
        log("[funnel] triage list exhausted; nothing new to card")
        return []
    new_cards = stage2(fresh, rows, llm)
    left = []
    for p in CARDS_DIR.glob("*.json"):
        if p.stem not in exclude and p.stem not in {c["ticker"] for c in new_cards}:
            left.append(json.loads(p.read_text(encoding="utf-8")))
    q = stage3(new_cards + left, llm)
    write_report(rows)
    return q


def run_all(force0: bool = False, llm=None) -> list[dict]:
    FUNNEL_DIR.mkdir(parents=True, exist_ok=True)
    if llm is None:
        meter = CostMeter()
        llm = make_llm(meter, log)
    rows = stage0(force0)
    tri = stage1(rows, llm)
    cards = stage2(tri, rows, llm)
    q = stage3(cards, llm) if cards else []
    write_report(rows)
    return q


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stage", type=int, default=None, help="run only this stage (0 = free quant screen)")
    ap.add_argument("--force", action="store_true", help="recompute stage 0 even if today's exists")
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    if a.report:
        write_report()
        print(REPORT.read_text(encoding="utf-8"))
        return
    if a.stage == 0:
        stage0(a.force)
        write_report()
        return
    q = run_all(a.force)
    print(json.dumps(q, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
