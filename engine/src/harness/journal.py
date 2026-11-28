"""The research journal: one human-readable record per ticker of everything a
run did, so the process can be reviewed (and retraced by hand) later.

    python -m harness.journal GTLB        # (re)write pitches/GTLB/research_log/JOURNAL.md

Written automatically by autopitch.py after every experiment. Everything in it
is assembled from files the run already writes: nothing here calls a model.

Sections: how the name was found (funnel card, triage, quant flags), each base
task's summary, the candidate theses and how the ranker scored them, every
revision round (move, gates, fact-check, red team, judge), the final pitch's
headline numbers, the legwork list, and pointers to the raw records:
research_log/tool_calls.jsonl (every tool call the agents made and what came
back) and research_log/calls/ (every model call's full prompt and output).
"""
from __future__ import annotations

import csv
import json
import sys
from datetime import datetime
from pathlib import Path

import config


def _j(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _cell(s, n: int = 220) -> str:
    return str(s if s is not None else "").replace("|", "/").replace("\n", " ")[:n]


def write_journal(ticker: str) -> Path:
    t = ticker.upper()
    root = config.PITCHES_DIR / t
    L = [f"# Research journal — {t}", "", f"_Generated {datetime.now():%Y-%m-%d %H:%M} from the run's own records._", ""]

    # --- how it was found --------------------------------------------------
    card = _j(root / "funnel_card.json") or _j(config.DATA_DIR / "funnel" / "cards" / f"{t}.json")
    screen = _j(root / "screen.json") or _j(config.DATA_DIR / "screen" / f"{t}.json")
    L += ["## 1. How this name was found", ""]
    if card:
        q = card.get("quant") or {}
        tri = card.get("triage") or {}
        L += [f"- **Quant screen (stage 0):** composite {q.get('quant_composite')}; flags: "
              f"{'; '.join(q.get('flags') or []) or 'none'}",
              f"- **Triage (stage 1, Sonnet):** score {tri.get('score')}, {tri.get('direction')}: "
              f"{tri.get('hypothesis')} _Why it might not work:_ {tri.get('why_not')}"]
    src = card or screen
    if src:
        L += [f"- **Screen card:** verdict {src.get('verdict')}, composite {src.get('composite')}. "
              f"{src.get('one_line_what_it_does', '')}",
              f"- **Central debate:** {src.get('central_debate', '')}",
              f"- **Why a mispricing could exist:** {src.get('why_mispricing_would_exist', '')}"]
        for u in (src.get("undigested") or [])[:5]:
            L.append(f"  - undigested: {u.get('item')} — {u.get('why_matters') or u.get('why_it_matters')} "
                     f"(seen: {u.get('where_seen')})")
    q = _j(config.DATA_DIR / "funnel" / "queue.json")
    if q and t in (q.get("all_scores") or {}):
        L.append(f"- **Funnel tournament (stage 3):** score {q['all_scores'][t]} "
                 f"(of {len(q['all_scores'])} cards; Opus + Sonnet, Borda over shuffled groups)")
    if not (card or screen):
        L.append("- (no screen or funnel record)")

    # --- base research -----------------------------------------------------
    L += ["", "## 2. Base research", "", "| Task | Stop | Turns | Notional $ | Summary |", "|---|---|---|---|---|"]
    for m in sorted((root / "notes").glob(".done_*")):
        d = _j(m) or {}
        L.append(f"| {m.name[6:]} | {d.get('stop')} | {d.get('turns')} | {d.get('cost') and round(d['cost'], 2)} | "
                 f"{_cell(d.get('summary'), 400)} |")
    notes = sorted(p.name for p in (root / "notes").glob("*.md"))
    L += ["", f"Notes written ({len(notes)}): " + ", ".join(f"`notes/{n}`" for n in notes)]

    # --- theses ------------------------------------------------------------
    th = _j(root / "theses.json") or {}
    pool = th.get("theses") or []
    ranked = {r["index"]: r for r in (th.get("ranking") or {}).get("ranked", [])}
    sel = {s.get("index"): s for s in th.get("selected") or []}
    L += ["", f"## 3. Candidate theses ({len(pool)})", "",
          "| # | Mandate | Dir | Thesis | Ceiling | Non-consensus | Feasible | Built |", "|---|---|---|---|---|---|---|---|"]
    for i, c in enumerate(pool):
        r = ranked.get(i, {})
        L.append(f"| {i} | {c.get('mandate')} | {c.get('direction')} | {_cell(c.get('thesis'), 200)} | "
                 f"{r.get('ceiling', '')} | {r.get('non_consensus', '')} | {r.get('feasibility', '')} | "
                 f"{'branch ' + str(sel[i].get('branch')) if i in sel else ''} |")

    # --- rounds ------------------------------------------------------------
    for bdir in sorted((root / "branches").glob("*")):
        st = _j(bdir / "state.json") or {}
        L += ["", f"## 4. Branch {bdir.name} — revision rounds (accepted version: iteration {st.get('best_it')})", ""]
        res = bdir / "results.tsv"
        if res.exists():
            with res.open(encoding="utf-8") as f:
                rows = list(csv.DictReader(f, delimiter="\t"))
            for r in rows:
                it = int(r.get("iter") or 0)
                L.append(f"### Iteration {it} — {r.get('status')}")
                if r.get("move"):
                    L.append(f"- **Move:** {r['move']}")
                if r.get("gates_failed"):
                    L.append(f"- **Gates failed:** {r['gates_failed']}")
                if r.get("verify"):
                    L.append(f"- **Fact-check:** {r['verify']}")
                atk = _j(bdir / "eval" / f"attack_{it:03d}.json")
                if atk:
                    L.append(f"- **Red team (severity {atk.get('severity')}, {atk.get('attack_mode', 'agentic')}):** "
                             f"{atk.get('one_line', '')}")
                pw = _j(bdir / "eval" / f"pairwise_{it:03d}.json")
                if pw:
                    L.append(f"- **Judge:** keep={pw.get('keep')} ({pw.get('total_new')} vs {pw.get('total_best')}, "
                             f"confidence {pw.get('confidence')}, split={pw.get('split_decision')})")
                    for reason in (pw.get("reasons") or [])[:3]:
                        L.append(f"  - {_cell(reason, 300)}")
                elif r.get("note"):
                    L.append(f"- **Note:** {_cell(r['note'], 300)}")
                L.append("")
        best = bdir / "best"
        p = _j(best / "pitch.json")
        if p:
            sc = p.get("scenarios") or {}
            L += [f"### Final pitch (branch {bdir.name})",
                  f"- **{p.get('direction', '').upper()}** ${p.get('price')} → ${p.get('target_price')} "
                  f"({p.get('horizon_months')} months), as of {p.get('as_of')}",
                  f"- **Thesis:** {p.get('thesis_sentence')}",
                  f"- **Why mispriced:** {p.get('why_mispricing_exists')}",
                  "- **Scenarios:** " + "; ".join(f"{k} ${(sc.get(k) or {}).get('price')} p={(sc.get(k) or {}).get('probability')}"
                                                 for k in ("bear", "base", "bull")),
                  f"- Files: `{(best / 'memo.md').relative_to(config.ROOT).as_posix()}`, "
                  f"`{(best / 'legwork.md').relative_to(config.ROOT).as_posix()}`, "
                  f"`{(best / 'model.csv').relative_to(config.ROOT).as_posix()}`"]
            if (best / "legwork.md").exists():
                L += ["", "#### Legwork (who to call, what to ask)", "",
                      (best / "legwork.md").read_text(encoding="utf-8").split("\n", 2)[-1].strip()[:6000]]

    # --- raw records ---------------------------------------------------------
    tc = root / "research_log" / "tool_calls.jsonl"
    n_tools = sum(1 for _ in tc.open(encoding="utf-8")) if tc.exists() else 0
    calls = sorted((root / "research_log" / "calls").glob("*.json")) if (root / "research_log" / "calls").exists() else []
    cost = _j(root / "cost.json") or {}
    L += ["", "## 5. Raw records", "",
          f"- `research_log/tool_calls.jsonl`: {n_tools} tool calls (what every agent looked up, and the head of each result)",
          f"- `research_log/calls/`: {len(calls)} archived model calls (full prompt, system prompt, output)",
          f"- `sources/`: every cited document, by source_id; `run.log`: the run's own log",
          f"- Notional spend on this ticker: ${cost.get('usd', 0):.2f} over {cost.get('calls', 0)} calls "
          "(API-equivalent pacing number, not money)"]
    out = root / "research_log" / "JOURNAL.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    return out


def write_card_md(card: dict) -> Path:
    """data/funnel/cards/<T>.md: a readable version of a screening card, for
    names that were carded but may never get a full research run."""
    t = card.get("ticker", "?")
    q, tri = card.get("quant") or {}, card.get("triage") or {}
    L = [f"# Screening card — {t}", "", f"_{card.get('one_line_what_it_does', '')}_", "",
         f"- **Verdict:** {card.get('verdict')} (composite {card.get('composite')}); made {card.get('made_at', '')}",
         f"- **Triage:** {tri.get('score')} / {tri.get('direction')}: {tri.get('hypothesis')}. Why not: {tri.get('why_not')}",
         f"- **Quant flags:** {'; '.join(q.get('flags') or []) or 'none'}",
         f"- **Central debate:** {card.get('central_debate', '')}",
         f"- **Why a mispricing could exist:** {card.get('why_mispricing_would_exist', '')}", "",
         "## Undigested", ""]
    for u in card.get("undigested") or []:
        L.append(f"- {u.get('item')} — {u.get('why_it_matters')} _(seen: {u.get('where_seen')})_")
    L += ["", "## Candidate angles", ""]
    for a in card.get("candidate_angles") or []:
        L.append(f"- **[{a.get('direction')}]** {a.get('angle')} — variable: {a.get('key_variable')}; evidence: "
                 f"{a.get('public_evidence_available')}; catalyst: {a.get('catalyst')} ({a.get('catalyst_date')}); "
                 f"contrarian {a.get('contrarian_score')}")
    L += ["", f"Scores: {json.dumps(card.get('scores'))}", f"Calendar: {json.dumps(card.get('calendar'))}",
          "", f"Rationale: {card.get('rationale', '')}"]
    out = config.DATA_DIR / "funnel" / "cards" / f"{t}.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    return out


def write_index() -> Path:
    """data/RESEARCH_INDEX.md: every ticker the search has touched, how far it
    got, and where its record lives. Rewritten after every experiment."""
    fdir = config.DATA_DIR / "funnel"
    tri = {x["ticker"]: x for x in (_j(fdir / "stage1.json") or [])}
    q = _j(fdir / "queue.json") or {}
    scores = q.get("all_scores") or {}
    st = _j(config.DATA_DIR / "autopitch" / "state.json") or {}
    ranked = st.get("ranked") or []
    cards = {p.stem: _j(p) for p in (fdir / "cards").glob("*.json")} if (fdir / "cards").exists() else {}
    for c in cards.values():
        if c:
            write_card_md(c)
    researched = sorted(p.parent.name for p in config.PITCHES_DIR.glob("*/theses.json"))
    L = [f"# Research index — {datetime.now():%Y-%m-%d %H:%M}", "",
         "Every ticker the search has touched, the furthest stage it reached, and its record.", "",
         "## Fully researched (deep research run; journal has everything)", "",
         "| Ticker | Ideas (leaderboard rank) | Journal | Memos |", "|---|---|---|---|"]
    for t in researched:
        write_journal(t)
        ideas = [f"{i} (#{ranked.index(i) + 1})" if i in ranked else f"{i} (not ranked)"
                 for i in list(st.get("ideas", {})) + list(st.get("ineligible", {})) if i.startswith(t + "-b")]
        memos = ", ".join(f"[b{b.name}](../pitches/{t}/branches/{b.name}/best/memo.md)"
                          for b in sorted((config.PITCHES_DIR / t / "branches").glob("*")) if (b / "best" / "memo.md").exists())
        L.append(f"| {t} | {', '.join(ideas) or '-'} | [JOURNAL](../pitches/{t}/research_log/JOURNAL.md) | {memos} |")
    L += ["", "## Screening cards (stage 2; tournament score)", "", "| Ticker | Tournament | Triage | Card |", "|---|---|---|---|"]
    for t in sorted(cards, key=lambda k: -scores.get(k, -1)):
        L.append(f"| {t} | {scores.get(t, '')} | {tri.get(t, {}).get('score', '')} | [card](funnel/cards/{t}.md) |")
    L += ["", f"## Triage only (stage 1): {len([t for t in tri if t not in cards])} names", "",
          "| Ticker | Score | Dir | Hypothesis |", "|---|---|---|---|"]
    for t, x in sorted(tri.items(), key=lambda kv: -kv[1].get("score", 0)):
        if t not in cards:
            L.append(f"| {t} | {x.get('score')} | {x.get('direction')} | {_cell(x.get('hypothesis'), 200)} |")
    L += ["", "## Quant screen (stage 0)", "",
          "All eligible names with their features and flags: `data/quant_screen.tsv` (ranked) and "
          "`data/quant_screen/<TICKER>.json` (every feature). Ineligible names and why: "
          "`data/autopitch/eligibility.json`.", "",
          "## Raw records", "",
          "- `data/autopitch/calls.jsonl`: one line per model call (model, minutes, tokens, notional $, plan usage)",
          "- `data/autopitch/calls/` and `pitches/<T>/research_log/calls/`: full prompt + output of every call, and "
          "`*.transcript.jsonl` with every turn (reasoning, tool calls, tool results)",
          "- `pitches/<T>/research_log/tool_calls.jsonl`: every tool call and its full result",
          "- `pitches/<T>/sources/`: every document fetched, by source_id",
          "- `data/funnel/report.md`, `data/funnel/tournament.jsonl`: the funnel's reasoning and every judge call",
          "- `data/leaderboard.md`, `data/autopitch/comparisons.jsonl`: head-to-head results with reasons"]
    out = config.DATA_DIR / "RESEARCH_INDEX.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    return out


if __name__ == "__main__":
    if len(sys.argv) > 1:
        for tk in sys.argv[1:]:
            print(write_journal(tk))
    print(write_index())
