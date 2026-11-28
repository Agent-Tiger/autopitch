"""Outcome tracking: mark every finished idea to market. Free (price data only).

  python reprice.py            # every idea in the current run directory

For each accepted idea (a best/summary.json) it records today's price, the
direction-adjusted return since the pitch's as_of date, which scenario the
price is closest to, and which catalysts have passed. Snapshots append to
<idea>/outcomes.jsonl and the latest one is written to <idea>/outcome.json.

This is the only real test of whether the pipeline picks winners: the judge's
rankings are opinions; realised moves are not. Benchmark-relative return
(vs SPY) is recorded next to the raw return.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

import config
from harness import sources as S


def _spy_return(since: str) -> float | None:
    try:
        from harness import altdata as A
        rows = A.yahoo_prices("SPY", "2y").get("rows") or []
        start = next((r for r in rows if r["date"] >= since), None)
        if start and rows:
            return rows[-1]["close"] / start["close"] - 1
    except Exception:  # noqa: BLE001
        return None
    return None


def outcome(summary: dict, today: date | None = None, price: float | None = None,
            spy_ret: float | None = None) -> dict:
    """Pure: the outcome record for one idea given a current price."""
    today = today or date.today()
    p0 = float(summary["price"])
    d = summary.get("direction", "long")
    raw = (price / p0 - 1) if price else None
    ret = None if raw is None else (raw if d == "long" else -raw)
    rel = None
    if raw is not None and spy_ret is not None:
        rel = (raw - spy_ret) if d == "long" else (spy_ret - raw)
    sc = summary.get("scenarios") or {}
    nearest = None
    if price and sc:
        nearest = min(sc, key=lambda k: abs((sc[k].get("price") or 0) - price))
    passed, upcoming = [], []
    for c in summary.get("catalysts") or []:
        try:
            cd = date.fromisoformat(str(c.get("date"))[:10])
        except ValueError:
            continue
        (passed if cd <= today else upcoming).append({"date": cd.isoformat(), "event": c.get("event")})
    try:
        age = (today - date.fromisoformat(str(summary.get("as_of"))[:10])).days
    except ValueError:
        age = None
    target = summary.get("target_price")
    to_target = None
    if price and target:
        to_target = (target / price - 1) if d == "long" else (1 - target / price)
    return {"at": datetime.now().isoformat(timespec="seconds"), "price": price, "pitch_price": p0,
            "days_since_pitch": age, "return_since_pitch": ret, "return_vs_spy": rel,
            "nearest_scenario": nearest, "remaining_to_target": to_target,
            "catalysts_passed": passed, "catalysts_upcoming": upcoming,
            "horizon_elapsed": (age / (30.4 * float(summary.get("horizon_months") or 12))) if age is not None else None}


def reprice_run(run_dir: Path | None = None, log=print) -> list[dict]:
    root = (run_dir or config.RUN_DIR) / "pitches"
    out = []
    for sp in sorted(root.glob("*/branches/*/best/summary.json")):
        try:
            summary = json.loads(sp.read_text(encoding="utf-8"))
            px = S.last_price(summary["ticker"]).get("price")
            rec = outcome(summary, price=px, spy_ret=_spy_return(str(summary.get("as_of"))[:10]))
        except Exception as e:  # noqa: BLE001
            log(f"[reprice] {sp}: {type(e).__name__}: {e}")
            continue
        with (sp.parent / "outcomes.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        (sp.parent / "outcome.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
        r = rec["return_since_pitch"]
        log(f"[reprice] {summary['ticker']} {summary.get('direction')}: "
            + (f"{r:+.1%} since {summary.get('as_of')}" if r is not None else "no price")
            + f"; nearest scenario {rec['nearest_scenario']}; {len(rec['catalysts_passed'])} catalysts passed")
        out.append({"ticker": summary["ticker"], "branch": summary.get("branch"), **rec})
    return out


if __name__ == "__main__":
    reprice_run()
