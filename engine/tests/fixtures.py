"""A synthetic, fully-formed pitch for offline tests. Fictional company; every
number is made up and internally consistent, so each test can break exactly
one thing and see exactly one gate fail."""
from __future__ import annotations

import copy
from datetime import date, timedelta


def _claim(i: int, kind: str = "fact", sid: str = "src1") -> dict:
    return {"statement": f"Segment B revenue grew {10 + i}% in the quarter, per the 10-Q (claim {i}).",
            "value": 10.0 + i, "unit": "%", "source_ids": [sid],
            "quote": f"Segment B revenue increased {10 + i}% compared with the prior-year period",
            "kind": kind, "test_date": None}


def make_pitch(today: date | None = None) -> dict:
    today = today or date.today()
    d = lambda n: (today + timedelta(days=n)).isoformat()  # noqa: E731
    return {
        "ticker": "TEST", "company": "Testco Industries", "direction": "long", "as_of": today.isoformat(),
        "price": 50.0, "price_source_id": "px1", "market_cap_usd": 5e9, "horizon_months": 12,
        "target_price": 62.0,
        "thesis_title": "Segment B margins expand faster than the street models",
        "thesis_sentence": "Consensus has FY27 EPS at $3.00; segment B mix takes it to $3.45 by the Q4 print.",
        "spine": {"what_is_priced_in": "x" * 130, "why_it_is_wrong": "y" * 160, "what_closes_the_gap": "z" * 60},
        "archetype": ["undigested_information"],
        "why_mispricing_exists": "Segment B is reported inside 'Other' until the FY26 10-K resegmentation.",
        "consensus": {
            "narrative": "The street models flat margins and 4% growth; the debate is whether segment B scales. " * 2,
            "items": [
                {"metric": "FY27 EPS", "value": 3.0, "unit": "$", "source_ids": ["cons1"], "note": "Yahoo consensus",
                 "n_analysts": 9, "as_of": today.isoformat()},
                {"metric": "FY27 revenue", "value": 2000.0, "unit": "$M", "source_ids": ["cons1"],
                 "note": "Yahoo consensus", "n_analysts": 8, "as_of": today.isoformat()},
            ],
            "consensus_target_price": 52.0, "how_derived": "Sell-side aggregate from the consensus tool"},
        "pillars": [
            {"title": "Segment B grows twice as fast as the core", "argument": "a" * 100,
             "claims": [_claim(i) for i in range(5)], "evidence_type": ["filing"]},
            {"title": "Mix lifts gross margin 150bps by FY27", "argument": "b" * 100,
             "claims": [_claim(i) for i in range(5, 10)], "evidence_type": ["filing"]},
        ],
        "variant_table": [
            {"metric": "FY27 EPS", "period": "FY27", "consensus": 3.0, "ours": 3.45, "unit": "$", "delta_pct": 15.0,
             "driver": "segment B mix", "source_ids": ["cons1"], "consensus_basis": "street_estimates"},
            {"metric": "FY27 gross margin", "period": "FY27", "consensus": 31.0, "ours": 32.5, "unit": "%",
             "delta_pct": 1.5, "driver": "segment B mix", "source_ids": ["cons1"],
             "consensus_basis": "street_estimates"},
        ],
        "catalysts": [
            {"event": "Q3 earnings", "date": d(40), "hard": True, "what_we_expect": "segment B disclosed",
             "source_ids": ["src1"], "tests": "Q3 print: segment b revenue must grow above 20% to confirm the mix shift"},
            {"event": "FY26 10-K resegmentation", "date": d(120), "hard": True, "what_we_expect": "segment B split out",
             "source_ids": ["src1"], "tests": "10-K: segment b margin disclosed for the first time; above 30% confirms"},
        ],
        "scenarios": {
            "bear": {"price": 42.0, "probability": 0.25, "narrative": "n", "key_assumptions": "consensus right"},
            "base": {"price": 62.0, "probability": 0.55, "narrative": "n", "key_assumptions": "mix shift"},
            "bull": {"price": 72.0, "probability": 0.20, "narrative": "n", "key_assumptions": "mix + rerate"},
        },
        "valuation": {"method": "P/E", "why_this_method": "w", "target_math": "18x $3.45",
                      "reverse_dcf": "r", "multiple_context": "m"},
        "risks": [{"risk": "Segment B stalls", "mitigant": "backlog covers two quarters of growth",
                   "monitorable": "quarterly backlog line", "severity": "high"},
                  {"risk": "Input costs rise", "mitigant": "pass-through clauses in contracts",
                   "monitorable": "gross margin bridge", "severity": "medium"}],
        "falsifiers": [{"statement": "Segment B growth below 10%", "threshold": "<10%", "when": "Q3"},
                       {"statement": "Gross margin below 30%", "threshold": "<30%", "when": "Q4"}],
        "what_you_need_to_believe": ["B keeps growing", "mix lifts margin", "no price war"],
        "original_evidence": [{"description": "Built a segment B series from 8 10-Qs", "method": "run_python",
                               "source_ids": ["src1"]}],
        "model_summary": {"thesis_driver": "segment b revenue", "drivers": ["segment b revenue", "gross margin"],
                          "decomposition": [{"component": "volume", "value": 0.2, "unit": "$", "basis": "b",
                                             "source_ids": ["src1"]},
                                            {"component": "price", "value": 0.15, "unit": "$", "basis": "b",
                                             "source_ids": ["src1"]},
                                            {"component": "mix", "value": 0.1, "unit": "$", "basis": "b",
                                             "source_ids": ["src1"]}],
                          "decomposition_total": 0.45, "sensitivities": ["segment b growth", "gross margin"],
                          "note": ""},
        "market_reaction": {"event": "Q2 10-Q", "date": today.isoformat(), "abnormal_return_pct": 1.0,
                            "volume_multiple": 1.2, "z_score": 0.4,
                            "read": "The stock barely moved on the filing: the footnote went unread.",
                            "source_ids": ["react1"]},
        "positioning": {"short_interest_pct_float": 3.0, "days_to_cover": 2.0, "institutional_pct": 85.0,
                        "crowding_read": "Short interest is low and stable; this is not a crowded long or short.",
                        "squeeze_or_borrow_risk": "n/a for a long", "source_ids": ["mkt1"]},
        "portfolio": {"suggested_size_pct": 2.0, "sizing_rationale": "1% NAV loss budget / 16% bear loss",
                      "factor_exposure": "Modest value and small-cap tilt; low beta to rates.",
                      "behavior_in_risk_off": "falls with small caps",
                      "add_or_cut_on_20pct_drawdown": "Add if segment B still grows above 15%; cut otherwise."},
        "legwork_residual": [{"variable": "segment b backlog", "who_sees_it_first": "distributors",
                              "question": "Are segment B orders up?"}],
        "costs": {"dividend_yield_pct": 1.0, "borrow_fee_pct": None, "note": "1% dividend; long, no borrow",
                  "source_ids": ["mkt1"]},
        "panels": [],
    }


MODEL_CSV = """line_item,bear,base,bull,source_or_assumption
revenue,1900,2100,2200,model
segment b revenue,300,420,480,model
gross margin,0.30,0.325,0.33,model
pretax_income,330,445,500,model
tax_rate,0.25,0.25,0.25,10-K
net_income,247.5,333.75,375,pretax x (1 - tax)
diluted_shares,100,100,100,10-Q cover
eps,2.475,3.3375,3.75,net_income / shares
price_target,42,62,72,P/E x EPS
"""


def variant(**changes) -> dict:
    p = copy.deepcopy(make_pitch())
    p.update(changes)
    return p
