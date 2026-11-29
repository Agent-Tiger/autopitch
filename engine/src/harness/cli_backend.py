"""Claude Code CLI backend: runs the loop on a claude.ai subscription instead
of an API key, by shelling out to `claude -p`.

Same surface as harness.llm.LLM (text / json / run_agent), so research.py,
screen.py and evaluate.py do not care which backend is active.

How an agent turn works here:
  1. write an MCP config pointing at `python -m harness.mcp_server` bound to
     this ticker / mode / branch
  2. invoke `claude -p <prompt> --model ... --effort ... --mcp-config ...
     --strict-mcp-config --allowedTools mcp__autopitch__* WebSearch WebFetch
     --output-format json`
  3. Claude Code runs the agent loop and executes tools inside our MCP server
  4. read the result JSON (cost, usage, final text) and the payload file the
     MCP server appended to

Structured output uses the CLI's own --json-schema, which returns a validated
object in `structured_output`.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

import config
from harness.llm import AgentRun, CostMeter, Tool, is_concession

# Match the shapes a plan/rate limit actually arrives in. The first version of
# this required "resets at", and the real message says "resets 4:20am" - so the
# retry never fired and a whole run died five seconds per task.
#
# A plan limit means "come back in an hour"; a transient capacity or network
# error means "try again in thirty seconds". These used to share one pattern,
# which cost a live run fifteen minutes of wall clock on an "Overloaded" that
# would have cleared on the next attempt. They now get separate patterns,
# separate retry budgets and separate backoffs.
_USAGE_LIMIT_RE = re.compile(
    r"(hit your limit|usage limit|limit reached|reached your limit|out of (?:usage|credit)|"
    r"insufficient credit|quota|resets?\s|"
    # 09-29: "You've hit your individual spend limit · run /usage-credits to ask
    # your admin for a higher limit" carries no reset time and was treated as
    # a crash. Also the session/weekly/model-family variants.
    r"hit your \w+(?: \w+)? limit|spend limit|usage-credits|session limit|weekly limit)", re.I)

_TRANSIENT_RE = re.compile(
    r"(overloaded|too many requests|rate limit|try again later|service unavailable|"
    r"bad gateway|gateway timeout|internal server error|unable to connect|"
    r"connection (?:reset|refused|error|aborted)|socket hang up|econnreset|etimedout|"
    r"status (?:429|500|502|503|504))", re.I)

# No network at all (2026-09-29: Wi-Fi was down 11:54-13:29 and every call
# failed with "Can't reach the API server ... (ENOTFOUND)"; AGX and RBA were
# burned as crashes). These wait for connectivity, however long it takes,
# without spending any retry budget.
_OFFLINE_RE = re.compile(
    r"(can.t reach the api|cannot reach|enotfound|eai_again|getaddrinfo|network is unreachable|"
    r"no internet|check your internet|name resolution|dns)", re.I)


def _online(host: str = "api.anthropic.com", port: int = 443, timeout: float = 5.0) -> bool:
    import socket
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _wait_for_network(log: Callable[[str], None]) -> None:
    """Block until the API host is reachable; log every 5 minutes."""
    if _online():
        return
    t0 = time.time()
    last = 0.0
    log("[cli] network down (API host unreachable); waiting for it to come back")
    while not _online():
        if time.time() - last >= 300:
            log(f"[cli] still offline after {(time.time() - t0) / 60:.0f} min")
            last = time.time()
        time.sleep(30)
    log(f"[cli] network back after {(time.time() - t0) / 60:.0f} min")

# "resets 4:20am (America/Chicago)" / "resets at 16:40" -> when to wake up.
_RESET_AT_RE = re.compile(r"resets?\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", re.I)


# Awake-time timeout: poll the CLI every _POLL_S; a step longer than
# _SUSPEND_GAP_S means this process was frozen by a sleep, not working.
_POLL_S = 5
_SUSPEND_GAP_S = 60


def _transient_nap(attempt: int) -> int:
    """30s, 60s, 2m, 4m, 8m ... capped. Attempt is 1-based."""
    return min(config.TRANSIENT_MAX_SLEEP_S, 30 * (2 ** max(0, attempt - 1)))


def _read_payloads(path: "Path | None") -> list:
    """Terminal tool payloads the MCP server has written so far.

    Read on the happy path and again after a timeout, so a killed agent still
    yields the work it finished before the clock ran out.
    """
    if not path or not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            blob = json.loads(line)
        except json.JSONDecodeError:
            continue
        out.append(blob.get("payload"))
    return out


def current_account() -> tuple[str, str]:
    """(account uuid, email) of the claude.ai login the CLI will use next,
    from ~/.claude.json. ('', '') if unreadable. Cheap; read before every
    call and during waits."""
    try:
        p = Path(os.path.expanduser("~")) / ".claude.json"
        oa = (json.loads(p.read_text(encoding="utf-8")) or {}).get("oauthAccount") or {}
        return str(oa.get("accountUuid") or ""), str(oa.get("emailAddress") or "")
    except (OSError, ValueError):
        return "", ""


def _sleep_until(seconds: int, log: Callable[[str], None], why: str, abort_on_login_change: bool = False) -> None:
    """Sleep in short chunks against a wall-clock deadline.

    One long time.sleep() is fragile and invisible: on Windows a power-state
    transition can leave a 62-minute sleep unelapsed hours later, and the run
    looks identical to a hang. Chunking re-checks real time, survives clock
    weirdness, and logs progress so a watcher can tell sleeping from stuck.

    A plan-limit wait belongs to the account that hit the limit. When the user
    logs the CLI in to another account (`claude /login`) the wait is moot, so
    it ends within 30 s and the call is retried on the new login (09-29: RBA
    slept 90 min on the old account's timer after he had switched).
    """
    deadline = time.time() + seconds
    last_note = 0.0
    start_acct = current_account()[0] if abort_on_login_change else ""
    while True:
        remaining = deadline - time.time()
        if remaining <= 0:
            log(f"[cli] resuming after {why}")
            return
        if abort_on_login_change:
            acct, email = current_account()
            if acct and start_acct and acct != start_acct:
                log(f"[cli] login changed to {email}; ending the {why} and retrying now")
                return
        if time.time() - last_note >= 300:          # a heartbeat every 5 minutes
            log(f"[cli] {why}: {int(remaining // 60)}m remaining")
            last_note = time.time()
        time.sleep(min(30.0, remaining))


def _seconds_until_reset(msg: str, now: float | None = None) -> int | None:
    """Seconds until the wall-clock time named in a limit message, or None.

    Sleeping a fixed 15 minutes against a limit that resets in three hours just
    burns the retry budget, so honour the time the message gives us.
    """
    m = _RESET_AT_RE.search(msg or "")
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    ampm = (m.group(3) or "").lower()
    if ampm == "pm" and hour != 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    if not (0 <= hour <= 23):
        return None
    import datetime as _dt
    now_dt = _dt.datetime.fromtimestamp(now) if now else _dt.datetime.now()
    target = now_dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now_dt:
        target += _dt.timedelta(days=1)
    secs = int((target - now_dt).total_seconds()) + 120      # small buffer
    # The message carries no timezone we can trust, so cap the wait rather than
    # sleeping through a whole day on a misparse.
    return max(60, min(secs, config.USAGE_LIMIT_MAX_SLEEP_S))

# Claude Code's built-ins we let the agent keep. WebSearch and WebFetch are the
# news / open-web channel; everything else it needs comes from our MCP server.
# WebFetch was dropped 2026-09-29: it bypassed BLOCKED_HOSTS and the source
# cache (an AMKR base task read Seeking Alpha through it, uncitably). Pages are
# read through the MCP fetch_url tool, which caches and enforces the policy.
BUILTIN_TOOLS = ["WebSearch"]


class PayloadDone(Exception):
    """The agent submitted its terminal payload but kept running past the grace period."""


class CLIError(RuntimeError):
    pass


class ClaudeCLI:
    def __init__(self, meter: CostMeter | None = None, log: Callable[[str], None] | None = None) -> None:
        self.meter = meter or CostMeter()
        self.log = log or (lambda s: None)
        # Set by the caller (research.py sets {"ticker": T}); decides where the
        # per-call archive goes. Calls are thread-safe; parallel calls are fine.
        self.context: dict = {}
        self.bin = shutil.which(config.CLAUDE_BIN) or config.CLAUDE_BIN
        self._last_stderr = ""
        if not shutil.which(config.CLAUDE_BIN):
            raise CLIError(f"claude binary not found on PATH (looked for {config.CLAUDE_BIN!r}). "
                           "Install Claude Code or set AUTOPITCH_BACKEND=api.")

    # ------------------------------------------------------------------ core
    def _communicate(self, cmd: list[str], stdin_f, env: dict, timeout: int,
                     done_path: "Path | None" = None) -> subprocess.CompletedProcess:
        """Run the CLI, enforcing `timeout` against AWAKE time only.

        subprocess.run(timeout=) cannot tell a hung agent from a closed laptop
        lid. Modern Standby suspends this process too, so a poll step that
        spans far longer than the poll interval is a suspend: it is logged and
        not charged. The CLI re-establishes its API connection on wake (seen
        live: a red-team call resumed fetching 90 seconds after a 68-minute
        standby), so a call interrupted by sleep usually still finishes.
        """
        cwd = None
        if config.ISOLATE_CLI:
            # An empty directory: the CLI then finds no CLAUDE.md and no
            # project auto-memory, and every call shares one cache prefix.
            config.AGENT_CWD.mkdir(parents=True, exist_ok=True)
            cwd = str(config.AGENT_CWD)
        proc = subprocess.Popen(cmd, stdin=stdin_f, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace", env=env, cwd=cwd)
        awake = 0.0
        last = time.time()
        while True:
            try:
                out, err = proc.communicate(timeout=_POLL_S)   # retrying loses no output
                return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
            except subprocess.TimeoutExpired:
                now = time.time()
                step, last = now - last, now
                if step > _SUSPEND_GAP_S:
                    self.log(f"[cli] machine was suspended ~{step / 60:.0f} min mid-call; not charged to the timeout")
                else:
                    awake += step
                if awake >= timeout:
                    proc.kill()
                    proc.communicate()
                    raise CLIError(f"claude -p timed out after {timeout}s of awake time")
                # The terminal payload is on disk and the agent is still going:
                # a red team that submitted at 14:19 was only killed by the
                # 30-minute timeout at 14:22. Give it a grace period, then stop.
                if done_path is not None and done_path.exists():
                    try:
                        idle = now - done_path.stat().st_mtime
                    except OSError:
                        idle = 0
                    if idle >= config.PAYLOAD_DONE_GRACE_S:
                        proc.kill()
                        proc.communicate()
                        raise PayloadDone(f"terminal payload submitted {idle:.0f}s ago; stopped the lingering agent")

    def _run(self, args: list[str], *, prompt: str, timeout: int, system: str | None = None,
             label: str = "", done_path: "Path | None" = None) -> dict:
        """One `claude -p` invocation, with usage-limit backoff.

        The prompt goes in on stdin and the system prompt goes in as a file, so
        neither counts against the command-line length limit (32,767 chars on
        Windows) no matter how large program.md or a pitch grows."""
        waits = 0
        transients = 0
        offline = 0
        while True:
            _wait_for_network(self.log)
            # v2: pause (not fail) on paid extra usage or the weekly threshold,
            # before every call, so an experiment already in flight stops
            # spending too; resumes by itself at the reset (harness/usage.py).
            from harness import usage as _usage
            _usage.gate(self.log, label)
            env = dict(os.environ)
            env.pop("ANTHROPIC_API_KEY", None)   # force subscription auth
            if config.CACHE_TTL in ("5m", "1h"):
                env["CLAUDE_CODE_PROMPT_CACHE_TTL"] = config.CACHE_TTL
                env["CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL"] = config.CACHE_TTL
            with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
                f.write(prompt)
                prompt_path = f.name
            sys_path = None
            call_args = list(args)
            if system:
                with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as sf:
                    sf.write(system)
                    sys_path = sf.name
                # v2: optionally REPLACE Claude Code's default system prompt (a
                # coding-assistant manual none of our calls need) with ours,
                # instead of appending to it. config.REPLACE_SYSTEM_PROMPT is
                # {"tools": bool, "notools": bool}: agents with tools / one-shot
                # JSON calls. Measured before enabling; see config.
                mode = "tools" if "--allowedTools" in call_args or "--mcp-config" in call_args else "notools"
                replace = (config.REPLACE_SYSTEM_PROMPT or {}).get(mode, False)
                call_args += ["--system-prompt-file" if replace else "--append-system-prompt-file", sys_path]
            try:
                t_call = time.time()
                with open(prompt_path, encoding="utf-8") as stdin_f:
                    proc = self._communicate([self.bin, "-p", *call_args], stdin_f, env, timeout, done_path)
            finally:
                Path(prompt_path).unlink(missing_ok=True)
                if sys_path:
                    Path(sys_path).unlink(missing_ok=True)

            out = (proc.stdout or "").strip()
            # stream-json: one event per line (system, assistant turns with
            # thinking and tool calls, tool results, rate_limit_event, and a
            # final `result` event with the fields the old json format had).
            data: dict = {}
            rate_limit = None
            for line in out.splitlines():
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if ev.get("type") == "result":
                    data = ev
                elif ev.get("type") == "rate_limit_event":
                    rate_limit = ev
            if not data and out.startswith("{"):
                try:
                    data = json.loads(out)          # plain json output
                except json.JSONDecodeError:
                    pass
            if not data:
                err = (proc.stderr or out)[-800:]
                if _USAGE_LIMIT_RE.search(err) and waits < config.USAGE_LIMIT_MAX_WAITS:
                    waits += 1
                    nap = _seconds_until_reset(err) or config.USAGE_LIMIT_SLEEP_S
                    self.log(f"[cli] usage limit; waiting {nap // 60}m "
                             f"({waits}/{config.USAGE_LIMIT_MAX_WAITS}): {err[:160]}")
                    _sleep_until(nap, self.log, f"plan-limit wait {waits}/{config.USAGE_LIMIT_MAX_WAITS}", abort_on_login_change=True)
                    continue
                if _OFFLINE_RE.search(err) and offline < 40:
                    offline += 1
                    self.log(f"[cli] offline ({offline}/40): {err[:120]}")
                    time.sleep(30)
                    continue                     # _wait_for_network at loop top; no retry budget spent
                if _TRANSIENT_RE.search(err) and transients < config.TRANSIENT_MAX_WAITS:
                    transients += 1
                    nap = _transient_nap(transients)
                    self.log(f"[cli] transient ({transients}/{config.TRANSIENT_MAX_WAITS}), "
                             f"retrying in {nap}s: {err[:160]}")
                    _sleep_until(nap, self.log, f"transient retry {transients}")
                    continue
                raise CLIError(f"claude -p returned no JSON (exit {proc.returncode}): {err[:400]}")

            self._last_stderr = (proc.stderr or "")[-2000:]
            usd = self._meter_from(data)
            self._record(label, args, prompt, system, data, usd, time.time() - t_call,
                         transcript=out, rate_limit=rate_limit)
            if data.get("is_error"):
                msg = str(data.get("result") or data.get("subtype") or "")[:400]
                if _USAGE_LIMIT_RE.search(msg) and waits < config.USAGE_LIMIT_MAX_WAITS:
                    waits += 1
                    nap = _seconds_until_reset(msg) or config.USAGE_LIMIT_SLEEP_S
                    self.log(f"[cli] plan limit: {msg[:120]} -> waiting {nap // 60}m "
                             f"({waits}/{config.USAGE_LIMIT_MAX_WAITS})")
                    _sleep_until(nap, self.log, f"plan-limit wait {waits}/{config.USAGE_LIMIT_MAX_WAITS}", abort_on_login_change=True)
                    continue
                if _OFFLINE_RE.search(msg) and offline < 40:
                    offline += 1
                    self.log(f"[cli] offline ({offline}/40): {msg[:120]}")
                    time.sleep(30)
                    continue                     # _wait_for_network at loop top; no retry budget spent
                if _TRANSIENT_RE.search(msg) and transients < config.TRANSIENT_MAX_WAITS:
                    transients += 1
                    nap = _transient_nap(transients)
                    self.log(f"[cli] transient ({transients}/{config.TRANSIENT_MAX_WAITS}), "
                             f"retrying in {nap}s: {msg[:160]}")
                    _sleep_until(nap, self.log, f"transient retry {transients}")
                    continue
                raise CLIError(f"claude -p error ({data.get('subtype')}): {msg}")
            return data

    def _meter_from(self, data: dict) -> None:
        """Accumulate spend. The budget is the only thing standing between a
        bug and an all-night run, so it must not depend on one optional field:
        if the CLI reports no cost (or zero), price the reported token usage
        ourselves rather than silently metering nothing."""
        usd = data.get("total_cost_usd")
        derived = 0.0
        for model, u in (data.get("modelUsage") or {}).items():
            inp = u.get("inputTokens") or 0
            out = u.get("outputTokens") or 0
            cr = u.get("cacheReadInputTokens") or 0
            cw = u.get("cacheCreationInputTokens") or 0
            p = config.PRICES_USD_PER_MTOK.get(model) or next(
                (v for k, v in config.PRICES_USD_PER_MTOK.items() if model.startswith(k)), None) \
                or {"in": 5.0, "out": 25.0}
            derived += (inp * p["in"] + cr * p["in"] * config.CACHE_READ_MULT
                        + cw * p["in"] * config.CACHE_WRITE_MULT + out * p["out"]) / 1e6
            with self.meter._lock:  # noqa: SLF001
                self.meter.input_tokens += inp + cr + cw
                self.meter.output_tokens += out
                self.meter.cache_read += cr
                self.meter.cache_write += cw
        charged = usd if isinstance(usd, (int, float)) and usd > 0 else derived
        with self.meter._lock:  # noqa: SLF001
            self.meter.usd += charged
            self.meter.calls += 1
        # Outside the lock: flush to disk so a kill cannot roll the budget back
        # to the last exit. Three killed runs lost their spend this way.
        self.meter.touch()
        return charged

    def _record(self, label: str, args: list[str], prompt: str, system: str | None, data: dict,
                usd: float, wall_s: float, transcript: str | None = None, rate_limit: dict | None = None) -> None:
        """Per-call ledger (data/autopitch/calls.jsonl: one line per call with
        model, effort, duration, turns, tokens, notional $) and a full archive
        of the call (prompt, system prompt, result, structured output) under
        pitches/<T>/research_log/calls/ or data/autopitch/calls/. Best effort."""
        try:
            def _arg(flag):
                return args[args.index(flag) + 1] if flag in args else None
            mu = data.get("modelUsage") or {}
            ticker = (self.context or {}).get("ticker")
            now = time.strftime("%Y%m%d-%H%M%S")
            safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", label or "call")[:60]
            arc_dir = (config.ws_root(ticker) / "research_log" / "calls") if ticker else (config.DATA_DIR / "autopitch" / "calls")
            arc_dir.mkdir(parents=True, exist_ok=True)
            arc = arc_dir / f"{now}_{os.getpid()}_{self.meter.calls:04d}_{safe}.json"
            rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "ticker": ticker, "label": label,
                   "account": current_account()[1],
                   "model": _arg("--model"), "effort": _arg("--effort"),
                   "duration_s": round((data.get("duration_ms") or 0) / 1000, 1) or round(wall_s, 1),
                   "wall_s": round(wall_s, 1), "turns": data.get("num_turns"), "usd_notional": round(usd, 4),
                   "is_error": bool(data.get("is_error")), "stop": data.get("stop_reason") or data.get("subtype"),
                   "tokens": {m: {"in": u.get("inputTokens"), "out": u.get("outputTokens"),
                                  "cache_read": u.get("cacheReadInputTokens"),
                                  "cache_write": u.get("cacheCreationInputTokens")} for m, u in mu.items()},
                   "archive": config.rel(arc),
                   "rate_limit": (rate_limit or {}).get("rate_limit_info") or rate_limit}
            if transcript:
                # Full turn-by-turn record: the model's visible reasoning, every
                # tool call with arguments, every tool result, in order.
                tpath = arc.with_suffix(".transcript.jsonl")
                tpath.write_text(transcript, encoding="utf-8")
                rec["transcript"] = config.rel(tpath)
            ledger = config.DATA_DIR / "autopitch" / "calls.jsonl"
            ledger.parent.mkdir(parents=True, exist_ok=True)
            with ledger.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + chr(10))
            arc.write_text(json.dumps({**rec, "system": system, "prompt": prompt,
                                       "result": data.get("result"),
                                       "structured_output": data.get("structured_output")},
                                      ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            self.log(f"[cli] ledger write failed: {type(e).__name__}: {e}")

    @staticmethod
    def _base_args(model: str, effort: str, budget_usd: float | None) -> list[str]:
        # Least privilege on purpose: no permission bypass. Every tool the agent
        # may call is named in --allowedTools, and in -p mode anything not on
        # that list is simply unavailable. The spawned agent has no file, shell
        # or edit tools at all — only our MCP data tools plus web read.
        # stream-json (+ --verbose, which it requires) so every call's full
        # turn-by-turn transcript is kept for review; see _record.
        args = ["--model", model, "--effort", _effort(effort), "--output-format", "stream-json", "--verbose",
                "--no-session-persistence"]
        if config.ISOLATE_CLI:
            # No user/project/local settings (so none of the operator's plugins
            # or hooks) and no skills listing. See config.ISOLATE_CLI.
            args += ["--setting-sources", "", "--disable-slash-commands"]
            # v2 (10-01): --setting-sources does NOT stop the claude.ai account
            # connectors (Canva, Gmail, Drive, Docs, Calendar...) from loading
            # their tool lists and instructions into every call that has no MCP
            # config of its own: every one-shot call (fact-check, judge, rank,
            # rebuttal, prior-art) carried ~72,000 extra tokens. Measured on a
            # trivial call: 76,853 -> 4,401 prompt tokens, $0.19 -> $0.01.
            # Tool agents already passed this flag next to their --mcp-config.
            args += ["--strict-mcp-config"]
        if budget_usd:
            args += ["--max-budget-usd", f"{max(budget_usd, 1.0):.2f}"]
        return args

    # ------------------------------------------------------------- single calls
    def text(self, *, model: str, system: str | None, user: str | list, effort: str,
             max_tokens: int = 0, label: str = "text") -> str:
        args = self._base_args(model, effort, None) + ["--tools", ""]
        data = self._run(args, prompt=_as_text(user), timeout=config.CLI_TIMEOUT_JUDGE_S, system=system, label=label)
        return data.get("result") or ""

    def json(self, *, model: str, system: str | None, user: str | list, schema: dict, effort: str,
             max_tokens: int = 0, label: str = "json", timeout: int | None = None) -> dict:
        args = (self._base_args(model, effort, None)
                + ["--tools", "", "--json-schema", json.dumps(schema)])
        data = self._run(args, prompt=_as_text(user), timeout=timeout or config.CLI_TIMEOUT_JUDGE_S,
                         system=system, label=label)
        so = data.get("structured_output")
        if isinstance(so, dict):
            return so
        txt = data.get("result") or ""
        s, e = txt.find("{"), txt.rfind("}")
        if s < 0 or e < 0:
            raise CLIError(f"no JSON in CLI result: {txt[:300]}")
        return json.loads(txt[s:e + 1])

    # ------------------------------------------------------------------ agent
    def run_agent(self, *, model: str, system: str, user: str | list, tools: list[Tool],
                  effort: str, max_turns: int, max_input_tokens: int | None = None,
                  budget_usd: float | None = None, web_search_uses: int = 0,
                  json_schema: dict | None = None,
                  on_turn: Callable[[int, Any], None] | None = None,
                  mcp: dict | None = None, require_payload: bool = True, label: str = "") -> AgentRun:
        """`mcp` carries {"ticker","mode","branch"} so the spawned MCP server
        binds to the right workspace. With no `mcp`, the agent runs with only
        the built-in web tools (that is how the screen runs)."""
        run = AgentRun()
        args = self._base_args(model, effort, budget_usd)
        allowed = list(BUILTIN_TOOLS) if web_search_uses else []
        payload_path: Path | None = None

        if not label:
            label = (mcp["mode"] + (":" + str(mcp["tag"]) if mcp.get("tag") else "")) if mcp else "agent"
        if mcp:
            root = Path(config.ROOT)
            ws_dir = config.ws_root(mcp["ticker"])
            base_dir = (ws_dir / "branches" / str(mcp["branch"])) if mcp.get("branch") is not None else ws_dir
            # One payload file per mode, and per call when calls run in
            # parallel (mcp["tag"]): this parent deletes the file at the start
            # of each call, so two concurrent calls sharing one file would
            # erase each other's output.
            tag = mcp.get("tag")
            payload_path = base_dir / (f"_payloads_{mcp['mode']}_{tag}.jsonl" if tag else f"_payloads_{mcp['mode']}.jsonl")
            server = {"command": sys.executable,
                      "args": ["-m", "harness.mcp_server", "--ticker", mcp["ticker"], "--mode", mcp["mode"],
                               "--payloads", str(payload_path), "--label", label]
                              + (["--branch", str(mcp["branch"])] if mcp.get("branch") is not None else []),
                      # The MCP server must see the same run, home, cache and
                      # mandate as this process; nothing else (no API keys) is
                      # passed, so tools and run_python never see secrets.
                      "env": {"PYTHONPATH": str(root), "PYTHONIOENCODING": "utf-8",
                              "AUTOPITCH_CONTACT": config.CONTACT,
                              "AUTOPITCH_HOME": str(config.HOME), "AUTOPITCH_RUN_DIR": str(config.RUN_DIR),
                              "AUTOPITCH_CACHE_DIR": str(config.CACHE_DIR),
                              **{k: os.environ[k] for k in config.CHILD_ENV_PASSTHROUGH if os.environ.get(k)}}}
            cfg = {"mcpServers": {"autopitch": server}}
            args += ["--mcp-config", json.dumps(cfg)]      # --strict-mcp-config is in _base_args
            allowed += [f"mcp__autopitch__{t.name}" for t in tools]
            payload_path.parent.mkdir(parents=True, exist_ok=True)
            if payload_path.exists():
                payload_path.unlink()
        # v2 (09-30): --allowedTools only PRE-APPROVES tools; it does not remove
        # the built-ins. Every agent call therefore carried the definitions of
        # Bash, Edit, Write, Read, Glob, Grep and the rest (about 30k tokens),
        # rewritten to the cache and re-read on every turn, and the agents
        # sometimes wasted a turn on a denied Glob. --tools limits the built-ins
        # to the ones we want. Measured: prefix 42k -> 11k tokens, same MCP tools.
        # It also makes invariant 1 true by construction, not by permission denial.
        args += ["--tools", ",".join(BUILTIN_TOOLS) if web_search_uses else ""]
        if allowed:
            args += ["--allowedTools", *allowed]
        if json_schema:
            args += ["--json-schema", json.dumps(json_schema)]

        start_usd = self.meter.usd
        mode = (mcp or {}).get("mode", "")
        timeout = config.CLI_TIMEOUT_BY_MODE.get(mode, config.CLI_TIMEOUT_S)
        early = payload_path if mode in config.PAYLOAD_DONE_MODES else None
        try:
            data = self._run(args, prompt=_as_text(user), timeout=timeout, system=system, label=label,
                             done_path=early)
        except (CLIError, PayloadDone) as e:
            # A timeout kills the subprocess mid-flight, but the MCP server has
            # already written every terminal tool call the agent completed. Those
            # results are finished and paid for. Discarding them threw away eight
            # complete theses on a live run, so salvage them and hand back a
            # partial run rather than nothing.
            salvaged = _read_payloads(payload_path)
            if not salvaged:
                raise
            # The CLI only reports spend in its final JSON, which a kill never
            # produces, so the meter would under-count and the budget would drift
            # upward with every timeout. Charge the running average instead.
            avg = (self.meter.usd / self.meter.calls) if self.meter.calls else 1.0
            with self.meter._lock:  # noqa: SLF001
                self.meter.usd += avg
                self.meter.calls += 1
            self.meter.touch()
            self.log(f"[cli] {e}; salvaged {len(salvaged)} payload(s) written before the kill "
                     f"(charging ${avg:.2f} est. for the unmetered call)")
            run.final_text = ""
            run.stop_reason = "payload_done" if isinstance(e, PayloadDone) else "timeout_salvaged"
            self._record(label + ("" if isinstance(e, PayloadDone) else ":timeout"), args, _as_text(user), system,
                         {"result": "(killed: " + str(e)[:200] + ")", "stop_reason": run.stop_reason}, avg, 0.0)
            run.cost_usd = self.meter.usd - start_usd
            run.payloads.extend(salvaged)
            run.tool_calls = len(salvaged)
            return run
        run.final_text = data.get("result") or ""
        run.stop_reason = data.get("stop_reason") or data.get("subtype") or "end_turn"
        run.turns = int(data.get("num_turns") or 0)
        run.cost_usd = self.meter.usd - start_usd
        if isinstance(data.get("structured_output"), dict):
            run.payloads.append(data["structured_output"])
        for blob in _read_payloads(payload_path):
            run.payloads.append(blob)
            run.tool_calls += 1
        denials = data.get("permission_denials") or []
        if denials:
            self.log(f"[cli] {len(denials)} permission denials: {str(denials)[:200]}")
        if mcp and require_payload and not run.payloads and not (mode == "loop" and is_concession(run.final_text)):
            # A dead MCP server looks exactly like a successful run that did
            # nothing: turns burn, no tool is ever called, stop_reason is
            # end_turn. Never let that pass silently — an empty base task
            # would poison every downstream phase.
            raise CLIError(
                f"agent finished without calling a terminal tool (mode={mcp.get('mode')}, "
                f"turns={run.turns}). The MCP server probably failed to start. "
                f"stderr tail: {self._last_stderr[-600:] or '(empty)'} | "
                f"final text: {(run.final_text or '')[:200]!r}")
        return run


def _effort(e: str) -> str:
    """The CLI exposes low|medium|high|max. Map anything finer onto those."""
    return {"xhigh": "max", "maximum": "max"}.get(e, e if e in ("low", "medium", "high", "max") else "high")


def _as_text(user: str | list) -> str:
    if isinstance(user, str):
        return user
    parts = []
    for b in user:
        if isinstance(b, str):
            parts.append(b)
        elif isinstance(b, dict) and b.get("type") == "text":
            parts.append(b.get("text", ""))
    return "\n\n".join(parts)


def make_llm(meter: CostMeter | None = None, log: Callable[[str], None] | None = None):
    """Backend selector used by research.py / screen.py / evaluate.py."""
    if config.BACKEND == "cli":
        return ClaudeCLI(meter, log)
    from harness.llm import LLM
    return LLM(meter, log)
