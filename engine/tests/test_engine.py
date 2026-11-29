"""Regression tests for the 2026-11 research-quality and security fixes. Each
test is built from a defect the audit found in a real pitch. Offline: no
network, no model calls (the SSRF test resolves only literal IP addresses)."""
from __future__ import annotations

import copy
import dataclasses
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import config  # noqa: E402
from fixtures import MODEL_CSV, make_pitch  # noqa: E402


def gates(p, model_csv=MODEL_CSV, **kw):
    from harness.schema import hard_gates
    kinds = {"react1": "market:event_reaction", "cons1": "consensus"}
    return hard_gates(p, lambda s: True, model_csv, shares_outstanding=1e8,
                      cache_kind=lambda s: kinds.get(s, "edgar"), **kw)


def failed(g):
    return sorted(k for k, v in g.items() if not v[0])


# ------------------------------------------------------------------ the fixture is clean
def test_fixture_passes_every_gate():
    from harness.schema import validate
    p = make_pitch()
    assert validate(p, strict=True) == []
    assert failed(gates(p)) == []


# ------------------------------------------------------------------ mandates
def test_general_mandate_has_no_return_floor_and_presets_load():
    import mandate
    assert config.MANDATE.name == "general" and config.MANDATE.min_expected_return is None
    bam = mandate.load("bam-2026")
    assert bam.min_expected_return == 0.20 and bam.mcap_min_usd == 3e9 and bam.horizon_min == 12
    custom = mandate.load(json.dumps({"extends": "general", "mcap_min_usd": 2e9, "directions": ["long"]}))
    assert custom.mcap_min_usd == 2e9 and custom.directions == ("long",)
    try:
        mandate.from_dict({"mcap_minimum": 1})
        raise AssertionError("typo in a mandate field must be rejected")
    except ValueError:
        pass


def test_return_floor_only_when_the_mandate_sets_one():
    p = make_pitch()
    assert "expected_return_min" not in gates(p)
    old = config.MANDATE
    try:
        config.MANDATE = dataclasses.replace(old, min_expected_return=0.30)
        assert gates(p)["expected_return_min"][0] is False
    finally:
        config.MANDATE = old


# ------------------------------------------------------------------ market cap (ALIT)
def test_share_count_by_period_end_not_filing_date():
    """ALIT passed a $3B gate at $0.2B on a 2021 cover-page count from before a
    1-for-20 reverse split. The newest period wins; a stale cover count loses."""
    from harness.sources import pick_shares
    dei = [{"val": 446.8e6, "end": "2021-07-02", "filed": "2026-08-01"}]
    wa = [{"val": 22.3e6, "end": "2026-06-30", "filed": "2026-08-05"}]
    sh, end = pick_shares(dei, wa)
    assert sh == 22.3e6 and end == "2026-06-30"
    assert pick_shares([{"val": 100e6, "end": "2026-07-25", "filed": "2026-08-01"}], wa)[0] == 100e6
    assert pick_shares([], []) == (None, None)


def test_mcap_crosscheck_catches_a_stale_share_count():
    p = make_pitch()                     # $50 x 100M SEC shares = $5B
    assert gates(p, quote_mcap=5.1e9)["mcap_crosscheck"][0] is True
    assert gates(p, quote_mcap=0.25e9)["mcap_crosscheck"][0] is False


# ------------------------------------------------------------------ scenarios (return-gate gaming)
def test_bear_probability_and_reward_risk():
    p = make_pitch()
    p["scenarios"]["bear"]["probability"] = 0.05
    p["scenarios"]["base"]["probability"] = 0.75
    assert "bear_probability_real" in failed(gates(p))
    p = make_pitch()
    p["scenarios"]["base"]["price"] = p["target_price"] = 51.0
    p["scenarios"]["bull"]["price"] = 53.0
    assert "reward_risk" in failed(gates(p))


def test_same_bear_floor_for_longs_and_shorts():
    """The old gate let a short's bear lose only 7% (12% for a long)."""
    p = make_pitch()
    p["direction"] = "short"
    p["scenarios"] = {"bull": {"price": 38.0, "probability": 0.25, "narrative": "n", "key_assumptions": "k"},
                      "base": {"price": 42.0, "probability": 0.5, "narrative": "n", "key_assumptions": "k"},
                      "bear": {"price": 53.5, "probability": 0.25, "narrative": "n", "key_assumptions": "k"}}
    p["target_price"] = 42.0
    assert "scenarios_complete" in failed(gates(p))      # 7% adverse case: too shallow now


def test_carry_reduces_a_shorts_return():
    from harness.schema import scenario_math
    p = make_pitch()
    p["direction"] = "short"
    p["scenarios"] = {"bull": {"price": 30.0, "probability": 0.25, "narrative": "n", "key_assumptions": "k"},
                      "base": {"price": 40.0, "probability": 0.5, "narrative": "n", "key_assumptions": "k"},
                      "bear": {"price": 60.0, "probability": 0.25, "narrative": "n", "key_assumptions": "k"}}
    p["costs"] = {"dividend_yield_pct": 3.0, "borrow_fee_pct": 2.0, "note": "n", "source_ids": []}
    m = scenario_math(p)
    assert abs(m["pw_gross"] - 0.15) < 1e-9 and abs(m["carry"] + 0.05) < 1e-9 and abs(m["pw_net"] - 0.10) < 1e-9


# ------------------------------------------------------------------ bridge (DKS "-166.7%")
def test_percent_metrics_use_percentage_points():
    from harness.schema import bridge_delta
    assert bridge_delta(1.5, -1.0, "%") == (-2.5, "pp")
    assert bridge_delta(1.5, -1.0, "% comp")[1] == "pp"
    d, k = bridge_delta(3.0, 3.45, "$")
    assert k == "pct" and abs(d - 15.0) < 1e-9
    p = make_pitch()
    p["variant_table"][1]["delta_pct"] = 4.8          # percent-of-percent (32.5/31 - 1): wrong for a margin
    assert "variant_quantified" in failed(gates(p))


def test_consensus_depth_must_be_disclosed():
    p = make_pitch()
    p["consensus"]["items"][0]["n_analysts"] = 2       # FTAI: "Street" EPS from two analysts
    assert "consensus_depth_disclosed" in failed(gates(p))
    p["consensus"]["items"][0]["note"] = "thin: two analysts"
    assert "consensus_depth_disclosed" not in failed(gates(p))


def test_web_pages_are_not_a_consensus_source():
    from harness.schema import EXTERNAL_KINDS
    assert "web" not in EXTERNAL_KINDS


# ------------------------------------------------------------------ model consistency (DKS bear EPS)
def test_model_eps_chain_must_recompute():
    from harness.schema import model_consistency
    assert model_consistency(MODEL_CSV)[0] is True
    bad = MODEL_CSV.replace("eps,2.475,", "eps,2.30,")             # printed EPS its own rows do not produce
    ok, why = model_consistency(bad)
    assert ok is False and "bear" in why
    bad_tax = MODEL_CSV.replace("net_income,247.5,", "net_income,235.0,")
    assert model_consistency(bad_tax)[0] is False
    no_chain = "\n".join(l for l in MODEL_CSV.splitlines() if not l.startswith(("eps", "net_income")))
    assert model_consistency(no_chain)[0] is False
    assert "model_consistent" in failed(gates(make_pitch(), model_csv=bad))


def test_model_price_row_must_match_scenarios():
    bad = MODEL_CSV.replace("price_target,42,62,72", "price_target,42,66,72")
    assert "model_matches_scenarios" in failed(gates(make_pitch(), model_csv=bad))


# ------------------------------------------------------------------ panels (DKS "last of 10")
def test_cross_sectional_claim_needs_full_panel():
    p = make_pitch()
    p["pillars"][0]["claims"][0]["statement"] = "Testco ranked last of 10 merchants on August card spend."
    assert "panel_disclosed" in failed(gates(p))
    p["panels"] = [{"claim": "last of 10 merchants", "attempted": ["A", "B", "C"], "included": ["A", "B"],
                    "excluded": [], "source_ids": ["src1"]}]
    assert "panel_disclosed" in failed(gates(p))                   # C silently dropped
    p["panels"][0]["excluded"] = [{"name": "C", "reason": "series returned empty twice"}]
    assert "panel_disclosed" not in failed(gates(p))


# ------------------------------------------------------------------ catalysts
def test_one_print_thesis_is_flagged():
    p = make_pitch()
    for c in p["catalysts"]:
        c["date"] = (date.today() + timedelta(days=30)).isoformat()
    assert "catalyst_path" in failed(gates(p))


# ------------------------------------------------------------------ memo for the judge
def test_judge_reads_the_full_memo():
    from harness.schema import render_memo
    p = make_pitch()
    p["spine"]["why_it_is_wrong"] = "word " * 200 + "SENTINEL"
    assert "SENTINEL" not in render_memo(p)
    assert "SENTINEL" in render_memo(p, full=True)
    from harness import judge
    assert "SENTINEL" in judge._pack("A", p, None, None)


# ------------------------------------------------------------------ security
def test_ssrf_guard_blocks_private_and_metadata_addresses():
    from harness.sources import public_url
    for u in ("http://127.0.0.1/", "http://169.254.169.254/latest/meta-data/", "http://10.0.0.5/x",
              "http://192.168.1.1/", "http://[::1]/", "file:///etc/passwd", "http://localhost:8080/",
              "http://100.64.0.1/"):
        assert public_url(u)[0] is False, u
    assert public_url("https://8.8.8.8/")[0] is True


def test_run_python_sandbox(tmp_path):
    from harness.tools import run_sandboxed
    os.environ["ANTHROPIC_API_KEY"] = "sk-test-should-not-leak"
    try:
        r = run_sandboxed("import os\nprint(os.environ.get('ANTHROPIC_API_KEY'))", cwd=tmp_path, read_dirs=[])
        assert "sk-test" not in r.content and "None" in r.content
    finally:
        os.environ.pop("ANTHROPIC_API_KEY", None)
    r = run_sandboxed("import socket\nsocket.create_connection(('8.8.8.8', 53))", cwd=tmp_path, read_dirs=[])
    assert r.is_error and "sandbox" in r.content
    outside = tmp_path.parent / "outside.txt"
    r = run_sandboxed(f"open({str(outside)!r}, 'w').write('x')", cwd=tmp_path, read_dirs=[])
    assert r.is_error and not outside.exists()
    r = run_sandboxed("import subprocess\nsubprocess.run(['whoami'])", cwd=tmp_path, read_dirs=[])
    assert r.is_error
    r = run_sandboxed("open('ok.csv','w').write('a,b\\n1,2\\n')\nimport csv, statistics\nprint(statistics.mean([1,2,3]))",
                      cwd=tmp_path, read_dirs=[])
    assert not r.is_error and "2" in r.content and (tmp_path / "ok.csv").exists()


def test_mcp_child_env_carries_no_api_key():
    assert not any("ANTHROPIC" in k for k in config.CHILD_ENV_PASSTHROUGH)


# ------------------------------------------------------------------ run isolation
def test_paths_are_run_scoped():
    assert config.PITCHES_DIR.parent == config.RUN_DIR
    assert config.CACHE_DIR.is_relative_to(config.HOME) or os.environ.get("AUTOPITCH_CACHE_DIR")
    assert not config.RUN_DIR.is_relative_to(SRC)
    from harness import quant_screen as Q
    assert Q.QS_JSON.parent == config.RUN_DIR and Q.QS_DIR.parent == config.SHARED_DIR
    assert config.USE_GIT is False


# ------------------------------------------------------------------ api backend
def test_api_backend_accepts_label_and_enforces_tool_budget(monkeypatch):
    from types import SimpleNamespace as NS
    from harness import llm as L

    class FakeStream:
        def __init__(self, msg): self.msg = msg
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self): return self.msg

    turns = []

    def stream(**kw):
        turns.append(kw)
        use = NS(type="tool_use", id=f"t{len(turns)}", name="probe", input={})
        usage = NS(input_tokens=10, output_tokens=5, cache_read_input_tokens=0, cache_creation_input_tokens=0,
                   server_tool_use=NS(web_search_requests=1))
        return FakeStream(NS(stop_reason="tool_use", content=[use], usage=usage))

    fake_client = NS(beta=NS(messages=NS(stream=stream)))
    monkeypatch.setattr(L, "anthropic", NS(Anthropic=lambda **k: fake_client, BadRequestError=Exception,
                                            RateLimitError=Exception, APIStatusError=Exception))
    calls = []
    tool = L.Tool("probe", "p", {"properties": {}, "required": []}, lambda inp: calls.append(1) or L.ToolResult("ok"))
    llm = L.LLM()
    run = llm.run_agent(model=config.SONNET, system="s", user="u", tools=[tool], effort="low", max_turns=40,
                        mcp={"mode": "attack"}, label="attack:test")
    assert run.stop_reason == "max_turns"
    assert len(calls) == config.TOOL_CALL_BUDGET["attack"]          # budget enforced like the MCP server
    assert llm.meter.usd > 40 * L.WEB_SEARCH_USD_PER_CALL * 0.99     # web searches are priced


# ------------------------------------------------------------------ outcome tracking
def test_reprice_outcome_math():
    from reprice import outcome
    s = {"ticker": "TEST", "direction": "short", "price": 100.0, "target_price": 80.0, "as_of": "2026-10-01",
         "horizon_months": 12, "scenarios": {"bull": {"price": 70}, "base": {"price": 80}, "bear": {"price": 120}},
         "catalysts": [{"date": "2026-10-20", "event": "Q3"}, {"date": "2027-03-01", "event": "FY"}]}
    o = outcome(s, today=date(2026, 11, 28), price=90.0, spy_ret=0.02)
    assert abs(o["return_since_pitch"] - 0.10) < 1e-9 and abs(o["return_vs_spy"] - 0.12) < 1e-9
    assert o["nearest_scenario"] == "base" and len(o["catalysts_passed"]) == 1 and o["days_since_pitch"] == 58


# ------------------------------------------------------------------ writer concession (CROX live run)
def test_concession_is_not_an_infrastructure_error():
    from harness.llm import is_concession
    assert is_concession("CONCEDE: reward/risk is 0.36")
    assert is_concession("I did not submit.\n\nMOVE: Concede the kill shot with new evidence")
    assert is_concession("**CONCEDE:** the margin squeeze is not there")
    assert not is_concession("MOVE: add a dataset")
    assert not is_concession("The bears concede nothing here")
    assert not is_concession("")
