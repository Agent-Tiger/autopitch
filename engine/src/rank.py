"""autopitch — the outer loop. One experiment = one new pitch idea.

    python autopitch.py                       # run until stopped (Ctrl-C is safe)
    python autopitch.py --experiments 6       # stop after six new ideas
    python autopitch.py --status              # print the leaderboard and exit

This is the autoresearch loop the project was meant to be. research.py hill-
climbs ONE idea; this file searches ACROSS ideas, because a wide, high-variance
search with a hard judge is how a truly good pitch gets found. Each experiment:

  1. picks an idea. Usually a new ticker: the best unresearched name on the
     screen shortlist, screening the next random batch of the universe when the
     shortlist runs dry. Every --alt-every experiments it instead develops a
     different side of a ticker already researched: the strongest divergence
     candidate nobody built yet, preferring the opposite direction.
  2. researches it with research.py, run as a subprocess so a crash cannot take
     the loop down and every resume path in research.py still applies.
  3. places it on the leaderboard by binary insertion against the ideas already
     ranked, using the pairwise judge in both orderings, and rewrites
     data/leaderboard.md.

State lives in data/autopitch/. Re-running the same command resumes, including
an experiment that was interrupted halfway.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import random
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

import config
from harness import universe as U
from harness.cli_backend import make_llm
from harness.judge import VerifyReport, pairwise
from harness.llm import CostMeter
from harness.workspace import Workspace, write_atomic

STATE_DIR = config.DATA_DIR / "autopitch"
STATE = STATE_DIR / "state.json"
COMPARISONS = STATE_DIR / "comparisons.jsonl"
LEADERBOARD_MD = config.DATA_DIR / "leaderboard.md"
LOG = STATE_DIR / "autopitch.log"
SCREEN_DIR = config.DATA_DIR / "screen"
INELIGIBLE_SCREEN = STATE_DIR / "ineligible_universe.json"   # ticker -> reason; skipped by the screen
LOCK = STATE_DIR / "autopitch.lock"
EXIT_INFRA = 75                  # research.py: stopped by infrastructure, resumable
EXIT_ALREADY_RUNNING = 3         # launch.cmd must not restart on this
EXIT_RELOAD = 76                 # code changed on disk between experiments: launch.cmd restarts at once, no pause
MAX_UNCOUNTED = 3                # infra-lost experiments per batch that do not use up one of the approved slots
MAX_RETRIES = 6                  # infra retries of one experiment before it counts as a failure
RETRY_WAIT_S = 15 * 60
PY = sys.executable
UNIVERSE_SEED = 20260927        # fixed, so the random screening order survives restarts


def log(msg: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------
def load_state() -> dict:
    st = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    st.setdefault("n", 0)                  # experiments started
    st.setdefault("ideas", {})             # id -> metadata
    st.setdefault("ranked", [])            # idea ids, best first
    st.setdefault("current", None)         # the experiment in flight, for resume
    st.setdefault("ticker_failures", {})   # ticker -> failed attempts
    st.setdefault("history", [])           # one line per finished experiment
    st.setdefault("ineligible", {})        # idea id -> why it can't be entered in config.COMPETITION
    st.setdefault("target_n", None)        # stop once st["n"] reaches this; survives restarts
    st.setdefault("retries", 0)            # infra retries of st["current"]
    return st


def save_state(st: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    write_atomic(STATE, json.dumps(st, indent=1, ensure_ascii=False))


# ---------------------------------------------------------------------------
# Ideas on disk
# ---------------------------------------------------------------------------
def researched_tickers() -> list[str]:
    return sorted(p.parent.name for p in config.PITCHES_DIR.glob("*/theses.json"))


def branch_state(ticker: str, branch: int) -> dict:
    p = config.PITCHES_DIR / ticker / "branches" / str(branch) / "state.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def load_idea(idea_id: str) -> dict | None:
    """Everything the judge needs for one idea: its accepted pitch, the
    verifier report and the red-team attack on that exact version."""
    ticker, b = idea_id.rsplit("-b", 1)
    ws = Workspace(ticker)
    br = ws.branch(int(b))
    best_it = branch_state(ticker, int(b)).get("best_it")
    if best_it is None:
        return None
    hist = br.dir / "history" / f"iter_{best_it:03d}" / "pitch.json"
    if not hist.exists():
        return None
    pitch = json.loads(hist.read_text(encoding="utf-8"))
    v = br.get_eval("verify", best_it)
    vr = VerifyReport(**{k: v[k] for k in ("verdicts", "n_claims", "n_supported", "n_partial", "n_struck")}) if v else None
    return {"id": idea_id, "ticker": ticker, "branch": int(b), "best_it": best_it, "pitch": pitch,
            "verify": vr, "attack": br.get_eval("attack", best_it)}


def ideas_on_disk() -> list[str]:
    """Every branch of every researched ticker that has an accepted pitch."""
    out = []
    for t in researched_tickers():
        sel = (json.loads((config.PITCHES_DIR / t / "theses.json").read_text(encoding="utf-8")).get("selected") or [])
        for s in sel:
            if branch_state(t, s["branch"]).get("best_it") is not None:
                out.append(f"{t}-b{s['branch']}")
    return out


def idea_meta(idea: dict) -> dict:
    p = idea["pitch"]
    sel = json.loads((config.PITCHES_DIR / idea["ticker"] / "theses.json").read_text(encoding="utf-8"))["selected"]
    s = next((x for x in sel if x["branch"] == idea["branch"]), {})
    return {"ticker": idea["ticker"], "branch": idea["branch"], "best_it": idea["best_it"],
            "direction": p.get("direction"), "title": p.get("thesis_title", ""),
            "price": p.get("price"), "target": p.get("target_price"),
            "thesis_index": s.get("index"), "mandate": s.get("mandate"),
            "verify": (f"{idea['verify'].n_supported} supported, {idea['verify'].n_partial} partial, "
                       f"{idea['verify'].n_struck} struck of {idea['verify'].n_claims}") if idea["verify"] else "",
            "severity": (idea["attack"] or {}).get("severity"),
            "memo": config.rel(config.PITCHES_DIR / idea["ticker"] / "branches" / str(idea["branch"]) / "best" / "memo.md")}


# ---------------------------------------------------------------------------
# Choosing the next idea
# ---------------------------------------------------------------------------
def shortlist() -> list[dict]:
    if not config.SHORTLIST_TSV.exists():
        return []
    with config.SHORTLIST_TSV.open(encoding="utf-8") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def eligible_for_new_work(t: str) -> bool:
    """Competition rules (config.COMPETITION) with the selection buffer, so a
    name that sags before the deadline stays above the floor."""
    ok, why, _ = U.eligible(t, buffer=config.MCAP_SELECT_BUFFER)
    if not ok:
        log(f"[eligible] skip {t}: {why}")
    return ok


def idea_ineligible(idea: dict) -> str | None:
    """Why an accepted idea cannot be entered, or None. A lookup outage is not
    a disqualification."""
    p = idea["pitch"]
    if (config.PITCHES_DIR / idea["ticker"] / "branches" / str(idea["branch"]) / "concession.md").exists():
        return "withdrawn: the writer conceded this thesis in a later revision"
    hm = int(p.get("horizon_months") or 0)
    if not (config.MANDATE.horizon_min <= hm <= config.MANDATE.horizon_max):
        return f"horizon {hm} months; mandate {config.MANDATE.name} allows {config.MANDATE.horizon_min}-{config.MANDATE.horizon_max}"
    ok, why, _ = U.eligible(idea["ticker"])
    if not ok and not why.startswith("lookup failed"):
        return why
    return None


def next_new_ticker(st: dict) -> str | None:
    done = set(researched_tickers())
    for r in shortlist():                                   # already sorted: pursue, maybe, skip; then composite
        t = r["ticker"]
        if r.get("verdict") not in ("pursue", "maybe") or t in done:
            continue
        if st["ticker_failures"].get(t, 0) >= 2:
            continue
        if not eligible_for_new_work(t):
            continue
        return t
    return None


def screen_next_batch(n: int) -> int:
    """Screen the next n unscreened universe names, in a fixed random order so
    the search spreads across the whole universe instead of its top rows."""
    rows = U.load()
    random.Random(UNIVERSE_SEED).shuffle(rows)
    seen = {p.stem for p in SCREEN_DIR.glob("*.json")}
    ineligible = json.loads(INELIGIBLE_SCREEN.read_text(encoding="utf-8")) if INELIGIBLE_SCREEN.exists() else {}
    batch = []
    for r in rows:                     # screening costs plan usage; never spend it on a name that can't be entered
        t = r["ticker"]
        if len(batch) >= n:
            break
        if t in seen or t in ineligible:
            continue
        ok, why, _ = U.eligible(t, r.get("cik"), buffer=config.MCAP_SELECT_BUFFER)
        if ok:
            batch.append(t)
        elif not why.startswith("lookup failed"):
            ineligible[t] = why
            write_atomic(INELIGIBLE_SCREEN, json.dumps(ineligible, indent=1))
    if not batch:
        return 0
    log(f"[screen] screening {len(batch)} new names: {','.join(batch)}")
    rc = subprocess.run([PY, "-u", "screen.py", "--tickers", ",".join(batch), "--workers", "3"],
                        cwd=config.ROOT, env=os.environ.copy()).returncode
    if rc != 0:
        log(f"[screen] screen.py exited {rc}; continuing with whatever it saved")
    return len(batch)


def best_alt_idea(st: dict) -> tuple[str, int, str] | None:
    """The strongest undeveloped divergence candidate on a researched ticker.
    Preference: the opposite direction of what that ticker already has (the
    'other side'), then high ceiling and non-consensus over feasibility."""
    best, best_score = None, float("-inf")
    for t in researched_tickers():
        if not eligible_for_new_work(t):
            continue
        d = json.loads((config.PITCHES_DIR / t / "theses.json").read_text(encoding="utf-8"))
        pool, sel = d.get("theses") or [], d.get("selected") or []
        taken = {s.get("index") for s in sel}
        built_dirs = {s.get("direction") for s in sel}
        ranked = {r["index"]: r for r in (d.get("ranking") or {}).get("ranked", [])}
        for i, cand in enumerate(pool):
            if i in taken:
                continue
            r = ranked.get(i)
            if r:
                score = r.get("ceiling", 0) + r.get("non_consensus", 0) + 0.5 * r.get("feasibility", 0)
            else:
                score = 10 * (cand.get("contrarian_score", 0) + cand.get("evidence_gettable_score", 0))
            if cand.get("direction") not in built_dirs:
                score += 25                                   # a genuinely different side of the name
            if score > best_score:
                best, best_score = (t, i, f"[{cand.get('direction')}] {str(cand.get('thesis', ''))[:110]}"), score
    return best


def funnel_next(st: dict, llm) -> str | None:
    """Next ticker from the BAM funnel (funnel.py): its research queue, then
    the rest of its cards by tournament score; runs or extends the funnel when
    it has nothing left."""
    import funnel as F
    done = set(researched_tickers()) | {t for t, k in st["ticker_failures"].items() if k >= 2}
    for attempt in range(3):
        for t in F.next_candidates(done):
            if eligible_for_new_work(t):
                return t
            done.add(t)
        if attempt == 0 and not F.QUEUE.exists():
            log("[funnel] no funnel yet; running it (stage 0 is free, stages 1-3 ~25 Sonnet/Opus calls)")
            F.run_all(llm=llm)
        else:
            log("[funnel] candidates used up; extending the funnel with the next triage names")
            if not F.extend(llm, done):
                return None
    return None


def choose(st: dict, alt_every: int, screen_batch: int, llm=None) -> dict | None:
    n = st["n"] + 1
    if alt_every and n % alt_every == 0:
        alt = best_alt_idea(st)
        if alt:
            return {"kind": "alt", "ticker": alt[0], "thesis": alt[1], "why": alt[2], "n": n}
    if config.USE_FUNNEL and llm is not None:
        t = funnel_next(st, llm)
        if t:
            return {"kind": "new", "ticker": t, "n": n}
    for _ in range(4):                                        # screen up to four batches looking for a live name
        t = next_new_ticker(st)
        if t:
            return {"kind": "new", "ticker": t, "n": n}
        if not screen_next_batch(screen_batch):
            break
    alt = best_alt_idea(st)                                   # universe exhausted: fall back to other sides
    if alt:
        return {"kind": "alt", "ticker": alt[0], "thesis": alt[1], "why": alt[2], "n": n}
    return None


# ---------------------------------------------------------------------------
# Running and ranking
# ---------------------------------------------------------------------------
def run_experiment(exp: dict, iters: int) -> int:
    cmd = [PY, "-u", "research.py", exp["ticker"], "--profile", config.AUTOPITCH_PROFILE]
    if exp["kind"] == "alt":
        cmd += ["--thesis", str(exp["thesis"])]
    logf = config.PITCHES_DIR / f"{exp['ticker']}_autopitch_{exp['n']:03d}.log"
    logf.parent.mkdir(parents=True, exist_ok=True)
    log(f"[exp {exp['n']}] {' '.join(cmd[2:])}  (log: {config.rel(logf)})")
    with logf.open("a", encoding="utf-8") as f:
        return subprocess.run(cmd, cwd=config.ROOT, env=os.environ.copy(), stdout=f, stderr=subprocess.STDOUT).returncode


def new_is_better(new: dict, other: dict, llm) -> tuple[bool, dict]:
    """Symmetric head-to-head for two DIFFERENT ideas. research.py's keep rule
    deliberately favours the incumbent (a revision must clearly win); across
    ideas that would favour whichever was researched first, so here a split
    decision goes to the higher averaged score, with no margin."""
    pw = pairwise(new["pitch"], other["pitch"], new["verify"], other["verify"], new["attack"], other["attack"], llm,
                  cache_new=Workspace(new["ticker"]).sources, cache_best=Workspace(other["ticker"]).sources)
    a, b = pw["pass1_new_wins"], pw["pass2_new_wins"]
    better = (a and b) or (a != b and pw["total_new"] > pw["total_best"])
    return better, pw


def place(idea_id: str, st: dict, llm) -> None:
    """Binary insertion: about log2(n) head-to-heads per new idea instead of a
    full round-robin, so the leaderboard stays cheap as it grows."""
    new = load_idea(idea_id)
    ranked = [r for r in st["ranked"] if r != idea_id]
    lo, hi = 0, len(ranked)
    while lo < hi:
        mid = (lo + hi) // 2
        other = load_idea(ranked[mid])
        if other is None:                      # its files vanished; drop it rather than crash
            ranked.pop(mid); hi -= 1
            continue
        better, pw = new_is_better(new, other, llm)
        _record_cmp(idea_id, ranked[mid], better, pw)
        if better:
            hi = mid
        else:
            lo = mid + 1
    ranked.insert(lo, idea_id)
    st["ranked"] = ranked
    st["ideas"][idea_id] = idea_meta(new)
    log(f"[rank] {idea_id} placed #{lo + 1} of {len(ranked)} by insertion")
    # One noisy comparison per level can misplace an idea for good. Play the
    # new idea against its neighbours it has not met, then order the whole
    # board by a Bradley-Terry fit over EVERY stored comparison (a split
    # verdict counts as a tie).
    pos = st["ranked"].index(idea_id)
    met = _met(idea_id)
    for nb in [st["ranked"][k] for k in (pos - 1, pos + 1) if 0 <= k < len(st["ranked"])]:
        if nb in met:
            continue
        other = load_idea(nb)
        if other is None:
            continue
        better, pw = new_is_better(new, other, llm)
        _record_cmp(idea_id, nb, better, pw)
    st["ranked"] = bt_order(st["ranked"])
    log(f"[rank] after Bradley-Terry refit: {idea_id} is #{st['ranked'].index(idea_id) + 1} of {len(st['ranked'])}")


def _record_cmp(a: str, b: str, better: bool, pw: dict) -> None:
    with COMPARISONS.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "new": a, "vs": b,
                            "new_better": better, "total_new": pw["total_new"], "total_other": pw["total_best"],
                            "split": pw["split_decision"], "confidence": pw["confidence"],
                            "scores_new": pw.get("scores_new"), "scores_other": pw.get("scores_best"),
                            "reasons": pw["reasons"]}, ensure_ascii=False) + "\n")
    log(f"[rank] {a} vs {b}: {'WIN' if better else 'loss'} ({pw['total_new']} vs {pw['total_best']}"
        f"{', split' if pw['split_decision'] else ''})")


def _comparisons() -> list[dict]:
    if not COMPARISONS.exists():
        return []
    out = []
    for line in COMPARISONS.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _met(idea_id: str) -> set[str]:
    return {c["vs"] for c in _comparisons() if c["new"] == idea_id} | \
           {c["new"] for c in _comparisons() if c["vs"] == idea_id}


def bt_order(ids: list[str]) -> list[str]:
    """Bradley-Terry strengths by minorization-maximization over all stored
    head-to-heads among `ids`; a split decision is half a win each. Ideas with
    no comparisons keep their insertion position relative to each other."""
    ids = list(ids)
    if len(ids) < 2:
        return ids
    wins = {i: 0.0 for i in ids}
    games: dict[tuple[str, str], float] = {}
    for c in _comparisons():
        a, b = c["new"], c["vs"]
        if a not in wins or b not in wins or a == b:
            continue
        if c.get("split"):
            wa = 0.5
        else:
            wa = 1.0 if c.get("new_better") else 0.0
        wins[a] += wa
        wins[b] += 1 - wa
        key = tuple(sorted((a, b)))
        games[key] = games.get(key, 0) + 1
    if not games:
        return ids
    prior = 0.5                                  # one virtual tie vs an average opponent keeps strengths finite
    p = {i: 1.0 for i in ids}
    for _ in range(200):
        newp = {}
        for i in ids:
            denom = prior * 2 / (p[i] + 1.0)
            for (a, b), n in games.items():
                if i == a:
                    denom += n / (p[i] + p[b])
                elif i == b:
                    denom += n / (p[i] + p[a])
            newp[i] = (wins[i] + prior) / denom if denom else p[i]
        g = sum(newp.values()) / len(newp)
        p = {i: v / g for i, v in newp.items()}
    pos = {i: k for k, i in enumerate(ids)}
    return sorted(ids, key=lambda i: (-round(p[i], 6), pos[i]))


def write_leaderboard(st: dict) -> None:
    lines = [f"# autopitch leaderboard — {datetime.now():%Y-%m-%d %H:%M}", "",
             f"{len(st['ranked'])} ideas ranked by head-to-head judging (both orderings). "
             f"{st['n']} experiments run. Each memo is a full pitch; `legwork.md` beside it lists who to call.", "",
             "| # | Idea | Side | Price → target | Thesis | Fact-check | Red team | Memo |",
             "|---|---|---|---|---|---|---|---|"]
    for i, iid in enumerate(st["ranked"], 1):
        m = st["ideas"].get(iid, {})
        title = str(m.get("title", "")).replace("|", "/")
        if len(title) > 150:
            title = title[:147] + "..."
        pt = f"${m.get('price')} → ${m.get('target')}" if m.get("price") else ""
        lines.append(f"| {i} | {iid} | {m.get('direction', '')} | {pt} | {title} | {m.get('verify', '')} | "
                     f"{m.get('severity', '')} | [{Path(m.get('memo', '')).name}]({m.get('memo', '')}) |")
    if st["ineligible"]:
        lines += ["", f"## Not eligible for {config.COMPETITION} (validated, but not ranked)", ""]
        for iid, m in st["ineligible"].items():
            pt = f"${m.get('price')} → ${m.get('target')}" if m.get("price") else ""
            lines.append(f"- **{iid}** ({m.get('direction', '')}, {pt}): {m.get('why')}. "
                         f"[{Path(m.get('memo', '')).name}]({m.get('memo', '')})")
    if st["history"]:
        lines += ["", "## Experiments", ""] + [f"- {h}" for h in st["history"]]
    write_atomic(LEADERBOARD_MD, "\n".join(lines) + "\n")


def register_new_ideas(st: dict, llm) -> list[str]:
    """Place every accepted idea on disk that the leaderboard has not seen,
    writing its per-idea outputs first if research.py predates them."""
    from research import write_outputs
    added = []
    for iid in ideas_on_disk():
        if iid in st["ideas"] or iid in st["ineligible"] or iid in st.get("excluded", {}):
            continue                   # excluded: v1 ideas judged under the old rubric (v2 started empty)
        t, b = iid.rsplit("-b", 1)
        ws = Workspace(t)
        br = ws.branch(int(b))
        if not (br.dir / "best" / "memo.md").exists():
            write_outputs(ws, br, branch_state(t, int(b))["best_it"], br.dir / "best")
        idea = load_idea(iid)
        why = idea_ineligible(idea) if idea else None
        if why:
            st["ineligible"][iid] = {**idea_meta(idea), "why": why}
            log(f"[eligible] {iid} not ranked: {why}")
            save_state(st)
            write_leaderboard(st)
            continue
        place(iid, st, llm)
        save_state(st)
        write_leaderboard(st)
        added.append(iid)
    return added


# ---------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--experiments", type=int, default=0, help="stop after this many new ideas (0 = until stopped)")
    # Default 0: breadth
    # across new funnel names beats building the other side of old tickers.
    ap.add_argument("--alt-every", type=int, default=0,
                    help="every Nth experiment develops another side of an already-researched ticker (0 = never)")
    ap.add_argument("--screen-batch", type=int, default=10, help="names to screen when the shortlist runs dry")
    ap.add_argument("--iters", type=int, default=None, help="judged rounds per idea (default: the profile's)")
    ap.add_argument("--status", action="store_true", help="print the leaderboard and exit")
    a = ap.parse_args()

    st = load_state()
    if a.status:
        print(LEADERBOARD_MD.read_text(encoding="utf-8") if LEADERBOARD_MD.exists() else "(no leaderboard yet)")
        return
    if not os.environ.get("AUTOPITCH_CONTACT"):
        raise SystemExit("set AUTOPITCH_CONTACT (SEC requires a contact in the User-Agent), e.g.\n"
                         "  export AUTOPITCH_CONTACT=you@school.edu")

    if not acquire_lock():
        log("[autopitch] another autopitch.py already holds the lock; exiting so two runs never share a workspace")
        sys.exit(EXIT_ALREADY_RUNNING)

    from research import _keep_awake
    _keep_awake(True)
    meter = CostMeter()
    prior = json.loads((STATE_DIR / "judge_cost.json").read_text(encoding="utf-8")) if (STATE_DIR / "judge_cost.json").exists() else {}
    meter.usd, meter.calls = float(prior.get("usd", 0.0)), int(prior.get("calls", 0))
    meter.on_change = lambda: write_atomic(STATE_DIR / "judge_cost.json", json.dumps(meter.snapshot()))
    llm = make_llm(meter, log)

    # The experiment target persists in state.json, so a crash-restart by
    # launch.cmd (or a relaunch after a reboot) finishes the SAME run instead
    # of starting a fresh count of --experiments.
    if st["target_n"] is not None and st["current"] is None and st["n"] >= st["target_n"]:
        st["target_n"] = None
    if st["target_n"] is None:
        # An experiment already in flight counts as one of the N (the 09-29
        # launch resumed AMKR and then ran 6 more, 7 in all).
        st["target_n"] = (st["n"] + a.experiments - (1 if st["current"] else 0)) if a.experiments else None
    else:
        log(f"[autopitch] resuming an unfinished run: target is experiment {st['target_n']} "
            f"(--experiments {a.experiments} ignored until it completes)")
    save_state(st)

    log(f"=== autopitch: target experiment {st['target_n'] or 'until stopped'} (now at {st['n']}) "
        f"alt_every={a.alt_every} iters={a.iters}; {len(st['ranked'])} ideas already ranked ===")
    sweep_eligibility(st)
    register_new_ideas(st, llm)          # e.g. GTLB from before this loop existed
    write_leaderboard(st)

    errors = 0
    try:
        while st["target_n"] is None or st["current"] is not None or st["n"] < st["target_n"]:
            try:
                if not step(st, a, llm):
                    break
                errors = 0
                # v2 (10-01): this process keeps the code it imported at start, so a fix made
                # during a batch only applied to research.py (a fresh process per idea). Between
                # experiments, restart to pick up edited code; launch.cmd relaunches at once.
                if False:  # code-reload restarts were for the old Windows supervisor
                    log("[autopitch] code changed on disk; exiting 76 so the supervisor restarts with the new code")
                    sys.exit(EXIT_RELOAD)
            except Exception as e:  # noqa: BLE001
                # A bug or outage in the outer loop (judge call, a bad file) must
                # not end the night. State is saved; wait and try again.
                errors += 1
                log(f"[autopitch] outer-loop error {errors}/5: {type(e).__name__}: {e} | "
                    + traceback.format_exc()[-1500:].replace(chr(10), " | "))
                if errors >= 5:
                    log("[autopitch] 5 consecutive outer-loop errors; exiting non-zero so launch.cmd restarts the process")
                    sys.exit(1)
                nap(300)
        if st["current"] is None:
            st["target_n"] = None
            save_state(st)
    finally:
        _keep_awake(False)
        log(f"=== autopitch stopped; {len(st['ranked'])} ideas ranked; leaderboard: {LEADERBOARD_MD} ===")


def _me() -> str:
    from harness.cli_backend import current_account
    return current_account()[1]


def plan_usage() -> dict | None:
    """The newest rate-limit snapshot the CLI reported (stream-json
    rate_limit_event, saved per call in data/autopitch/calls.jsonl):
    five_hour / seven_day utilization 0-1 and overage status."""
    ledger = config.DATA_DIR / "autopitch" / "calls.jsonl"
    if not ledger.exists():
        return None
    for line in reversed(ledger.read_text(encoding="utf-8").splitlines()[-200:]):
        try:
            c = json.loads(line)
        except json.JSONDecodeError:
            continue
        rl = c.get("rate_limit")
        if isinstance(rl, dict) and c.get("account") and c["account"] != _me():
            return None                     # newest report is another account's; wait for this one's
        # The newest report only: an older one may be another account's
        # (logins can change mid-run). None when it carries no 5h/7d windows.
        if isinstance(rl, dict):
            return rl if rl.get("unifiedWindows") else None
    return None


STOP_FILE = STATE_DIR / "STOP"      # written by watchdog.py (dashboard "stop after this idea")


def step(st: dict, a, llm) -> bool:
    """One experiment, or one retry of it. False when there is nothing left."""
    if STOP_FILE.exists() and st["current"] is None:
        log("[autopitch] stop requested from the dashboard; not starting another experiment")
        STOP_FILE.unlink(missing_ok=True)
        st["target_n"] = None
        save_state(st)
        return False
    rl = plan_usage()
    if rl:
        w = rl["unifiedWindows"]
        log(f"[usage] 5h {((w.get('five_hour') or {}).get('utilization') or 0):.0%}, "
            f"7d {((w.get('seven_day') or {}).get('utilization') or 0):.0%}, overage {rl.get('overageStatus')}")
    # v2 (09-30): never END the run on usage. Paid extra usage and the weekly
    # threshold (the user's own chats share the allowance) now PAUSE until the
    # window resets or he switches login, then continue. The same gate runs
    # before every claude -p call, so an experiment in flight pauses too.
    # Stale reports (reset time already passed) are ignored: waiting on one
    # cost 2 hours on 09-30. See harness/usage.py.
    from harness import usage as _usage
    _usage.gate(log, "before next experiment")
    exp = st["current"] or choose(st, a.alt_every, a.screen_batch, llm)
    if exp is None:
        log("[autopitch] nothing left to research: universe screened and no undeveloped candidates")
        return False
    if st["current"] is None:
        st["n"] = exp["n"]
        st["retries"] = 0
    st["current"] = exp
    save_state(st)
    what = (f"new ticker {exp['ticker']}" if exp["kind"] == "new"
            else f"other side of {exp['ticker']}: candidate {exp['thesis']} {exp.get('why', '')}")
    log(f"[exp {exp['n']}] {what}" + (f" (retry {st['retries']})" if st["retries"] else ""))
    t0 = time.time()
    inel_before = set(st["ineligible"])
    rc = run_experiment(exp, a.iters)
    added = register_new_ideas(st, llm)
    mins = (time.time() - t0) / 60
    inel_new = [i for i in st["ineligible"] if i not in inel_before]
    if not added and not inel_new and rc != 0:
        # EXIT_INFRA: research.py stopped on plan limits / timeouts / dead MCP and
        # can resume. Any other non-zero exit is a crash, which gets 2 tries.
        cap = MAX_RETRIES if rc == EXIT_INFRA else 2
        if st["retries"] < cap:
            st["retries"] += 1
            save_state(st)
            log(f"[exp {exp['n']}] research.py exit {rc} after {mins:.0f} min; "
                f"{'infrastructure stop' if rc == EXIT_INFRA else 'crash'}, retry {st['retries']}/{cap} "
                f"in {RETRY_WAIT_S // 60} min (resumes where it stopped)")
            nap(RETRY_WAIT_S)
            return True
    if added:
        places = ", ".join(f"{i} -> #{st['ranked'].index(i) + 1}" for i in added)
        st["history"].append(f"exp {exp['n']}: {what} — {places} ({mins:.0f} min)")
    elif inel_new:
        st["history"].append(f"exp {exp['n']}: {what} — accepted but not eligible: "
                             + "; ".join(f"{i}: {st['ineligible'][i]['why']}" for i in inel_new) + f" ({mins:.0f} min)")
    else:
        st["ticker_failures"][exp["ticker"]] = st["ticker_failures"].get(exp["ticker"], 0) + 1
        st["history"].append(f"exp {exp['n']}: {what} — no accepted pitch (exit {rc}, {mins:.0f} min, "
                             f"{st['retries']} retries)")
        log(f"[exp {exp['n']}] produced no accepted pitch (exit {rc}); see its log")
        # v2 (10-01): an experiment lost to infrastructure (usage, network, power) is not a
        # research result and must not use up one of the experiments the user approved. Capped
        # so a persistent outage cannot loop forever.
        if rc == EXIT_INFRA and st.get("uncounted", 0) < MAX_UNCOUNTED:
            st["uncounted"] = st.get("uncounted", 0) + 1
            st["n"] = exp["n"] - 1
            st["history"][-1] += f" - infrastructure loss, slot not used ({st['uncounted']}/{MAX_UNCOUNTED})"
    st["current"] = None
    st["retries"] = 0
    save_state(st)
    write_leaderboard(st)
    try:
        from harness.journal import write_index, write_journal
        path = write_journal(exp["ticker"])
        log(f"[exp {exp['n']}] research journal: {path}; index: {write_index()}")
    except Exception as e:  # noqa: BLE001
        log(f"[exp {exp['n']}] journal failed: {type(e).__name__}: {e}")
    write_leaderboard_json(st)
    return True


def write_leaderboard_json(st: dict) -> None:
    """Machine-readable leaderboard (the web app and worker read this)."""
    rows = []
    for i, iid in enumerate(st["ranked"], 1):
        m = st["ideas"].get(iid, {})
        rows.append({"rank": i, "id": iid, **{k: m.get(k) for k in ("ticker", "branch", "direction", "title", "price",
                                                                    "target", "verify", "severity", "memo")}})
    write_atomic(config.DATA_DIR / "leaderboard.json",
                 json.dumps({"generated_at": datetime.now().isoformat(timespec="seconds"), "provisional": True,
                             "note": "Rankings come from an LLM pairwise judge whose accuracy against human "
                                     "placings is unproven (39% on 18 pairs in 2026). Treat as an ordering of "
                                     "what to read first, not a forecast.",
                             "ranked": rows,
                             "ineligible": [{"id": k, "why": v.get("why")} for k, v in st["ineligible"].items()]},
                            indent=1))


def sweep_eligibility(st: dict) -> None:
    """Move ranked ideas that break the competition rules off the leaderboard
    (e.g. GTLB-b0's 9-month horizon, from before the BAM rules). Nothing is
    deleted; they are listed separately."""
    for iid in list(st["ranked"]):
        idea = load_idea(iid)
        why = idea_ineligible(idea) if idea else None
        if why:
            st["ranked"].remove(iid)
            st["ineligible"][iid] = {**st["ideas"].pop(iid, idea_meta(idea)), "why": why}
            log(f"[eligible] {iid} moved off the leaderboard: {why}")
    save_state(st)


def _code_stamp() -> float:
    """Newest modification time among the files that define behaviour."""
    files = [config.ROOT / n for n in ("autopitch.py", "research.py", "funnel.py", "screen.py", "config.py",
                                       "program.md", "rubric.md")]
    files += list((config.ROOT / "harness").glob("*.py"))
    return max((f.stat().st_mtime for f in files if f.exists()), default=0.0)


_CODE_STAMP_AT_START = _code_stamp()


def _code_changed() -> bool:
    return _code_stamp() > _CODE_STAMP_AT_START + 1.0


def nap(seconds: float) -> None:
    """Sleep in slices against a deadline, so a machine suspend can't turn one
    long sleep into a hang (same rule as cli_backend._sleep_until)."""
    end = time.time() + seconds
    while time.time() < end:
        time.sleep(min(30, max(0.0, end - time.time())))


_LOCK_FH = None


def acquire_lock() -> bool:
    """Exclusive, OS-held lock: released automatically when the process dies,
    so a crash never leaves a stale lock, and a second launch (double-click,
    Startup-folder relaunch) exits instead of corrupting the workspace."""
    global _LOCK_FH
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    fh = open(LOCK, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return False
    fh.seek(0); fh.truncate(); fh.write(f"{os.getpid()} {datetime.now().isoformat(timespec='seconds')}" + chr(10)); fh.flush()
    _LOCK_FH = fh
    return True


if __name__ == "__main__":
    main()
