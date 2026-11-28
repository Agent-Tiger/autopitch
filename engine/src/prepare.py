"""One-time preparation and self-tests (the analogue of autoresearch's prepare.py).

  python prepare.py universe [--min 2e8] [--max 2e10]     build data/universe.tsv (TMT+industrial+consumer, SEC-only)
  python prepare.py check TICKER                         exercise the data layer on one ticker (no LLM)
  python prepare.py smoke                                one tiny model call to confirm credentials + SDK
"""
from __future__ import annotations

import argparse
import json
import sys

import config


def cmd_universe(a) -> None:
    from harness import universe as U
    rows = U.build(mcap_min=a.min, mcap_max=a.max)
    U.save(rows)
    print(f"[universe] wrote {len(rows)} rows to {config.UNIVERSE_TSV}")
    for r in rows[:15]:
        print(f"  {r['ticker']:6s} {r['name'][:38]:38s} {r['sic']} {r['sic_desc'][:30] if r.get('sic_desc') else '':30s} "
              f"float ${r['public_float_usd'] / 1e9:5.2f}bn  10-K {r['last_10k']}")


def cmd_check(a) -> None:
    from harness import sources as S
    e = S.EDGAR
    d = e.resolve(a.ticker)
    print("resolve:", d)
    print("profile:", e.profile(d["cik"]))
    fs = e.filings(d["cik"], forms=["10-K", "10-Q", "8-K"], limit=6)
    for f in fs:
        print(" ", f.form, f.filed, f.items, f.url)
    print("market cap / float:", S.market_cap(d["ticker"], d["cik"]))
    concept, rows = e.revenue_series(d["cik"])
    print("revenue:", concept, [(r["frame"], r["val"]) for r in rows[-6:]])
    ins = e.insider_transactions(d["cik"], months=6, limit=10)
    print("insiders:", S.summarize_insiders(ins))
    cache = S.SourceCache(config.DATA_DIR / "check_cache")
    tenk = e.filings(d["cik"], forms=["10-K"], limit=1)
    if tenk:
        sid, text, meta = e.fetch_filing(tenk[0], cache)
        print("10-K cached:", sid, meta["chars"], "chars; items:", {k: len(v) for k, v in S.slice_10k(text).items()})
    px = S.prices(d["ticker"], years=1)
    print("prices:", (len(px), px[-1]) if px else "no provider configured (see README)")
    print("news:", S.news(d.get("name") or d["ticker"], 3))
    print("OK")


def cmd_smoke(a) -> None:
    from harness.cli_backend import make_llm
    from harness.llm import CostMeter
    print("backend:", config.BACKEND)
    llm = make_llm(CostMeter(), print)
    out = llm.json(model=config.CHEAP_MODEL if a.cheap else config.AGENT_MODEL, system="Reply in JSON.",
                   user="Return {\"ok\": true, \"model_family\": \"<your model family>\"}",
                   schema={"type": "object", "properties": {"ok": {"type": "boolean"}, "model_family": {"type": "string"}},
                           "required": ["ok", "model_family"], "additionalProperties": False},
                   effort="low", max_tokens=2000)
    print(out, llm.meter.snapshot())


def cmd_doctor(a) -> None:
    """Preflight: everything that can fail before you spend money, checked in
    the order it would bite you. Exits non-zero if anything is FAIL."""
    import json
    import shutil
    import subprocess
    import sys as _sys
    from pathlib import Path

    results: list[tuple[str, str, str]] = []

    def ok(name, note=""):
        results.append(("PASS", name, note))

    def warn(name, note=""):
        results.append(("WARN", name, note))

    def bad(name, note=""):
        results.append(("FAIL", name, note))

    # 1 -- identity for the SEC
    if "set AUTOPITCH_CONTACT" in config.CONTACT:
        bad("AUTOPITCH_CONTACT", "unset; SEC wants a contact in the User-Agent. export AUTOPITCH_CONTACT=you@school.edu")
    else:
        ok("AUTOPITCH_CONTACT", config.CONTACT)

    # 2 -- backend reachable and authenticated
    if config.BACKEND == "cli":
        binpath = shutil.which(config.CLAUDE_BIN)
        if not binpath:
            bad("claude binary", f"{config.CLAUDE_BIN!r} not on PATH")
        else:
            ok("claude binary", binpath)
            try:
                r = subprocess.run([binpath, "auth", "status"], capture_output=True, text=True, timeout=60)
                blob = json.loads((r.stdout or "{}")[r.stdout.find("{"):]) if "{" in (r.stdout or "") else {}
                if blob.get("loggedIn"):
                    ok("claude auth", f"{blob.get('authMethod')} / {blob.get('subscriptionType')} / {blob.get('email')}")
                else:
                    bad("claude auth", "not logged in — run `claude auth login`")
            except Exception as e:  # noqa: BLE001
                warn("claude auth", f"could not read status: {type(e).__name__}")
    else:
        import os
        if os.environ.get("ANTHROPIC_API_KEY"):
            ok("ANTHROPIC_API_KEY", "set")
        else:
            bad("ANTHROPIC_API_KEY", "backend=api but no key in the environment")
        try:
            import anthropic
            major = int(anthropic.__version__.split(".")[0])
            (ok if major >= 1 else bad)("anthropic SDK", f"{anthropic.__version__}"
                                        + ("" if major >= 1 else " — needs >=1.0"))
        except Exception as e:  # noqa: BLE001
            bad("anthropic SDK", str(e)[:80])

    # 3 -- python deps
    for mod in ("requests", "bs4", "lxml", "pypdf"):
        try:
            __import__(mod)
            ok(f"dep:{mod}")
        except ImportError:
            bad(f"dep:{mod}", "pip install it")

    # 4 -- disk
    try:
        free_gb = shutil.disk_usage(config.ROOT).free / 1e9
        (ok if free_gb > 2 else warn)("disk space", f"{free_gb:.1f} GB free")
    except Exception:  # noqa: BLE001
        warn("disk space", "could not measure")

    # 5 -- data sources that the pipeline cannot work without
    from harness import sources as S
    try:
        d = S.EDGAR.resolve("AAPL")
        ok("SEC EDGAR", f"resolved AAPL -> CIK {d['cik']}")
    except Exception as e:  # noqa: BLE001
        bad("SEC EDGAR", f"{type(e).__name__}: {str(e)[:90]}")
    from harness import altdata as A
    est = A.yahoo_estimates("AAPL")
    if est.get("error"):
        warn("Yahoo consensus", f"{str(est['error'])[:90]} (rate limits recover; the agent falls back to guidance)")
    else:
        ok("Yahoo consensus", f"{est['price_targets'].get('n_analysts')} analysts, "
                              f"next earnings {est.get('earnings_dates')}")
    k = A.kalshi_search("Apple", limit=3)
    (ok if not k.get("error") else warn)("Kalshi", f"{k.get('total', 0)} series" if not k.get("error") else str(k["error"])[:80])

    # 6 -- universe file
    if config.UNIVERSE_TSV.exists():
        try:
            from harness import universe as U
            rows = U.load()
            ok("universe.tsv", f"{len(rows)} tickers")
        except Exception as e:  # noqa: BLE001
            bad("universe.tsv", f"unreadable: {type(e).__name__}")
    else:
        warn("universe.tsv", "missing — run `python prepare.py universe` (only needed for a broad screen)")

    # 7 -- the MCP round trip, which is the part most likely to be silently broken
    try:
        proc = subprocess.run(
            [_sys.executable, "-m", "harness.mcp_server", "--ticker", "AAPL", "--mode", "base"],
            input=('{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}\n'
                   '{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n'),
            capture_output=True, text=True, timeout=180, cwd=str(config.ROOT),
            encoding="utf-8", errors="replace")
        n = 0
        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            listed = (msg.get("result") or {}).get("tools")
            if isinstance(listed, list):          # the tools/list reply, not initialize's capabilities
                n = len(listed)
        (ok if n else bad)("MCP server", f"{n} tools advertised" if n else
                           f"no tools; stderr: {(proc.stderr or '')[-200:]}")
    except Exception as e:  # noqa: BLE001
        bad("MCP server", f"{type(e).__name__}: {str(e)[:120]}")

    # 9 -- v2, opt-in (one small Sonnet call): the CLI still loads our MCP
    # server under the isolation flags (--setting-sources "" and the empty
    # working directory). If this broke, every agent would run toolless.
    if getattr(a, "live", False) and config.BACKEND == "cli":
        try:
            from harness.cli_backend import make_llm
            from harness.llm import CostMeter
            from harness.tools import build_tools
            from harness.workspace import Workspace
            tk = next((p.parent.name for p in config.PITCHES_DIR.glob("*/notes")), "AAON")
            ws = Workspace(tk)
            cik = S.EDGAR.resolve(tk)["cik"]
            llm = make_llm(CostMeter(), lambda *_: None)
            run = llm.run_agent(model=config.CHEAP_MODEL, system="You are testing a tool connection.",
                                user="Call the list_notes tool exactly once. Then reply with the first note name "
                                     "it returned, or NONE.",
                                tools=build_tools(ws, None, cik, mode="base"), effort="low", max_turns=4,
                                mcp={"ticker": tk, "mode": "base", "tag": "doctor"}, require_payload=False,
                                label="doctor:mcp")
            names = [n["name"] for n in ws.list_notes()]
            hit = any(n in (run.final_text or "") for n in names)
            (ok if hit else bad)("CLI + MCP under isolation",
                                 f"{tk}: agent answered {run.final_text[:60]!r} in {run.turns} turns"
                                 + ("" if hit else f"; expected one of {names[:3]}"))
        except Exception as e:  # noqa: BLE001
            bad("CLI + MCP under isolation", f"{type(e).__name__}: {str(e)[:160]}")

    # 8 -- git, for keep/discard commits
    if config.USE_GIT:
        (ok if shutil.which("git") else warn)("git", "found" if shutil.which("git")
                                              else "not found — snapshots still work, commits are skipped")

    width = max(len(n) for _, n, _ in results)
    print()
    for status, name, note in results:
        mark = {"PASS": "  ok  ", "WARN": " warn ", "FAIL": " FAIL "}[status]
        print(f"[{mark}] {name.ljust(width)}  {note}")
    n_fail = sum(1 for s, _, _ in results if s == "FAIL")
    n_warn = sum(1 for s, _, _ in results if s == "WARN")
    print(f"\n{len(results)} checks: {len(results) - n_fail - n_warn} pass, {n_warn} warn, {n_fail} fail")
    if n_fail:
        print("\nFix the FAILs before spending money on a run.")
        raise SystemExit(1)
    print("\nReady. Next: python prepare.py smoke   then   python research.py <TICKER> --profile quick")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("universe"); u.add_argument("--min", type=float, default=config.FLOAT_MIN_USD); u.add_argument("--max", type=float, default=config.FLOAT_MAX_USD)
    c = sub.add_parser("check"); c.add_argument("ticker")
    s = sub.add_parser("smoke"); s.add_argument("--cheap", action="store_true")
    d = sub.add_parser("doctor"); d.add_argument("--live", action="store_true",
                                                 help="also run one small Sonnet call through the MCP server")
    a = ap.parse_args()
    {"universe": cmd_universe, "check": cmd_check, "smoke": cmd_smoke, "doctor": cmd_doctor}[a.cmd](a)


if __name__ == "__main__":
    main()
