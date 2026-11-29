"""Collect a run's results into one JSON bundle (what the worker uploads and the
website renders). Reads files only; never calls a model.

  python export.py [out.json]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import config


def _j(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _t(p: Path, limit: int = 400_000) -> str | None:
    try:
        return p.read_text(encoding="utf-8")[:limit]
    except OSError:
        return None


def _fact_check(branch: Path, summary: dict | None, pitch: dict) -> list[dict] | None:
    """Every claim of the accepted iteration next to the verifier's verdict."""
    it = (summary or {}).get("iteration")
    if not isinstance(it, int):
        return None
    report = _j(branch / "eval" / f"verify_{it:03d}.json")
    if not report:
        return None
    try:
        from harness.schema import all_claims
        claims = all_claims(pitch)
    except Exception:  # noqa: BLE001
        return None
    out = []
    for v in report.get("verdicts") or []:
        i = v.get("index")
        if not isinstance(i, int) or not 0 <= i < len(claims):
            continue
        c = claims[i]
        out.append({"statement": c.get("statement"), "kind": c.get("kind"), "source_ids": c.get("source_ids"),
                    "quote": v.get("best_quote") or c.get("quote"), "verdict": v.get("verdict"),
                    "reason": v.get("reason")})
    return out or None


def collect(run_dir: Path | None = None) -> dict:
    run = Path(run_dir or config.RUN_DIR)
    ideas = []
    for best in sorted((run / "pitches").glob("*/branches/*/best")):
        summary = _j(best / "summary.json")
        pitch = _j(best / "pitch.json")
        if not pitch:
            continue
        ticker = best.parent.parent.parent.name
        ws = best.parent.parent.parent
        manifest = _j(ws / "sources" / "manifest.json") or {}
        cited = set()
        try:
            from harness.schema import all_source_ids
            cited = all_source_ids(pitch)
        except Exception:  # noqa: BLE001
            pass
        sources = [{"id": sid, **{k: (manifest.get(sid) or {}).get(k) for k in ("url", "title", "kind", "fetched_at")}}
                   for sid in sorted(cited)]
        kinds: dict[str, int] = {}
        for entry in manifest.values():
            k = str((entry or {}).get("kind") or "other")
            kinds[k] = kinds.get(k, 0) + 1
        stats = {"sources_read": len(manifest) or None, "source_kinds": kinds, "sources_cited": len(sources),
                 "research_notes": len(list((ws / "notes").glob("*.md"))),
                 "branches": len(list((ws / "branches").glob("*")))}
        ideas.append({
            "stats": stats, "deck_outline_md": _t(best / "deck_outline.md", 60_000),
            "fact_check": _fact_check(best.parent, summary, pitch),
            "id": f"{ticker}-b{best.parent.name}", "ticker": ticker, "branch": int(best.parent.name),
            "summary": summary, "pitch": pitch, "memo_md": _t(best / "memo_full.md") or _t(best / "memo.md"),
            "model_csv": _t(best / "model.csv"), "attack": _j(best / "attack.json"),
            "legwork_md": _t(best / "legwork.md"), "outcome": _j(best / "outcome.json"), "sources": sources,
        })
    notes = {}
    for nd in sorted((run / "pitches").glob("*/notes")):
        notes[nd.parent.name] = {p.stem: _t(p, 60_000) for p in sorted(nd.glob("*.md"))}
    screen = _j(run / "quant_screen.json")
    return {
        "run_dir": str(run),
        "run_meta": {p.parent.name: _j(p) for p in (run / "pitches").glob("*/run_meta.json")},
        "status": {p.parent.name: _j(p) for p in (run / "pitches").glob("*/status.json")},
        "cost": {p.parent.name: _j(p) for p in (run / "pitches").glob("*/cost.json")},
        "ideas": ideas,
        "notes": notes,
        "leaderboard": _j(run / "leaderboard.json"),
        "screen": ({"generated_at": screen.get("generated_at"), "weights": screen.get("weights"),
                    "rows": [{k: r.get(k) for k in ("rank", "ticker", "name", "sic_desc", "composite", "long_setup",
                                                    "short_setup", "lean", "flags")}
                             | {"mcap_usd": (r.get("features") or {}).get("mcap_usd"),
                                "features": r.get("features")} for r in screen.get("rows", [])]}
                   if isinstance(screen, dict) else None),
    }


if __name__ == "__main__":
    data = collect()
    out = sys.argv[1] if len(sys.argv) > 1 else None
    text = json.dumps(data, indent=1, default=str, ensure_ascii=False)
    if out:
        Path(out).write_text(text, encoding="utf-8")
    else:
        print(text)
