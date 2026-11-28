"""The research agent's tool surface. Every tool is a thin, typed wrapper over
the frozen data layer, bound to one ticker's workspace and (in the loop
phase) one branch. Nothing here can reach a network host except through
sources.HTTP, which enforces robots.txt and the blocked-host list.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

import config
from harness import sources as S
from harness import altdata as A
from harness.llm import Tool, ToolResult
from harness.schema import validate, model_ok, PITCH_SCHEMA, PITCH_SCHEMA_STRICT, all_source_ids
from harness.workspace import Workspace, Branch


def _j(x) -> str:
    return json.dumps(x, indent=1, ensure_ascii=False, default=str)


_NET_RE = re.compile(r"\b(requests|urllib|http\.client|httpx|aiohttp|socket|ftplib|smtplib|telnetlib|"
                     r"subprocess|os\.system|shutil\.rmtree|os\.remove|os\.unlink|webbrowser)\b")


# ---------------------------------------------------------------------------
# run_python sandbox. Model-written code runs with web text in its context, so
# prompt injection can reach it. Layers, none of which trusts the code:
#   1. a separate interpreter with -I (isolated mode) and an EMPTY environment:
#      no API keys, tokens or provider keys are visible to it;
#   2. a Python audit hook installed before the code runs (audit hooks cannot be
#      removed from Python code): no sockets, no subprocesses, no os.system /
#      exec / spawn, no ctypes, no file writes outside the working directory and
#      no reads outside the workspace, the source cache and the Python install;
#   3. on POSIX, CPU / memory / file-size limits;
#   4. in the cloud worker, the container itself (no secrets on disk, read-only
#      code, ephemeral filesystem).
# The regex pre-check above stays as a cheap first filter with a helpful message.
# ---------------------------------------------------------------------------
_SANDBOX_PRELUDE = r'''
import sys as _sys, os as _os
_WRITE = [_os.path.realpath(p) for p in __WRITE_DIRS__]
_READ = _WRITE + [_os.path.realpath(p) for p in __READ_DIRS__] + [
    _os.path.realpath(p) for p in {_sys.prefix, _sys.base_prefix, _sys.exec_prefix, _os.path.dirname(_os.__file__)}]
_BLOCK = ("socket.", "subprocess.", "os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.fork", "os.kill",
          "ctypes.", "winreg.", "_winapi.", "webbrowser.", "urllib.Request", "http.client.", "ftplib.", "smtplib.",
          "os.startfile", "pty.", "msvcrt.")
def _inside(p, roots):
    try:
        rp = _os.path.realpath(p)
    except Exception:
        return False
    return any(rp == r or rp.startswith(r + _os.sep) for r in roots)
def _hook(event, args):
    if event.startswith(_BLOCK):
        raise PermissionError(f"run_python sandbox: {event} is not allowed (no network, processes or native calls)")
    if event == "open" and args and isinstance(args[0], (str, bytes, _os.PathLike)):
        path = _os.fsdecode(args[0])
        mode = str(args[1] if len(args) > 1 and args[1] is not None else "r")
        flags = args[2] if len(args) > 2 and isinstance(args[2], int) else 0
        writing = any(c in mode for c in "wax+") or (flags & (_os.O_WRONLY | _os.O_RDWR | _os.O_CREAT | _os.O_APPEND))
        if writing and not _inside(path, _WRITE):
            raise PermissionError(f"run_python sandbox: writes are allowed only in the working directory ({path})")
        if not writing and not _inside(path, _READ):
            raise PermissionError(f"run_python sandbox: reading {path} is outside the workspace")
    if event in ("os.remove", "os.unlink", "os.rmdir", "shutil.rmtree", "os.rename", "os.replace") and args:
        if not _inside(_os.fsdecode(args[0]), _WRITE):
            raise PermissionError(f"run_python sandbox: {event} outside the working directory")
_sys.addaudithook(_hook)
del _hook
'''


def run_sandboxed(code: str, *, cwd: Path, read_dirs: list[Path], timeout: int | None = None) -> ToolResult:
    timeout = timeout or config.RUN_PYTHON_TIMEOUT_S
    cwd.mkdir(parents=True, exist_ok=True)
    src_root = next((d for d in read_dirs if d.name == "sources"), read_dirs[0] if read_dirs else cwd)
    notes_root = next((d for d in read_dirs if d.name == "notes"), cwd)
    prelude = (_SANDBOX_PRELUDE.replace("__WRITE_DIRS__", repr([str(cwd)]))
               .replace("__READ_DIRS__", repr([str(d) for d in read_dirs])))
    helpers = ("import os, sys, json, csv, re, math, statistics\n"
               f"SOURCES_DIR = {str(src_root)!r}\nNOTES_DIR = {str(notes_root)!r}\n"
               "def source_text(sid):\n    return open(os.path.join(SOURCES_DIR, sid + '.txt'), encoding='utf-8').read()\n"
               "def note_text(name):\n    return open(os.path.join(NOTES_DIR, name + '.md'), encoding='utf-8').read()\n\n")
    with tempfile.NamedTemporaryFile("w", suffix=".py", dir=cwd, delete=False, encoding="utf-8") as f:
        f.write(prelude + helpers + code)
        path = f.name
    env = {"PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    if sys.platform == "win32":                       # Windows needs these to start an interpreter at all
        for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
            if k in __import__("os").environ:
                env[k] = __import__("os").environ[k]

    def _limits():                                    # POSIX only
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (timeout, timeout + 5))
        resource.setrlimit(resource.RLIMIT_AS, (2 * 1024 ** 3, 2 * 1024 ** 3))
        resource.setrlimit(resource.RLIMIT_FSIZE, (200 * 1024 ** 2, 200 * 1024 ** 2))
    try:
        r = subprocess.run([sys.executable, "-I", path], cwd=str(cwd), capture_output=True, text=True, env=env,
                           timeout=timeout, encoding="utf-8", errors="replace",
                           preexec_fn=_limits if sys.platform != "win32" else None)
        out = (r.stdout or "")[-16000:]
        err = (r.stderr or "")[-4000:]
        return ToolResult(f"exit={r.returncode}\n--- stdout ---\n{out}\n--- stderr ---\n{err}", is_error=r.returncode != 0)
    except subprocess.TimeoutExpired:
        return ToolResult(f"timeout after {timeout}s", is_error=True)
    finally:
        Path(path).unlink(missing_ok=True)


def build_tools(ws: Workspace, branch: Branch | None, cik: int, *, mode: str) -> list[Tool]:
    """mode: 'base' | 'diverge' | 'loop'. The three modes expose different
    terminal tools (finish_task / propose_theses / write_pitch)."""
    tk = ws.ticker
    cache = ws.sources
    tools: list[Tool] = []

    # ------------------------------------------------------------------ EDGAR
    def edgar_filings(inp):
        forms = inp.get("forms") or None
        rows = S.EDGAR.filings(cik, forms=forms, limit=int(inp.get("limit", 40)), since=inp.get("since") or None)
        return ToolResult(_j([f.as_dict() for f in rows]))
    tools.append(Tool("edgar_filings", "List this company's SEC filings (newest first) with form, filing date, "
                      "8-K item codes, and the primary-document URL. forms e.g. ['10-K','10-Q','8-K','DEF 14A','4','SC 13D'].",
                      {"properties": {"forms": {"type": "array", "items": {"type": "string"}},
                                      "limit": {"type": "integer"}, "since": {"type": "string", "description": "YYYY-MM-DD"}},
                       "required": []}, edgar_filings))

    def edgar_exhibits(inp):
        acc = inp["accession"]
        f = next((x for x in S.EDGAR.filings(cik, limit=400) if x.accession == acc), None)
        if not f:
            return ToolResult(f"accession {acc} not found in recent filings", is_error=True)
        items = S.EDGAR.folder_index(cik, acc)
        return ToolResult(_j({"folder": f.folder, "files": [i.get("name") for i in items],
                              "ex99": S.EDGAR.exhibit_urls(f, "ex99")}))
    tools.append(Tool("edgar_exhibits", "List every file in a filing's folder (exhibits such as EX-99.1 earnings "
                      "releases, EX-10 contracts, EX-21 subsidiaries). Pass the accession number from edgar_filings.",
                      {"properties": {"accession": {"type": "string"}}, "required": ["accession"]}, edgar_exhibits))

    def edgar_fetch(inp):
        url = inp["url"]
        if "sec.gov" not in url:
            return ToolResult("edgar_fetch is for sec.gov URLs; use fetch_url for others", is_error=True)
        sid, text, meta = S.fetch_url(url, cache, kind="edgar", title=inp.get("title", ""))
        head = text[:3000]
        extra = ""
        if "10-K" in (meta.get("title") or "") or "10k" in url.lower():
            secs = S.slice_10k(text)
            if secs:
                extra = "\n\n10-K items found (chars): " + ", ".join(f"{k}:{len(v)}" for k, v in sorted(secs.items()))
                extra += "\nUse search_source / read_source to page; e.g. search_source(id, 'Item 7')."
        return ToolResult(f"source_id: {sid}\ntitle: {meta.get('title')}\nchars: {meta.get('chars')}{extra}\n\n--- head ---\n{head}")
    tools.append(Tool("edgar_fetch", "Fetch a sec.gov document (10-K, 10-Q, 8-K, exhibit, proxy, Form 4 XML) into the "
                      "source cache. Returns a source_id you MUST use when citing anything from it, plus the first "
                      "3000 chars. Page through the rest with read_source / search_source.",
                      {"properties": {"url": {"type": "string"}, "title": {"type": "string"}}, "required": ["url"]}, edgar_fetch))

    def xbrl_concepts(inp):
        rows = S.EDGAR.concepts(cik, inp.get("keyword", ""))[:60]
        return ToolResult(_j(rows))
    tools.append(Tool("xbrl_concepts", "Search this company's XBRL concept names (e.g. keyword 'revenue', 'segment', "
                      "'shares', 'backlog'). Returns concept, label, units, number of data points.",
                      {"properties": {"keyword": {"type": "string"}}, "required": ["keyword"]}, xbrl_concepts))

    def xbrl_series(inp):
        rows = S.EDGAR.series(cik, inp["concept"], inp.get("taxonomy") or None, inp.get("unit") or None,
                              frames_only=bool(inp.get("frames_only", True)))
        return ToolResult(_j(rows[-int(inp.get("last", 40)):]))
    tools.append(Tool("xbrl_series", "Time series for one XBRL concept from the company's filings. frames_only=true "
                      "returns deduplicated calendar frames (CY2025Q3, CY2025). Numbers here are citable: cite the "
                      "10-K/10-Q source_id that contains them, or fetch the companyfacts URL with fetch_url.",
                      {"properties": {"concept": {"type": "string"}, "taxonomy": {"type": "string"},
                                      "unit": {"type": "string"}, "frames_only": {"type": "boolean"}, "last": {"type": "integer"}},
                       "required": ["concept"]}, xbrl_series))

    def edgar_fulltext(inp):
        excl = cik if inp.get("exclude_self") else None
        return ToolResult(_j(S.EDGAR.fulltext(inp["query"], inp.get("forms") or None, inp.get("start") or None,
                                              inp.get("end") or None, exclude_cik=excl)))
    tools.append(Tool("edgar_fulltext", "SEC full-text search across ALL filers' documents since 2001 (phrase search "
                      "with quotes). Use it to find: who else names this company (customers, suppliers, competitors "
                      "that disclose it: query the company name with exclude_self=true, forms 10-K/10-Q/8-K); the "
                      "same KPI or accounting phrase at peers; contracts and exhibits. Returns filer, form, date and "
                      "a sec.gov URL to open with edgar_fetch.",
                      {"properties": {"query": {"type": "string", "description": "e.g. \"\\\"Acme Corp\\\" customer\" or \"\\\"book-to-bill\\\"\""},
                                      "forms": {"type": "array", "items": {"type": "string"}},
                                      "start": {"type": "string", "description": "YYYY-MM-DD"},
                                      "end": {"type": "string", "description": "YYYY-MM-DD"},
                                      "exclude_self": {"type": "boolean", "description": "drop this company's own filings"}},
                       "required": ["query"]}, edgar_fulltext))

    def insider_transactions(inp):
        rows = S.EDGAR.insider_transactions(cik, months=int(inp.get("months", 12)))
        return ToolResult(_j({"summary": S.summarize_insiders(rows), "rows": rows[:80]}))
    tools.append(Tool("insider_transactions", "Form 4 open-market buys/sells by insiders over the last N months, "
                      "with a summary. Cite the Form 4 URL via edgar_fetch if you use a specific transaction.",
                      {"properties": {"months": {"type": "integer"}}, "required": []}, insider_transactions))

    # ------------------------------------------------------------------ generic
    def fetch_url(inp):
        try:
            sid, text, meta = S.fetch_url(inp["url"], cache, kind=inp.get("kind", "web"), title=inp.get("title", ""))
        except S.FetchBlocked as e:
            return ToolResult(f"blocked: {e}", is_error=True)
        return ToolResult(f"source_id: {sid}\ntitle: {meta.get('title')}\nformat: {meta.get('format')}\nchars: {meta.get('chars')}"
                          f"\n\n--- head ---\n{text[:3000]}")
    tools.append(Tool("fetch_url", "Fetch any PUBLIC web page or PDF into the source cache (robots.txt is enforced; "
                      "login-walled hosts are blocked). Returns a source_id for citation and the first 3000 chars. "
                      "Use this for competitor IR pages, industry data, government datasets, press, company pricing "
                      "pages, franchise disclosure documents, foreign filings, etc.",
                      {"properties": {"url": {"type": "string"}, "kind": {"type": "string"}, "title": {"type": "string"}},
                       "required": ["url"]}, fetch_url))

    def wayback(inp):
        av = S.wayback_available(inp["url"], inp.get("timestamp", ""))
        if not av.get("available"):
            return ToolResult(_j({"available": False, "note": "no snapshot (or archive.org offline); try another date"}))
        sid, text, meta = S.fetch_url(av["url"], cache, kind="wayback", title=f"Wayback {av['timestamp']} {inp['url']}")
        return ToolResult(f"snapshot: {av['url']}\nsource_id: {sid}\nchars: {meta.get('chars')}\n\n--- head ---\n{text[:3000]}")
    tools.append(Tool("wayback", "Fetch the Internet Archive snapshot of a URL closest to a timestamp (YYYYMMDD). "
                      "Price archaeology, old product pages, old investor decks, what the site said a year ago.",
                      {"properties": {"url": {"type": "string"}, "timestamp": {"type": "string"}}, "required": ["url"]}, wayback))

    def news(inp):
        return ToolResult(_j(S.news(inp["query"], int(inp.get("n", 25)), int(inp.get("days", 90)))))
    tools.append(Tool("news", "Recent headlines for a query (GDELT). Best-effort and rate limited; the web_search "
                      "tool is usually better for news. To cite an article, fetch_url it.",
                      {"properties": {"query": {"type": "string"}, "n": {"type": "integer"}, "days": {"type": "integer"}},
                       "required": ["query"]}, news))

    def _yahoo_rows(t: str, years: int) -> list[dict]:
        y = A.yahoo_prices(t, f"{max(1, min(years, 10))}y")
        return y.get("rows") or []

    def prices(inp):
        years = int(inp.get("years", 3))
        bname = inp.get("benchmark", "SPY") or "SPY"
        px = S.prices(tk, years=years)
        bench = S.prices(bname, years=years) if px else None
        source = "price_provider"
        if not px:
            # No paid provider configured: Yahoo's public chart endpoint. The
            # old message ("no price history provider configured") made a
            # writer conclude price history "cannot be constructed" while the
            # red team pulled the same data through market_data (GTLB).
            px, bench, source = _yahoo_rows(tk, years), _yahoo_rows(bname, years), "yahoo/chart"
        if not px:
            return ToolResult(_j({"error": "no price history available", "last_price": S.last_price(tk)}), is_error=True)
        out = {"source": source, "benchmark": bname, "stats": S.price_stats(px, bench),
               "rows_tail": px[-int(inp.get("tail", 10)):]}
        sid = cache.put(_j(out), url=f"autopitch://prices/{tk}/{date.today().isoformat()}", title=f"price stats {tk}",
                        kind="market:prices", extra={"format": "json"})
        return ToolResult(f"source_id: {sid}\n" + _j(out))

    def event_reaction(inp):
        """Did the market already react to the disclosure the thesis leans on?"""
        dates = [d for d in (inp.get("dates") or []) if d][:12]
        bname = inp.get("benchmark", "SPY") or "SPY"
        rows, brows = _yahoo_rows(tk, 3), _yahoo_rows(bname, 3)
        if not rows or not brows:
            return ToolResult(_j({"error": "price history unavailable"}), is_error=True)
        bmap = {r["date"]: r["close"] for r in brows}
        idx = {r["date"]: i for i, r in enumerate(rows)}
        rets = [None] + [rows[i]["close"] / rows[i - 1]["close"] - 1 for i in range(1, len(rows))]
        out = []
        for d in dates:
            # first trading day on/after the event date (after-hours filings react next day)
            i0 = next((i for i, r in enumerate(rows) if r["date"] >= d), None)
            if i0 is None or i0 == 0:
                out.append({"date": d, "error": "outside price history"})
                continue
            def car(k):
                j = min(len(rows) - 1, i0 + k)
                a, b = rows[i0 - 1], rows[j]
                if a["date"] not in bmap or b["date"] not in bmap:
                    return None
                return round((b["close"] / a["close"] - 1) - (bmap[b["date"]] / bmap[a["date"]] - 1), 4)
            win = [r for r in rets[max(1, i0 - 61):i0 - 1] if r is not None]
            sd = (sum(x * x for x in win) / len(win)) ** 0.5 if win else None
            vol60 = [r["volume"] for r in rows[max(0, i0 - 61):i0 - 1] if r.get("volume")]
            vmult = round(rows[i0]["volume"] / (sum(vol60) / len(vol60)), 2) if vol60 and rows[i0].get("volume") else None
            c1 = car(1)
            out.append({"event_date": d, "reaction_day": rows[i0]["date"], "abnormal_return_day0_1": c1,
                        "abnormal_return_day0_5": car(5), "abnormal_return_day0_20": car(20),
                        "volume_multiple_day0": vmult, "daily_sd_60d": round(sd, 4) if sd else None,
                        "z_day0_1": round(c1 / (sd * 2 ** 0.5), 2) if (c1 is not None and sd) else None})
        res = {"ticker": tk, "benchmark": bname, "events": out,
               "how_to_read": "abnormal return = stock return minus benchmark return from the close before the "
                              "event. |z| > 2 or volume multiple > 3 means the market clearly reacted: an "
                              "'undigested' thesis must then argue why the reaction was too small or wrong."}
        sid = cache.put(_j(res), url=f"autopitch://event_reaction/{tk}/{'_'.join(dates)[:80]}",
                        title=f"event reaction {tk}", kind="market:event_reaction", extra={"format": "json"})
        return ToolResult(f"source_id: {sid}\n" + _j(res))
    tools.append(Tool("prices", "Daily closes and summary stats (returns, drawdown, relative to a benchmark ETF, "
                      "default SPY; pass a sector ETF such as XLK/XLI/XLY). Cached with a source_id.",
                      {"properties": {"years": {"type": "integer"}, "benchmark": {"type": "string"}, "tail": {"type": "integer"}},
                       "required": []}, prices))
    tools.append(Tool("event_reaction", "Event study: for each date (a filing, earnings release, 8-K, press "
                      "release), the stock's abnormal return vs a benchmark ETF over day 0-1, 0-5 and 0-20, the "
                      "volume multiple vs the prior 60 days, and a z-score. USE THIS on the disclosure your thesis "
                      "says is undigested: if the market already moved hard on it, the thesis must say why that "
                      "move was too small or wrong. Cached with a source_id.",
                      {"properties": {"dates": {"type": "array", "items": {"type": "string"},
                                                "description": "YYYY-MM-DD event dates (up to 12)"},
                                      "benchmark": {"type": "string"}},
                       "required": ["dates"]}, event_reaction))

    def company_profile(inp):
        prof = S.EDGAR.profile(cik)
        mc = S.market_cap(tk, cik)
        screen = ws.get_json("screen")
        tr = S.ingest_transcripts(tk, cache)
        return ToolResult(_j({"profile": prof, "market_cap": mc, "screen": screen, "transcripts_in_cache": tr,
                              "consensus_provider": S.consensus(tk), "today": date.today().isoformat()}))
    tools.append(Tool("company_profile", "SEC profile (SIC, FYE), market cap / public float, the stage-1 screen "
                      "result for this ticker, any user-supplied transcripts already in the cache, and whether a "
                      "consensus provider is configured.", {"properties": {}, "required": []}, company_profile))

    # ------------------------------------------------------------------ alt data
    def _alt(fn_name, arg_map=None):
        def run(inp):
            fn = A.REGISTRY[fn_name]
            kwargs = {(arg_map or {}).get(k, k): v for k, v in inp.items() if v not in (None, "")}
            out = fn(**kwargs)
            return ToolResult(_j(out), is_error=bool(isinstance(out, dict) and out.get("error")))
        return run

    def _cache_alt(name, data, url, kind):
        """Put an alt-data payload into the source cache so it can be cited."""
        sid = cache.put(_j(data), url=url, title=name, kind=kind,
                        extra={"format": "json", "note": "captured by autopitch at the time shown"})
        return sid

    def consensus(inp):
        t = (inp.get("ticker") or tk).upper()
        est = A.yahoo_estimates(t)
        if est.get("error"):
            return ToolResult(_j(est) + "\n\n[If this is rate limited, retry in a few minutes, or derive consensus "
                              "from guidance + public analyst commentary found with web_search.]", is_error=True)
        sid = _cache_alt(f"consensus snapshot {t}", est,
                         f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{t}", "consensus")
        return ToolResult(f"source_id: {sid}  (cite this for any consensus number)\n" + _j(est))
    tools.append(Tool("consensus", "THE 'what is priced in' TOOL. Analyst consensus for a ticker: EPS and revenue "
                      "estimates by quarter and fiscal year with analyst counts and high/low ranges, price target "
                      "mean/median/high/low, buy-hold-sell distribution and how it moved, next earnings date, "
                      "forward multiples, short interest and float stats, earnings surprise history, and recent "
                      "rating changes by firm. The result is cached and returns a source_id you cite.",
                      {"properties": {"ticker": {"type": "string"}}, "required": []}, consensus))

    def market_data(inp):
        t = (inp.get("ticker") or tk).upper()
        what = inp.get("what", "quote")
        fn = {"quote": lambda: A.yahoo_quote(t), "prices": lambda: A.yahoo_prices(t, inp.get("range", "2y")),
              "options": lambda: A.options(t, str(inp.get("around_date") or "")),       # Yahoo, CBOE fallback
              "short_interest": lambda: A.short_interest(t),                          # Nasdaq, FINRA fallback
              "institutional": lambda: A.nasdaq_institutional(t),
              "short_volume": lambda: A.finra_short_volume(t, int(inp.get("days", 30))),
              "insiders": lambda: A.openinsider(t)}.get(what)
        if fn is None:
            return ToolResult(f"unknown what={what}", is_error=True)
        out = fn()
        sid = _cache_alt(f"{what} {t}", out, f"autopitch://market/{what}/{t}", f"market:{what}")
        return ToolResult(f"source_id: {sid}\n" + _j(out), is_error=bool(out.get("error")))
    tools.append(Tool("market_data", "Market structure and positioning. what = quote | prices | options (implied vol "
                      "and skew around the next catalyst) | short_interest (exchange bi-monthly, days to cover) | "
                      "institutional (ownership %, top holders, position changes) | short_volume (FINRA daily "
                      "off-exchange short volume share) | insiders (aggregated Form 4 activity). Cached with a "
                      "source_id.",
                      {"properties": {"what": {"type": "string", "enum": ["quote", "prices", "options",
                                      "short_interest", "institutional", "short_volume", "insiders"]},
                                      "ticker": {"type": "string"}, "range": {"type": "string"},
                                      "days": {"type": "integer"},
                                      "around_date": {"type": "string", "description": "options: YYYY-MM-DD catalyst date; picks the expiry spanning it"}},
                       "required": ["what"]}, market_data))

    def prediction_markets(inp):
        q = inp["query"]
        out = {"kalshi": A.kalshi_search(q, int(inp.get("limit", 20))),
               "polymarket": A.polymarket_search(q), "manifold": A.manifold_search(q)}
        sid = _cache_alt(f"prediction markets {q}", out, f"autopitch://prediction/{q}", "prediction_markets")
        return ToolResult(f"source_id: {sid}\n" + _j(out) +
                          "\n\n[Kalshi lists per-company KPI series (headcount, deliveries, customer counts, "
                          "average fare) and earnings-call mention markets. Take a series_ticker from the results "
                          "and call kalshi_ladder to get the strike ladder and prices = implied probabilities.]")
    tools.append(Tool("prediction_markets", "Search Kalshi, Polymarket and Manifold for markets about a company, "
                      "its KPIs, or an event in your thesis. Market-implied odds are a second, independent read on "
                      "'what is priced in' — and on Kalshi they are often priced on the exact operating metric a "
                      "pitch forecasts.",
                      {"properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
                       "required": ["query"]}, prediction_markets))

    def kalshi_ladder(inp):
        out = A.kalshi_markets(inp["series_ticker"], int(inp.get("limit", 40)))
        sid = _cache_alt(f"kalshi ladder {inp['series_ticker']}", out,
                         f"https://kalshi.com/series/{inp['series_ticker']}", "kalshi")
        return ToolResult(f"source_id: {sid}\n" + _j(out), is_error=bool(out.get("error")))
    tools.append(Tool("kalshi_ladder", "The strike ladder and prices for one Kalshi series. Prices are in dollars "
                      "and read as implied probabilities; the ladder across strikes is the market's distribution "
                      "for that KPI. Check volume/open_interest before leaning on a price.",
                      {"properties": {"series_ticker": {"type": "string"}, "limit": {"type": "integer"}},
                       "required": ["series_ticker"]}, kalshi_ladder))

    def product_adoption(inp):
        what = inp["what"]
        args = {k: v for k, v in inp.items() if k != "what" and v not in (None, "")}
        fn = {"github_repo": A.github_repo, "github_search": A.github_search, "npm": A.npm_downloads,
              "pypi": A.pypi_downloads, "docker": A.dockerhub_pulls, "app_search": A.app_store_search,
              "app_lookup": A.app_store_lookup, "app_charts": A.app_store_top_charts, "steam": A.steam_app}.get(what)
        if fn is None:
            return ToolResult(f"unknown what={what}", is_error=True)
        out = fn(**args)
        sid = _cache_alt(f"{what} {args}", out, f"autopitch://product/{what}/{list(args.values())[:1]}", f"product:{what}")
        return ToolResult(f"source_id: {sid}\n" + _j(out), is_error=bool(out.get("error")))
    tools.append(Tool("product_adoption", "Product-level demand proxies a filing will not give you. "
                      "what=github_repo (full_name) | github_search (query) | npm (package) | pypi (package) | "
                      "docker (repo) | app_search (term) | app_lookup (app_id: rating COUNT is a public install "
                      "proxy — snapshot it, or pull old values from Wayback, for an adoption series) | "
                      "app_charts | steam (appid).",
                      {"properties": {"what": {"type": "string"}, "full_name": {"type": "string"},
                                      "query": {"type": "string"}, "package": {"type": "string"},
                                      "repo": {"type": "string"}, "term": {"type": "string"},
                                      "app_id": {"type": "string"}, "appid": {"type": "string"},
                                      "country": {"type": "string"}, "kind": {"type": "string"},
                                      "limit": {"type": "integer"}, "period": {"type": "string"},
                                      "genre": {"type": "string"}},
                       "required": ["what"]}, product_adoption))

    def hiring(inp):
        out = A.job_board(inp["company_slug"], inp.get("provider", "greenhouse"))
        sid = _cache_alt(f"job board {inp['company_slug']}", out,
                         f"autopitch://jobs/{inp.get('provider','greenhouse')}/{inp['company_slug']}", "hiring")
        return ToolResult(f"source_id: {sid}\n" + _j(out), is_error=bool(out.get("error")))
    tools.append(Tool("hiring", "Open roles from a company's public ATS board, counted by department and location. "
                      "Where management is hiring is where it is spending, months before opex shows it. Try the "
                      "company's slug on greenhouse, then lever, then ashby (find the right one by fetching the "
                      "company's careers page first).",
                      {"properties": {"company_slug": {"type": "string"},
                                      "provider": {"type": "string", "enum": ["greenhouse", "lever", "ashby"]}},
                       "required": ["company_slug"]}, hiring))

    def public_datasets(inp):
        what = inp["what"]
        args = {k: v for k, v in inp.items() if k != "what" and v not in (None, "")}
        fn = {"federal_awards": A.usaspending_awards, "clinical_trials": A.clinical_trials,
              "openfda": A.openfda_events, "lobbying": A.senate_lobbying, "bls": A.bls_series,
              "trade": A.comtrade, "fred": A.fred_series, "wikipedia": A.wikipedia_pageviews,
              "hn": A.hn_search, "news": A.gdelt_news}.get(what)
        if fn is None:
            return ToolResult(f"unknown what={what}", is_error=True)
        out = fn(**args)
        sid = _cache_alt(f"{what} {args}", out, f"autopitch://dataset/{what}", f"dataset:{what}")
        return ToolResult(f"source_id: {sid}\n" + _j(out), is_error=bool(out.get("error")))
    tools.append(Tool("public_datasets", "Government, macro and attention datasets. "
                      "what=federal_awards (recipient: US contract awards) | clinical_trials (sponsor) | "
                      "openfda (query) | lobbying (client: what they lobby on, quarterly spend) | bls (series_id) | "
                      "trade (UN Comtrade by HS code) | fred (series_id) | wikipedia (article: monthly pageviews) | "
                      "hn (query: Hacker News volume and sentiment) | news (query: GDELT headlines).",
                      {"properties": {"what": {"type": "string"}, "recipient": {"type": "string"},
                                      "sponsor": {"type": "string"}, "client": {"type": "string"},
                                      "query": {"type": "string"}, "series_id": {"type": "string"},
                                      "article": {"type": "string"}, "hs_code": {"type": "string"},
                                      "reporter": {"type": "integer"}, "period": {"type": "string"},
                                      "flow": {"type": "string"}, "months": {"type": "integer"},
                                      "days": {"type": "integer"}, "limit": {"type": "integer"},
                                      "start": {"type": "string"}, "end": {"type": "string"},
                                      "endpoint": {"type": "string"}},
                       "required": ["what"]}, public_datasets))

    def wayback_history(inp):
        out = A.wayback_snapshots(inp["url"], inp.get("from_year"), int(inp.get("limit", 40)))
        return ToolResult(_j(out) + "\n\n[Fetch any snapshot_url with fetch_url to cite what the page said then. "
                          "Pricing pages, product pages and job pages are the highest-signal targets.]",
                          is_error=bool(out.get("error")))
    tools.append(Tool("wayback_history", "Every archived snapshot of a URL (the CDX index), so you can see when a "
                      "page changed. Then fetch_url the snapshot you want.",
                      {"properties": {"url": {"type": "string"}, "from_year": {"type": "integer"},
                                      "limit": {"type": "integer"}}, "required": ["url"]}, wayback_history))

    # ------------------------------------------------------------------ cache
    def read_source(inp):
        sid = inp["source_id"]
        if not cache.has(sid):
            return ToolResult(f"unknown source_id {sid}", is_error=True)
        text = cache.text(sid)
        start = max(0, int(inp.get("start", 0)))
        length = min(int(inp.get("length", 12000)), config.READ_PAGE_MAX_CHARS)
        return ToolResult(f"[{sid} chars {start}-{min(len(text), start + length)} of {len(text)}]\n" + text[start:start + length])
    tools.append(Tool("read_source", "Read a page of a cached source by character offset.",
                      {"properties": {"source_id": {"type": "string"}, "start": {"type": "integer"}, "length": {"type": "integer"}},
                       "required": ["source_id"]}, read_source))

    def search_source(inp):
        sid = inp["source_id"]
        if not cache.has(sid):
            return ToolResult(f"unknown source_id {sid}", is_error=True)
        text = cache.text(sid)
        q = inp["query"]
        ctx = int(inp.get("context", 600))
        hits = []
        for m in re.finditer(re.escape(q), text, re.I):
            a = max(0, m.start() - ctx)
            hits.append({"offset": m.start(), "excerpt": text[a:m.end() + ctx]})
            if len(hits) >= int(inp.get("max_hits", 8)):
                break
        return ToolResult(_j({"query": q, "n_hits": len(hits), "hits": hits}) if hits else f"no hits for {q!r} in {sid}")
    tools.append(Tool("search_source", "Find a phrase inside a cached source and return surrounding text with offsets "
                      "(then read_source from that offset). Case-insensitive literal match.",
                      {"properties": {"source_id": {"type": "string"}, "query": {"type": "string"},
                                      "context": {"type": "integer"}, "max_hits": {"type": "integer"}},
                       "required": ["source_id", "query"]}, search_source))

    def list_sources(inp):
        rows = [{k: m.get(k) for k in ("id", "title", "kind", "chars", "url")} for m in cache.listing()]
        return ToolResult(_j(rows))
    tools.append(Tool("list_sources", "List everything in the source cache (id, title, kind, chars, url).",
                      {"properties": {}, "required": []}, list_sources))

    # ------------------------------------------------------------------ notes
    def write_note(inp):
        if mode == "attack":
            return ToolResult("the red team is read-only: it does not write notes", is_error=True)
        p = ws.write_note(inp["name"], inp["content"])
        return ToolResult(f"saved note {p.stem} ({len(inp['content'])} chars)")
    tools.append(Tool("write_note", "Save/overwrite a working note (markdown). Notes persist across iterations and are "
                      "your memory: kpi_tree, language_diff, priced_in, debate_map, competitor_read, datasets, ...",
                      {"properties": {"name": {"type": "string"}, "content": {"type": "string"}},
                       "required": ["name", "content"]}, write_note))

    def read_note(inp):
        try:
            return ToolResult(ws.read_note(inp["name"]))
        except FileNotFoundError as e:
            return ToolResult(str(e), is_error=True)
    tools.append(Tool("read_note", "Read a note by name.", {"properties": {"name": {"type": "string"}}, "required": ["name"]}, read_note))

    def list_notes(inp):
        return ToolResult(_j(ws.list_notes()))
    tools.append(Tool("list_notes", "List notes.", {"properties": {}, "required": []}, list_notes))

    # ------------------------------------------------------------------ python sandbox
    def run_python(inp):
        code = inp["code"]
        if _NET_RE.search(code):
            return ToolResult("rejected: network/process/deletion calls are not allowed in run_python. All fetching "
                              "goes through fetch_url/edgar_fetch so robots.txt and caching are enforced.", is_error=True)
        cwd = (branch.dir if branch else ws.root)
        return run_sandboxed(code, cwd=Path(cwd), read_dirs=[Path(cache.root), Path(ws.notes_dir), Path(ws.root)])
    tools.append(Tool("run_python", "Run a Python snippet (stdlib only; no network) with helpers source_text(sid) and "
                      "note_text(name). Use it to build datasets from cached sources, reconcile series, regress, "
                      "compute a reverse DCF, or write CSVs into the working directory. Print what you need back.",
                      {"properties": {"code": {"type": "string"}}, "required": ["code"]}, run_python))

    # ------------------------------------------------------------------ terminal tools by mode
    if mode in ("base", "deep"):
        def finish_task(inp):
            return ToolResult("task finished", stop=True, payload={"summary": inp.get("summary", "")})
        tools.append(Tool("finish_task", "Call when the assigned task's notes are written. Include a 3-6 line summary.",
                          {"properties": {"summary": {"type": "string"}}, "required": ["summary"]}, finish_task))

    if mode == "attack":
        from harness.judge import _REDTEAM_SCHEMA

        def submit_attack(inp):
            atk = inp["attack"]
            ev = atk.get("contradicting_evidence") or []
            good = [e for e in ev if e.get("source_ids") and all(cache.has(s) for s in e["source_ids"])]
            if not good:
                return ToolResult(
                    "attack rejected: contradicting_evidence needs at least one item whose source_ids are in the "
                    "cache. Go pull a document that cuts against the thesis (a competitor filing, the consensus "
                    "snapshot, a positioning series, a prediction market) and cite it.", is_error=True)
            return ToolResult(f"attack recorded ({len(good)} pieces of contradicting evidence)",
                              stop=True, payload=atk)
        tools.append(Tool("submit_attack", "Submit the finished attack. Call exactly once, after you have pulled "
                          "evidence. At least one contradicting_evidence item must cite a source_id you fetched.",
                          {"properties": {"attack": _REDTEAM_SCHEMA}, "required": ["attack"]}, submit_attack))

    if mode == "diverge":
        def propose_theses(inp):
            th = inp["theses"]
            # Each divergence run is one mandate among several, so the per-run
            # floor is a fraction of the total candidate pool, not the whole of it.
            floor = max(4, config.N_CANDIDATE_THESES // 2)
            if len(th) < floor:
                return ToolResult(f"need at least {floor} theses in this run, got {len(th)}", is_error=True)
            return ToolResult(f"{len(th)} theses recorded", stop=True, payload={"theses": th})
        tools.append(Tool("propose_theses", f"Submit {max(4, config.N_CANDIDATE_THESES // 2)}+ candidate theses spanning long AND "
                          "short and different archetypes. Each: direction, one-sentence thesis, what consensus "
                          "believes, why it is wrong, the single variable it turns on, the evidence you could gather "
                          "from public sources, the hard catalyst and date, why the mispricing exists, and a "
                          "self-rated contrarian score 1-10.",
                          {"properties": {"theses": {"type": "array", "items": {
                              "type": "object",
                              "properties": {"direction": {"type": "string", "enum": ["long", "short"]},
                                             "thesis": {"type": "string"}, "consensus": {"type": "string"},
                                             "why_wrong": {"type": "string"}, "key_variable": {"type": "string"},
                                             "evidence_plan": {"type": "string"}, "catalyst": {"type": "string"},
                                             "catalyst_date": {"type": "string"}, "why_mispricing_exists": {"type": "string"},
                                             "archetype": {"type": "string"}, "contrarian_score": {"type": "integer"},
                                             "evidence_gettable_score": {"type": "integer"}},
                              "required": ["direction", "thesis", "consensus", "why_wrong", "key_variable", "evidence_plan",
                                           "catalyst", "catalyst_date", "why_mispricing_exists", "archetype",
                                           "contrarian_score", "evidence_gettable_score"],
                              "additionalProperties": False}}},
                           "required": ["theses"]}, propose_theses))

    if mode == "loop":
        assert branch is not None

        def write_model(inp):
            ok, why = model_ok(inp["csv"])
            if not ok:
                return ToolResult(f"model rejected: {why}", is_error=True)
            branch.write_model(inp["csv"])
            return ToolResult(f"model.csv saved ({why})")
        tools.append(Tool("write_model", "Save model.csv. Format: header 'line_item,unit,<hist cols>,<FY1E_base>,"
                          "<FY1E_bull>,<FY1E_bear>,<FY2E_base>,...,source_or_assumption'; one row per driver and P&L "
                          "line (units x price x mix by segment, then revenue, margins, EBIT, FCF, EPS, and the "
                          "valuation bridge). The thesis driver must be a named line item. >=8 rows.",
                          {"properties": {"csv": {"type": "string"}}, "required": ["csv"]}, write_model))

        gate_rejections = [0]

        def write_pitch(inp):
            pitch = inp["pitch"]
            errs = validate(pitch, strict=True)
            if errs:
                return ToolResult("pitch rejected by schema:\n" + "\n".join(errs[:30]), is_error=True)
            missing = sorted({s for s in _all_ids(pitch) if not cache.has(s)})
            if missing:
                return ToolResult(f"pitch rejected: these source_ids are not in the cache: {missing[:20]}", is_error=True)
            if not branch.model_path.exists():
                return ToolResult("pitch rejected: call write_model first (model.csv missing)", is_error=True)
            # v2 (10-01): run the deterministic gates HERE, in the writer's own
            # session. A pitch that fails one used to be submitted, fact-checked
            # (about $1), and only then discarded as a lost iteration (about
            # $3). Failing fast costs a few turns instead. After
            # MAX_INSESSION_GATE_REJECTIONS the pitch goes through as written
            # and the evaluation records the failed gate, so a gate the
            # writer cannot satisfy cannot loop forever.
            failed = _quick_gate_failures(pitch)
            if failed and gate_rejections[0] < config.MAX_INSESSION_GATE_REJECTIONS:
                gate_rejections[0] += 1
                return ToolResult(
                    f"pitch NOT saved ({gate_rejections[0]}/{config.MAX_INSESSION_GATE_REJECTIONS}): "
                    "these deterministic gates fail. Fix them and call write_pitch again; you do not need to redo "
                    "research for a formatting or arithmetic failure.\n"
                    + "\n".join(f"- {name}: {why}" for name, why in failed), is_error=True)
            branch.write_pitch(pitch)
            return ToolResult("pitch saved; evaluation will run now", stop=True, payload={"pitch": pitch})

        def _quick_gate_failures(pitch: dict) -> list[tuple[str, str]]:
            """The claim-independent gates (everything except the ones that need the
            verifier). External numbers (SEC shares, live quote) are best effort."""
            from harness.schema import hard_gates, SKIP_PREVERIFY
            try:
                shares = S.EDGAR.shares_outstanding(cik)[0]
            except Exception:  # noqa: BLE001
                shares = None
            try:
                live = S.last_price(tk).get("price")
            except Exception:  # noqa: BLE001
                live = None
            kind = lambda sid: (cache.meta(sid) or {}).get("kind")  # noqa: E731
            gates = hard_gates(pitch, cache.has, branch.model_csv(), shares_outstanding=shares, live_price=live,
                               cache_kind=kind)
            return [(k, v[1]) for k, v in gates.items() if not v[0] and k not in SKIP_PREVERIFY]
        tools.append(Tool("write_pitch", "Submit the full pitch object (schema in program.md). This ends the iteration and "
                          "triggers the fact-check, red team and judge, but FIRST the deterministic gates run: if one "
                          "fails you get the list back and may fix and resubmit. Every source_id must exist in the "
                          "cache; every claim needs a verbatim quote from its source.",
                          {"properties": {"pitch": PITCH_SCHEMA_STRICT}, "required": ["pitch"]}, write_pitch))

    return tools


def _all_ids(pitch: dict) -> set[str]:
    return all_source_ids(pitch)
