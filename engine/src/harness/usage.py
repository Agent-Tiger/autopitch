"""Usage gate: pause (never stop) when the plan says so, resume on its own.

Every `claude -p` call and every new experiment passes through `gate()`.
It reads the newest rate-limit report the CLI gave for the CURRENT login
(data/autopitch/calls.jsonl) and waits when:

  - the account is on paid extra usage (config.AVOID_OVERAGE): until the
    5-hour window resets;
  - 7-day usage is at or above config.WEEKLY_STOP_AT: until the 7-day window
    resets (the user's own chats share the allowance).

A wait ends early when the user logs the CLI in to another account (they switch
by hand; the code never does). It never ends the run: v1/v2 on 09-30 ended a
batch at 85% weekly and sat 2 hours on a stale report, and both cost the
night. Lessons built in:

  - A report is only as new as the last call. Once its window's reset time
    has passed it is STALE and says nothing; proceed and let the next call
    report fresh numbers. (Waiting on a stale report waits forever.)
  - A report with no reset time is waited on at most once
    (config.USAGE_LIMIT_SLEEP_S), then probed.
  - One thread waits and logs; parallel callers queue behind it and re-check.

Hard limits the CLI enforces itself (5h at 100% on an account without extra
usage) still arrive as an error message and are handled by cli_backend's
plan-limit wait, which also resumes on its own.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Callable

import config

LEDGER = config.DATA_DIR / "autopitch" / "calls.jsonl"
_LOCK = threading.Lock()
_WAITED_ON: set[str] = set()        # report timestamps already waited on with no reset time
_BUFFER_S = 120


def newest_report(me: str | None = None) -> tuple[dict | None, str | None]:
    """(rate_limit dict, report time) for the current login, or (None, None)
    when the newest report belongs to another account or none exists."""
    if me is None:
        from harness.cli_backend import current_account
        me = current_account()[1]
    if not LEDGER.exists():
        return None, None
    try:
        with LEDGER.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 400_000))
            tail = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return None, None
    for line in reversed(tail):
        try:
            c = json.loads(line)
        except json.JSONDecodeError:
            continue
        rl = c.get("rate_limit")
        if not isinstance(rl, dict):
            continue
        if c.get("account") and me and c["account"] != me:
            return None, None                      # switched login: nothing known yet
        return rl, c.get("at")
    return None, None


def decide(rl: dict | None, at: str | None, now: float | None = None) -> tuple[float, str]:
    """(seconds to wait, why). 0 = go. Pure function (tested)."""
    now = now or time.time()
    if not isinstance(rl, dict):
        return 0, ""
    w = rl.get("unifiedWindows") or {}
    five, seven = w.get("five_hour") or {}, w.get("seven_day") or {}
    if config.AVOID_OVERAGE and rl.get("isUsingOverage"):
        reset = five.get("resetsAt")
        if reset:
            if reset > now:
                return reset - now + _BUFFER_S, "account is on paid extra usage; waiting for the 5-hour reset"
        elif at and at not in _WAITED_ON:
            return config.USAGE_LIMIT_SLEEP_S, "account is on paid extra usage (no reset time reported)"
    fh = five.get("utilization")
    if isinstance(fh, (int, float)) and fh >= config.FIVE_HOUR_STOP_AT:
        reset = five.get("resetsAt")
        if reset and reset > now:
            return reset - now + _BUFFER_S, f"5-hour usage {fh:.0%} >= {config.FIVE_HOUR_STOP_AT:.0%}; waiting for the 5-hour reset"
    wk = seven.get("utilization")
    if isinstance(wk, (int, float)) and wk >= config.WEEKLY_STOP_AT:
        reset = seven.get("resetsAt")
        if reset:
            if reset > now:
                return reset - now + _BUFFER_S, f"7-day usage {wk:.0%} >= {config.WEEKLY_STOP_AT:.0%}; waiting for the weekly reset"
        elif at and at not in _WAITED_ON:
            return config.USAGE_LIMIT_SLEEP_S, f"7-day usage {wk:.0%} (no reset time reported)"
    return 0, ""


def gate(log: Callable[[str], None], where: str = "") -> None:
    """Block until the current login may be used. Never raises."""
    from harness.cli_backend import _sleep_until
    with _LOCK:
        for _ in range(50):                        # each pass either waits or returns
            try:
                rl, at = newest_report()
                secs, why = decide(rl, at)
            except Exception as e:  # noqa: BLE001  (a gate must never break a call)
                log(f"[usage] gate check failed ({type(e).__name__}); proceeding")
                return
            if secs <= 0:
                return
            if at:
                _WAITED_ON.add(at)
            resume = time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() + secs))
            log(f"[usage] {why}{' (' + where + ')' if where else ''}: pausing {secs / 3600:.1f} h, "
                f"until about {resume}. Switching login by hand ends the wait early.")
            _sleep_until(int(secs), log, f"usage pause ({why[:60]})", abort_on_login_change=True)
