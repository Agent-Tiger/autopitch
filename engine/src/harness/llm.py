"""Thin wrapper over the Anthropic SDK: streaming calls, JSON-schema outputs,
a manual tool loop, and a running cost meter.

All model calls in autopitch go through `LLM`. It is deliberately boring:
- every request streams (long inputs, large max_tokens)
- adaptive thinking + an explicit effort level on every request
- the stable system prompt is cache-controlled; the conversation tail is
  auto-cached
- refusal fallbacks are on by default (config.ENABLE_FALLBACKS)
- usage is accumulated into dollars so budgets can be enforced
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import config

try:                       # the cli backend does not need the SDK at all
    import anthropic
except ImportError:        # pragma: no cover - only the api backend needs it
    anthropic = None  # type: ignore[assignment]

WEB_SEARCH_USD_PER_CALL = 0.01     # $10 per 1,000 searches (server-side web search)


# ---------------------------------------------------------------------------
# Tool plumbing
# ---------------------------------------------------------------------------
@dataclass
class ToolResult:
    content: str
    is_error: bool = False
    stop: bool = False          # tool asks the loop to end after this turn
    payload: Any = None         # structured data the harness may want back


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    fn: Callable[[dict], ToolResult]

    def as_param(self) -> dict:
        schema = dict(self.input_schema)
        schema.setdefault("type", "object")
        schema.setdefault("additionalProperties", False)
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": schema,
            # Eager input streaming is off on purpose: it improves latency for
            # interactive UIs but hands validation of possibly-truncated tool
            # inputs to the client. This loop is unattended; correctness wins.
        }


@dataclass
class AgentRun:
    final_text: str = ""
    stop_reason: str = ""
    turns: int = 0
    tool_calls: int = 0
    payloads: list = field(default_factory=list)   # ToolResult.payload values, in order
    transcript: list = field(default_factory=list)  # [{"role":..., "content":...}] as sent
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0


def is_concession(text: str | None) -> bool:
    """True when the writer deliberately declined to submit: a line starting
    CONCEDE, or a MOVE line that says it concedes. This is a research result
    ("no trade"), not a broken tool server."""
    for line in (text or "").splitlines():
        s = line.strip().strip("*#> ").upper()
        if s.startswith("CONCEDE") or (s.startswith("MOVE:") and "CONCEDE" in s):
            return True
    return False


# ---------------------------------------------------------------------------
# Cost meter
# ---------------------------------------------------------------------------
class CostMeter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.usd = 0.0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cache_read = 0
        self.cache_write = 0
        self.calls = 0
        # Set by the runner to persist spend. Cost used to reach disk only in an
        # atexit handler, so every killed run silently rolled the budget back to
        # the previous checkpoint and re-spent what it had already paid for.
        self.on_change: Any = None

    def touch(self) -> None:
        """Flush the meter through `on_change`. Never called holding the lock,
        and never allowed to kill a run over a failed write."""
        cb = self.on_change
        if cb is None:
            return
        try:
            cb()
        except Exception:  # noqa: BLE001 - a cost write must not end the run
            pass

    def add(self, model: str, usage: Any) -> float:
        p = config.PRICES_USD_PER_MTOK.get(model, {"in": 5.0, "out": 25.0})
        inp = getattr(usage, "input_tokens", 0) or 0
        out = getattr(usage, "output_tokens", 0) or 0
        cr = getattr(usage, "cache_read_input_tokens", 0) or 0
        cw = getattr(usage, "cache_creation_input_tokens", 0) or 0
        usd = (inp * p["in"] + cr * p["in"] * config.CACHE_READ_MULT
               + cw * p["in"] * config.CACHE_WRITE_MULT + out * p["out"]) / 1e6
        with self._lock:
            self.usd += usd
            self.input_tokens += inp + cr + cw
            self.output_tokens += out
            self.cache_read += cr
            self.cache_write += cw
            self.calls += 1
        return usd

    def add_usd(self, usd: float) -> None:
        with self._lock:
            self.usd += usd

    def snapshot(self) -> dict:
        return {"usd": round(self.usd, 4), "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens, "cache_read": self.cache_read,
                "cache_write": self.cache_write, "calls": self.calls}


class BudgetExceeded(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# LLM
# ---------------------------------------------------------------------------
class BudgetStop(RuntimeError):
    """The job's hard dollar cap (AUTOPITCH_HARD_BUDGET_USD) was reached."""


class LLM:
    """The Anthropic API backend (an API key: the user's own, in the cloud worker).

    Same interface as cli_backend.ClaudeCLI: text(), json(), run_agent().
    Tools run in-process; run_python still runs in a separate interpreter with
    an empty environment, so the API key is never visible to model-written code.
    AUTOPITCH_HARD_BUDGET_USD is a hard per-process stop: every request checks it."""

    def __init__(self, meter: CostMeter | None = None, log: Callable[[str], None] | None = None) -> None:
        if anthropic is None:
            raise RuntimeError("the api backend needs the anthropic SDK: pip install 'anthropic>=1,<2'")
        self.client = anthropic.Anthropic(max_retries=6, timeout=600.0)
        self.meter = meter or CostMeter()
        self.log = log or (lambda s: None)
        self.context: dict = {}
        hb = os.environ.get("AUTOPITCH_HARD_BUDGET_USD")
        self.hard_budget = float(hb) if hb else None
        self._start_usd = None

    def _check_budget(self) -> None:
        if self.hard_budget is None:
            return
        if self._start_usd is None:
            self._start_usd = self.meter.usd
        if self.meter.usd - self._start_usd >= self.hard_budget:
            raise BudgetStop(f"hard budget ${self.hard_budget:.2f} reached")

    def _record(self, label: str, model: str, msg: Any, wall_s: float) -> None:
        """Ledger line per call (same file the cli backend writes)."""
        try:
            u = getattr(msg, "usage", None)
            rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "ticker": self.context.get("ticker"), "label": label,
                   "backend": "api", "model": model, "wall_s": round(wall_s, 1),
                   "stop": getattr(msg, "stop_reason", None),
                   "tokens": {model: {"in": getattr(u, "input_tokens", None), "out": getattr(u, "output_tokens", None),
                                      "cache_read": getattr(u, "cache_read_input_tokens", None),
                                      "cache_write": getattr(u, "cache_creation_input_tokens", None)}},
                   "usd_total": round(self.meter.usd, 4)}
            ledger = config.DATA_DIR / "autopitch" / "calls.jsonl"
            ledger.parent.mkdir(parents=True, exist_ok=True)
            with ledger.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
        except Exception:  # noqa: BLE001
            pass

    # -- request assembly ----------------------------------------------------
    def _common(self, model: str, effort: str, system: str | list | None,
                json_schema: dict | None) -> dict:
        kw: dict[str, Any] = {
            "model": model,
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": effort},
            "cache_control": {"type": "ephemeral"},
        }
        if json_schema is not None:
            kw["output_config"]["format"] = {"type": "json_schema", "schema": json_schema}
        if system:
            if isinstance(system, str):
                system = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
            kw["system"] = system
        betas: list[str] = []
        if config.ENABLE_FALLBACKS:
            betas.append("server-side-fallback-2026-07-01")
            kw["fallbacks"] = "default"
        if betas:
            kw["betas"] = betas
        return kw

    def _stream(self, **kw) -> Any:
        """One streamed request, returning the final message. Retries JSON
        parse errors from the stream a couple of times; API errors propagate."""
        attempts = 0
        optional = ["fallbacks", "betas", "cache_control", "output_config"]
        label = kw.pop("_label", "")
        while True:
            self._check_budget()
            try:
                t0 = time.time()
                with self.client.beta.messages.stream(**kw) as stream:
                    msg = stream.get_final_message()
                self.meter.add(kw["model"], msg.usage)
                stu = getattr(msg.usage, "server_tool_use", None)
                n_search = getattr(stu, "web_search_requests", 0) or 0 if stu is not None else 0
                if n_search:
                    self.meter.add_usd(n_search * WEB_SEARCH_USD_PER_CALL)
                self.meter.touch()
                self._record(label, kw["model"], msg, time.time() - t0)
                return msg
            except TypeError as e:
                # Older SDK without one of the optional fields: drop it and retry.
                dropped = next((k for k in optional if k in kw and k in str(e)), None)
                if dropped is None:
                    raise
                self.log(f"[llm] SDK rejected '{dropped}' ({e}); retrying without it")
                kw.pop(dropped)
            except anthropic.BadRequestError as e:
                msg_txt = str(e)
                dropped = next((k for k in optional if k in kw and k in msg_txt), None)
                if dropped is None or dropped == "output_config":
                    raise
                self.log(f"[llm] API rejected '{dropped}' ({msg_txt[:120]}); retrying without it")
                kw.pop(dropped)
            except ValueError as e:  # unparseable tool JSON from the stream
                attempts += 1
                if attempts > 2:
                    raise
                self.log(f"[llm] stream ValueError, retrying: {e}")
                time.sleep(2)
            except anthropic.RateLimitError as e:
                wait = int(getattr(e, "response", None) and e.response.headers.get("retry-after", "30") or 30)
                self.log(f"[llm] rate limited; sleeping {wait}s")
                time.sleep(min(wait, 120))
            except anthropic.APIStatusError as e:
                if e.status_code >= 500:
                    self.log(f"[llm] server error {e.status_code}; sleeping 20s")
                    time.sleep(20)
                    continue
                raise

    # -- single calls --------------------------------------------------------
    def text(self, *, model: str, system: str | None, user: str | list, effort: str,
             max_tokens: int = config.MAX_TOKENS_PER_TURN, label: str = "", **_ignored) -> str:
        kw = self._common(model, effort, system, None)
        kw.update(max_tokens=max_tokens or config.MAX_TOKENS_PER_TURN, messages=[{"role": "user", "content": user}],
                  _label=label)
        msg = self._stream(**kw)
        if msg.stop_reason == "refusal":
            raise RuntimeError("model refused the request")
        return "".join(b.text for b in msg.content if b.type == "text")

    def json(self, *, model: str, system: str | None, user: str | list, schema: dict, effort: str,
             max_tokens: int = config.MAX_TOKENS_PER_TURN, label: str = "", **_ignored) -> dict:
        kw = self._common(model, effort, system, schema)
        kw.update(max_tokens=max_tokens or config.MAX_TOKENS_PER_TURN, messages=[{"role": "user", "content": user}],
                  _label=label)
        msg = self._stream(**kw)
        if msg.stop_reason == "refusal":
            raise RuntimeError("model refused the request")
        text = next((b.text for b in msg.content if b.type == "text"), "")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            # structured outputs guarantee valid JSON; this is belt-and-braces
            start, end = text.find("{"), text.rfind("}")
            return json.loads(text[start:end + 1])

    # -- agent loop ----------------------------------------------------------
    def run_agent(self, *, model: str, system: str, user: str | list, tools: list[Tool],
                  effort: str, max_turns: int, max_input_tokens: int | None = None,
                  budget_usd: float | None = None, web_search_uses: int = 0,
                  json_schema: dict | None = None,
                  on_turn: Callable[[int, Any], None] | None = None,
                  mcp: dict | None = None, require_payload: bool = False, label: str = "",
                  **_ignored) -> AgentRun:
        """Manual tool loop. Executes all tool calls in a turn, returns all
        results in a single user message, handles pause_turn / max_tokens /
        refusal, and stops when a tool sets ToolResult.stop or budgets hit.

        `mcp` carries the agent mode (base, loop, attack...). The CLI backend
        uses it to spawn an MCP server; here tools run in-process, and the
        mode selects the same research-call budget the MCP server enforces
        (config.TOOL_CALL_BUDGET), so both backends behave the same."""
        mode = (mcp or {}).get("mode", "")
        call_budget = config.TOOL_CALL_BUDGET.get(mode)
        data_calls = 0
        label = label or mode or "agent"
        tool_map = {t.name: t for t in tools}
        tool_params: list[dict] = [t.as_param() for t in tools]
        if web_search_uses > 0:
            tool_params.append({"type": "web_search_20260209", "name": "web_search",
                                "max_uses": web_search_uses})
        messages: list[dict] = [{"role": "user", "content": user}]
        run = AgentRun()
        start_usd = self.meter.usd
        cum_input = 0
        cutoff_nudges = 0

        for turn in range(1, max_turns + 1):
            kw = self._common(model, effort, system, json_schema)
            kw.update(max_tokens=config.MAX_TOKENS_PER_TURN, messages=messages, _label=f"{label}:t{turn}")
            if tool_params:
                kw["tools"] = tool_params
            try:
                msg = self._stream(**kw)
            except BudgetStop:
                run.stop_reason = "hard_budget"
                break
            run.turns = turn
            cum_input += (msg.usage.input_tokens or 0) + (getattr(msg.usage, "cache_read_input_tokens", 0) or 0)
            run.cost_usd = self.meter.usd - start_usd
            if on_turn:
                on_turn(turn, msg)

            if msg.stop_reason == "refusal":
                run.stop_reason = "refusal"
                break

            if msg.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": msg.content})
                continue

            tool_uses = [b for b in msg.content if b.type == "tool_use"]

            if msg.stop_reason == "max_tokens" and tool_uses:
                # The tool_use may be incomplete; drop the turn and nudge.
                cutoff_nudges += 1
                if cutoff_nudges > 3:
                    run.stop_reason = "max_tokens"
                    break
                messages.append({"role": "user", "content":
                    "Your previous turn was cut off by max_tokens before a tool call completed. "
                    "Re-issue it with a smaller input (write shorter notes; page through sources "
                    "in smaller chunks)."})
                continue

            messages.append({"role": "assistant", "content": msg.content})
            run.final_text = "".join(b.text for b in msg.content if b.type == "text")

            if not tool_uses:
                run.stop_reason = msg.stop_reason or "end_turn"
                break

            results = []
            stop = False
            for tu in tool_uses:
                run.tool_calls += 1
                tool = tool_map.get(tu.name)
                if tool is None:
                    results.append({"type": "tool_result", "tool_use_id": tu.id,
                                    "content": f"unknown tool {tu.name}", "is_error": True})
                    continue
                counted = tu.name not in config.TOOL_CALL_EXEMPT
                if counted and call_budget is not None and data_calls >= call_budget:
                    results.append({"type": "tool_result", "tool_use_id": tu.id, "is_error": True,
                                    "content": f"research-call budget ({call_budget}) used up: submit now with "
                                               f"{config.TERMINAL_TOOL.get(mode, 'the terminal tool')}."})
                    continue
                try:
                    inp = tu.input if isinstance(tu.input, dict) else json.loads(tu.input)
                    missing = [k for k in tool.input_schema.get("required", []) if k not in inp]
                    if missing:
                        raise ValueError(f"missing required fields: {missing}")
                    res = tool.fn(inp)
                except Exception as e:  # noqa: BLE001 — tool errors go back to the model
                    res = ToolResult(content=f"tool error: {type(e).__name__}: {e}", is_error=True)
                if counted:
                    data_calls += 1
                content = res.content
                if counted and call_budget is not None and data_calls >= call_budget - config.TOOL_CALL_SOFT_MARGIN:
                    content += (f"\n\n[research-call budget: {data_calls}/{call_budget} used. Wrap up: close the most "
                                f"important gap and submit with {config.TERMINAL_TOOL.get(mode, 'the terminal tool')}.]")
                if len(content) > config.TOOL_RESULT_MAX_CHARS:
                    content = (content[:config.TOOL_RESULT_MAX_CHARS]
                               + f"\n...[truncated at {config.TOOL_RESULT_MAX_CHARS} chars; "
                                 "use read_source/search_source to page]")
                results.append({"type": "tool_result", "tool_use_id": tu.id,
                                "content": content, "is_error": res.is_error})
                if res.payload is not None:
                    run.payloads.append(res.payload)
                stop = stop or res.stop
            messages.append({"role": "user", "content": results})

            if stop:
                run.stop_reason = "tool_stop"
                break
            if budget_usd is not None and (self.meter.usd - start_usd) > budget_usd:
                run.stop_reason = "budget"
                break
            if max_input_tokens is not None and cum_input > max_input_tokens:
                run.stop_reason = "input_tokens"
                break
        else:
            run.stop_reason = "max_turns"

        if json_schema is not None and run.final_text:
            # Same contract as the CLI backend: a schema-constrained final
            # answer is returned as a payload.
            txt = run.final_text
            s, e = txt.find("{"), txt.rfind("}")
            if s >= 0 and e > s:
                try:
                    run.payloads.append(json.loads(txt[s:e + 1]))
                except json.JSONDecodeError:
                    pass
        run.transcript = messages
        run.cost_usd = self.meter.usd - start_usd
        return run
