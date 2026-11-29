"""Publish archived pitches (from the earlier v2 program) as showcase ideas.

  python scripts/import_showcase.py --archive <path to 5-autopitch-v2>              # preview, writes nothing online
  python scripts/import_showcase.py --archive <...> --publish                       # upload
  python scripts/import_showcase.py --archive <...> --publish --with-sources        # also source links and counts

No model calls. It reads each idea's accepted files (pitch, memo, model, red
team, legwork, fact-check) and the list of research note names.

--with-sources additionally reads each ticker's sources/manifest.json, to show
the web address and kind of every cited source. It is off by default because
that folder may be restricted on your machine.

Secrets come from SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY, or from
~/.autopitch/secrets/deploy.env. Nothing secret is printed. Running it again
updates the same entries.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path

ENGINE_SRC = Path(__file__).resolve().parent.parent / "engine" / "src"
TICKERS = ["VSH", "AAON", "KRMN", "RBA", "MIR"]
ARCHIVE_NOTE = (
    "Archived run from the previous version of the engine, October 2026. Prices, consensus and returns are as of "
    "the pitch date. That version required a 20% probability-weighted return, which pushed scenario probabilities "
    "toward clearing it; the requirement has since been removed. Treat the expected return as optimistic.")


def _json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def ranks(archive: Path) -> dict[str, int]:
    try:
        text = (archive / "data" / "leaderboard.md").read_text(encoding="utf-8")
    except OSError:
        return {}
    return {m.group(2): int(m.group(1)) for m in re.finditer(r"^\|\s*(\d+)\s*\|\s*([A-Z.]+-b\d+)\s*\|", text, re.M)}


def build_summary(branch: Path, pitch: dict) -> dict:
    from harness.schema import scenario_math
    state = _json(branch / "state.json") or {}
    it = state.get("best_it")
    ver = (_json(branch / "eval" / f"verify_{it:03d}.json") if isinstance(it, int) else None) or {}
    atk = _json(branch / "best" / "attack.json") or {}
    last = _json(branch / "eval" / "last_summary.json") or {}
    kill = atk.get("kill_shot") or atk.get("what_would_kill_it")
    return {
        "iteration": it, "thesis_title": pitch.get("thesis_title"),
        "scenarios": {k: {"price": v.get("price"), "probability": v.get("probability")}
                      for k, v in (pitch.get("scenarios") or {}).items()},
        "returns": scenario_math(pitch),
        "catalysts": [{"date": c.get("date"), "event": c.get("event"), "hard": c.get("hard"),
                       "tests": c.get("tests", "")} for c in pitch.get("catalysts", [])],
        "verify": {k: ver.get(k) for k in ("n_claims", "n_supported", "n_partial", "n_struck")} if ver else None,
        "red_team": {"severity": atk.get("severity"), "one_line": atk.get("one_line"),
                     "kill_shot": kill.get("question") if isinstance(kill, dict) else kill},
        "gates": last.get("gates") if last.get("iteration") == it else None,
        "mandate": "bam-2026",
    }


def stage(archive: Path, ticker: str, run_dir: Path, with_sources: bool) -> None:
    """Copy one accepted idea into the layout the current engine exports."""
    src_ws = archive / "pitches" / ticker
    src = src_ws / "branches" / "0"
    ws = run_dir / "pitches" / ticker
    if ws.exists():
        shutil.rmtree(ws)
    shutil.copytree(src / "best", ws / "branches" / "0" / "best")
    summary = build_summary(src, _json(src / "best" / "pitch.json") or {})
    (ws / "branches" / "0" / "best" / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    (ws / "branches" / "0" / "eval").mkdir(parents=True, exist_ok=True)
    if isinstance(summary.get("iteration"), int):
        name = f"verify_{summary['iteration']:03d}.json"
        if (src / "eval" / name).exists():
            shutil.copy2(src / "eval" / name, ws / "branches" / "0" / "eval" / name)
    if (src_ws / "cost.json").exists():
        shutil.copy2(src_ws / "cost.json", ws / "cost.json")
    if with_sources:
        (ws / "sources").mkdir(exist_ok=True)
        shutil.copy2(src_ws / "sources" / "manifest.json", ws / "sources" / "manifest.json")


def rows_for(archive: Path, tickers: list[str], run_dir: Path, with_sources: bool) -> list[dict]:
    for t in tickers:
        stage(archive, t, run_dir, with_sources)
    import export
    import worker_core as W
    bundle = export.collect(run_dir)
    bundle["ideas"] = [i for i in bundle["ideas"] if i["ticker"] in tickers]
    rank = ranks(archive)
    rows = json.loads(json.dumps(W.idea_rows(bundle), default=str))
    for r in rows:
        r["rank"] = rank.get(r["idea_key"])
        notes = sorted(p.stem for p in (archive / "pitches" / r["ticker"] / "notes").glob("*.md"))
        extras = r.setdefault("extras", {})
        extras.pop("status", None)
        stats = extras.setdefault("stats", {})
        stats["research_notes"] = len(notes)
        stats["note_titles"] = notes
        if not stats.get("source_kinds"):
            stats.pop("source_kinds", None)
        extras["archive_note"] = ARCHIVE_NOTE
    return rows


def secrets() -> tuple[str, str]:
    values = dict(os.environ)
    path = Path.home() / ".autopitch" / "secrets" / "deploy.env"
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                values.setdefault(k.strip(), v.strip().strip('"'))
    try:
        return values["SUPABASE_URL"], values["SUPABASE_SERVICE_ROLE_KEY"]
    except KeyError as e:
        raise SystemExit(f"missing {e.args[0]}") from None


def publish(rows: list[dict]) -> None:
    import worker_core as W
    url, key = secrets()
    db = W.SupabaseTransport(url, key, "local", "showcase-import")
    owners = db.select("profiles", "is_owner=eq.true&select=id&order=created_at&limit=1")
    if not owners:
        raise SystemExit("no owner profile yet: sign in on the site, then set profiles.is_owner = true")
    uid = owners[0]["id"]
    for row in rows:
        t = row["ticker"]
        found = db.select("runs", f"user_id=eq.{uid}&params->>showcase=eq.{t}&select=id,user_id")
        if not found:
            db.insert("runs", {"user_id": uid, "kind": "research", "runner": "local", "backend": "none",
                               "status": "succeeded", "title": f"{t} · archived research (Oct 2026)",
                               "params": {"showcase": t, "ticker": t, "archived": True}})
            found = db.select("runs", f"user_id=eq.{uid}&params->>showcase=eq.{t}&select=id,user_id")
        db.save_ideas(found[0], [{**row, "published": True, "collection": "showcase"}])
        print(f"published {row['idea_key']}")
    print("Next: python worker/worker.py --runner local --reprice   (marks them to market, free)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--archive", required=True, help="the 5-autopitch-v2 folder")
    ap.add_argument("--tickers", default=",".join(TICKERS))
    ap.add_argument("--publish", action="store_true")
    ap.add_argument("--with-sources", action="store_true")
    a = ap.parse_args()
    archive = Path(a.archive).expanduser().resolve()
    run_dir = Path(os.environ.get("AUTOPITCH_HOME") or (Path.home() / ".autopitch")) / "runs" / "showcase-2026-10"
    os.environ["AUTOPITCH_RUN_DIR"] = str(run_dir)
    sys.path.insert(0, str(ENGINE_SRC))
    tickers = [t.strip().upper() for t in a.tickers.split(",") if t.strip()]
    rows = rows_for(archive, tickers, run_dir, a.with_sources)
    for r in rows:
        v = r.get("verify") or {}
        print(f"{r['idea_key']:<9} {r['direction']:<5} rank {r['rank']}  {r['price']} -> {r['target_price']}  "
              f"facts {v.get('n_supported')}/{v.get('n_claims')}  checked rows {len(r['extras'].get('fact_check') or [])}"
              f"  sources {len(r.get('sources') or [])}  size {len(json.dumps(r)) // 1024} KB")
    if not rows:
        print("nothing to import", file=sys.stderr)
        return 1
    if a.publish:
        publish(rows)
    else:
        print("preview only; add --publish to upload")
    return 0


if __name__ == "__main__":
    sys.exit(main())
