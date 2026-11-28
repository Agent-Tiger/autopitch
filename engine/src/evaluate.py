"""Stage 3 — evaluate and rank.

  python evaluate.py pitch TICKER [--branch 0] [--iter N]     gates + verifier + red team + absolute score on one version
  python evaluate.py tournament [TICKER ...]                  pairwise tournament across pitches/*/best -> data/ranking.md
  python evaluate.py gates TICKER [--branch 0]                deterministic gates only (no LLM)

The same functions research.py calls inside the loop, exposed so a pitch can
be judged on its own or all finished pitches can be ranked against each other.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime

import config
from harness.judge import verify, red_team, absolute, tournament, VerifyReport
from harness.cli_backend import make_llm
from harness.llm import CostMeter
from harness.schema import hard_gates, all_claims, render_memo
from harness.workspace import Workspace


def _load_version(ws: Workspace, branch: str, it: int | None):
    b = ws.branch(branch)
    if it is None:
        st = json.loads((b.dir / "state.json").read_text(encoding="utf-8")) if (b.dir / "state.json").exists() else {}
        it = st.get("best_it")
    if it is None:
        pitch, model = b.pitch(), b.model_csv()
    else:
        d = b.dir / "history" / f"iter_{it:03d}"
        pitch = json.loads((d / "pitch.json").read_text(encoding="utf-8"))
        model = (d / "model.csv").read_text(encoding="utf-8") if (d / "model.csv").exists() else None
    if pitch is None:
        raise SystemExit("no pitch found")
    return b, it, pitch, model


def cmd_gates(a) -> None:
    ws = Workspace(a.ticker)
    b, it, pitch, model = _load_version(ws, str(a.branch), a.iter)
    g = hard_gates(pitch, ws.sources.has, model, cache_kind=lambda s: (ws.sources.meta(s) or {}).get("kind"))
    for k, (ok, why) in g.items():
        print(f"{'PASS' if ok else 'FAIL':4s} {k:26s} {why}")


def cmd_pitch(a) -> None:
    ws = Workspace(a.ticker)
    b, it, pitch, model = _load_version(ws, str(a.branch), a.iter)
    llm = make_llm(CostMeter(), print)
    g = hard_gates(pitch, ws.sources.has, model, cache_kind=lambda s: (ws.sources.meta(s) or {}).get("kind"))
    print("# Gates"); [print(f"  {'PASS' if ok else 'FAIL'} {k}: {why}") for k, (ok, why) in g.items()]
    if not g["schema_valid"][0]:
        return
    v = verify(pitch, ws.sources, llm)
    print(f"# Verifier: {v.summary()}")
    for x in v.verdicts:
        if x["verdict"] != "SUPPORTED":
            print(f"  claim {x['index']}: {x['verdict']} - {x['reason'][:160]}")
    atk = red_team(pitch, v, llm)
    print("# Red team"); print(json.dumps(atk, indent=1)[:6000])
    sc = absolute(pitch, v, atk, llm)
    print("# Absolute score"); print(json.dumps(sc, indent=1))
    out = b.dir / "eval" / f"standalone_{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps({"iter": it, "gates": {k: v_ for k, v_ in g.items()}, "verify": v.as_dict(),
                               "attack": atk, "absolute": sc}, indent=1), encoding="utf-8")
    print(f"saved {out}; cost ${llm.meter.usd:.2f}")


def cmd_tournament(a) -> None:
    tickers = a.tickers or [p.name for p in config.PITCHES_DIR.iterdir() if (p / "best" / "pitch.json").exists()]
    entries = []
    for t in tickers:
        ws = Workspace(t)
        best = ws.root / "best"
        if not (best / "pitch.json").exists():
            print(f"[tournament] {t}: no best/pitch.json; skipping")
            continue
        pitch = json.loads((best / "pitch.json").read_text(encoding="utf-8"))
        attack = json.loads((best / "attack.json").read_text(encoding="utf-8")) if (best / "attack.json").exists() else None
        entries.append({"name": t, "pitch": pitch, "verify": None, "attack": attack})
    if len(entries) < 2:
        raise SystemExit("need at least two finished pitches")
    llm = make_llm(CostMeter(), print)
    ranking, log = tournament(entries, llm)
    config.DATA_DIR.mkdir(exist_ok=True)
    (config.DATA_DIR / "ranking.json").write_text(json.dumps({"ranking": ranking, "log": log}, indent=1), encoding="utf-8")
    lines = [f"# Pitch ranking ({datetime.now().date().isoformat()})", "", "| # | Ticker | Points | Total | " + " | ".join(ranking[0]["mean_scores"].keys()) + " |",
             "|---|---|---:|---:|" + "---:|" * len(ranking[0]["mean_scores"])]
    for i, r in enumerate(ranking, 1):
        lines.append(f"| {i} | {r['name']} | {r['points']} | {r['total']} | " + " | ".join(str(v) for v in r["mean_scores"].values()) + " |")
    lines += ["", "## Head-to-head reasons", ""]
    for m in log:
        lines.append(f"- **{m['a']} vs {m['b']}** — " + "; ".join(m["result"]["reasons"][:3]))
    (config.DATA_DIR / "ranking.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:len(ranking) + 4]))
    print(f"cost ${llm.meter.usd:.2f}; written to data/ranking.md")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pitch"); p.add_argument("ticker"); p.add_argument("--branch", default="0"); p.add_argument("--iter", type=int, default=None)
    g = sub.add_parser("gates"); g.add_argument("ticker"); g.add_argument("--branch", default="0"); g.add_argument("--iter", type=int, default=None)
    t = sub.add_parser("tournament"); t.add_argument("tickers", nargs="*")
    a = ap.parse_args()
    {"pitch": cmd_pitch, "gates": cmd_gates, "tournament": cmd_tournament}[a.cmd](a)


if __name__ == "__main__":
    main()
