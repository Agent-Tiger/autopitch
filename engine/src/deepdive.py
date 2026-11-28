"""Deep-dive phase for one company (the `deep` profile).

Runs after the base load and before divergence. Staged and resumable: a
finished task leaves notes/.done_deep_<name>; every task is one fresh-context
agent that writes notes and ends with finish_task. Nothing here is specific to
one ticker: the planner and the fronts decide what to investigate from the
base notes.

  S0  document digests     user-supplied documents for the ticker (if any)
  S1  creative strategist  invent ways to get proprietary evidence from public sources -> `creative_plan`
  S1.5 front planner       turns the plan into N distinct investigation fronts
  S2  investigation fronts one agent per front; each builds a dataset or reconciliation
  S3  street model map + creative follow-ups
  S4  follow-up executors
  S5  synthesis            evidence ledger, thesis stacks (long AND short), diligence kit
"""
from __future__ import annotations

import json
from datetime import date

import config
from harness.tools import build_tools

N_FRONTS = 4
N_FOLLOWUP = 2

CONTEXT = """
CONTEXT RULES: any notes already in this workspace from earlier AI runs (and any earlier AI pitch) are UNVERIFIED leads,
never facts. Do not anchor on their conclusions: form your own view from primary evidence, and say when your finding
disagrees with an earlier note.
"""

FOOTER = """
RULES FOR THIS TASK: public information only; every number you write carries a source_id from a tool result (or is labelled as your own
estimate or judgment). Do not invent sources. If a site is blocked, behind a login, or returns nothing, say so in the note and move on to a
public alternative: never try to get around a login wall or anti-bot challenge. Report NEGATIVE results too (what you looked for and did not
find): they save the next agent time. When you compare across a set of peers or series, list EVERY member you tried and the reason any
was dropped (a fetch that returned nothing is a reason; a value you did not like is not). Where a finding would be strengthened by a human
call, write the exact question and who to ask. Page long documents with search_source then read_source. Write the named notes with
write_note (dense: numbers, dates, source_ids, method, gaps), then call finish_task with a 2-3 sentence summary of your best findings.
"""

# (name, stage, model, effort, web_uses, prompt)
TASKS: list[tuple] = []


def T(name, stage, model, effort, web, prompt):
    TASKS.append((name, stage, model, effort, web, prompt))


T("creative_strategist", 1, "opus", "high", 8, """TASK: You are the creative research strategist. Your only job is to invent the most original, high-yield ways to
obtain PROPRIETARY information about this company from public sources: evidence a portfolio manager would not find in a broker note. Read the
notes first (list_notes, then business, kpi_tree, priced_in, debate_map, datasets, events, competitors, risk_factor_diff, language_diff,
incentives_and_insiders, and any digest_* notes). Then think laterally across these families and go beyond them:
- registries and regulators relevant to THIS business (product approvals, permits, licences, recalls, dockets, patents and trademarks, UCC
  filings, SEC comment letters, Form D / ABS filings, procurement and award databases);
- supply chain and prices (public marketplaces, price lists over time via Wayback, distributor and customer disclosures, trade data, input costs);
- demand (customer filings, industry series from government data, prediction markets, app or product adoption, web traffic proxies that are public);
- company digital exhaust (Wayback diffs of product/pricing/investor pages, hiring by function and location, definition changes in non-GAAP
  metrics across years, disclosure that was added or dropped);
- reference classes and analogies (how comparable companies' similar situations played out, with numbers);
- structural or forced flows (index changes, buybacks, converts and maturity walls, covenants, insider 10b5-1 patterns, holder concentration).
For each idea give: exact public source or URL pattern, exact method (what to count, query, reconcile), what result supports a LONG and what
supports a SHORT, novelty (is it in the broker narrative?), feasibility with THIS toolset (fetch_url, wayback, edgar tools, public_datasets,
web_search, run_python on cached text; no logins, no paywalls), and a 1-5 impact score on earnings or cash flow. Also propose five contrarian
reframings ("what if this is really a ... business?") each testable with the data above. Use web_search and fetch_url to PROVE FEASIBILITY for
the ten most promising ideas: confirm the page loads and has the data, and note the exact URL and fields. An item you have not touched is UNTESTED.
Write note `creative_plan` (at least 25 numbered items ordered by impact x novelty x feasibility; fields: id, idea, source/URL, method,
long-signal, short-signal, novelty, feasibility, impact) and `creative_reframings`. Then finish_task.""" + CONTEXT + FOOTER)

T("front_planner", 1.5, "opus", "medium", 2,
  f"TASK: Front planner. Read `creative_plan`, `creative_reframings`, any digest_* notes, the base notes (business, kpi_tree, priced_in, debate_map, "
  f"events, competitors) and every deep_* note that already exists.\nDesign exactly {N_FRONTS} investigation FRONTS, each a distinct body of work one "
  f"agent can finish in about 50 tool calls, chosen to maximize (impact on earnings or cash flow) x (novelty versus consensus) x (feasibility). "
  f"Prefer fronts that produce an ORIGINAL dataset or reconciliation and rest on DIFFERENT evidence types. For each front write: id (front_1..front_{N_FRONTS}), "
  f"a short tag, the central question, which creative_plan items to execute (by id) plus any new methods, exact sources/URLs proven reachable, "
  f"the deliverable (table, series, regression), and the decision rule (what result supports a long, what a short). At least one front must be "
  f"able to produce evidence for the side opposite to the debate_map's majority view. Write note `front_assignments`. Then finish_task."
  + CONTEXT + FOOTER)

for _k in range(1, N_FRONTS + 1):
    T(f"front_{_k}", 2, "sonnet", "medium", 8,
      f"TASK: Investigation front {_k}. Read `front_assignments` and execute YOUR assignment, front_{_k}, exactly: run the listed methods, build the "
      f"dataset/series/regression with run_python from cached sources, apply the decision rule, and report numeric findings with source_ids, method, "
      f"window and gaps (including negative results). If the assignment's source is blocked or empty, use the closest public alternative and say so.\n"
      f"Write notes `deep_front_{_k}` (findings with numbers and source_ids, datasets built, what each implies for a LONG and for a SHORT, how it "
      f"could be wrong) and `deep_front_{_k}_questions` (open questions and the exact human calls that remain). Then finish_task." + CONTEXT + FOOTER)

T("street_model_map", 3, "sonnet", "high", 3, """TASK: Rebuild what the Street actually models. Read any digest_* notes, priced_in (consensus table with
analyst counts), and every deep_* note. Produce a table: the consensus estimates by year for revenue, segment profit, EPS, with the NUMBER OF
ANALYSTS and the date behind each figure; where estimates disperse; which assumptions nobody states; which of our deep_* findings directly
contradict a specific consensus number (name it); the bridge from segment profit to EPS (D&A, interest, corporate, tax, share count); and a
reverse-DCF of what the price requires. Mark any consensus figure built on fewer than 5 analysts as THIN. Use run_python for arithmetic.
Write notes `street_model_map` and `street_vs_findings` (consensus assumption | our evidence | direction | strength). Then finish_task.""" + CONTEXT + FOOTER)

T("creative_followups", 3, "opus", "high", 6, """TASK: Second creative pass. Read `creative_plan`, `creative_reframings` and EVERY deep_* note, including
negative results. Find: (a) the three to five findings that most change the earnings or cash-flow picture and are not yet nailed down, with the
follow-up that would nail each; (b) plan items that were UNTESTED but now look high-value; (c) NEW ideas the fronts make possible (a second source
that would triangulate a first, a counterparty whose filing would test a claim, a reference class); (d) contradictions between fronts that need a
tie-breaker; (e) the best human-legwork targets. Prove feasibility for the top items with real fetches.
Write note `creative_followups`: a numbered list of 8-12 executable investigations, best first, each with goal, exact sources, method, decision
rule, feasibility. Then finish_task.""" + CONTEXT + FOOTER)

for _k in range(1, N_FOLLOWUP + 1):
    T(f"followup_{_k}", 4, "sonnet", "medium", 8,
      f"TASK: Follow-up executor {_k} of {N_FOLLOWUP}. Read `creative_followups` and the deep_* notes that relate to your items. Execute the numbered "
      f"items whose number n satisfies (n - 1) % {N_FOLLOWUP} == {_k - 1} (if you finish early, take any item still unstarted). For each item run the "
      f"method, build the dataset or reconciliation with run_python, apply the decision rule, and state the result as a numeric finding with "
      f"source_ids, or a clear negative or inconclusive result. Show the arithmetic and the window.\n"
      f"Write note `followup_{_k}`. Then finish_task." + CONTEXT + FOOTER)

T("evidence_ledger", 5, "opus", "high", 3, """TASK: Synthesis. Read EVERY note. Build the evidence ledger a pitch is made from:
(1) EVIDENCE TABLE: every finding that moves earnings, cash flow or valuation: finding | numbers | source_ids | kind (fact/estimate/judgment) |
proprietary or already in consensus narrative | strength 1-5 | supports LONG / SHORT / neutral | what could undermine it.
(2) THESIS STACKS: the best 2 SHORT stacks and the best 2 LONG stacks. A stack is one headline insight plus 2-3 INDEPENDENT supports on different
evidence, each with a dated catalyst, the specific consensus number it overturns (with analyst count), the model driver, and the bridge from
consensus to our estimate (EPS and price). Say honestly which side the evidence favours and how strong the best evidence for the other side is.
(3) The three strongest disconfirming facts found anywhere, and how each stack answers them.
(4) A 'what I would bet' paragraph with probabilities that you would defend to a risk manager: no number chosen to clear a return threshold.
Use run_python for all arithmetic. Write notes `evidence_ledger`, `thesis_stacks`, `proprietary_findings`. Then finish_task.""" + CONTEXT + FOOTER)

T("diligence_kit", 5, "sonnet", "medium", 6, """TASK: Primary-research kit. Using `thesis_stacks`, `evidence_ledger` and the *_questions notes, design the
human legwork that would turn the best findings into proprietary evidence an analyst can legitimately collect (public information only, no MNPI):
(a) 10-15 target interviewee TYPES (former employees, customers, distributors, suppliers, industry consultants, regulators' public staff) and how
to find them legally; (b) for each, 5 precise questions that settle an open variable; (c) a plain outreach template that states who is asking and
the no-MNPI ground rules, and what NOT to ask; (d) two or three survey or data-collection designs; (e) a compliance checklist (no MNPI, no
deception, expert-network rules). Write note `diligence_kit`. Then finish_task.""" + CONTEXT + FOOTER)


def digest_tasks(ws) -> list[tuple]:
    """Digest tasks sized to however many user-supplied documents are in the cache."""
    try:
        docs = [m for m in ws.sources.listing()
                if str(m.get("title", "")).startswith("transcript:") and "00_INDEX" not in str(m.get("title", ""))]
    except Exception:  # noqa: BLE001
        docs = []
    if not docs:
        return []
    total = sum(int(m.get("chars") or 0) for m in docs)
    k = max(1, min(3, -(-total // 350_000)))
    out = []
    for j in range(k):
        out.append((f"digest_{j + 1}", 0, "sonnet", "low", 2,
                    f"TASK: Digest the user-supplied documents in the cache (sources whose title starts 'transcript:'; list_sources, sort by "
                    f"title; there are {len(docs)}). You are digester {j + 1} of {k}: take the files whose position i in that sorted list "
                    f"satisfies i % {k} == {j}. For each document: date, author/type, every estimate with period, explicit assumptions, "
                    f"scenarios, risks, data tables, and what changed vs the previous document of the same kind. Write note `digest_{j + 1}` "
                    f"(dated, numbers, source_ids) and `digest_{j + 1}_quotes` (15-25 verbatim passages with source_id and offset). "
                    f"Then finish_task." + CONTEXT + FOOTER))
    return out


def phase_deepdive(ws, llm, cik, program, run_wave, budget=None, only_stage=None):
    """Run every deep-dive task, stage by stage. Resumable."""
    all_tasks = digest_tasks(ws) + list(TASKS)
    for st in sorted({t[1] for t in all_tasks}):
        if only_stage is not None and st != only_stage:
            continue
        todo = []
        for name, stage, model, effort, web, prompt in all_tasks:
            if stage != st:
                continue
            if (ws.root / "notes" / f".done_deep_{name}").exists():
                ws.log(f"[deep] {name}: done earlier, skipping")
                continue
            todo.append((name, model, effort, web, prompt))
        if not todo:
            continue
        ws.log(f"[deep] stage S{st}: {len(todo)} tasks: {[t[0] for t in todo]}")

        def _task(item):
            name, model, effort, web, prompt = item
            if budget is not None and llm.meter.usd >= budget:
                ws.log(f"[deep] budget ${budget:.0f} reached; not starting {name}")
                return None
            ws.log(f"[deep] {name}: starting (cost so far ${llm.meter.usd:.2f})")
            tools = build_tools(ws, None, cik, mode="deep")
            user = (f"TICKER: {ws.ticker}   TODAY: {date.today().isoformat()}\n"
                    f"EXISTING NOTES: {[n['name'] for n in ws.list_notes()]}\n\n{prompt}")
            m = config.OPUS if model == "opus" else config.SONNET
            try:
                run = llm.run_agent(model=m, system=program, user=user, tools=tools, effort=effort,
                                    max_turns=config.DEEP_MAX_TURNS, max_input_tokens=config.ITER_MAX_INPUT_TOKENS,
                                    web_search_uses=web, mcp={"ticker": ws.ticker, "mode": "deep", "tag": name},
                                    label=f"deep:{name}")
            except Exception as e:  # noqa: BLE001
                ws.log(f"[deep] {name}: FAILED {type(e).__name__}: {str(e)[:220]}")
                return False
            summ = next((p.get("summary") for p in run.payloads if isinstance(p, dict) and "summary" in p), "")
            ws.log(f"[deep] {name}: {run.stop_reason} after {run.turns} turns, ${run.cost_usd:.2f}. {summ[:300]}")
            if run.payloads:      # a run with no finish_task payload is retried on the next resume
                (ws.root / "notes" / f".done_deep_{name}").write_text(
                    json.dumps({"stop": run.stop_reason, "turns": run.turns, "cost": run.cost_usd, "summary": summ}),
                    encoding="utf-8")
                return True
            ws.log(f"[deep] {name}: no finish_task payload; will retry on resume")
            return False

        res = run_wave(_task, todo)
        if len(todo) >= 2 and res.count(False) == len(todo):
            raise RuntimeError(f"deep dive stage S{st} aborted: all {len(todo)} tasks failed")
