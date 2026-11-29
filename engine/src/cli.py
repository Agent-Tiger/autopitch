"""autopitch command line.

  autopitch research NVDA --profile quick
  autopitch research CROX --profile notes --docs my_call_notes.txt
  autopitch screen --tickers AAPL,MSFT,CROX,DECK --top 10
  autopitch screen --all --sectors consumer,industrial --cap-min 2e9 --cap-max 20e9
  autopitch rank --file my_universe.txt --experiments 5 --profile quick
  autopitch reprice --run-dir ~/.autopitch/runs/20261128-research-NVDA
  autopitch export --run-dir ... out.json
  autopitch doctor [--live]
  autopitch connect --token apw_...          # run your website jobs on this computer

Global options (before the command): --home, --run-dir, --mandate, --backend.
Every run gets its own folder under $AUTOPITCH_HOME/runs/ unless --run-dir is
given; runs never share a funnel, leaderboard or ticker workspace.

Environment is set first and the engine is imported after, because config
reads it at import time. research and rank run as subprocesses (each its own
process, so a crash cannot take the caller down and resumes work as before).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

SRC = Path(__file__).resolve().parent


def _env(a, kind: str, label: str = "") -> dict:
    home = Path(a.home or os.environ.get("AUTOPITCH_HOME") or (Path.home() / ".autopitch")).expanduser().resolve()
    if a.run_dir:
        run_dir = Path(a.run_dir).expanduser().resolve()
    else:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        run_dir = home / "runs" / f"{stamp}-{kind}{('-' + label) if label else ''}"
    run_dir.mkdir(parents=True, exist_ok=True)
    os.environ["AUTOPITCH_HOME"] = str(home)
    os.environ["AUTOPITCH_RUN_DIR"] = str(run_dir)
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    if a.mandate:
        os.environ["AUTOPITCH_MANDATE"] = a.mandate
    if a.backend:
        os.environ["AUTOPITCH_BACKEND"] = a.backend
    if not os.environ.get("AUTOPITCH_CONTACT"):
        print("note: set AUTOPITCH_CONTACT to an email or URL; SEC EDGAR asks every client to identify itself.",
              file=sys.stderr)
    print(f"[autopitch] run folder: {run_dir}", file=sys.stderr)
    return dict(os.environ)


def _tickers(a) -> list[str] | None:
    out: list[str] = []
    if getattr(a, "tickers", None):
        out += [t for t in a.tickers.replace(" ", ",").split(",") if t.strip()]
    if getattr(a, "file", None):
        for line in Path(a.file).read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                out += [t for t in line.replace("\t", ",").replace(" ", ",").split(",") if t.strip()][:1]
    return [t.strip().upper() for t in out] or None


def _build_universe(a) -> int:
    """Write <run>/universe.tsv from a ticker list, or from filters over all filers."""
    import config
    from harness import universe as U
    tick = _tickers(a)
    if tick:
        rows = U.from_tickers(tick)
    else:
        sic = None
        if getattr(a, "sectors", None):
            names = [s.strip().lower() for s in a.sectors.split(",") if s.strip()]
            bad = [s for s in names if s not in config.SIC_SETS]
            if bad:
                raise SystemExit(f"unknown sectors {bad}; choose from {sorted(config.SIC_SETS)}")
            sic = set().union(*(config.SIC_SETS[s] for s in names))
        lo = float(a.cap_min) / 3 if getattr(a, "cap_min", None) else None
        hi = float(a.cap_max) * 1.5 if getattr(a, "cap_max", None) else None
        rows = U.build(sic_codes=sic if sic is not None else (config.UNIVERSE_SIC or set()), mcap_min=lo, mcap_max=hi)
    U.save(rows, config.RUN_DIR / "universe.tsv")
    print(f"[universe] {len(rows)} names -> {config.RUN_DIR / 'universe.tsv'}", file=sys.stderr)
    return len(rows)


def cmd_research(a) -> int:
    env = _env(a, "research", a.ticker.upper())
    if a.docs:
        rc = subprocess.run([sys.executable, str(SRC / "ingest_docs.py"), a.ticker, *a.docs], cwd=SRC, env=env).returncode
        if rc:
            return rc
    cmd = [sys.executable, "-u", str(SRC / "research.py"), a.ticker.upper(), "--profile", a.profile]
    for flag, val in (("--budget", a.budget), ("--iters", a.iters), ("--branches", a.branches)):
        if val is not None:
            cmd += [flag, str(val)]
    return subprocess.run(cmd, cwd=SRC, env=env).returncode


def cmd_screen(a) -> int:
    _env(a, "screen")
    if a.cap_min or a.cap_max:
        m = {"extends": os.environ.get("AUTOPITCH_MANDATE", "general")}
        if a.cap_min:
            m["mcap_min_usd"] = float(a.cap_min)
        if a.cap_max:
            m["mcap_max_usd"] = float(a.cap_max)
        import json
        os.environ["AUTOPITCH_MANDATE"] = json.dumps(m)
    if not (a.tickers or a.file or a.all):
        raise SystemExit("give --tickers, --file or --all")
    n = _build_universe(a)
    if not n:
        print("no names resolved; nothing to screen", file=sys.stderr)
        return 1
    from harness import quant_screen as Q
    from harness import universe as U
    import config
    rows = Q.run(U.load(config.RUN_DIR / "universe.tsv"), workers=a.workers)
    Q.save(rows)
    print(f"{'rank':>4} {'ticker':<7} {'debate':>6} {'long':>5} {'short':>5} {'lean':<8} flags")
    for r in rows[: a.top]:
        print(f"{r['rank']:>4} {r['ticker']:<7} {r['composite']:>6.3f} {r.get('long_setup') or 0:>5.2f} "
              f"{r.get('short_setup') or 0:>5.2f} {str(r.get('lean')):<8} {', '.join(r['flags'][:4])}")
    print(f"[screen] full results: {Q.QS_TSV}", file=sys.stderr)
    return 0


def cmd_rank(a) -> int:
    env = _env(a, "rank")
    if a.tickers or a.file or a.all:
        _build_universe(a)
    env = dict(os.environ)
    env["AUTOPITCH_PROFILE"] = a.profile
    cmd = [sys.executable, "-u", str(SRC / "rank.py"), "--experiments", str(a.experiments)]
    if a.iters:
        cmd += ["--iters", str(a.iters)]
    return subprocess.run(cmd, cwd=SRC, env=env).returncode


def cmd_reprice(a) -> int:
    _env(a, "reprice")
    import reprice
    reprice.reprice_run()
    return 0


def cmd_export(a) -> int:
    _env(a, "export")
    import json
    import export
    data = export.collect()
    text = json.dumps(data, indent=1, default=str, ensure_ascii=False)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0


def cmd_doctor(a) -> int:
    env = _env(a, "doctor")
    cmd = [sys.executable, str(SRC / "prepare.py"), "doctor"] + (["--live"] if a.live else [])
    return subprocess.run(cmd, cwd=SRC, env=env).returncode


def cmd_connect(a) -> int:
    if a.home:
        os.environ["AUTOPITCH_HOME"] = str(Path(a.home).expanduser().resolve())
    import connect
    return connect.run(a.token, a.site, a.contact, a.stay, a.once)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="autopitch", description="Equity research engine: screen, research, rank.")
    ap.add_argument("--home", help="state folder (default ~/.autopitch or $AUTOPITCH_HOME)")
    ap.add_argument("--run-dir", help="run folder (default: a new folder under $HOME/runs)")
    ap.add_argument("--mandate", help="mandate preset (general, long-only, bam-2026, point72-2026) or a .json path")
    ap.add_argument("--backend", choices=["cli", "api"], help="cli = Claude Code on your subscription; api = API key")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("research", help="research one ticker")
    r.add_argument("ticker")
    r.add_argument("--profile", default="quick", choices=["notes", "quick", "standard", "deep"])
    r.add_argument("--budget", type=float)
    r.add_argument("--iters", type=int)
    r.add_argument("--branches", type=int)
    r.add_argument("--docs", nargs="*", help="your own documents (PDF/TXT/MD/HTML/CSV) to load for this ticker")
    r.set_defaults(fn=cmd_research)

    def universe_args(p):
        p.add_argument("--tickers", help="comma-separated tickers")
        p.add_argument("--file", help="text file, one ticker per line")
        p.add_argument("--all", action="store_true", help="every US-listed 10-K filer that passes the filters")
        p.add_argument("--sectors", help="comma list: tmt, industrial, consumer (default all sectors)")
        p.add_argument("--cap-min", help="minimum market cap, USD (e.g. 2e9)")
        p.add_argument("--cap-max", help="maximum market cap, USD")

    s = sub.add_parser("screen", help="free quantitative screen of a universe (no LLM)")
    universe_args(s)
    s.add_argument("--top", type=int, default=25)
    s.add_argument("--workers", type=int, default=6)
    s.set_defaults(fn=cmd_screen)

    k = sub.add_parser("rank", help="screen, research and rank ideas across a universe")
    universe_args(k)
    k.add_argument("--experiments", type=int, default=3, help="number of ideas to research")
    k.add_argument("--profile", default="quick", choices=["quick", "standard", "deep"])
    k.add_argument("--iters", type=int)
    k.set_defaults(fn=cmd_rank)

    rp = sub.add_parser("reprice", help="mark finished ideas to market (free)")
    rp.set_defaults(fn=cmd_reprice)

    ex = sub.add_parser("export", help="bundle a run's results as JSON")
    ex.add_argument("out", nargs="?")
    ex.set_defaults(fn=cmd_export)

    d = sub.add_parser("doctor", help="check the environment")
    d.add_argument("--live", action="store_true", help="also make one tiny model call")
    d.set_defaults(fn=cmd_doctor)

    c = sub.add_parser("connect", help="run the jobs you queue on the website, here, on your own Claude login")
    c.add_argument("--token", help="personal worker token from the website (saved after the first use)")
    c.add_argument("--site", help="website address (default https://autopitch-one.vercel.app)")
    c.add_argument("--contact", help="your email or website, sent to data sources such as SEC EDGAR")
    c.add_argument("--stay", action="store_true", help="keep running instead of stopping after an idle hour")
    c.add_argument("--once", action="store_true", help="run at most one queued job, then exit")
    c.set_defaults(fn=cmd_connect)

    a = ap.parse_args(argv)
    sys.path.insert(0, str(SRC))
    return int(a.fn(a) or 0)


if __name__ == "__main__":
    sys.exit(main())
