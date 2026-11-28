"""The evaluator: grounding verifier, red team, pairwise judge, absolute
score, and a tournament for ranking across pitches.

Order of operations for one pitch version:
  gates (deterministic) -> verifier (Sonnet, per claim, strikes unsupported)
  -> gates again on surviving claims -> red team (Opus, max effort)
  -> pairwise vs current best (Opus, max effort, both orderings)
"""
from __future__ import annotations

import json
import os
import random
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import config
from harness.llm import LLM
from harness.schema import all_claims, all_source_ids, render_memo
from harness.sources import SourceCache

RUBRIC = (config.ROOT / "rubric.md").read_text(encoding="utf-8")
if config.MANDATE.extra_rules:
    RUBRIC += "\n\n# Mandate\n" + config.MANDATE.extra_rules


# ---------------------------------------------------------------------------
# Grounding verifier
# ---------------------------------------------------------------------------
def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip().lower()


def number_variants(value, statement: str = "") -> list[str]:
    """Ways a number is written in a filing. v2: v1 searched only by quote and
    keywords, so a claim like "backlog $1.23B" pointed at a table that prints
    "1,230,456" (in thousands) came back NOT_FOUND and was struck. Pure
    function (tested)."""
    out: list[str] = []
    nums: list[float] = []
    if isinstance(value, (int, float)) and value == value:        # not NaN
        nums.append(float(value))
    for m in re.findall(r"(?<![\w.])\$?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(%|bn|b|billion|m|mm|million|k|thousand)?",
                        statement or "", flags=re.I)[:6]:
        try:
            x = float(m[0].replace(",", ""))
        except ValueError:
            continue
        mult = {"bn": 1e9, "b": 1e9, "billion": 1e9, "m": 1e6, "mm": 1e6, "million": 1e6,
                "k": 1e3, "thousand": 1e3}.get((m[1] or "").lower(), 1.0)
        nums.append(x * mult)
    for x in nums:
        if x == 0:
            continue
        cands = set()
        for scale in (1.0, 1e-3, 1e-6, 1e-9):                    # as-is, in thousands/millions/billions
            y = abs(x) * scale
            if y < 0.1:
                continue
            if y >= 1000:
                cands.add(f"{y:,.0f}")
            if y != int(y) or y < 1000:
                cands.add(f"{y:,.1f}".rstrip("0").rstrip("."))
                cands.add(f"{y:,.2f}".rstrip("0").rstrip("."))
            if y == int(y) or y >= 100:
                # truncated too: $1,970.8M sits in a thousands table as
                # "1,970,844", whose leading group "1,970" is what matches
                cands.add(f"{int(y):,}")
        out.extend(c for c in cands if len(c.replace(",", "").replace(".", "")) >= 2)
    seen, uniq = set(), []
    for c in sorted(out, key=len, reverse=True):                  # longest (most specific) first
        if c not in seen:
            seen.add(c)
            uniq.append(c)
    return uniq[:12]


def _windows_for(claim: dict, cache: SourceCache, max_windows: int = 4, width: int = 2200) -> list[dict]:
    """Best-effort excerpts from the cited sources: exact quote hit first,
    then windows around the claimed number (v2), then keyword-overlap windows."""
    out = []
    nvars = number_variants(claim.get("value"), claim.get("statement", ""))
    quote = _norm(claim.get("quote", ""))
    tokens = {t for t in re.findall(r"[a-z0-9][a-z0-9\.\-%]{2,}", _norm(claim.get("statement", ""))) if len(t) > 3}
    for sid in claim.get("source_ids", []):
        if not cache.has(sid):
            out.append({"source_id": sid, "excerpt": "[source id not in cache]", "how": "missing"})
            continue
        text = cache.text(sid)
        low = text.lower()
        hit = -1
        if quote:
            for probe in (quote, quote[:80], quote[:40]):
                if len(probe) < 15:
                    break
                # whitespace-insensitive search
                pat = re.escape(probe).replace(r"\ ", r"\s+")
                m = re.search(pat, low)
                if m:
                    hit = m.start()
                    break
        if hit >= 0:
            a = max(0, hit - width // 3)
            out.append({"source_id": sid, "excerpt": text[a:a + width], "how": "quote_match"})
            continue
        # number-anchored windows: every place the claimed number appears,
        # ranked by keyword overlap around it
        num_hits: list[tuple[int, int, str]] = []
        for nv in nvars:
            for m in re.finditer(r"(?<![\d,.])" + re.escape(nv) + r"(?![\d])", text):
                a = max(0, m.start() - width // 2)
                chunk = low[a:a + width]
                num_hits.append((sum(1 for t in tokens if t in chunk), a, nv))
                if len(num_hits) > 60:
                    break
        num_hits.sort(reverse=True)
        used: list[int] = []
        for score, a, nv in num_hits:
            if any(abs(a - u) < width // 2 for u in used):
                continue
            used.append(a)
            out.append({"source_id": sid, "excerpt": text[a:a + width], "how": f"number_match={nv},kw={score}"})
            if len(used) >= 2:
                break
        # keyword windows
        best: list[tuple[int, int]] = []
        step = width // 2
        for a in range(0, max(1, len(low) - width + 1), step):
            chunk = low[a:a + width]
            score = sum(1 for t in tokens if t in chunk)
            if score and not any(abs(a - u) < width // 2 for u in used):
                best.append((score, a))
        best.sort(reverse=True)
        for score, a in best[:max(1, 3 - len(used))]:
            out.append({"source_id": sid, "excerpt": text[a:a + width], "how": f"keyword_overlap={score}"})
        if not best and not used:
            out.append({"source_id": sid, "excerpt": text[:width], "how": "head_of_document"})
    return out[:max_windows * max(1, len(claim.get("source_ids", [])))]


_VERIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "results": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "index": {"type": "integer"},
                "verdict": {"type": "string", "enum": ["SUPPORTED", "PARTIAL", "UNSUPPORTED", "NOT_FOUND"]},
                "reason": {"type": "string"},
                "best_quote": {"type": "string"},
            },
            "required": ["index", "verdict", "reason", "best_quote"], "additionalProperties": False}},
    },
    "required": ["results"], "additionalProperties": False,
}

_VERIFY_SYSTEM = """You are a fact-checker for an investment memo. For each claim you receive the claim text, the
number it asserts (if any), and excerpts from the sources the author cited. Decide, per claim:

SUPPORTED   - the excerpt states the claim (same number, same period, same entity), or the claim is a
              straightforward arithmetic consequence of numbers in the excerpt.
PARTIAL     - the excerpt is on-topic and consistent but does not establish the specific number/period,
              or the author's number is a rounding/derivation not shown in the excerpt.
UNSUPPORTED - the excerpt contradicts the claim, or the number/period/entity does not match.
NOT_FOUND   - nothing in the excerpts relates to the claim (the citation is wrong or the excerpt search missed;
              say which you think).

Claims marked kind=judgment are opinions: mark SUPPORTED if the cited excerpt supplies the facts the judgment
rests on, PARTIAL if loosely, NOT_FOUND if the source is unrelated.
Be strict about numbers and periods. Quote the best supporting sentence verbatim in best_quote (<=300 chars)."""


@dataclass
class VerifyReport:
    verdicts: list[dict] = field(default_factory=list)   # one per claim index
    n_claims: int = 0
    n_supported: int = 0
    n_partial: int = 0
    n_struck: int = 0
    n_reused: int = 0

    def surviving(self, claims: list[dict]) -> list[dict]:
        keep = {v["index"] for v in self.verdicts if v["verdict"] in ("SUPPORTED", "PARTIAL")}
        return [c for i, c in enumerate(claims) if i in keep]

    def summary(self) -> str:
        return (f"{self.n_supported} supported, {self.n_partial} partial, {self.n_struck} struck "
                f"of {self.n_claims} claims")

    def as_dict(self) -> dict:
        return {"n_claims": self.n_claims, "n_supported": self.n_supported, "n_partial": self.n_partial,
                "n_struck": self.n_struck, "n_reused": self.n_reused, "verdicts": self.verdicts}


def claim_key(c: dict) -> str:
    """Identity of a claim for verdict reuse: same words, number, sources and
    quote means the same verdict (sources are content-hashed, so the evidence
    behind a source id cannot have changed)."""
    import hashlib
    blob = json.dumps([c.get("statement"), c.get("value"), c.get("unit"), sorted(c.get("source_ids") or []),
                       c.get("quote"), c.get("kind")], sort_keys=True, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def reusable_verdicts(prev_pitch: dict | None, prev_report: "VerifyReport | None") -> dict[str, dict]:
    """claim_key -> verdict from the previous accepted version, so a revision
    only pays to re-check the claims it added or changed."""
    if not prev_pitch or not prev_report:
        return {}
    pc = all_claims(prev_pitch)
    out = {}
    for v in prev_report.verdicts:
        i = v.get("index")
        if isinstance(i, int) and 0 <= i < len(pc) and not v.get("reason", "").startswith("[no verdict"):
            out[claim_key(pc[i])] = v
    return out


def verify(pitch: dict, cache: SourceCache, llm: LLM, batch: int = config.VERIFY_BATCH,
           reuse: dict[str, dict] | None = None) -> VerifyReport:
    """Batches run in parallel (config.PARALLEL_CALLS). A batch that fails
    twice raises: a verifier outage is an infrastructure error, never a pass.
    (It used to mark every claim in a failed batch PARTIAL, which survives.)

    v2: `reuse` (from reusable_verdicts) carries over the verdict of every claim
    that is unchanged since the previous version; only new or edited claims go
    to the model."""
    claims = all_claims(pitch)
    rep = VerifyReport(n_claims=len(claims))
    reuse = reuse or {}
    keys = [claim_key(c) for c in claims]
    todo = [i for i, k in enumerate(keys) if k not in reuse]
    rep.n_reused = len(claims) - len(todo)

    def _one(group: list[int]) -> dict:
        blocks = []
        for i in group:
            c = claims[i]
            wins = _windows_for(c, cache)
            ex = "\n\n".join(f"[source {w['source_id']} | {w['how']}]\n{w['excerpt']}" for w in wins)
            blocks.append(f"### CLAIM {i}\nkind: {c.get('kind')}\nstatement: {c.get('statement')}\n"
                          f"value: {c.get('value')} {c.get('unit')}\nauthor's quote: {c.get('quote')}\n\nEXCERPTS:\n{ex}")
        user = "\n\n".join(blocks)
        last = None
        for _attempt in range(2):
            try:
                res = llm.json(model=config.VERIFY_MODEL, system=_VERIFY_SYSTEM, user=user, schema=_VERIFY_SCHEMA,
                               effort=config.VERIFY_EFFORT, label=f"verify:{group[0]}")
                return {r["index"]: r for r in res.get("results", [])}
            except Exception as e:  # noqa: BLE001
                last = e
        raise RuntimeError(f"verifier failed twice on claims {group[0]}-{group[-1]}: "
                           f"{type(last).__name__}: {last}")

    groups = [todo[k:k + batch] for k in range(0, len(todo), batch)]
    with ThreadPoolExecutor(max_workers=max(1, config.PARALLEL_CALLS)) as ex:
        results = list(ex.map(_one, groups)) if groups else []
    fresh: dict[int, dict] = {}
    for got in results:
        fresh.update(got)
    for i, k in enumerate(keys):
        if i in fresh:
            v = dict(fresh[i])
        elif k in reuse:
            v = dict(reuse[k])
            v["reused"] = True
        else:
            v = {"verdict": "NOT_FOUND", "reason": "no verdict returned", "best_quote": ""}
        v["index"] = i
        v["key"] = k
        rep.verdicts.append(v)
    for v in rep.verdicts:
        if v["verdict"] == "SUPPORTED":
            rep.n_supported += 1
        elif v["verdict"] == "PARTIAL":
            rep.n_partial += 1
        else:
            rep.n_struck += 1
    return rep


# ---------------------------------------------------------------------------
# Red team
# ---------------------------------------------------------------------------
_REDTEAM_SCHEMA = {
    "type": "object",
    "properties": {
        "strongest_counterarguments": {"type": "array", "items": {"type": "string"}},
        "weakest_claims": {"type": "array", "items": {
            "type": "object", "properties": {"claim": {"type": "string"}, "why": {"type": "string"}},
            "required": ["claim", "why"], "additionalProperties": False}},
        "is_it_actually_consensus": {"type": "string",
                                     "description": "Where the 'variant' view is really the sell-side view restated."},
        "base_rate_objection": {"type": "string"},
        "missing_evidence": {"type": "array", "items": {"type": "string"}},
        "unanswerable_questions": {"type": "array", "items": {"type": "string"},
                                   "description": "Questions from a PM the pitch cannot currently answer."},
        "what_would_kill_it": {"type": "string"},
        "contradicting_evidence": {
            "type": "array",
            "description": "Evidence YOU pulled that cuts against the pitch. At least one entry, each citing a "
                           "source_id you fetched yourself. An attack with no new evidence is a weak attack.",
            "items": {
                "type": "object",
                "properties": {"finding": {"type": "string"},
                               "source_ids": {"type": "array", "items": {"type": "string"}},
                               "how_it_damages_the_thesis": {"type": "string"}},
                "required": ["finding", "source_ids", "how_it_damages_the_thesis"],
                "additionalProperties": False}},
        "legwork_needed": {"type": "array", "items": {
            "type": "object", "properties": {"variable": {"type": "string"}, "who_sees_it_first": {"type": "string"},
                                             "question": {"type": "string"}},
            "required": ["variable", "who_sees_it_first", "question"], "additionalProperties": False}},
        "severity": {"type": "integer", "description": "1 (pitch survives easily) .. 10 (pitch is dead)."},
        "one_line": {"type": "string"},
        # v2: the single question a PM would ask that ends the
        # pitch if unanswered. The revision must answer it with evidence, and
        # the writer gets one rebuttal before placement (research.py).
        "kill_shot": {"type": "object", "properties": {
            "question": {"type": "string", "description": "The one Q&A question that ends the pitch if unanswered."},
            "why_it_kills": {"type": "string"},
            "evidence_that_would_answer_it": {"type": "string",
                                              "description": "What specific public evidence would survive it."}},
            "required": ["question", "why_it_kills", "evidence_that_would_answer_it"], "additionalProperties": False},
    },
    "required": ["strongest_counterarguments", "weakest_claims", "is_it_actually_consensus", "base_rate_objection",
                 "missing_evidence", "unanswerable_questions", "what_would_kill_it", "contradicting_evidence",
                 "legwork_needed", "severity", "one_line", "kill_shot"],
    "additionalProperties": False,
}

_REDTEAM_SYSTEM = """You are a portfolio manager who is paid to kill this trade. You have the memo, the structured
pitch, and a verification report showing which cited claims held up. Your job is to write the strongest possible
case against it - not a list of generic risks, but the specific argument a smart person on the other side would
make, with the specific numbers they would point to.

YOU HAVE RESEARCH TOOLS. Use them. Do not argue only from the pitch's own text - go and find the document that
contradicts it. Specifically, before you write your attack:
- pull `consensus` and check whether the pitch's "variant" view is just the sell-side view restated, and whether
  its consensus numbers are stated honestly (a pitch that misquotes consensus is dead on arrival)
- read the competitor's, customer's or supplier's filing on the same KPI with `edgar_fetch` - if their disclosure
  contradicts the thesis, that is your strongest weapon
- check `market_data` (positioning, options) and `prediction_markets` - if the market already prices what the
  pitch claims is unpriced, the edge does not exist
- search for the specific number the whole thesis rests on and try to break it with `search_source` over the
  cached filings, or a `WebSearch` for the primary source
You must cite at least one source_id you pulled yourself in `contradicting_evidence`. An attack with no new
evidence is a weak attack.

Use these questions as your weapons:
- What is priced in, really? Is the "variant" view actually the sell-side consensus in different words?
- Who is on the other side, and why might they be right?
- Why hasn't this been arbitraged away? Is the stated reason real?
- What is the base rate for what the pitch forecasts (turnarounds, margin expansions, share gains of this size)?
- Which single line item does the whole thesis rest on, and how well is it evidenced?
- What did they NOT look at - the competitor, the supplier, the customer, the balance sheet, the incentive comp?
- What happens if they are early? What is the bleed?
- If the stock drops 20% on the next print, does the driver move or only the multiple?
- What could a phone call to someone in the channel tell you that the filings cannot?

Be concrete. Quote the pitch's own numbers back at it. Treat struck claims as absent. Severity 1-10.

Finally, name the KILL SHOT: the single question a portfolio manager would ask that ends the pitch if the analyst
cannot answer it with evidence, and what public evidence would answer it."""


def red_team(pitch: dict, verify_rep: VerifyReport, llm: LLM, *, tools=None, mcp: dict | None = None) -> dict:
    """Attack the pitch.

    With `tools` and `mcp` the adversary is agentic: it goes and finds the
    document that contradicts the thesis instead of arguing from the pitch's
    own text. That is the difference between a plausible objection and the
    thing that actually kills a trade in Q&A. Falls back to the text-only
    attack if the agentic path fails.
    """
    # v2 (10-01): the attacker re-reads this prompt on every turn, so it gets the
    # pitch once (compact JSON, which already holds every claim and source id; the
    # rendered memo only repeated it) and only the verdicts that are not clean.
    user = (f"# PITCH (JSON; claims carry their source ids)\n"
            f"{json.dumps(pitch, separators=(',', ':'), ensure_ascii=False)[:60000]}\n\n"
            f"# VERIFICATION\n{verify_rep.summary()}\n"
            + "\n".join(f"- claim {v['index']}: {v['verdict']} - {v['reason'][:200]}"
                        for v in verify_rep.verdicts if v["verdict"] != "SUPPORTED"))
    if tools and mcp:
        agentic = user + ("\n\nResearch first, then submit your attack by calling `submit_attack` exactly once. "
                          "You must include at least one item in contradicting_evidence carrying a source_id "
                          "you pulled yourself.")
        try:
            run = llm.run_agent(model=config.REDTEAM_MODEL, system=_REDTEAM_SYSTEM, user=agentic, tools=tools,
                                effort=config.REDTEAM_EFFORT, max_turns=config.REDTEAM_MAX_TURNS,
                                web_search_uses=6, mcp=mcp)
            for pl in reversed(run.payloads):
                if isinstance(pl, dict) and "severity" in pl:
                    return {**pl, "attack_mode": "agentic"}
        except Exception:  # noqa: BLE001 - never let the adversary block the loop
            pass
    # Text-only fallback is a weaker adversary; it is labelled so a comparison
    # between an agentic and a fallback attack is visible in the record.
    out = llm.json(model=config.REDTEAM_MODEL, system=_REDTEAM_SYSTEM, user=user, schema=_REDTEAM_SCHEMA,
                   effort=config.REDTEAM_EFFORT, label="attack:text_fallback")
    return {**out, "attack_mode": "text_fallback"}


# ---------------------------------------------------------------------------
# Pairwise judge
# ---------------------------------------------------------------------------
# v2: reweighted to BAM's five published criteria (variant thinking; depth and
# uniqueness of research; risks and rewards; clarity of communication;
# modeling vs consensus). v1 had no clarity dimension at all, gave "survives
# the attack" 5 points and modeling-vs-consensus 8 - the two things the Q&A
# and the model review actually test. See rubric.md and docs/research-2026-09-30-v2.md.
_DIMS = ["variant_perception", "contrarian", "research_depth", "why_mispricing_exists", "catalyst_clock",
         "skew_downside", "survives_attack", "model_alignment", "clarity"]

_PAIR_SCHEMA = {
    "type": "object",
    "properties": {
        "winner": {"type": "string", "enum": ["A", "B"]},
        "confidence": {"type": "number", "description": "0.5 (coin flip) .. 1.0 (certain)"},
        "reasons": {"type": "array", "items": {"type": "string"}},
        "scores": {"type": "object", "properties": {
            "A": {"type": "object", "properties": {d: {"type": "number"} for d in _DIMS}, "required": _DIMS, "additionalProperties": False},
            "B": {"type": "object", "properties": {d: {"type": "number"} for d in _DIMS}, "required": _DIMS, "additionalProperties": False},
        }, "required": ["A", "B"], "additionalProperties": False},
        "biggest_weakness_A": {"type": "string"},
        "biggest_weakness_B": {"type": "string"},
    },
    "required": ["winner", "confidence", "reasons", "scores", "biggest_weakness_A", "biggest_weakness_B"],
    "additionalProperties": False,
}

_PAIR_SYSTEM = RUBRIC + """

# Task
You will receive two pitches, A and B, each with its verification report and the red-team attack written against
it. Score each on the nine dimensions (use the weights in the rubric: variant_perception /20, contrarian /12,
research_depth /18, why_mispricing_exists /5, catalyst_clock /7, skew_downside /10, survives_attack /10,
model_alignment /10, clarity /8). Then decide which one a PM would put risk behind after Q&A. If they are on the
same ticker, you are judging whether the newer version is a genuine improvement, not just longer. Ignore ordering;
ignore length. Direction earns nothing: a short is not more contrarian than a long.
Each attack may carry a `writer_rebuttal`: the author's one answer to the attack's kill_shot, as in the Q&A. Credit
it only where it points to evidence already in the pitch; a confident rebuttal with nothing behind it is a
weakness under survives_attack, and an honest "not tested" is neutral.
"""


def source_digest(pitch: dict, cache: SourceCache | None) -> str:
    """What the pitch actually cites: counts by source kind and host, plus a
    title per id. The rubric asks the judge to count KINDS of evidence, which
    it cannot do from opaque hashes."""
    if cache is None:
        return ""
    from collections import Counter
    from urllib.parse import urlparse
    rows, kinds, hosts = [], Counter(), Counter()
    for sid in sorted(all_source_ids(pitch)):
        try:
            m = cache.meta(sid)
        except KeyError:
            rows.append(f"- {sid}: (not in cache)")
            continue
        host = urlparse(m.get("url", "")).netloc or m.get("url", "")[:40]
        kinds[m.get("kind", "?")] += 1
        hosts[host] += 1
        rows.append(f"- {sid}: [{m.get('kind')}] {m.get('title', '')[:90]} ({host})")
    head = ("Cited sources by kind: " + ", ".join(f"{k} {v}" for k, v in kinds.most_common())
            + " | distinct hosts: " + str(len(hosts)))
    # v2: the counts in `head` carry the "kinds of evidence" signal; 30 titles show what they are.
    return head + "\n" + "\n".join(rows[:30])


def _pack(label: str, pitch: dict, verify_rep: VerifyReport | None, attack: dict | None,
          cache: SourceCache | None = None) -> str:
    memo = render_memo(pitch, full=True)
    v = verify_rep.summary() if verify_rep else "not verified"
    struck = ""
    if verify_rep:
        struck = "\n".join(f"  - struck claim {x['index']}: {x['reason'][:160]}" for x in verify_rep.verdicts
                           if x["verdict"] in ("UNSUPPORTED", "NOT_FOUND"))
    # v2: the judge decides who wins; it does not need the research to-do lists
    # (legwork, missing evidence, unanswerable questions) or the pretty-printing.
    keep = ("one_line", "severity", "kill_shot", "writer_rebuttal", "is_it_actually_consensus", "base_rate_objection",
            "strongest_counterarguments", "weakest_claims", "contradicting_evidence", "what_would_kill_it")
    atk = (json.dumps({k: attack[k] for k in keep if k in attack}, separators=(",", ":"), ensure_ascii=False)[:12000]
           if attack else "none")
    words = len(memo.split())
    src = source_digest(pitch, cache)
    return (f"# PITCH {label}\n{memo}\n\n## Length of {label}\n{words} words\n\n"
            f"## Evidence cited by {label}\n{src or 'n/a'}\n\n"
            f"## Verification for {label}\n{v}\n{struck}\n\n## Red-team attack on {label}\n{atk}\n")


WEIGHTS = {"variant_perception": 20, "contrarian": 12, "research_depth": 18, "why_mispricing_exists": 5,
           "catalyst_clock": 7, "skew_downside": 10, "survives_attack": 10, "model_alignment": 10, "clarity": 8}
assert sum(WEIGHTS.values()) == 100 and set(WEIGHTS) == set(_DIMS)


def _clamp(r: dict) -> dict:
    """A judge that writes 30/25 inflates its favourite; clamp to the rubric."""
    for side in ("A", "B"):
        sc = r["scores"][side]
        for d in _DIMS:
            sc[d] = max(0.0, min(float(sc.get(d, 0)), float(WEIGHTS[d])))
    return r


def pairwise_once(a: dict, b: dict, va, vb, atk_a, atk_b, llm: LLM, model: str,
                  cache_a: SourceCache | None = None, cache_b: SourceCache | None = None) -> dict:
    user = _pack("A", a, va, atk_a, cache_a) + "\n\n" + _pack("B", b, vb, atk_b, cache_b)
    return _clamp(llm.json(model=model, system=_PAIR_SYSTEM, user=user, schema=_PAIR_SCHEMA,
                           effort=config.JUDGE_EFFORT, label=f"judge:{model}"))


def pairwise(new: dict, best: dict, v_new, v_best, atk_new, atk_best, llm: LLM,
             cache_new: SourceCache | None = None, cache_best: SourceCache | None = None) -> dict:
    """Two passes with positions swapped AND models swapped (Opus and Sonnet),
    run in parallel. new wins only if it wins both.

    v2: v1 always gave Opus the new-as-A ordering and Sonnet new-as-B, so a
    model preference and a position preference were the same variable and
    could not be told apart in the logs. The assignment is now a coin flip,
    recorded as `opus_saw_new_as`."""
    m_a, m_b = config.JUDGE_MODEL, config.JUDGE_MODEL_ALT
    if config.JUDGE_RANDOMIZE_MODEL_ORDER and random.random() < 0.5:
        m_a, m_b = m_b, m_a
    with ThreadPoolExecutor(max_workers=2) as ex:
        f1 = ex.submit(pairwise_once, new, best, v_new, v_best, atk_new, atk_best, llm, m_a,
                       cache_new, cache_best)                                                   # new = A
        f2 = ex.submit(pairwise_once, best, new, v_best, v_new, atk_best, atk_new, llm, m_b,
                       cache_best, cache_new)                                                   # new = B
        r1, r2 = f1.result(), f2.result()
    new_wins_1 = r1["winner"] == "A"
    new_wins_2 = r2["winner"] == "B"
    sc_new = {d: round((r1["scores"]["A"][d] + r2["scores"]["B"][d]) / 2, 1) for d in _DIMS}
    sc_best = {d: round((r1["scores"]["B"][d] + r2["scores"]["A"][d]) / 2, 1) for d in _DIMS}
    t_new, t_best = total(sc_new), total(sc_best)
    # Both-orderings agreement is the strong signal; when the two passes split,
    # fall back to the averaged score with a margin, so a genuinely better
    # version is not discarded by judge noise alone. A tie keeps the incumbent.
    if new_wins_1 and new_wins_2:
        keep = True
    elif not new_wins_1 and not new_wins_2:
        keep = False
    else:
        keep = t_new >= t_best + 2.0
    return {"keep": keep, "split_decision": new_wins_1 != new_wins_2,
            "total_new": t_new, "total_best": t_best,
            "pass1_new_wins": new_wins_1, "pass2_new_wins": new_wins_2,
            "pass1_model": m_a, "pass2_model": m_b,
            "opus_saw_new_as": "A" if m_a == config.JUDGE_MODEL else "B",
            "confidence": round((r1["confidence"] + r2["confidence"]) / 2, 3),
            "scores_new": sc_new, "scores_best": sc_best,
            "reasons": r1["reasons"][:4] + r2["reasons"][:4],
            "weakness_new": r1["biggest_weakness_A"], "weakness_best": r1["biggest_weakness_B"]}


def total(scores: dict) -> float:
    return round(sum(scores.values()), 1)


# ---------------------------------------------------------------------------
# Absolute score (tracking only)
# ---------------------------------------------------------------------------
_ABS_SCHEMA = {
    "type": "object",
    "properties": {
        "scores": {"type": "object", "properties": {d: {"type": "number"} for d in _DIMS}, "required": _DIMS, "additionalProperties": False},
        "total": {"type": "number"},
        "biggest_weakness": {"type": "string"},
        "what_would_make_it_a_winner": {"type": "string"},
    },
    "required": ["scores", "total", "biggest_weakness", "what_would_make_it_a_winner"], "additionalProperties": False,
}


def absolute(pitch: dict, verify_rep, attack, llm: LLM) -> dict:
    user = _pack("X", pitch, verify_rep, attack)
    # v2: tracking only (no decision reads it), so the cheaper model at medium effort.
    return llm.json(model=config.JUDGE_MODEL_ALT, system=RUBRIC + "\n\n# Task\nScore this single pitch on the nine "
                    "dimensions with the rubric weights, total to 100, and say what would make it a winner.",
                    user=user, schema=_ABS_SCHEMA, effort="medium", label="absolute")


# ---------------------------------------------------------------------------
# Tournament across pitches (different tickers or branches)
# ---------------------------------------------------------------------------
def tournament(entries: list[dict], llm: LLM) -> list[dict]:
    """entries: [{"name", "pitch", "verify", "attack"}]. Round-robin, both
    orderings, Elo-style points. Returns entries sorted best-first with
    points and per-dimension mean scores."""
    n = len(entries)
    pts = {e["name"]: 0.0 for e in entries}
    dims = {e["name"]: {d: [] for d in _DIMS} for e in entries}
    log = []
    for i in range(n):
        for j in range(i + 1, n):
            a, b = entries[i], entries[j]
            r = pairwise(a["pitch"], b["pitch"], a.get("verify"), b.get("verify"), a.get("attack"), b.get("attack"), llm)
            if r["pass1_new_wins"] and r["pass2_new_wins"]:
                pts[a["name"]] += 1
            elif not r["pass1_new_wins"] and not r["pass2_new_wins"]:
                pts[b["name"]] += 1
            elif abs(r["total_new"] - r["total_best"]) >= 2.0:
                winner = a["name"] if r["total_new"] > r["total_best"] else b["name"]
                pts[winner] += 1
            else:
                pts[a["name"]] += 0.5
                pts[b["name"]] += 0.5
            for d in _DIMS:
                dims[a["name"]][d].append(r["scores_new"][d])
                dims[b["name"]][d].append(r["scores_best"][d])
            log.append({"a": a["name"], "b": b["name"], "result": r})
    out = []
    for e in entries:
        mean = {d: round(sum(v) / len(v), 1) if v else 0 for d, v in dims[e["name"]].items()}
        out.append({"name": e["name"], "points": pts[e["name"]], "mean_scores": mean, "total": total(mean)})
    out.sort(key=lambda x: (-x["points"], -x["total"]))
    return out, log
