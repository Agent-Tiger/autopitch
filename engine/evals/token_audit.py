"""Token audit: where does the compute go, inside each call?

    python -m evals.token_audit                       v2 ideas since 2026-09-30 01:25 (MIR, FTAI, GVA, DKS)
    python -m evals.token_audit --since 2026-09-30T06:22 --until 2026-09-30T07:04     one idea
    python -m evals.token_audit --json out.json       machine-readable

Offline and free: it reads data/autopitch/calls.jsonl and the per-call
stream-json transcripts the harness already saves. No model calls.

For every call it rebuilds the per-turn context, then answers:
  - how much of the cost is the fixed prefix (re-read every turn) vs the
    tool results that pile up vs the model's own output;
  - which tools produce the results that sit in context longest;
  - how often the agent batches independent tool calls in one turn;
  - how many tool calls were exact repeats;
  - what each candidate saving would be worth (what-if arithmetic on the real
    turns, not a guess): cap tool results, mask old results, drop a stage's
    model from Opus to Sonnet.

Prices come from config (notional): fresh input, 5-minute cache write (1.25x),
cache read (0.1x), output.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

CHARS_PER_TOKEN = 3.6      # mixed JSON and prose; used only to size tool results


def _price(model: str) -> dict:
    p = next((v for k, v in config.PRICES_USD_PER_MTOK.items() if model.startswith(k)), None)
    if not p:
        p = {"in": 2.0, "out": 10.0}
    return {"in": p["in"] / 1e6, "out": p["out"] / 1e6,
            "read": p["in"] * config.CACHE_READ_MULT / 1e6, "write": p["in"] * config.CACHE_WRITE_MULT / 1e6}


def stage_of(label: str) -> str:
    base = label.split(":")[0]
    if base in ("base", "diverge"):
        return label
    return base


def parse_call(path: Path) -> dict | None:
    """Per-turn usage and tool-result sizes from one stream-json transcript."""
    turns: dict[str, dict] = {}                 # message id -> usage + tool_uses
    order: list[str] = []
    tool_names: dict[str, str] = {}             # tool_use_id -> tool name
    tool_inputs: dict[str, str] = {}
    results: list[tuple[str, int, int]] = []    # (tool name, chars, turn index it was added after)
    model = ""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    turn_idx = -1
    for line in text.splitlines():
        if not line.startswith("{"):
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = e.get("type")
        if t == "assistant":
            m = e.get("message") or {}
            mid = m.get("id") or e.get("uuid")
            model = m.get("model") or model
            u = m.get("usage") or {}
            if mid not in turns:
                turns[mid] = {"in": 0, "cw": 0, "cr": 0, "out": 0, "tool_uses": [], "kinds": Counter()}
                order.append(mid)
                turn_idx += 1
            d = turns[mid]
            d["in"] = max(d["in"], u.get("input_tokens") or 0)
            d["cw"] = max(d["cw"], u.get("cache_creation_input_tokens") or 0)
            d["cr"] = max(d["cr"], u.get("cache_read_input_tokens") or 0)
            d["out"] = max(d["out"], u.get("output_tokens") or 0)
            for b in m.get("content") or []:
                d["kinds"][b.get("type")] += 1
                if b.get("type") == "tool_use":
                    d["tool_uses"].append(b.get("name"))
                    tool_names[b.get("id")] = b.get("name", "?")
                    tool_inputs[b.get("id")] = json.dumps(b.get("input"), sort_keys=True)[:300]
        elif t == "user":
            for b in (e.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    c = b.get("content")
                    n = sum(len(x.get("text", "")) for x in c if isinstance(x, dict)) if isinstance(c, list) else len(str(c or ""))
                    results.append((tool_names.get(b.get("tool_use_id"), "?"), n, max(turn_idx, 0)))
    if not order:
        return None
    seq = [turns[i] for i in order]
    dup = Counter(tool_names[k] + tool_inputs[k] for k in tool_names)
    return {"model": model, "turns": seq, "results": results,
            "dups": sum(v - 1 for v in dup.values() if v > 1), "n_tool_calls": len(tool_names)}


def cost_of_turns(model: str, seq: list[dict]) -> dict:
    p = _price(model)
    out = {"fresh": 0.0, "write": 0.0, "read": 0.0, "output": 0.0}
    for d in seq:
        out["fresh"] += d["in"] * p["in"]
        out["write"] += d["cw"] * p["write"]
        out["read"] += d["cr"] * p["read"]
        out["output"] += d["out"] * p["out"]
    return out


def whatif(call: dict, cap_chars: int | None = None, mask_after: int | None = None) -> float:
    """Saving ($) if tool results were capped at `cap_chars`, or replaced by a
    stub once they are `mask_after` turns old. Counts the re-reads of the
    removed tokens on every later turn (price: cache read) plus their one-time
    write (cache write), so it is the real recurring cost of long results."""
    p = _price(call["model"])
    n_turns = len(call["turns"])
    saved = 0.0
    for _name, chars, idx in call["results"]:
        toks = chars / CHARS_PER_TOKEN
        later = max(0, n_turns - 1 - idx)               # turns that re-read it
        drop = 0.0
        if cap_chars and chars > cap_chars:
            drop = (chars - cap_chars) / CHARS_PER_TOKEN
            saved += drop * (p["write"] + p["read"] * later)
        if mask_after is not None and later > mask_after:
            keep = min(toks, 200)
            saved += (toks - keep) * p["read"] * (later - mask_after)
    return saved


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", default="2026-09-30T01:25")
    ap.add_argument("--until", default="2999")
    ap.add_argument("--json", default=None)
    a = ap.parse_args(argv)

    ledger = config.DATA_DIR / "autopitch" / "calls.jsonl"
    rows = [json.loads(l) for l in ledger.read_text(encoding="utf-8").splitlines() if l.strip()]
    rows = [r for r in rows if a.since <= r["at"] < a.until and r.get("transcript") and r.get("ticker") != "doctor"
            and not r["label"].startswith(("toolsprobe", "doctor", "judge_eval"))]
    calls = []
    for r in rows:
        tp = ROOT / r["transcript"]
        pc = parse_call(tp)
        if pc:
            pc["label"], pc["stage"], pc["at"] = r["label"], stage_of(r["label"]), r["at"]
            calls.append(pc)
    if not calls:
        print("no transcripts in range")
        return 1

    by: dict[str, list[dict]] = defaultdict(list)
    for c in calls:
        by[c["stage"]].append(c)
    tot = {"fresh": 0.0, "write": 0.0, "read": 0.0, "output": 0.0}
    report = {}
    print(f"{len(calls)} calls, {a.since} .. {a.until}\n")
    hdr = f"{'stage':30s} {'n':>3} {'turns':>5} {'$':>6} {'%':>4} | {'write':>5} {'read':>5} {'out':>5} | {'prefix':>6} {'endctx':>6} {'par%':>4} {'dup':>3} {'resultTok':>9}"
    rows_out = []
    for st, cs in by.items():
        comp = {"fresh": 0.0, "write": 0.0, "read": 0.0, "output": 0.0}
        turns = pref = endc = par = multi = dup = rtok = 0
        for c in cs:
            k = cost_of_turns(c["model"], c["turns"])
            for kk in comp:
                comp[kk] += k[kk]
            t0 = c["turns"][0]
            pref += t0["in"] + t0["cw"] + t0["cr"]
            tl = c["turns"][-1]
            endc += tl["in"] + tl["cw"] + tl["cr"]
            turns += len(c["turns"])
            for d in c["turns"]:
                if len(d["tool_uses"]) > 1:
                    par += 1
                if d["tool_uses"]:
                    multi += 1
            dup += c["dups"]
            rtok += sum(x[1] for x in c["results"]) / CHARS_PER_TOKEN
        usd = sum(comp.values())
        for kk in tot:
            tot[kk] += comp[kk]
        rows_out.append((usd, st, len(cs), turns, comp, pref // len(cs), endc // len(cs), 100 * par / max(multi, 1), dup, rtok))
    T = sum(tot.values())
    print(hdr)
    for usd, st, n, turns, comp, pref, endc, parp, dup, rtok in sorted(rows_out, reverse=True):
        print(f"{st:30s} {n:3d} {turns:5d} {usd:6.2f} {100 * usd / T:4.0f} | {100 * comp['write'] / usd:4.0f}% {100 * comp['read'] / usd:4.0f}% {100 * comp['output'] / usd:4.0f}% | "
              f"{pref:6d} {endc:6d} {parp:4.0f} {dup:3d} {rtok:9.0f}")
        report[st] = {"n": n, "turns": turns, "usd": round(usd, 3), "prefix_tokens": pref, "end_context": endc,
                      "parallel_turn_pct": round(parp, 1), "dup_calls": dup}
    print(f"\nTOTAL ${T:.2f}: " + ", ".join(f"{k} {100 * v / T:.0f}%" for k, v in tot.items()))

    # which tools put the most tokens into context, weighted by how long they sit there
    tool_tok: Counter = Counter()
    tool_n: Counter = Counter()
    tool_tax: Counter = Counter()
    for c in calls:
        p = _price(c["model"])
        nt = len(c["turns"])
        for name, chars, idx in c["results"]:
            short = name.replace("mcp__autopitch__", "")
            toks = chars / CHARS_PER_TOKEN
            tool_tok[short] += toks
            tool_n[short] += 1
            tool_tax[short] += toks * (p["write"] + p["read"] * max(0, nt - 1 - idx))
    print("\nTool results: tokens added to context, and the $ it costs to carry them (write once + re-read every later turn)")
    print(f"{'tool':26s} {'calls':>5} {'avg tok':>8} {'total tok':>10} {'carry $':>8}")
    for name, tax in tool_tax.most_common(14):
        print(f"{name:26s} {tool_n[name]:5d} {tool_tok[name] / tool_n[name]:8.0f} {tool_tok[name]:10.0f} {tax:8.2f}")
    carry = sum(tool_tax.values())
    print(f"all tool results carried in context: ${carry:.2f} ({100 * carry / T:.0f}% of total)")

    print("\nWhat-if (arithmetic on the real turns):")
    for cap in (4000, 6000, 8000):
        s = sum(whatif(c, cap_chars=cap) for c in calls)
        print(f"  cap tool results at {cap} chars: saves ${s:.2f} ({100 * s / T:.1f}%)")
    for m in (6, 10):
        s = sum(whatif(c, mask_after=m) for c in calls)
        print(f"  replace results older than {m} turns with a stub: saves ${s:.2f} ({100 * s / T:.1f}%)")
    pref_cost = 0.0
    for c in calls:
        p = _price(c["model"])
        first = c["turns"][0]
        pref_tokens = first["in"] + first["cw"] + first["cr"]
        pref_cost += pref_tokens * (p["write"] if first["cw"] > first["cr"] else p["read"]) \
            + pref_tokens * p["read"] * (len(c["turns"]) - 1)
    print(f"  the first-turn prefix, written once and re-read every turn: ${pref_cost:.2f} ({100 * pref_cost / T:.0f}%)")
    opus = sum(sum(cost_of_turns(c["model"], c["turns"]).values()) for c in calls if c["model"].startswith("claude-opus"))
    print(f"  Opus calls cost ${opus:.2f} ({100 * opus / T:.0f}%); moving a stage to Sonnet saves 50% of that stage")

    if a.json:
        Path(a.json).write_text(json.dumps(report, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
