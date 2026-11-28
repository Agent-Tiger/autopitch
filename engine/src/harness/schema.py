"""The pitch object: JSON schema, deterministic validation, hard gates, and
renderers (two-page memo, 13-slide outline).

The schema is the contract between the research agent and the judge. Every
number the agent asserts must carry source_ids that exist in the per-pitch
source cache; the verifier re-opens those texts. Gates are pass/fail and run
before any LLM judgment, so the judge never spends attention on a pitch that
lacks a dated catalyst or a stated consensus.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
from datetime import date, timedelta
from pathlib import Path

# A topic title names a subject ("Industry Overview"); an action title asserts
# something ("ICE Is Not Melting Oil Change Market"). That is the measurable
# difference between CROX (1st, zero topic titles) and DRVN (3rd, four of them
# before any argument), and PITCH-CRAFT calls it the single highest-value fix
# available to a student deck.
#
# Deliberately word-set logic rather than regexes: an escape sequence in a
# generated pattern already cost an afternoon here once (a stray \b became a
# literal backspace byte and silently matched nothing).
_TOPIC_WORDS = frozenset(
    ("industry company business segment situation market financial valuation competitive "
     "management product revenue margin risk thesis overview snapshot breakdown analysis "
     "summary update background profile review the a an and of for").split())

_ASSERT_WORDS = frozenset(
    ("is are was were has have will can create creates creating drive drives driven misread "
     "misprice misprices mispriced underestimate underestimates overestimate overestimates "
     "understate understates overstate overstates mask masks hide hides break breaks broken "
     "collapse collapses expand expands expanding compress compresses accelerate accelerates "
     "decelerate decelerates reverse reverses inflect inflects beat beats miss misses missing "
     "fall falls fallen rise rises rising grow grows shrink shrinks face faces ignore ignores "
     "fail fails win wins lose loses lost not no unnoticed underappreciated overlooked melting "
     "swings unlock unlocks delivers deliver outperform outperforms better worse cheap "
     "expensive wrong right top bottom above below than").split())


def _words(t: str) -> list[str]:
    return [w for w in "".join(c.lower() if c.isalnum() or c == "'" else " " for c in (t or "")).split() if w]


def _is_topic_title(t: str) -> bool:
    """True when the title is only naming a subject: short, and made entirely of
    subject/filler words with nothing asserted."""
    w = _words(t)
    return bool(w) and len(w) <= 4 and all(x in _TOPIC_WORDS for x in w)


def _has_number(t: str) -> bool:
    return any(c.isdigit() for c in (t or ""))


def _has_verb(t: str) -> bool:
    return bool(set(_words(t)) & _ASSERT_WORDS)

ARCHETYPES = ["corporate_event", "narrative_dislocation", "cycle_position", "orphaned",
              "undigested_information", "other"]

_CLAIM = {
    "type": "object",
    "properties": {
        "statement": {"type": "string", "description": "One specific, checkable sentence."},
        "value": {"type": ["number", "null"], "description": "The number in the claim, if any."},
        "unit": {"type": "string"},
        "source_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                       "description": "IDs from the source cache (fetch_url / edgar_fetch)."},
        "quote": {"type": "string", "description": "Verbatim excerpt (<=300 chars) from the cited source that supports the claim."},
        "kind": {"type": "string", "enum": ["fact", "estimate", "judgment"]},
        "test_date": {"type": ["string", "null"], "description": "YYYY-MM-DD when this claim gets tested, if predictive."},
    },
    "required": ["statement", "value", "unit", "source_ids", "quote", "kind", "test_date"],
    "additionalProperties": False,
}

_SCENARIO = {
    "type": "object",
    "description": ("bear = the case that LOSES money on this trade; bull = the case that makes the most. "
                    "For a SHORT that inverts against the usual equity habit: the bear case is a HIGHER "
                    "price and the bull case a LOWER one. Order must be bear < price < bull for a long, "
                    "and bull < price < bear for a short."),
    "properties": {
        "price": {"type": "number"},
        "probability": {"type": "number"},
        "narrative": {"type": "string"},
        "key_assumptions": {"type": "string"},
    },
    "required": ["price", "probability", "narrative", "key_assumptions"],
    "additionalProperties": False,
}

# v2 (10-01): where a bridge row's consensus number comes from. Only the first
# three are the street's view; a row built on the pitch's own reverse DCF or
# model is not a consensus and does not satisfy bridge_external_basis.
CONSENSUS_BASES = ["street_estimates", "company_guidance", "derived_from_street", "reverse_dcf_or_own_model"]
EXTERNAL_BASES = {"street_estimates", "company_guidance", "derived_from_street"}
# Source kinds that are third-party records of a consensus or guidance number
# (cache `kind`), not the pitch's own output. "web" was removed (2026 audit): any
# fetched page passed, so a self-declared basis cleared the gate with almost
# any citation.
EXTERNAL_KINDS = ("consensus", "edgar", "transcript", "press", "prediction", "kalshi")

# Units that are already percentages: a bridge delta on these is a difference
# in percentage points, never a percent change of a percent (a comp of 1.5% vs
# -1.0% is -2.5pp, not "-166.7%").
PCT_UNITS = {"%", "pct", "percent", "pp", "% yoy", "%yoy", "percentage", "percentage points", "bps"}


def is_pct_unit(unit: str | None) -> bool:
    u = (unit or "").strip().lower()
    return u in PCT_UNITS or u.endswith("%") or "margin" in u or u.startswith("% ")


def bridge_delta(consensus, ours, unit) -> tuple[float | None, str]:
    """(delta, kind): percentage points for percent metrics, percent change otherwise."""
    try:
        c, o = float(consensus), float(ours)
    except (TypeError, ValueError):
        return None, "n/a"
    if is_pct_unit(unit):
        d = o - c
        if (unit or "").strip().lower() == "bps":
            d = d / 100.0
        return d, "pp"
    if c == 0:
        return None, "n/a"
    return 100.0 * (o / c - 1.0), "pct"

PITCH_SCHEMA = {
    "type": "object",
    "properties": {
        "ticker": {"type": "string"},
        "company": {"type": "string"},
        "direction": {"type": "string", "enum": ["long", "short"]},
        "as_of": {"type": "string"},
        "price": {"type": "number"},
        "price_source_id": {"type": "string"},
        "market_cap_usd": {"type": ["number", "null"]},
        "horizon_months": {"type": "integer"},
        "target_price": {"type": "number"},
        "thesis_title": {"type": "string", "description": "Action title: the conclusion in one line."},
        "thesis_sentence": {"type": "string"},
        "spine": {
            "type": "object",
            "properties": {
                "what_is_priced_in": {"type": "string"},
                "why_it_is_wrong": {"type": "string"},
                "what_closes_the_gap": {"type": "string"},
            },
            "required": ["what_is_priced_in", "why_it_is_wrong", "what_closes_the_gap"],
            "additionalProperties": False,
        },
        "archetype": {"type": "array", "items": {"type": "string", "enum": ARCHETYPES}},
        "why_mispricing_exists": {"type": "string", "description": "One clause. Structural, not 'the market is wrong'."},
        "consensus": {
            "type": "object",
            "properties": {
                "narrative": {"type": "string", "description": "What the street believes, stated fairly and specifically."},
                "items": {"type": "array", "items": {
                    "type": "object",
                    "properties": {
                        "metric": {"type": "string"}, "value": {"type": ["number", "null"]}, "unit": {"type": "string"},
                        "source_ids": {"type": "array", "items": {"type": "string"}}, "note": {"type": "string"},
                        "n_analysts": {"type": ["integer", "null"],
                                       "description": "Analysts behind the figure (from the consensus tool). Null only "
                                                      "for company guidance. Fewer than 5 is THIN consensus: say "
                                                      "'thin' in note and never call it 'the Street'."},
                        "as_of": {"type": ["string", "null"], "description": "Date of the estimate, YYYY-MM-DD."},
                    },
                    "required": ["metric", "value", "unit", "source_ids", "note"], "additionalProperties": False}},
                "consensus_target_price": {"type": ["number", "null"]},
                "how_derived": {"type": "string", "description": "Sell-side aggregate, guidance, reverse DCF, etc."},
            },
            "required": ["narrative", "items", "consensus_target_price", "how_derived"],
            "additionalProperties": False,
        },
        "pillars": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "A claim, never a topic."},
                "argument": {"type": "string"},
                "claims": {"type": "array", "items": _CLAIM},
                "evidence_type": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["title", "argument", "claims", "evidence_type"], "additionalProperties": False}},
        "variant_table": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "metric": {"type": "string"}, "period": {"type": "string"},
                "consensus": {"type": ["number", "null"]}, "ours": {"type": "number"}, "unit": {"type": "string"},
                "delta_pct": {"type": ["number", "null"],
                              "description": "Percent change (ours/consensus - 1, x100) for amounts such as EPS or "
                                             "revenue. For metrics that are ALREADY percentages (margins, comps, "
                                             "growth rates) it is the difference in percentage points."},
                "driver": {"type": "string"},
                "source_ids": {"type": "array", "items": {"type": "string"}},
                "consensus_basis": {"type": "string", "enum": CONSENSUS_BASES,
                                    "description": "Where the CONSENSUS number comes from. A number you derived "
                                                   "yourself (own reverse DCF or model) is reverse_dcf_or_own_model "
                                                   "and does not count as the street's view."},
            },
            "required": ["metric", "period", "consensus", "ours", "unit", "delta_pct", "driver", "source_ids"],
            "additionalProperties": False}},
        "catalysts": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "event": {"type": "string"}, "date": {"type": "string", "description": "YYYY-MM-DD (estimate allowed, say so in event)"},
                "hard": {"type": "boolean"}, "what_we_expect": {"type": "string"},
                "source_ids": {"type": "array", "items": {"type": "string"}},
                "tests": {"type": "string",
                          "description": "Which thesis variable this event measures, and the reading that confirms "
                                         "or kills the thesis. An earnings date that does not test the variable is "
                                         "not a catalyst."},
            },
            "required": ["event", "date", "hard", "what_we_expect", "source_ids"], "additionalProperties": False}},
        "scenarios": {
            "type": "object",
            "properties": {"bear": _SCENARIO, "base": _SCENARIO, "bull": _SCENARIO},
            "required": ["bear", "base", "bull"], "additionalProperties": False,
        },
        "valuation": {
            "type": "object",
            "properties": {
                "method": {"type": "string"}, "why_this_method": {"type": "string"},
                "target_math": {"type": "string"}, "reverse_dcf": {"type": "string"},
                "multiple_context": {"type": "string"},
            },
            "required": ["method", "why_this_method", "target_math", "reverse_dcf", "multiple_context"],
            "additionalProperties": False,
        },
        "risks": {"type": "array", "items": {
            "type": "object",
            "properties": {"risk": {"type": "string"}, "mitigant": {"type": "string"},
                           "monitorable": {"type": "string"}, "severity": {"type": "string", "enum": ["high", "medium", "low"]}},
            "required": ["risk", "mitigant", "monitorable", "severity"], "additionalProperties": False}},
        "falsifiers": {"type": "array", "items": {
            "type": "object",
            "properties": {"statement": {"type": "string"}, "threshold": {"type": "string"}, "when": {"type": "string"}},
            "required": ["statement", "threshold", "when"], "additionalProperties": False}},
        "what_you_need_to_believe": {"type": "array", "items": {"type": "string"}},
        "original_evidence": {"type": "array", "items": {
            "type": "object",
            "properties": {"description": {"type": "string"}, "method": {"type": "string"},
                           "source_ids": {"type": "array", "items": {"type": "string"}}},
            "required": ["description", "method", "source_ids"], "additionalProperties": False}},
        "model_summary": {
            "type": "object",
            "properties": {
                "thesis_driver": {"type": "string",
                                  "description": "Must match a line_item in model.csv exactly (case-insensitive)."},
                "drivers": {"type": "array", "items": {"type": "string"}},
                "decomposition": {
                    "type": "array",
                    "description": "The TEAM move: break the headline number into separately sourced parts that "
                                   "sum to it (e.g. 17.5% growth = price 7.5 + cross-sell 5 + seats 3 + migration 2). "
                                   "Attack the total and you must attack four defensible numbers.",
                    "items": {"type": "object",
                              "properties": {"component": {"type": "string"}, "value": {"type": "number"},
                                             "unit": {"type": "string"}, "basis": {"type": "string"},
                                             "source_ids": {"type": "array", "items": {"type": "string"}}},
                              "required": ["component", "value", "unit", "basis", "source_ids"],
                              "additionalProperties": False}},
                "decomposition_total": {"type": ["number", "null"],
                                        "description": "What the components sum to; must equal the headline."},
                "sensitivities": {"type": "array", "items": {"type": "string"},
                                  "description": "The two variables the thesis depends on — not WACC and terminal growth."},
                "note": {"type": "string"}},
            "required": ["thesis_driver", "drivers", "decomposition", "decomposition_total", "sensitivities", "note"],
            "additionalProperties": False,
        },
        "market_reaction": {
            "type": "object",
            "description": "Did the market already react to the disclosure or print this thesis leans on? Run "
                           "event_reaction on its date and report the abnormal return, volume multiple and z-score. "
                           "If the stock moved hard (|z| > 2 or volume > 3x), say why the move was too small or wrong.",
            "properties": {
                "event": {"type": "string"}, "date": {"type": "string"},
                "abnormal_return_pct": {"type": ["number", "null"]},
                "volume_multiple": {"type": ["number", "null"]},
                "z_score": {"type": ["number", "null"]},
                "read": {"type": "string"},
                "source_ids": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["event", "date", "abnormal_return_pct", "volume_multiple", "z_score", "read", "source_ids"],
            "additionalProperties": False,
        },
        "positioning": {
            "type": "object",
            "description": "Who else is in this trade. A short with no borrow/crowding read is not a short.",
            "properties": {
                "short_interest_pct_float": {"type": ["number", "null"]},
                "days_to_cover": {"type": ["number", "null"]},
                "institutional_pct": {"type": ["number", "null"]},
                "crowding_read": {"type": "string"},
                "squeeze_or_borrow_risk": {"type": "string"},
                "source_ids": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["short_interest_pct_float", "days_to_cover", "institutional_pct", "crowding_read",
                         "squeeze_or_borrow_risk", "source_ids"],
            "additionalProperties": False,
        },
        "portfolio": {
            "type": "object",
            "description": "The pod-shop questions: how big, and how does it behave when the tape turns.",
            "properties": {
                "suggested_size_pct": {"type": "number"},
                "sizing_rationale": {"type": "string"},
                "factor_exposure": {"type": "string"},
                "behavior_in_risk_off": {"type": "string"},
                "add_or_cut_on_20pct_drawdown": {"type": "string"},
            },
            "required": ["suggested_size_pct", "sizing_rationale", "factor_exposure", "behavior_in_risk_off",
                         "add_or_cut_on_20pct_drawdown"],
            "additionalProperties": False,
        },
        "legwork_residual": {"type": "array", "items": {
            "type": "object",
            "properties": {"variable": {"type": "string"}, "who_sees_it_first": {"type": "string"},
                           "question": {"type": "string"}},
            "required": ["variable", "who_sees_it_first", "question"], "additionalProperties": False}},
        "costs": {
            "type": "object",
            "description": "Carry over the horizon. A short pays the dividend and the borrow fee; a long receives the "
                           "dividend. Returns are shown gross and net of these.",
            "properties": {
                "dividend_yield_pct": {"type": ["number", "null"], "description": "Annual %, e.g. 2.5"},
                "borrow_fee_pct": {"type": ["number", "null"],
                                   "description": "Annual % for shorts; null when not verifiable from a public source"},
                "note": {"type": "string"},
                "source_ids": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["dividend_yield_pct", "borrow_fee_pct", "note", "source_ids"], "additionalProperties": False,
        },
        "panels": {
            "type": "array",
            "description": "Every cross-sectional comparison the pitch makes ('last of 10 peers', 'median of 9'). List "
                           "the full set you tried, what was included, and why anything was excluded. A comparison "
                           "whose set was trimmed after seeing results is cherry-picked.",
            "items": {"type": "object",
                      "properties": {"claim": {"type": "string"},
                                     "attempted": {"type": "array", "items": {"type": "string"}},
                                     "included": {"type": "array", "items": {"type": "string"}},
                                     "excluded": {"type": "array", "items": {
                                         "type": "object",
                                         "properties": {"name": {"type": "string"}, "reason": {"type": "string"}},
                                         "required": ["name", "reason"], "additionalProperties": False}},
                                     "source_ids": {"type": "array", "items": {"type": "string"}}},
                      "required": ["claim", "attempted", "included", "excluded", "source_ids"],
                      "additionalProperties": False}},
    },
    "required": ["ticker", "company", "direction", "as_of", "price", "price_source_id", "market_cap_usd",
                 "horizon_months", "target_price", "thesis_title", "thesis_sentence", "spine", "archetype",
                 "why_mispricing_exists", "consensus", "pillars", "variant_table", "catalysts", "scenarios",
                 "valuation", "risks", "falsifiers", "what_you_need_to_believe", "original_evidence",
                 "model_summary", "positioning", "portfolio", "legwork_residual"],
    "additionalProperties": False,
}


# ---------------------------------------------------------------------------
# Structural validation (cheap, no LLM)
# ---------------------------------------------------------------------------
def _check(node, schema, path, errs, depth=0):
    t = schema.get("type")
    types = t if isinstance(t, list) else [t] if t else []
    ok_type = True
    if types:
        ok_type = any(
            (ty == "object" and isinstance(node, dict)) or (ty == "array" and isinstance(node, list))
            or (ty == "string" and isinstance(node, str)) or (ty == "number" and isinstance(node, (int, float)) and not isinstance(node, bool))
            or (ty == "integer" and isinstance(node, int) and not isinstance(node, bool))
            or (ty == "boolean" and isinstance(node, bool)) or (ty == "null" and node is None)
            for ty in types)
    if not ok_type:
        errs.append(f"{path}: expected {types}, got {type(node).__name__}")
        return
    if "enum" in schema and node not in schema["enum"]:
        errs.append(f"{path}: {node!r} not in {schema['enum']}")
    if isinstance(node, dict) and "properties" in schema:
        for k in schema.get("required", []):
            if k not in node:
                errs.append(f"{path}.{k}: missing")
        if not schema.get("additionalProperties", True):
            for k in node:
                if k not in schema["properties"]:
                    errs.append(f"{path}.{k}: unexpected field")
        for k, sub in schema["properties"].items():
            if k in node:
                _check(node[k], sub, f"{path}.{k}", errs, depth + 1)
    if isinstance(node, list) and "items" in schema:
        if len(node) < schema.get("minItems", 0):
            errs.append(f"{path}: needs at least {schema['minItems']} items")
        for i, item in enumerate(node):
            _check(item, schema["items"], f"{path}[{i}]", errs, depth + 1)


# Gates that wait for the verifier's verdicts: they cannot be judged before it runs.
SKIP_PREVERIFY = frozenset({"claims_cited", "quotes_present", "claims_verified", "claims_supported"})


def strict_schema() -> dict:
    """PITCH_SCHEMA with the v2 fields required. New pitches must carry them;
    pitches written before v2 (v1 ideas) still validate against PITCH_SCHEMA,
    so old work can be re-read, rendered and judged."""
    import copy
    sc = copy.deepcopy(PITCH_SCHEMA)
    sc["properties"]["variant_table"]["items"]["required"].append("consensus_basis")
    sc["properties"]["catalysts"]["items"]["required"].append("tests")
    sc["properties"]["consensus"]["properties"]["items"]["items"]["required"] += ["n_analysts", "as_of"]
    sc["required"] += ["market_reaction", "costs", "panels"]
    return sc


PITCH_SCHEMA_STRICT = strict_schema()


def validate(pitch: dict, strict: bool = False) -> list[str]:
    errs: list[str] = []
    _check(pitch, PITCH_SCHEMA_STRICT if strict else PITCH_SCHEMA, "pitch", errs)
    return errs


def all_claims(pitch: dict) -> list[dict]:
    """Every assertion the verifier must re-open — not just the pillars.

    The bridge table and the consensus items carry the heaviest rubric weight
    (variant perception), so they are wrapped as claims here and fact-checked
    alongside the pillar claims rather than being trusted because their
    source_ids happen to exist.
    """
    out = []
    for p in pitch.get("pillars", []):
        out.extend(p.get("claims", []))
    for r in pitch.get("variant_table", []):
        out.append({"statement": f"Consensus for {r.get('metric')} ({r.get('period')}) is "
                                 f"{r.get('consensus')} {r.get('unit')}; our estimate is {r.get('ours')} "
                                 f"{r.get('unit')}, driven by {r.get('driver')}",
                    "value": r.get("consensus"), "unit": r.get("unit", ""),
                    "source_ids": r.get("source_ids", []), "quote": "", "kind": "estimate",
                    "test_date": None, "_origin": "variant_table"})
    for it in pitch.get("consensus", {}).get("items", []):
        out.append({"statement": f"Consensus {it.get('metric')} = {it.get('value')} {it.get('unit')}. "
                                 f"{it.get('note', '')}",
                    "value": it.get("value"), "unit": it.get("unit", ""),
                    "source_ids": it.get("source_ids", []), "quote": "", "kind": "fact",
                    "test_date": None, "_origin": "consensus"})
    # v2 (10-01): the decomposition parts and the positioning numbers carry real
    # weight (the TEAM move; the crowding read) and were never fact-checked.
    # Appended last so earlier claim indexes do not move.
    for c in (pitch.get("model_summary") or {}).get("decomposition") or []:
        if c.get("source_ids"):
            out.append({"statement": f"Component '{c.get('component')}' = {c.get('value')} {c.get('unit')}. "
                                     f"Basis: {c.get('basis')}",
                        "value": c.get("value"), "unit": c.get("unit", ""),
                        "source_ids": c.get("source_ids", []), "quote": "", "kind": "estimate",
                        "test_date": None, "_origin": "decomposition"})
    pos = pitch.get("positioning") or {}
    bits = []
    for key, label in (("short_interest_pct_float", "short interest, % of float"), ("days_to_cover", "days to cover"),
                       ("institutional_pct", "institutional ownership, %")):
        if isinstance(pos.get(key), (int, float)):
            bits.append(f"{label} {pos[key]}")
    if bits and pos.get("source_ids"):
        out.append({"statement": "Positioning: " + "; ".join(bits), "value": None, "unit": "",
                    "source_ids": pos.get("source_ids", []), "quote": "", "kind": "fact",
                    "test_date": None, "_origin": "positioning"})
    return out


def pillar_claims(pitch: dict) -> list[dict]:
    out = []
    for p in pitch.get("pillars", []):
        out.extend(p.get("claims", []))
    return out


def all_source_ids(pitch: dict) -> set[str]:
    ids: set[str] = set()
    ids.add(pitch.get("price_source_id", ""))
    for c in all_claims(pitch):
        ids.update(c.get("source_ids", []))
    for it in pitch.get("consensus", {}).get("items", []):
        ids.update(it.get("source_ids", []))
    for r in pitch.get("variant_table", []):
        ids.update(r.get("source_ids", []))
    for c in pitch.get("catalysts", []):
        ids.update(c.get("source_ids", []))
    for o in pitch.get("original_evidence", []):
        ids.update(o.get("source_ids", []))
    ids.discard("")
    return ids


# ---------------------------------------------------------------------------
# Hard gates
# ---------------------------------------------------------------------------
def _parse_date(s: str) -> date | None:
    try:
        return date.fromisoformat(s[:10])
    except (ValueError, TypeError, AttributeError):
        return None


def model_ok(model_csv: str | None) -> tuple[bool, str]:
    if not model_csv or not model_csv.strip():
        return False, "model.csv missing"
    try:
        rows = list(csv.reader(io.StringIO(model_csv)))
    except csv.Error as e:
        return False, f"model.csv unparseable: {e}"
    if len(rows) < 9:
        return False, "model.csv has fewer than 8 data rows"
    header = [h.strip().lower() for h in rows[0]]
    if not header or "line_item" not in header[0]:
        return False, "model.csv first column must be line_item"
    for tag in ("base", "bull", "bear"):
        if not any(tag in h for h in header):
            return False, f"model.csv needs a column containing '{tag}'"
    if not any("source" in h or "assumption" in h for h in header):
        return False, "model.csv needs a source_or_assumption column"
    return True, f"{len(rows) - 1} rows"


# ---------------------------------------------------------------------------
# Model consistency: recompute the EPS chain in model.csv. The 2026 audit found
# printed rows that their own inputs do not produce (DKS bear EPS 13.63 printed,
# 13.95 from its own pretax, tax rate and share count; PSN FY26 EPS). A judge
# reading the memo cannot see that; arithmetic is checked here instead.
# ---------------------------------------------------------------------------
_ROW_ALIASES = {
    "revenue": ("revenue", "net revenue", "total revenue", "net sales", "sales", "revenues"),
    "pretax": ("pretax income", "pre-tax income", "income before taxes", "income before tax", "ebt", "pretax"),
    "tax_rate": ("tax rate", "effective tax rate", "tax_rate"),
    "net_income": ("net income", "net income to common", "net income attributable", "net_income", "ni"),
    "shares": ("diluted shares", "shares", "diluted share count", "shares diluted", "weighted diluted shares",
               "diluted_shares", "share count"),
    "eps": ("eps", "diluted eps", "eps diluted", "adjusted eps", "adj eps", "eps (diluted)"),
}


def _norm(s: str) -> str:
    return " ".join("".join(c.lower() if c.isalnum() or c in "-()" else " " for c in (s or "")).split())


def _num(x) -> float | None:
    s = str(x or "").strip().replace(",", "").replace("$", "")
    pct = s.endswith("%")
    s = s.rstrip("%").strip()
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    try:
        v = float(s)
    except ValueError:
        return None
    return v / 100.0 if pct else v


def model_rows(model_csv: str | None) -> tuple[list[str], dict[str, list]]:
    """(header, {canonical row name: cells}) for the rows the checker knows."""
    try:
        rows = list(csv.reader(io.StringIO(model_csv or "")))
    except csv.Error:
        return [], {}
    if not rows:
        return [], {}
    header = [h.strip().lower() for h in rows[0]]
    found: dict[str, list] = {}
    for r in rows[1:]:
        if not r:
            continue
        name = _norm(r[0])
        for canon, aliases in _ROW_ALIASES.items():
            if canon not in found and (name in aliases or name.replace("_", " ") in aliases):
                found[canon] = r
    return header, found


def model_consistency(model_csv: str | None, tol: float = 0.02) -> tuple[bool, str]:
    """Recompute NI = pretax x (1 - tax) and EPS = NI / shares per numeric column."""
    header, f = model_rows(model_csv)
    if not header:
        return False, "model.csv missing or unparseable"
    need = [k for k in ("net_income", "shares", "eps") if k not in f]
    if need:
        return False, (f"model.csv must carry the EPS chain as rows named net_income, diluted_shares and eps "
                       f"(missing: {need}); add pretax_income and tax_rate rows so the net income is checkable")
    bad, checked = [], 0
    for j in range(1, len(header)):
        if not any(t in header[j] for t in ("base", "bull", "bear", "fy", "20", "q")):
            continue

        def cell(k):
            r = f.get(k)
            return _num(r[j]) if r is not None and j < len(r) else None
        ni, sh, eps = cell("net_income"), cell("shares"), cell("eps")
        if ni is not None and sh and eps is not None:
            checked += 1
            calc = ni / sh
            if abs(calc - eps) > max(0.02, abs(eps) * tol):
                bad.append(f"{header[j]}: eps {eps} vs net_income/shares {calc:.2f}")
        pt, tr = cell("pretax"), cell("tax_rate")
        if pt is not None and tr is not None and ni is not None:
            rate = tr if tr <= 1 else tr / 100.0
            calc = pt * (1 - rate)
            checked += 1
            if abs(calc - ni) > max(0.5, abs(ni) * tol):
                bad.append(f"{header[j]}: net_income {ni} vs pretax x (1 - tax) {calc:.1f}")
    if not checked:
        return False, "no column had net_income, shares and eps all numeric; the EPS chain cannot be checked"
    return (not bad, f"{checked} checks; mismatches: {bad[:4]}" if bad else f"{checked} recomputations agree within {tol:.0%}")


# Words that mark a cross-sectional claim ("last of 10 merchants", "median of 9 peers").
_PANEL_RE = re.compile(r"\b(last|first|worst|best|bottom|top|median|lowest|highest|weakest|strongest|average)\b"
                       r"[^.]{0,40}?\b(of|among|across)\s+(\d{1,3}|all|the)\b", re.I)


def panel_claims(pitch: dict) -> list[str]:
    out = []
    texts = [pitch.get("thesis_title", ""), pitch.get("thesis_sentence", "")]
    for p in pitch.get("pillars", []):
        texts += [p.get("title", ""), p.get("argument", "")] + [c.get("statement", "") for c in p.get("claims", [])]
    for t in texts:
        if t and _PANEL_RE.search(t):
            out.append(t)
    return out


_STOP = frozenset(("total revenue sales growth margin percent income earnings price rate year quarter "
                   "annual yearly segment company net gross per the and for").split())


def memo_word_count(pitch: dict) -> int:
    """Words a reader would count in the rendered memo: provenance brackets
    ([kind; source ids]), the over-budget note and table rules are not prose."""
    import re
    m = render_memo(pitch)
    m = re.sub(r"_\[[^\]]*\]_", "", m)
    m = re.sub(r"\|[-:| ]+\|", "", m)
    return len(m.split())


def scenario_math(pitch: dict) -> dict:
    """Probability-weighted return, gross and net of carry, reward/risk. One
    implementation for the gates, the memo and the website."""
    price = float(pitch["price"])
    d = pitch["direction"]
    sc = pitch["scenarios"]
    up = (lambda p: (p / price - 1)) if d == "long" else (lambda p: (1 - p / price))
    pw = sum(sc[k]["probability"] * up(sc[k]["price"]) for k in ("bear", "base", "bull"))
    hm = max(1, int(pitch.get("horizon_months") or 12))
    costs = pitch.get("costs") or {}
    div = float(costs.get("dividend_yield_pct") or 0) / 100.0
    borrow = float(costs.get("borrow_fee_pct") or 0) / 100.0
    carry = (div if d == "long" else -(div + borrow)) * hm / 12.0
    downside = abs(up(sc["bear"]["price"]))
    net = pw + carry
    return {"pw_gross": pw, "carry": carry, "pw_net": net, "downside": downside,
            "reward_risk": (net / downside) if downside > 0 else 99.0,
            "base_return": up(sc["base"]["price"]), "bear_return": up(sc["bear"]["price"]),
            "bull_return": up(sc["bull"]["price"]),
            "borrow_known": d == "long" or costs.get("borrow_fee_pct") is not None}


def hard_gates(pitch: dict, cache_has, model_csv: str | None, today: date | None = None,
               surviving_claims: list[dict] | None = None,
               shares_outstanding: float | None = None,
               live_price: float | None = None,
               cache_kind=None,
               quote_mcap: float | None = None) -> dict[str, tuple[bool, str]]:
    """Returns {gate: (passed, reason)}. `cache_has(sid)->bool`. If
    surviving_claims is given (post-verifier), citation gates use it.
    shares_outstanding (SEC, from the caller) turns on the mandate's
    market-cap gate, recomputed as the pitch's cited price x SEC shares, and
    `quote_mcap` (a quote source's market cap) cross-checks it.
    `cache_kind(sid)->str` lets the gates tell third-party sources from the
    pitch's own output; without it those gates pass unchecked."""
    import config
    M = config.MANDATE
    today = today or date.today()
    g: dict[str, tuple[bool, str]] = {}
    errs = validate(pitch)
    g["schema_valid"] = (not errs, "; ".join(errs[:8]) or "ok")
    if errs:
        return g

    d = pitch["direction"]
    price = pitch["price"]
    g["price_cited"] = (price > 0 and cache_has(pitch["price_source_id"]),
                        "price must be >0 and price_source_id must be a cached source")
    if price <= 0:
        return g          # every downstream gate divides by price

    # Mandate eligibility. Market cap is never taken from the pitch's own
    # market_cap_usd field.
    hm = int(pitch["horizon_months"])
    g["horizon_in_mandate"] = (M.horizon_min <= hm <= M.horizon_max,
                               f"horizon_months={hm}; mandate '{M.name}' allows {M.horizon_min}-{M.horizon_max}")
    if d not in M.directions:
        g["direction_allowed"] = (False, f"mandate '{M.name}' allows {list(M.directions)} only")
    if shares_outstanding is not None and (M.mcap_min_usd or M.mcap_max_usd):
        mcap = price * float(shares_outstanding)
        ok = (mcap >= (M.mcap_min_usd or 0)) and (M.mcap_max_usd is None or mcap <= M.mcap_max_usd * 1.25)
        g["mcap_eligible"] = (ok, f"price ${price:.2f} x {shares_outstanding / 1e6:.1f}M SEC shares = ${mcap / 1e9:.2f}B "
                                  f"(mandate band ${(M.mcap_min_usd or 0) / 1e9:.1f}B-"
                                  + (f"${M.mcap_max_usd / 1e9:.0f}B" if M.mcap_max_usd else "no cap") + ")")
    if shares_outstanding is not None and quote_mcap:
        mcap = price * float(shares_outstanding)
        gap = abs(mcap / quote_mcap - 1)
        g["mcap_crosscheck"] = (gap <= config.MCAP_CROSSCHECK_MAX_GAP,
                                f"SEC-shares market cap ${mcap / 1e9:.2f}B vs quote-source ${quote_mcap / 1e9:.2f}B "
                                f"({gap:.0%} apart; need <= {config.MCAP_CROSSCHECK_MAX_GAP:.0%}). A large gap usually "
                                "means a stale share count across a split or a large buyback/issuance")

    items = [i for i in pitch["consensus"]["items"] if isinstance(i.get("value"), (int, float))
             and i.get("source_ids") and all(cache_has(s) for s in i["source_ids"])]
    g["consensus_stated"] = (len(items) >= 2 and len(pitch["consensus"]["narrative"]) >= 120,
                             f"{len(items)} numeric, cited consensus items; narrative {len(pitch['consensus']['narrative'])} chars (need >=2 and >=120)")
    # Consensus depth. An "n=2" figure presented as "the Street" (FTAI, 2026)
    # misleads a reader about how much disagreement there is to exploit.
    thin_unlabelled = []
    undisclosed = []
    for it in pitch["consensus"]["items"]:
        n = it.get("n_analysts")
        if "n_analysts" not in it:
            undisclosed.append(it.get("metric"))
        elif isinstance(n, int) and n < config.MIN_CONSENSUS_ANALYSTS and "thin" not in (it.get("note") or "").lower():
            thin_unlabelled.append(f"{it.get('metric')} (n={n})")
    g["consensus_depth_disclosed"] = (not thin_unlabelled and not undisclosed,
                                      f"consensus items missing n_analysts: {undisclosed[:3]}; thin (<"
                                      f"{config.MIN_CONSENSUS_ANALYSTS}) and not labelled 'thin': {thin_unlabelled[:3]}")

    # The bridge table carries the heaviest weight, so nothing in it is taken
    # on trust: the delta is recomputed (percentage points for percent metrics,
    # percent change for amounts) and a stated delta that disagrees fails.
    vt = [r for r in pitch["variant_table"] if isinstance(r.get("consensus"), (int, float))]
    bad_math, big = [], []
    for r in vt:
        true_delta, kind_d = bridge_delta(r.get("consensus"), r.get("ours"), r.get("unit"))
        stated = r.get("delta_pct")
        if true_delta is not None:
            tol = 0.25 if kind_d == "pp" else max(1.0, abs(true_delta) * 0.1)
            if stated is None or abs(float(stated) - true_delta) > tol:
                bad_math.append(f"{r.get('metric')}: stated {stated}, computed {true_delta:.1f}"
                                + ("pp" if kind_d == "pp" else "%"))
            if (kind_d == "pp" and abs(true_delta) >= 1.0) or (kind_d == "pct" and abs(true_delta) >= 5):
                big.append(r)
    cited_vt = [r for r in vt if r.get("source_ids") and all(cache_has(s) for s in r["source_ids"])]
    g["variant_quantified"] = (len(vt) >= 2 and len(big) >= 1 and not bad_math and len(cited_vt) == len(vt),
                               f"{len(vt)} rows with numeric consensus, {len(big)} that differ materially "
                               f"(>=5% for amounts, >=1pp for percentages), {len(cited_vt)}/{len(vt)} cited"
                               + (f"; ARITHMETIC MISMATCH -> {bad_math[:3]}" if bad_math else ""))

    horizon_end = today + timedelta(days=31 * int(pitch["horizon_months"]))
    hard = [c for c in pitch["catalysts"] if c.get("hard") and (_parse_date(c.get("date", "")) or date.max) <= horizon_end
            and (_parse_date(c.get("date", "")) or date.min) >= today]
    g["hard_catalyst_in_horizon"] = (len(hard) >= 1, f"{len(hard)} hard catalysts dated within {pitch['horizon_months']} months")

    sc = pitch["scenarios"]
    probs = sum(sc[k]["probability"] for k in ("bear", "base", "bull"))
    up = lambda p: (p / price - 1) if d == "long" else (1 - p / price)  # noqa: E731
    ordered = (sc["bear"]["price"] < price < sc["bull"]["price"] and up(sc["base"]["price"]) > 0) if d == "long" \
        else (sc["bull"]["price"] < price < sc["bear"]["price"] and up(sc["base"]["price"]) > 0)
    sm = scenario_math(pitch)
    pw, downside = sm["pw_net"], sm["downside"]
    skew = (up(sc["base"]["price"]) / downside) if downside > 0 else 99.0
    # One adverse-case floor for both directions (2026 audit: a 7% floor for
    # shorts vs 12% for longs made shorts easier to pass, and 13 of 17 ranked
    # ideas were shorts). A skew ceiling catches a decorative bear.
    min_downside = 0.08
    g["scenarios_complete"] = (abs(probs - 1) <= 0.02 and ordered and skew <= 6.0 and downside >= min_downside,
                               f"probs sum {probs:.2f}; ordered={ordered}; base/bear skew {skew:.1f}x (need <=6.0); "
                               f"adverse case {downside:.1%} (need >={min_downside:.0%}). Required order: "
                               + ("bear < price < bull" if d == "long" else
                                  "bull < price < bear (a SHORT's bear case is a HIGHER price)"))
    # Honest odds. The bear case must carry real weight and the trade must pay
    # for its risk. No fixed return floor by default: a floor makes the writer
    # tune probabilities to clear it (most 2026 pitches landed at +19-24%
    # against a 20% gate, and one printed +21% where its own notes said +4-7%).
    bp = sc["bear"]["probability"]
    g["bear_probability_real"] = (bp >= M.min_bear_probability,
                                  f"bear-case probability {bp:.0%} (need >= {M.min_bear_probability:.0%})")
    g["reward_risk"] = (pw > 0 and sm["reward_risk"] >= M.min_reward_risk,
                        f"probability-weighted return net of carry {pw:+.1%} (gross {sm['pw_gross']:+.1%}, carry "
                        f"{sm['carry']:+.1%}); bear loss {downside:.1%}; reward/risk {sm['reward_risk']:.2f} "
                        f"(need > 0 and >= {M.min_reward_risk:.2f})")
    if M.min_expected_return is not None:
        g["expected_return_min"] = (pw >= M.min_expected_return,
                                    f"probability-weighted return net of carry {pw:+.1%} "
                                    f"(mandate '{M.name}' needs >= {M.min_expected_return:.0%})")
    if "costs" in pitch:
        g["carry_disclosed"] = (pitch["costs"].get("dividend_yield_pct") is not None
                                and len((pitch["costs"].get("note") or "").strip()) >= 15,
                                "state the dividend yield (0 if none) and, for a short, the borrow fee or why it "
                                "could not be verified")
    # A stale tick inflates the upside (GTLB quoted a two-day-old price). The
    # price must be recent and, when the caller supplies a live quote, close to it.
    as_of = _parse_date(pitch.get("as_of", ""))
    age = (today - as_of).days if as_of else None
    live_gap = abs(price / live_price - 1) if live_price else None
    g["price_fresh"] = (age is not None and 0 <= age <= config.MAX_PRICE_AGE_DAYS
                        and (live_gap is None or live_gap <= config.MAX_PRICE_GAP),
                        f"as_of {pitch.get('as_of')} ({age} days old; need <= {config.MAX_PRICE_AGE_DAYS})"
                        + (f"; price {price:.2f} vs live {live_price:.2f} ({live_gap:.1%} apart; need <= "
                           f"{config.MAX_PRICE_GAP:.0%})" if live_price else ""))
    # The target must be the base case, not a fourth number invented for the
    # headline.
    base_gap = abs(sc["base"]["price"] / pitch["target_price"] - 1) if pitch["target_price"] else 1.0
    g["target_equals_base"] = (base_gap <= 0.02,
                               f"target {pitch['target_price']:.2f} vs base scenario {sc['base']['price']:.2f} "
                               f"({base_gap:.1%} apart; must be within 2%)")

    claims = surviving_claims if surviving_claims is not None else all_claims(pitch)
    claims = [c for c in claims if c.get("_origin") is None]      # pillar claims only
    cited = [c for c in claims if c.get("source_ids") and all(cache_has(s) for s in c["source_ids"])]
    g["claims_cited"] = (len(cited) >= 8 and len(cited) == len(claims),
                         f"{len(cited)}/{len(claims)} claims fully cited from cache (need all, and >=8)")
    quoted = [c for c in claims if len((c.get("quote") or "").strip()) >= 20]
    g["quotes_present"] = (len(claims) > 0 and len(quoted) / max(1, len(claims)) >= 0.6,
                           f"{len(quoted)}/{len(claims)} claims carry a verbatim quote (need >=60%)")
    g["pillars_2_to_4"] = (2 <= len(pitch["pillars"]) <= 4, f"{len(pitch['pillars'])} pillars")

    # Action titles. PITCH-CRAFT calls this the single change that improves more
    # student decks than any other, and it is the measurable difference between
    # CROX (1st, zero topic titles) and DRVN (3rd, four of them before any
    # argument). A title must assert something, not name a subject.
    titles = [pitch["thesis_title"]] + [p["title"] for p in pitch["pillars"]]
    topicish = [t for t in titles if _is_topic_title(t)]
    assertive = [t for t in titles if _has_number(t) or _has_verb(t)]
    g["action_titles"] = (not topicish and len(assertive) == len(titles),
                          f"{len(topicish)} topic-style titles; {len(assertive)}/{len(titles)} assert something. "
                          f"Titles must be claims ('Share loss is one carrier, not a franchise break'), "
                          f"never topics ('Industry Overview')"
                          + (f" -> offending: {topicish[:2]}" if topicish else ""))

    risks = [r for r in pitch["risks"] if len(r.get("mitigant", "")) > 15 and len(r.get("monitorable", "")) > 10]
    g["risks_mitigated"] = (len(risks) >= 2, f"{len(risks)} risks with mitigant+monitorable (need >=2)")
    g["falsifiers"] = (len(pitch["falsifiers"]) >= 2, f"{len(pitch['falsifiers'])} falsifiers (need >=2)")
    g["why_mispricing_exists"] = (len(pitch["why_mispricing_exists"]) >= 25, "one structural clause required")
    oe = [o for o in pitch["original_evidence"] if o.get("source_ids") and all(cache_has(s) for s in o["source_ids"])]
    g["original_evidence"] = (len(oe) >= 1, f"{len(oe)} original-evidence items with cached sources (need >=1)")
    ok, why = model_ok(model_csv)
    g["model_present"] = (ok, why)
    if ok:
        g["model_consistent"] = model_consistency(model_csv)
        # The scenario prices in the pitch must be the model's, if the model prints them.
        header, rows = model_rows(model_csv)
        pt_row = None
        try:
            for r in csv.reader(io.StringIO(model_csv)):
                if r and _norm(r[0]) in ("price target", "implied price", "target price", "price per share",
                                         "implied share price", "value per share"):
                    pt_row = r
        except csv.Error:
            pt_row = None
        if pt_row is not None:
            mism = []
            for k in ("bear", "base", "bull"):
                cols = [j for j, h in enumerate(header) if h == k or h.endswith(k)]
                if cols and cols[-1] < len(pt_row):
                    v = _num(pt_row[cols[-1]])
                    if v and abs(v / sc[k]["price"] - 1) > 0.02:
                        mism.append(f"{k}: model {v} vs pitch {sc[k]['price']}")
            g["model_matches_scenarios"] = (not mism, f"scenario prices vs model.csv price row: {mism or 'agree'}")
    # Exact line-item match, not a first-word substring: "Gross margin per
    # credit" must not pass on any CSV that happens to contain "gross".
    driver = (pitch["model_summary"]["thesis_driver"] or "").strip().lower()
    line_items = []
    if model_csv:
        try:
            line_items = [(r[0] or "").strip().lower() for r in csv.reader(io.StringIO(model_csv)) if r]
        except csv.Error:
            line_items = []
    g["thesis_driver_in_model"] = (ok and bool(driver) and driver in line_items,
                                   f"thesis_driver {driver!r} must equal a line_item in model.csv "
                                   f"(found: {line_items[1:6]})")
    # The decomposition must actually add up.
    dec = pitch["model_summary"]["decomposition"]
    dec_sum = sum(c["value"] for c in dec) if dec else None
    total = pitch["model_summary"]["decomposition_total"]
    dec_ok = (len(dec) >= 3 and total is not None and dec_sum is not None
              and abs(dec_sum - total) <= max(0.2, abs(total) * 0.02)
              and all(c.get("source_ids") and all(cache_has(s) for s in c["source_ids"]) for c in dec))
    g["decomposition_adds_up"] = (dec_ok, f"{len(dec)} components summing to {dec_sum} vs stated {total}; "
                                          "need >=3 separately sourced parts that sum to the headline")
    g["sensitivities_named"] = (len(pitch["model_summary"]["sensitivities"]) >= 2,
                                "name the two variables the thesis depends on")

    pos = pitch["positioning"]
    pos_cited = pos.get("source_ids") and all(cache_has(s) for s in pos["source_ids"])
    g["positioning_evidenced"] = (bool(pos_cited) and len(pos["crowding_read"]) >= 40
                                  and (d == "long" or len(pos["squeeze_or_borrow_risk"]) >= 40),
                                  "crowding read must be cited; a short additionally needs a borrow/squeeze read")
    pf = pitch["portfolio"]
    g["sizing_and_factor"] = (pf["suggested_size_pct"] > 0 and len(pf["factor_exposure"]) >= 30
                              and len(pf["add_or_cut_on_20pct_drawdown"]) >= 30,
                              "size, factor exposure, and the add-or-cut answer are pod-shop table stakes")

    # Contrarianism is a difference in the *driver*, not an extreme target
    # price. The test is whether the bridge disagrees with the street on an
    # operating number, verified above, and whether the pitch says which
    # specific belief it is breaking.
    ctp = pitch["consensus"]["consensus_target_price"]
    target_gap = abs(pitch["target_price"] / ctp - 1) if isinstance(ctp, (int, float)) and ctp > 0 else None
    driver_disagreement = len(big) >= 1
    names_belief = len(pitch["spine"]["what_is_priced_in"]) >= 120 and len(pitch["spine"]["why_it_is_wrong"]) >= 150
    g["contrarian"] = (driver_disagreement and names_belief,
                       f"{len(big)} bridge rows disagree with consensus by >=5% (computed); "
                       f"belief named={names_belief}"
                       + (f"; target sits {target_gap:.0%} from the consensus target" if target_gap is not None else ""))
    g["legwork_residual"] = (len(pitch["legwork_residual"]) >= 1, "list what a phone call could still add")

    # ---- v2 (10-01) quality gates: the open gaps from the 09-29 audit ----------
    import re
    kind = cache_kind or (lambda s: None)

    # 1. The bridge must disagree with the STREET. A row whose "consensus" is the
    #    pitch's own reverse DCF or model (the GTLB loophole) is not a variant view.
    ext_big = []
    for r in vt:
        try:
            td = 100.0 * (float(r["ours"]) / float(r["consensus"]) - 1.0) if r["consensus"] else None
        except (TypeError, ValueError, ZeroDivisionError):
            td = None
        if td is None or abs(td) < 5 or r.get("consensus_basis") not in EXTERNAL_BASES:
            continue
        if cache_kind is None or any(str(kind(s) or "").startswith(EXTERNAL_KINDS) for s in r.get("source_ids", [])):
            ext_big.append(r)
    g["bridge_external_basis"] = (len(ext_big) >= 1,
                                  f"{len(ext_big)} bridge rows differ >=5% from an EXTERNAL consensus "
                                  "(consensus_basis street_estimates / company_guidance / derived_from_street, "
                                  "citing a third-party source). A row whose consensus is your own reverse DCF or "
                                  "model does not count")

    # 2. A catalyst must test the thesis variable, not just fall on a calendar date.
    driver_words = set(re.findall(r"[a-z]{4,}", (pitch["model_summary"]["thesis_driver"] or "").lower())) - _STOP

    def _tests_variable(c: dict) -> bool:
        t = (c.get("tests") or "").strip()
        if len(t) < 30:
            return False
        if not driver_words:
            return True
        text = " ".join([c.get("event", ""), t, c.get("what_we_expect", "")]).lower()
        return bool(driver_words & set(re.findall(r"[a-z]{4,}", text)))
    testing = [c for c in hard if _tests_variable(c)]
    g["catalyst_tests_thesis"] = (len(testing) >= 1,
                                  f"{len(testing)} hard in-horizon catalysts state what they test (>=30 chars in "
                                  f"`tests`) and mention the thesis driver {sorted(driver_words)[:4]}; a bare "
                                  "earnings date does not count")

    # 2b. A 12-month thesis that resolves entirely on one print in the next two
    #     months is a trade on one event: it needs a path after that.
    if int(pitch["horizon_months"]) >= 6:
        later = [c for c in pitch["catalysts"] if (_parse_date(c.get("date", "")) or date.min) > today + timedelta(days=75)]
        g["catalyst_path"] = (len(later) >= 1,
                              f"{len(later)} catalysts dated more than 75 days out; a {pitch['horizon_months']}-month "
                              "thesis needs at least one beyond the next print")

    # 2c. Cross-sectional claims must disclose the full panel (the DKS "last of
    #     10 merchants" claim dropped LULU at 77.8 after a batch fetch failed).
    pc = panel_claims(pitch)
    if pc:
        panels = pitch.get("panels") or []
        ok_p = [p for p in panels if p.get("attempted") and p.get("included")
                and set(p["attempted"]) <= set(p["included"]) | {e.get("name") for e in p.get("excluded", [])}
                and all(len((e.get("reason") or "").strip()) >= 10 for e in p.get("excluded", []))]
        g["panel_disclosed"] = (bool(panels) and len(ok_p) == len(panels),
                                f"{len(pc)} cross-sectional claims (e.g. {pc[0][:80]!r}); {len(ok_p)} panels list every "
                                "attempted member as included or excluded-with-reason")

    # 3. Dates that already happened are not catalysts.
    bad_dates = [str(c.get("event", ""))[:40] for c in pitch["catalysts"]
                 if _parse_date(c.get("date", "")) is None
                 or (as_of is not None and _parse_date(c["date"]) < as_of)]
    g["catalyst_dates_valid"] = (not bad_dates, f"catalysts with an unparseable date or one before as_of: {bad_dates[:3]}")

    # 4. Did the market already react? (program.md has always told the writer to check.)
    mr = pitch.get("market_reaction") or {}
    mr_ok = (len((mr.get("read") or "").strip()) >= 40 and bool(mr.get("source_ids"))
             and (cache_kind is None or any(kind(s) == "market:event_reaction" for s in mr["source_ids"])))
    g["market_reaction_checked"] = (mr_ok, "market_reaction needs a `read` (>=40 chars) citing an event_reaction "
                                           "result (kind market:event_reaction) for the disclosure the thesis leans on")

    # 5. The memo fits the mandate's word cap (counted on the full memo a reader sees).
    if M.memo_max_words:
        try:
            words = memo_word_count(pitch)
        except Exception:  # noqa: BLE001  (a render error is reported by the schema gate, not here)
            words = 0
        g["memo_within_cap"] = (words <= M.memo_max_words,
                                f"memo is {words} words; mandate '{M.name}' caps it at {M.memo_max_words}. "
                                "Cut claims and long narrative fields, not evidence classes")
    return g


def gates_passed(g: dict[str, tuple[bool, str]]) -> bool:
    return all(v[0] for v in g.values())


# ---------------------------------------------------------------------------
# Renderers
# ---------------------------------------------------------------------------
def _pct(x: float) -> str:
    return f"{x:+.0%}"


def _fit(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n - 1].rsplit(" ", 1)[0] + "\u2026"


def render_memo(pitch: dict, cache_meta=None, max_words: int | None = None, full: bool = False) -> str:
    """The memo. Everything the gates enforce is printed: there is no point
    gating on positioning, sizing or a driver decomposition if the reader never
    sees them.

    full=True prints every field untruncated. The judge and the red team read
    the full memo (the 2026 audit found the judge scoring a view cut to 170-320
    characters per field and 6 claims per pillar); the short view is for people
    skimming.
    """
    import config
    max_words = max_words or config.MEMO_MAX_WORDS
    fit = (lambda t, n: " ".join((t or "").split())) if full else _fit
    p = pitch
    d = p["direction"].upper()
    px, tp = p["price"], p["target_price"]
    up = (tp / px - 1) if p["direction"] == "long" else (1 - tp / px)
    sc = p["scenarios"]

    def sret(k):
        v = sc[k]["price"]
        return (v / px - 1) if p["direction"] == "long" else (1 - v / px)

    sm = scenario_math(p)
    L = []
    L.append(f"# {p['ticker']} \u2014 {d} \u2014 {p['thesis_title']}")
    L.append("")
    cap = ("$%.1fbn" % (p["market_cap_usd"] / 1e9)) if p.get("market_cap_usd") else "n/a"
    L.append(f"**{p['company']}** \u00b7 {d} \u00b7 ${px:,.2f} ({p['as_of']}) \u00b7 Target ${tp:,.2f} "
             f"({_pct(up)}) \u00b7 {p['horizon_months']}m \u00b7 Mkt cap {cap}")
    L.append(f"**Bear** ${sc['bear']['price']:,.2f} ({_pct(sret('bear'))}, p={sc['bear']['probability']:.0%}) \u00b7 "
             f"**Base** ${sc['base']['price']:,.2f} ({_pct(sret('base'))}, p={sc['base']['probability']:.0%}) \u00b7 "
             f"**Bull** ${sc['bull']['price']:,.2f} ({_pct(sret('bull'))}, p={sc['bull']['probability']:.0%})")
    carry_txt = ""
    if p.get("costs"):
        borrow = p["costs"].get("borrow_fee_pct")
        carry_txt = (f" \u00b7 carry {_pct(sm['carry'])}"
                     + (" (borrow not verified)" if p["direction"] == "short" and borrow is None else ""))
    L.append(f"**Prob-weighted {_pct(sm['pw_gross'])} gross, {_pct(sm['pw_net'])} net**{carry_txt} \u00b7 "
             f"reward/risk {sm['reward_risk']:.2f} (vs a {sm['downside']:.0%} bear loss)")
    L.append("")
    L.append(f"> {p['thesis_sentence']}")
    L.append("")
    sp = p["spine"]
    L.append(f"**Priced in.** {fit(sp['what_is_priced_in'], 320)}  ")
    L.append(f"**Why that is wrong.** {fit(sp['why_it_is_wrong'], 320)}  ")
    L.append(f"**What closes the gap.** {fit(sp['what_closes_the_gap'], 240)}  ")
    L.append(f"**Why the mispricing exists.** {fit(p['why_mispricing_exists'], 200)} "
             f"_({', '.join(p['archetype'])})_")
    L.append("")

    L.append("## Thesis")
    for i, pl in enumerate(p["pillars"], 1):
        # The two-line header: claim, then one sentence under it. The single
        # most consistent formatting decision across the winning decks.
        L.append(f"**{i}. {pl['title']}**  ")
        L.append(f"*{fit(pl['argument'], 260)}*")
        shown = pl["claims"] if full else pl["claims"][:6]
        for c in shown:
            L.append(f"- {fit(c['statement'], 170)} _[{c['kind']}; {', '.join(c['source_ids'])}]_")
        if len(pl["claims"]) > len(shown):
            L.append(f"- _…{len(pl['claims']) - 6} further claims in pitch.json_")
        L.append("")

    L.append("## Our numbers vs the street")
    L.append(f"{fit(p['consensus']['narrative'], 360)}  ")
    L.append(f"_Consensus derived from: {fit(p['consensus']['how_derived'], 120)}_")
    L.append("")
    depth = []
    for it in p["consensus"]["items"]:
        n = it.get("n_analysts")
        if isinstance(n, int):
            depth.append(f"{it['metric']} n={n}" + (" (thin)" if n < config.MIN_CONSENSUS_ANALYSTS else ""))
    if depth:
        L.append(f"_Analyst counts: {'; '.join(depth[:6])}_")
    L.append("")
    L.append("| Metric | Period | Consensus | Ours | \u0394 | Basis | Driver |")
    L.append("|---|---|---:|---:|---:|---|---|")
    for r in p["variant_table"]:
        cons = "n/a" if r["consensus"] is None else f"{r['consensus']:,.2f}"
        dv, kd = bridge_delta(r.get("consensus"), r.get("ours"), r.get("unit"))
        dl = "" if dv is None else (f"{dv:+.1f}pp" if kd == "pp" else f"{dv:+.1f}%")
        L.append(f"| {r['metric']} | {r['period']} | {cons} | {r['ours']:,.2f} {r['unit']} | {dl} "
                 f"| {r.get('consensus_basis', '')} | {fit(r['driver'], 70)} |")
    ms = p["model_summary"]
    if ms.get("decomposition"):
        parts = " + ".join(f"{c['component']} {c['value']}{c['unit']}" for c in ms["decomposition"])
        L.append("")
        L.append(f"**Decomposition of {ms['thesis_driver']}:** {parts} = **{ms['decomposition_total']}** "
                 f"\u2014 each part separately sourced.")
    for pn in p.get("panels") or []:
        ex = "; ".join(f"{e['name']} ({e['reason']})" for e in pn.get("excluded", []))
        L.append(f"_Panel for \u201c{fit(pn.get('claim', ''), 80)}\u201d: tried {len(pn.get('attempted', []))}, "
                 f"used {len(pn.get('included', []))}" + (f"; excluded {ex}" if ex else "") + "_")
    L.append("")

    L.append("## Valuation and return")
    v = p["valuation"]
    L.append(f"**{v['method']}** \u2014 {fit(v['why_this_method'], 170)}  ")
    L.append(f"**Target math:** {fit(v['target_math'], 220)}  ")
    L.append(f"**What the price requires:** {fit(v['reverse_dcf'], 240)}  ")
    L.append(f"**Multiple context:** {fit(v['multiple_context'], 170)}")
    L.append("")

    L.append("## Catalysts")
    for c in p["catalysts"][:5]:
        L.append(f"- **{c['date']}** {'(hard)' if c['hard'] else '(soft)'} {fit(c['event'], 90)} "
                 f"\u2014 {fit(c['what_we_expect'], 130)}")
    L.append("")

    pos, pf = p["positioning"], p["portfolio"]
    L.append("## Positioning and sizing")
    bits = []
    if pos.get("short_interest_pct_float") is not None:
        bits.append(f"short interest {pos['short_interest_pct_float']:.1f}% of float")
    if pos.get("days_to_cover") is not None:
        bits.append(f"{pos['days_to_cover']:.1f} days to cover")
    if pos.get("institutional_pct") is not None:
        bits.append(f"{pos['institutional_pct']:.0f}% institutional")
    L.append((", ".join(bits) + ". " if bits else "") + fit(pos["crowding_read"], 200))
    if p["direction"] == "short":
        L.append(f"**Borrow / squeeze:** {fit(pos['squeeze_or_borrow_risk'], 180)}")
    L.append(f"**Size** {pf['suggested_size_pct']:.1f}% \u2014 {fit(pf['sizing_rationale'], 130)}  ")
    L.append(f"**Factor exposure:** {fit(pf['factor_exposure'], 150)}  ")
    L.append(f"**If it moves 20% against us:** {fit(pf['add_or_cut_on_20pct_drawdown'], 150)}")
    L.append("")

    L.append("## What the bears think, and our research")
    L.append("| Risk | Our research | Monitorable |")
    L.append("|---|---|---|")
    for r in p["risks"][:4]:
        L.append(f"| {fit(r['risk'], 90)} ({r['severity']}) | {fit(r['mitigant'], 150)} "
                 f"| {fit(r['monitorable'], 70)} |")
    L.append("")
    L.append("## What would change our mind")
    for f in p["falsifiers"][:4]:
        L.append(f"- {fit(f['statement'], 130)} \u2014 **{fit(f['threshold'], 60)}** by {fit(f['when'], 40)}")
    L.append("")
    L.append("## What you need to believe")
    for b in p["what_you_need_to_believe"][:5]:
        L.append(f"- {fit(b, 150)}")
    L.append("")
    L.append("## Evidence we built")
    for o in p["original_evidence"][:4]:
        L.append(f"- {fit(o['description'], 160)} _({fit(o['method'], 80)}; {', '.join(o['source_ids'][:3])})_")
    L.append("")
    L.append("## Still needs a phone call")
    for l in p["legwork_residual"][:4]:
        L.append(f"- **{fit(l['variable'], 60)}** \u2014 {fit(l['who_sees_it_first'], 60)} \u2014 "
                 f"\u201c{fit(l['question'], 110)}\u201d")

    body = "\n".join(L)
    if cache_meta:
        srcs = []
        for sid in sorted(all_source_ids(p)):
            m = cache_meta(sid) if cache_meta else None
            if m:
                srcs.append(f"`{sid}` {fit(m.get('title', ''), 60)}")
        if srcs:
            body += "\n\n**Sources.** " + " \u00b7 ".join(srcs)

    words = len(body.split())
    if words > max_words:
        body += (f"\n\n_[{words} words \u2014 over the {max_words}-word budget by "
                 f"{words - max_words}.]_")
    return body


def render_deck_outline(pitch: dict) -> str:
    """The 13-slide skeleton, and actually 13 slides.

    Each pillar gets ONE evidence slide; with four pillars the body is capped
    by folding the extra pillar's evidence into its claim slide, because a deck
    that runs past thirteen body slides cannot be delivered inside ten minutes.
    """
    p = pitch
    sc = p["scenarios"]
    n_pillars = len(p["pillars"])
    # Body = 4 setup + n_pillars*(claim + optional evidence) + 5 closing. A
    # dedicated evidence slide per pillar only fits at two pillars; beyond that
    # the evidence folds into the claim slide, because a deck that runs past
    # thirteen body slides cannot be delivered inside ten minutes.
    evidence_each = 1 if n_pillars <= 2 else 0
    out = [f"# {p['ticker']} {p['direction'].upper()} \u2014 13-slide skeleton", ""]
    n = 1
    def slide(title, sub=""):
        nonlocal n
        out.append(f"**{n}. {title}**" + (f"  \n   {sub}" if sub else ""))
        n += 1
    slide(f"{p['ticker']} \u2014 {p['direction'].upper()}", p["company"])
    slide(p["thesis_title"],
          " | ".join(_fit(pl["title"], 60) for pl in p["pillars"])
          + f" \u2014 ${p['price']:.2f} \u2192 ${p['target_price']:.2f}; bear/base/bull "
            f"${sc['bear']['price']:.0f}/${sc['base']['price']:.0f}/${sc['bull']['price']:.0f}")
    slide(f"How {p['company']} actually makes money",
          "drivers: " + ", ".join(p["model_summary"]["drivers"][:4]))
    slide("What the market believes today", _fit(p["consensus"]["narrative"], 150))
    for pl in p["pillars"]:
        slide(pl["title"], _fit(pl["argument"], 140))
        if evidence_each:
            slide("Evidence: " + _fit(pl["title"], 45),
                  "; ".join(_fit(c["statement"], 70) for c in pl["claims"][:3]))
    slide("Our numbers vs the street", f"{len(p['variant_table'])}-row bridge, consensus / ours / delta / driver")
    slide("Valuation", f"{p['valuation']['method']} \u2014 {_fit(p['valuation']['target_math'], 110)}")
    slide("How will we make money?",
          "; ".join(f"{c['date']} {_fit(c['event'], 45)}" for c in p["catalysts"][:3]))
    slide("What the bears think\u2026 and why they are wrong",
          f"{len(p['risks'])} risks, each with our research and a monitorable")
    slide("What you need to believe", " | ".join(_fit(b, 55) for b in p["what_you_need_to_believe"][:4]))
    out.append("")
    out.append(f"_Body: {n - 1} slides._ Appendix: model.csv, sensitivities on "
               f"{' and '.join(p['model_summary']['sensitivities'][:2])}, the full claim list with sources, "
               f"positioning and sizing, and the legwork residual \u2014 cross-reference these by page number "
               f"in body footnotes.")
    return "\n".join(out)


def load_pitch(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def save_pitch(path: Path, pitch: dict) -> None:
    path.write_text(json.dumps(pitch, indent=1, ensure_ascii=False), encoding="utf-8")
