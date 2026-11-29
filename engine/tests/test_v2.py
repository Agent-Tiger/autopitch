"""Offline tests for the v2 changes. No network, no Claude calls.

  python -m tests.test_v2          (no pytest needed)
  python -m pytest tests           (if pytest is installed)
"""
from __future__ import annotations

import json
import re
import sys
import traceback
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import config  # noqa: E402


# --------------------------------------------------------------------------- fakes
class FakeCache:
    def __init__(self, docs: dict[str, str]):
        self.docs = docs

    def has(self, sid):
        return sid in self.docs

    def text(self, sid):
        return self.docs[sid]


class FakeRun:
    def __init__(self, payloads):
        self.payloads = payloads


class FakeLLM:
    """Records calls; answers json/text/run_agent from canned responses."""
    def __init__(self, json_fn=None, text="", agent_payloads=None):
        self.calls = []
        self.json_fn = json_fn
        self._text = text
        self.agent_payloads = agent_payloads or []

    def json(self, **kw):
        self.calls.append(("json", kw.get("model"), kw.get("label")))
        return self.json_fn(**kw)

    def text(self, **kw):
        self.calls.append(("text", kw.get("model"), kw.get("label")))
        return self._text

    def run_agent(self, **kw):
        self.calls.append(("agent", kw.get("model"), kw.get("label")))
        return FakeRun(self.agent_payloads)


# --------------------------------------------------------------------------- config / CLI isolation
def test_cli_isolation_flags():
    from harness.cli_backend import ClaudeCLI
    from harness.llm import CostMeter
    cli = ClaudeCLI(CostMeter(), lambda *_: None)
    args = cli._base_args(config.JUDGE_MODEL, "high", None)
    assert "--setting-sources" in args and args[args.index("--setting-sources") + 1] == ""
    assert "--disable-slash-commands" in args
    assert "bypassPermissions" not in " ".join(args)
    assert config.AGENT_CWD.name == "agent_home"


def test_cache_ttl_setting():
    assert config.CACHE_TTL in ("5m", "1h", "")
    assert config.CACHE_WRITE_MULT in (1.25, 2.0)


# --------------------------------------------------------------------------- EDGAR full text
def test_fulltext_url_and_exclude(monkeypatch=None):
    from harness import sources as S
    seen = {}
    fixture = {"hits": {"hits": [
        {"_id": "0001069202-26-000028:lii-20251231.htm",
         "_source": {"ciks": ["0001069202"], "display_names": ["LENNOX INTERNATIONAL INC"], "form": "10-K",
                     "file_date": "2026-02-17", "period_ending": "2025-12-31"}},
        {"_id": "0000824142-26-000010:aaon-20251231.htm",
         "_source": {"ciks": ["0000824142"], "display_names": ["AAON, INC."], "form": "10-K",
                     "file_date": "2026-02-26", "period_ending": "2025-12-31"}}]}}

    def fake_get_json(url, **kw):
        seen["url"] = url
        return fixture
    orig = S.HTTP.get_json
    S.HTTP.get_json = fake_get_json
    try:
        hits = S.EDGAR.fulltext('"AAON"', ["10-K"], "2025-01-01", None, exclude_cik=824142)
    finally:
        S.HTTP.get_json = orig
    assert seen["url"].startswith("https://efts.sec.gov/LATEST/search-index?q=")
    assert "forms=10-K" in seen["url"] and "startdt=2025-01-01" in seen["url"]
    assert len(hits) == 1 and hits[0]["cik"] == 1069202
    assert hits[0]["url"].endswith("/1069202/000106920226000028/lii-20251231.htm")


# --------------------------------------------------------------------------- FINRA / CBOE parsers
def test_finra_parser():
    from harness.altdata import parse_finra_short_interest
    rows = [{"settlementDate": "2026-08-31", "currentShortPositionQuantity": 100, "previousShortPositionQuantity": 90,
             "changePercent": 11.1, "averageDailyVolumeQuantity": 50, "daysToCoverQuantity": 2.0,
             "marketClassCode": "NYSE"},
            {"settlementDate": "2026-09-15", "currentShortPositionQuantity": 120, "previousShortPositionQuantity": 100,
             "changePercent": 20.0, "averageDailyVolumeQuantity": 60, "daysToCoverQuantity": 2.0,
             "marketClassCode": "NYSE"}, "junk"]
    out = parse_finra_short_interest(rows)
    assert [r["settlement_date"] for r in out] == ["2026-09-15", "2026-08-31"]
    assert out[0]["short_interest"] == 120 and out[0]["days_to_cover"] == 2.0


def test_cboe_parser():
    from harness.altdata import parse_cboe_chain
    opts = []
    for exp in ("261016", "261120"):
        for k in (90, 95, 100, 105, 110):
            for cp in "CP":
                opts.append({"option": f"ABC{exp}{cp}{k * 1000:08d}", "iv": 0.40 if exp == "261120" else 0.30,
                             "bid": 1, "ask": 1.2, "open_interest": 10 if cp == "C" else 20, "volume": 1,
                             "delta": 0.5})
    data = {"data": {"current_price": 100.0, "options": opts}}
    today = date(2026, 9, 30)
    out = parse_cboe_chain(data, "2026-11-06", today=today)
    assert out["expiry"] == "2026-11-20", out
    assert abs(out["atm_iv"] - 0.40) < 1e-9
    days = (date(2026, 11, 20) - today).days
    assert abs(out["implied_move_to_expiry"] - round(0.40 * (days / 365) ** 0.5, 4)) < 1e-9
    assert out["put_call_oi_ratio"] == 2.0
    # zero IVs must refuse to produce an implied move
    for o in opts:
        o["iv"] = 0.0
    bad = parse_cboe_chain(data, "", today=today)
    assert "error" in bad and "implied_move_to_expiry" not in bad


# --------------------------------------------------------------------------- verifier retrieval
def test_number_variants():
    from harness.judge import number_variants
    v = number_variants(1970.8, "Total backlog was $1,970.8M at 6/30/26")
    assert "1,970" in v and "1,970.8" in v
    v2 = number_variants(None, "revenue of $2.7 billion")
    assert "2,700,000" in v2 or "2,700" in v2
    assert number_variants(None, "") == []


def test_windows_find_number_in_thousands_table():
    from harness.judge import _windows_for
    filler = "Lorem ipsum dolor sit amet. " * 400          # ~11k chars before the table
    table = "Total Backlog | $ | 1,970,844 | | | $ | 1,828,495 |"
    doc = filler + table + filler
    claim = {"statement": "Total backlog was $1,970.8M at 6/30/26", "value": 1970.8, "unit": "$M",
             "quote": "backlog totalled nearly two billion dollars", "source_ids": ["s1"]}
    wins = _windows_for(claim, FakeCache({"s1": doc}))
    assert any(w["how"].startswith("number_match") and "1,970,844" in w["excerpt"] for w in wins), \
        [w["how"] for w in wins]


def test_verify_batch_config():
    import inspect
    from harness.judge import verify
    assert inspect.signature(verify).parameters["batch"].default == config.VERIFY_BATCH


# --------------------------------------------------------------------------- judge
def test_weights_match_rubric():
    from harness.judge import WEIGHTS, _DIMS, _PAIR_SYSTEM
    assert sum(WEIGHTS.values()) == 100 and set(WEIGHTS) == set(_DIMS)
    assert "clarity" in WEIGHTS
    rub = (ROOT / "rubric.md").read_text(encoding="utf-8")
    nums = [int(x) for x in re.findall(r"^\d\. \*\*.*?\((\d+)\)\.\*\*", rub, re.M)]
    assert sum(nums) == 100 and len(nums) == len(_DIMS), nums
    for d, w in WEIGHTS.items():
        assert f"{d} /{w}" in _PAIR_SYSTEM, d


def test_redteam_schema_has_kill_shot():
    from harness.judge import _REDTEAM_SCHEMA
    assert "kill_shot" in _REDTEAM_SCHEMA["required"]
    assert set(_REDTEAM_SCHEMA["properties"]["kill_shot"]["required"]) == {
        "question", "why_it_kills", "evidence_that_would_answer_it"}


def _fake_pair_json(winner_for_new_as):
    """A judge that always picks the pitch whose thesis_title contains 'GOOD'."""
    from harness.judge import _DIMS, WEIGHTS

    def fn(**kw):
        user = kw["user"]
        a_good = user.index("GOOD") < user.index("# PITCH B")
        w = "A" if a_good else "B"
        hi = {d: WEIGHTS[d] * 0.8 for d in _DIMS}
        lo = {d: WEIGHTS[d] * 0.4 for d in _DIMS}
        return {"winner": w, "confidence": 0.8, "reasons": ["r"],
                "scores": {"A": hi if a_good else lo, "B": lo if a_good else hi},
                "biggest_weakness_A": "x", "biggest_weakness_B": "y"}
    return fn


def _mini_pitch(title):
    """A real finished pitch (render_memo needs every field), retitled."""
    import copy
    from fixtures import make_pitch
    p = copy.deepcopy(make_pitch())
    p["thesis_title"] = title
    return p


def test_pairwise_randomizes_and_records_model_order():
    from harness import judge
    llm = FakeLLM(json_fn=_fake_pair_json(None))
    seen = set()
    import random
    random.seed(1)
    for _ in range(12):
        pw = judge.pairwise(_mini_pitch("GOOD one"), _mini_pitch("bad one"), None, None, None, None, llm)
        assert pw["keep"] is True and pw["split_decision"] is False
        assert {pw["pass1_model"], pw["pass2_model"]} == {config.JUDGE_MODEL, config.JUDGE_MODEL_ALT}
        seen.add(pw["opus_saw_new_as"])
    assert seen == {"A", "B"}


# --------------------------------------------------------------------------- research.py helpers
def test_eval_essentials_trims():
    import research
    last = {"iteration": 3, "verdict": {"keep": False}, "score_new": 60, "score_best": 64,
            "gates": {"a": {"pass": True, "why": "ok"}, "b": {"pass": False, "why": "bridge off"}},
            "verify": {"summary": "s", "struck": [{"i": i} for i in range(40)], "partial": [{"i": 1}] * 50},
            "red_team": {"one_line": "dead", "kill_shot": {"question": "Q?"}, "legwork_needed": [1] * 30,
                         "strongest_counterarguments": list(range(20))}}
    e = research.eval_essentials(last)
    assert e["failed_gates"] == {"b": "bridge off"}
    assert len(e["verify"]["struck"]) == 25 and "partial" not in e["verify"]
    assert "legwork_needed" not in e["red_team"] and len(e["red_team"]["strongest_counterarguments"]) == 6
    assert len(json.dumps(e)) < len(json.dumps(last))


def test_writer_rebuttal():
    import research
    llm = FakeLLM(text="  Claim 4 (source abc) shows deposits fell.  ")
    atk = {"kill_shot": {"question": "Do deposits lead revenue?", "why_it_kills": "x",
                         "evidence_that_would_answer_it": "y"}}
    assert research.writer_rebuttal(_mini_pitch("t"), atk, llm).startswith("Claim 4")
    assert llm.calls[0][1] == config.CHEAP_MODEL
    assert research.writer_rebuttal(_mini_pitch("t"), {}, llm) == ""
    assert research.writer_rebuttal(None, atk, llm) == ""


def test_prior_art_filters_to_checked_indices():
    import research

    class WS:
        ticker = "ABC"
        def log(self, *_): pass
    theses = [{"direction": "long", "thesis": f"t{i}", "key_variable": "k"} for i in range(6)]
    payload = {"checks": [{"index": 2, "verdict": "already_published", "evidence": "VIC 2025", "urls": []},
                          {"index": 5, "verdict": "novel", "evidence": "", "urls": []}]}   # 5 not in top
    llm = FakeLLM(agent_payloads=[payload])
    got = research._prior_art(WS(), llm, theses, [2, 0, 1, 5], 3)
    assert set(got) == {2} and got[2]["verdict"] == "already_published"
    assert llm.calls[0][1] == config.CHEAP_MODEL


def test_mandates_balanced():
    import research
    names = [m[0] for m in research.DIVERGENCE_MANDATES]
    assert "long_only" in names and "short_only" in names


# --------------------------------------------------------------------------- usage gate
def test_usage_gate_decisions():
    from harness import usage as U
    _old_avoid, config.AVOID_OVERAGE = config.AVOID_OVERAGE, True   # the production value may be False (10-08); test the guard itself
    now = 1_800_000_000.0
    rep = lambda over, five_util, five_reset, wk, wk_reset: {  # noqa: E731
        "isUsingOverage": over,
        "unifiedWindows": {"five_hour": {"utilization": five_util, "resetsAt": five_reset},
                           "seven_day": {"utilization": wk, "resetsAt": wk_reset}}}
    # healthy: go
    assert U.decide(rep(False, 0.5, now + 3600, 0.5, now + 86400), "t1", now)[0] == 0
    # on paid overage, reset in 1h: wait ~1h
    s, why = U.decide(rep(True, 1.0, now + 3600, 0.5, now + 86400), "t2", now)
    assert 3600 <= s <= 3600 + 300 and "extra usage" in why
    # STALE: overage report whose 5h reset already passed -> go (the 09-30 bug)
    assert U.decide(rep(True, 1.0, now - 60, 0.5, now + 86400), "t3", now)[0] == 0
    # weekly over threshold: wait until the weekly reset, never stop
    wk_over = config.WEEKLY_STOP_AT + 0.05   # whatever the threshold is 
    s, why = U.decide(rep(False, 0.3, now + 3600, wk_over, now + 2 * 86400), "t4", now)
    assert s > 86400 and "7-day" in why
    # weekly report stale -> go
    assert U.decide(rep(False, 0.3, now - 10, 0.92, now - 10), "t5", now)[0] == 0
    # no reset time: wait once per report, then probe
    r = {"isUsingOverage": True, "unifiedWindows": {"five_hour": {"utilization": 1.0}, "seven_day": {}}}
    assert U.decide(r, "t6", now)[0] == config.USAGE_LIMIT_SLEEP_S
    U._WAITED_ON.add("t6")
    assert U.decide(r, "t6", now)[0] == 0
    # no report (e.g. switched login) -> go
    assert U.decide(None, None, now)[0] == 0
    config.AVOID_OVERAGE = _old_avoid


def test_usage_thresholds_match_cli_fractions():
    from harness import usage as U
    now = 1_800_000_000.0
    rep = lambda five, wk: {"unifiedWindows": {  # noqa: E731
        "five_hour": {"utilization": five, "resetsAt": now + 3600},
        "seven_day": {"utilization": wk, "resetsAt": now + 86400}}}
    assert 0 < config.FIVE_HOUR_STOP_AT <= 1 and 0 < config.WEEKLY_STOP_AT <= 1
    assert "5-hour" in U.decide(rep(0.97, 0.5), "f1", now)[1]
    assert "7-day" in U.decide(rep(0.5, 0.92), "f2", now)[1]
    assert U.decide(rep(0.5, 0.5), "f3", now)[0] == 0


def test_agents_get_only_builtin_tools_we_allow():
    src = (ROOT / "harness" / "cli_backend.py").read_text(encoding="utf-8")
    assert '"--tools", ",".join(BUILTIN_TOOLS) if web_search_uses else ""' in src
    from harness.cli_backend import BUILTIN_TOOLS
    assert BUILTIN_TOOLS == ["WebSearch"]          # no Bash/Edit/Write/Read/Glob, no WebFetch


def test_run_never_ends_on_usage():
    src = (ROOT / "rank.py").read_text(encoding="utf-8")
    assert "not starting another experiment. Raise config.WEEKLY_STOP_AT" not in src
    assert "_usage.gate(" in src
    assert "_usage.gate(" in (ROOT / "harness" / "cli_backend.py").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- 10-01: prefix fixes, gates, reuse
def _capture_cmd(fn):
    """Run `fn(cli)` with the CLI call captured, never spawned and never recorded."""
    import subprocess
    from harness.cli_backend import ClaudeCLI
    from harness.llm import CostMeter
    seen = {}

    class P(ClaudeCLI):
        def _communicate(self, cmd, stdin_f, env, timeout, done_path=None):
            seen["cmd"] = cmd
            out = json.dumps({"type": "result", "result": "ok", "is_error": False, "structured_output": {"a": 1},
                              "usage": {}, "num_turns": 1})
            return subprocess.CompletedProcess(cmd, 0, out, "")

        def _record(self, *a, **k):
            pass

        def _meter_from(self, data):
            return 0.0
    import harness.usage as U
    orig = U.gate
    U.gate = lambda *a, **k: None
    try:
        fn(P(CostMeter(), lambda *_: None))
    finally:
        U.gate = orig
    return seen["cmd"]


def test_every_call_is_strict_about_mcp_and_builtin_tools():
    cmd = _capture_cmd(lambda c: c.text(model=config.CHEAP_MODEL, system="s", user="u", effort="low"))
    assert "--strict-mcp-config" in cmd           # no claude.ai connectors (66k tokens on the Pro account)
    assert cmd[cmd.index("--tools") + 1] == ""     # no built-in tools


def test_system_prompt_replace_flag_follows_config():
    old = config.REPLACE_SYSTEM_PROMPT
    try:
        config.REPLACE_SYSTEM_PROMPT = {"tools": False, "notools": True}
        cmd = _capture_cmd(lambda c: c.text(model=config.CHEAP_MODEL, system="s", user="u", effort="low"))
        assert "--system-prompt-file" in cmd and "--append-system-prompt-file" not in cmd
        config.REPLACE_SYSTEM_PROMPT = {"tools": False, "notools": False}
        cmd = _capture_cmd(lambda c: c.text(model=config.CHEAP_MODEL, system="s", user="u", effort="low"))
        assert "--append-system-prompt-file" in cmd
    finally:
        config.REPLACE_SYSTEM_PROMPT = old


def _v2_pitch():
    """A finished pitch given the three v2 fields, with sources the gates can see."""
    import copy
    p = copy.deepcopy(_mini_pitch("Long ABC: the 10-Q contracts more than the street models"))
    for r in p["variant_table"]:
        r["consensus_basis"] = "street_estimates"
    for c in p["catalysts"]:
        c["tests"] = ("Q3 10-Q: " + p["model_summary"]["thesis_driver"] + " must print above the street figure")
    p["market_reaction"] = {"event": "Q2 10-Q", "date": p["as_of"], "abnormal_return_pct": 1.0, "volume_multiple": 1.2,
                            "z_score": 0.4, "read": "The stock barely moved on the filing: the footnote went unread.",
                            "source_ids": ["react1"]}
    return p


def _gates(p, kinds=None, **kw):
    from harness.schema import hard_gates
    kinds = kinds or {}
    cache_kind = lambda s: kinds.get(s, "edgar")  # noqa: E731
    return hard_gates(p, lambda s: True, "line_item,base,bull,bear,source_or_assumption\n" + "\n".join(
        f"x{i},1,1,1,a" for i in range(9)) + "\n" + p["model_summary"]["thesis_driver"] + ",1,1,1,a",
        shares_outstanding=1e8, live_price=None, cache_kind=cache_kind, **kw)


def test_v2_fields_required_only_for_new_pitches():
    from harness.schema import validate
    legacy = _mini_pitch("Legacy")
    for r in legacy["variant_table"]:
        r.pop("consensus_basis", None)
    for c in legacy["catalysts"]:
        c.pop("tests", None)
    legacy.pop("market_reaction", None)
    assert validate(legacy) == []                                   # v1 ideas still read and render
    strict = validate(legacy, strict=True)
    assert any("consensus_basis" in e for e in strict) and any("market_reaction" in e for e in strict)
    assert validate(_v2_pitch(), strict=True) == []


def test_bridge_must_rest_on_a_third_party_consensus():
    p = _v2_pitch()
    g = _gates(p, {"react1": "market:event_reaction"})
    big = g["bridge_external_basis"]
    for r in p["variant_table"]:
        r["consensus_basis"] = "reverse_dcf_or_own_model"          # the GTLB loophole
    assert _gates(p, {"react1": "market:event_reaction"})["bridge_external_basis"][0] is False
    for r in p["variant_table"]:
        r["consensus_basis"] = "street_estimates"
    ext = {s: "dataset:fred" for r in p["variant_table"] for s in r["source_ids"]}   # not a third-party record
    ext["react1"] = "market:event_reaction"
    assert _gates(p, ext)["bridge_external_basis"][0] is False
    assert isinstance(big[0], bool)


def test_catalyst_must_test_the_variable_and_market_reaction_must_cite_event_reaction():
    p = _v2_pitch()
    assert _gates(p, {"react1": "market:event_reaction"})["market_reaction_checked"][0] is True
    assert _gates(p, {"react1": "edgar"})["market_reaction_checked"][0] is False      # not an event_reaction result
    for c in p["catalysts"]:
        c["tests"] = "earnings"
    assert _gates(p, {"react1": "market:event_reaction"})["catalyst_tests_thesis"][0] is False


def test_catalyst_dates_before_as_of_fail():
    p = _v2_pitch()
    p["catalysts"][0]["date"] = "2020-01-01"
    assert _gates(p, {"react1": "market:event_reaction"})["catalyst_dates_valid"][0] is False


def test_memo_word_cap_gate():
    from harness.schema import memo_word_count
    p = _v2_pitch()
    n = memo_word_count(p)
    assert 500 < n < 6000
    import dataclasses
    old = config.MANDATE
    try:
        config.MANDATE = dataclasses.replace(old, memo_max_words=n - 1)
        assert _gates(p, {"react1": "market:event_reaction"})["memo_within_cap"][0] is False
        config.MANDATE = dataclasses.replace(old, memo_max_words=n + 1)
        assert _gates(p, {"react1": "market:event_reaction"})["memo_within_cap"][0] is True
    finally:
        config.MANDATE = old


def test_decomposition_and_positioning_are_now_fact_checked():
    from harness.schema import all_claims
    p = _v2_pitch()
    origins = [c.get("_origin") for c in all_claims(p)]
    assert "decomposition" in origins and "positioning" in origins
    n_before = len([o for o in origins if o in (None, "variant_table", "consensus")])
    assert origins[:n_before].count("decomposition") == 0           # appended last: old indexes do not move


def test_verdict_reuse_skips_unchanged_claims():
    from harness.judge import verify, reusable_verdicts, VerifyReport, claim_key
    from harness.schema import all_claims
    p = _v2_pitch()
    claims = all_claims(p)
    first = verify(p, FakeCache({}), FakeLLM(json_fn=lambda **kw: {"results": [
        {"index": int(x.split()[0]), "verdict": "SUPPORTED", "reason": "ok", "best_quote": ""}
        for x in kw["user"].split("### CLAIM ")[1:]]}))
    assert first.n_supported == len(claims) and first.n_reused == 0

    def boom(**kw):
        raise AssertionError("an unchanged claim was sent to the verifier")
    second = verify(p, FakeCache({}), FakeLLM(json_fn=boom), reuse=reusable_verdicts(p, first))
    assert second.n_reused == len(claims) and second.n_supported == len(claims)
    p2 = json.loads(json.dumps(p))
    p2["pillars"][0]["claims"][0]["statement"] += " (edited)"
    seen = []

    def once(**kw):
        seen.append(kw["user"].count("### CLAIM "))
        return {"results": [{"index": int(x.split()[0]), "verdict": "PARTIAL", "reason": "r", "best_quote": ""}
                            for x in kw["user"].split("### CLAIM ")[1:]]}
    third = verify(p2, FakeCache({}), FakeLLM(json_fn=once), reuse=reusable_verdicts(p, first))
    assert seen == [1] and third.n_reused == len(claims) - 1 and third.n_partial == 1
    assert claim_key(claims[0]) != claim_key(all_claims(p2)[0])


def test_writer_does_not_see_judge_scores():
    import research
    last = {"iteration": 2, "verdict": {"keep": False, "weakness_new": "bridge is thin",
                                        "reasons": ["A scores 13 on variant"], "scores_new": {"clarity": 5}},
            "score_new": 61, "score_best": 64}
    blob = json.dumps(research.eval_essentials(last))
    assert "bridge is thin" in blob and "scores_new" not in blob and "reasons" not in blob and "64" not in blob
    from harness.workspace import Branch
    import inspect
    assert "score_new" not in inspect.getsource(Branch.results_tail).split("cols =")[1].split("\n")[0]


def test_run_wave_orders_results_and_staggers():
    import research
    import time as _t
    old = config.STAGGER_S
    config.STAGGER_S = 0.3
    try:
        started = []
        def fn(x):
            started.append((x, _t.time()))
            return x * 2
        t0 = _t.time()
        assert research.run_wave(fn, [1, 2, 3, 4]) == [2, 4, 6, 8]
        st = dict(started)
        assert st[1] - t0 < 0.2 and st[2] - st[1] >= 0.25           # first alone, the rest after the stagger
        assert research.run_wave(fn, [5]) == [10]
    finally:
        config.STAGGER_S = old


def test_infra_loss_does_not_use_a_slot_and_reload_exit_exists():
    import rank
    assert rank.MAX_UNCOUNTED >= 1 and rank.EXIT_INFRA == 75


# --------------------------------------------------------------------------- source files are clean
def test_no_control_bytes_in_edited_files():
    import ast
    for rel in ("config.py", "research.py", "harness/judge.py", "harness/altdata.py", "harness/sources.py",
                "harness/tools.py", "harness/cli_backend.py", "harness/schema.py", "mandate.py",
                "harness/usage.py", "rank.py", "cli.py", "reprice.py", "export.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        ast.parse(src, filename=rel)
        bad = [c for c in src if ord(c) < 32 and c not in "\n\r\t"]
        assert not bad, f"{rel}: control bytes {set(map(ord, bad))}"


# --------------------------------------------------------------------------- runner
if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}\n{traceback.format_exc()}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    raise SystemExit(1 if failed else 0)
