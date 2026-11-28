"""stdio MCP server exposing the autopitch tool surface to `claude -p`.

Run as:  python -m harness.mcp_server --ticker GTLB --mode loop --branch 0

The CLI backend spawns one of these per agent invocation and talks JSON-RPC
over stdin/stdout. Tools are the same objects the API backend uses
(harness/tools.py), so both backends see an identical surface.

Terminal-tool payloads (the submitted pitch, the proposed theses, the task
summary) are written to <workspace>/branches/<b>/_payloads_<mode>.jsonl so the parent
process can pick them up after the CLI exits.
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

# allow `python -m harness.mcp_server` from anywhere
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from harness.sources import EDGAR  # noqa: E402
from harness.tools import build_tools  # noqa: E402
from harness.workspace import Workspace  # noqa: E402

PROTOCOL = "2025-06-18"


def _send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _log(msg: str) -> None:
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


def _research_log(ws, a, started: str, name: str, args: dict, res, used) -> None:
    """One line per tool call in pitches/<T>/research_log/tool_calls.jsonl, so
    a human can replay what the agent looked at and what it got back. Best
    effort: a logging failure must never break the tool call."""
    try:
        d = ws.root / "research_log"
        d.mkdir(parents=True, exist_ok=True)
        arg_s = json.dumps(args, ensure_ascii=False, default=str)
        rec = {"at": datetime.now().isoformat(timespec="seconds"), "call": a.label or a.mode,
               "call_started": started, "mode": a.mode, "branch": a.branch, "tool": name,
               "args": arg_s if len(arg_s) <= 2000 else arg_s[:2000] + "...",
               "error": bool(res.is_error), "result_chars": len(res.content or ""),
               # the full result as the agent received it (capped like the agent's copy)
               "result": (res.content or "")[:config.NOTE_RESULT_MAX_CHARS if name == "read_note"
                                            else config.TOOL_RESULT_MAX_CHARS],
               "budget_used": used}
        with (d / "tool_calls.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticker", required=True)
    ap.add_argument("--mode", default="base", choices=["base", "deep", "diverge", "loop", "attack"])
    ap.add_argument("--branch", default=None)
    ap.add_argument("--payloads", default="")
    ap.add_argument("--label", default="", help="call label for the research log (e.g. base:priced_in)")
    a = ap.parse_args()
    started = datetime.now().isoformat(timespec="seconds")

    ws = Workspace(a.ticker)
    branch = ws.branch(a.branch) if a.branch is not None else None
    cik = EDGAR.resolve(ws.ticker)["cik"]
    tools = build_tools(ws, branch, cik, mode=a.mode)
    by_name = {t.name: t for t in tools}
    payload_path = Path(a.payloads) if a.payloads else (
        (branch.dir if branch else ws.root) / f"_payloads_{a.mode}.jsonl")
    payload_path.parent.mkdir(parents=True, exist_ok=True)

    listing = [{"name": t.name, "description": t.description,
                "inputSchema": {**t.input_schema, "type": "object",
                                "additionalProperties": t.input_schema.get("additionalProperties", False)}}
               for t in tools]

    budget = config.TOOL_CALL_BUDGET.get(a.mode)
    terminal = config.TERMINAL_TOOL.get(a.mode, "the submit tool")
    used = 0

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        method, rid = req.get("method"), req.get("id")
        try:
            if method == "initialize":
                _send({"jsonrpc": "2.0", "id": rid, "result": {
                    "protocolVersion": (req.get("params") or {}).get("protocolVersion", PROTOCOL),
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "autopitch", "version": "0.2"}}})
            elif method in ("notifications/initialized", "initialized"):
                continue
            elif method == "tools/list":
                _send({"jsonrpc": "2.0", "id": rid, "result": {"tools": listing}})
            elif method == "tools/call":
                params = req.get("params") or {}
                name = params.get("name", "")
                args = params.get("arguments") or {}
                tool = by_name.get(name)
                if tool is None:
                    _send({"jsonrpc": "2.0", "id": rid, "result": {
                        "content": [{"type": "text", "text": f"unknown tool {name}"}], "isError": True}})
                    continue
                missing = [k for k in tool.input_schema.get("required", []) if k not in args]
                if missing:
                    _send({"jsonrpc": "2.0", "id": rid, "result": {
                        "content": [{"type": "text", "text": f"missing required fields: {missing}"}],
                        "isError": True}})
                    continue
                counted = budget is not None and name not in config.TOOL_CALL_EXEMPT
                if counted and used >= budget:
                    _send({"jsonrpc": "2.0", "id": rid, "result": {
                        "content": [{"type": "text", "text": (
                            f"Research budget spent ({used}/{budget} calls). This tool is closed for this task. "
                            f"Call {terminal} now with what you have; record open questions as legwork or "
                            f"in your notes instead of researching further.")}],
                        "isError": True}})
                    continue
                if counted:
                    used += 1
                try:
                    res = tool.fn(args)
                except Exception as e:  # noqa: BLE001
                    _log(f"[mcp] tool {name} raised: {traceback.format_exc()[-600:]}")
                    _send({"jsonrpc": "2.0", "id": rid, "result": {
                        "content": [{"type": "text", "text": f"tool error: {type(e).__name__}: {e}"}],
                        "isError": True}})
                    continue
                if res.payload is not None:
                    with payload_path.open("a", encoding="utf-8") as f:
                        f.write(json.dumps({"tool": name, "payload": res.payload}, ensure_ascii=False, default=str) + "\n")
                _research_log(ws, a, started, name, args, res, used if counted else None)
                text = res.content
                cap = config.NOTE_RESULT_MAX_CHARS if name == "read_note" else config.TOOL_RESULT_MAX_CHARS
                if len(text) > cap:
                    text = (text[:cap]
                            + f"\n...[truncated at {cap} chars; "
                              "page with read_source(start=...) or search_source]")
                if counted:
                    left = budget - used
                    if left == 0:
                        text += f"\n\n[research budget spent ({budget}/{budget}). Call {terminal} now.]"
                    elif left <= config.TOOL_CALL_SOFT_MARGIN:
                        text += (f"\n\n[research budget: {left} of {budget} calls left. Stop exploring; "
                                 f"close the most important gap, then call {terminal}.]")
                    else:
                        text += f"\n\n[research calls used: {used}/{budget}]"
                if res.stop:
                    text += ("\n\n[This task is complete. Stop calling tools and end your turn with a short "
                             "summary — begin it with 'MOVE:' if this was a loop iteration.]")
                _send({"jsonrpc": "2.0", "id": rid, "result": {
                    "content": [{"type": "text", "text": text}], "isError": res.is_error}})
            elif method in ("resources/list", "prompts/list"):
                key = "resources" if method.startswith("resources") else "prompts"
                _send({"jsonrpc": "2.0", "id": rid, "result": {key: []}})
            elif method == "ping":
                _send({"jsonrpc": "2.0", "id": rid, "result": {}})
            elif rid is not None:
                _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method {method} not found"}})
        except Exception as e:  # noqa: BLE001
            _log(f"[mcp] fatal in {method}: {traceback.format_exc()[-800:]}")
            if rid is not None:
                _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": str(e)[:200]}})


if __name__ == "__main__":
    main()
