"""`autopitch connect`: run the jobs you queue on the website on this computer,
with your own Claude Code login.

The website never runs a model for you and never sees your Claude credentials.
This command asks the site for your queued jobs (and only yours), runs each one
here, and sends progress and results back.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time

import worker_core as W

DEFAULT_SITE = "https://autopitch-one.vercel.app"
POLL_S = 20
IDLE_POLL_S = 60
BACKOFF_AFTER_S = 5 * 60
EXIT_AFTER_S = 60 * 60


def config_path():
    return W.home_dir() / "connect.json"


def load_saved() -> dict:
    try:
        return json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save(values: dict) -> None:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(values, indent=1), encoding="utf-8")
    try:
        p.chmod(0o600)
    except OSError:
        pass


def poll_delay(idle_s: float, stay: bool) -> float | None:
    """Seconds to wait before asking for work again; None = stop (idle too long)."""
    if not stay and idle_s >= EXIT_AFTER_S:
        return None
    return IDLE_POLL_S if idle_s >= BACKOFF_AFTER_S else POLL_S


def claude_problem() -> str | None:
    """Why Claude Code cannot run AI jobs here, or None when it is ready."""
    exe = shutil.which(os.environ.get("AUTOPITCH_CLAUDE_BIN", "claude"))
    if not exe:
        return "Claude Code is not installed (or not on PATH). Install it: https://claude.com/claude-code"
    try:
        r = subprocess.run([exe, "auth", "status"], capture_output=True, text=True, timeout=60)
        out = r.stdout or ""
        if not json.loads(out[out.index("{"):]).get("loggedIn"):
            return "Claude Code is not signed in. Run: claude auth login"
    except (OSError, ValueError, subprocess.SubprocessError):
        return "could not check the Claude Code sign-in. Run: claude auth status"
    return None


def run(token: str | None, site: str | None, contact: str | None, stay: bool, once: bool = False) -> int:
    saved = load_saved()
    token = token or os.environ.get("AUTOPITCH_WORKER_TOKEN") or saved.get("token")
    site = site or saved.get("site") or DEFAULT_SITE
    contact = contact or os.environ.get("AUTOPITCH_CONTACT") or saved.get("contact")
    if not token:
        print("No worker token. Create one on the website (Connect page), then run:\n"
              "  autopitch connect --token <token> --contact <your email>", file=sys.stderr)
        return 2
    if not contact:
        if sys.stdin.isatty():
            contact = input("SEC EDGAR asks every client to identify itself. Your email or website: ").strip()
        if not contact:
            print("Add --contact <your email or website> (sent only to data sources such as SEC EDGAR).",
                  file=sys.stderr)
            return 2
    os.environ["AUTOPITCH_CONTACT"] = contact
    problem = claude_problem()
    if problem:
        print(f"warning: {problem}\n         Free screens still work; research runs will fail until this is fixed.",
              file=sys.stderr)
    worker_id = f"personal-{socket.gethostname()}-{os.getpid()}"
    try:
        transport = W.SiteTransport(site, token, worker_id)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    save({"token": token, "site": site, "contact": contact})
    W.log(f"connected to {site}. Waiting for your jobs. Press Ctrl+C to stop.")
    idle_since = time.time()
    try:
        while True:
            try:
                job = transport.claim()
                if job:
                    W.log(f"running: {job.get('title')} ({job['kind']})")
                    if job["backend"] == "cli" and claude_problem():
                        job_obj = W.Job(transport, job, "your", worker_id)
                        job_obj.emit(f"[worker] {claude_problem()}")
                        job_obj.flush()
                        transport.finish(job, {"status": "failed", "error": claude_problem(),
                                               "progress": {}, "cost_usd": 0})
                    else:
                        W.Job(transport, job, "your", worker_id).execute()
                    idle_since = time.time()
                    if once:
                        return 0
                    continue
                if once:
                    W.log("no queued jobs")
                    return 0
            except W.AuthError as e:
                print(e, file=sys.stderr)
                return 2
            except Exception as e:  # noqa: BLE001  (a network blip must not end the worker)
                W.log(f"could not reach the site: {e}")
            delay = poll_delay(time.time() - idle_since, stay)
            if delay is None:
                W.log("idle for an hour; stopping. Run `autopitch connect` again when you queue a job "
                      "(add --stay to keep it running).")
                return 0
            time.sleep(delay)
    except KeyboardInterrupt:
        W.log("stopped. An unfinished job resumes the next time you connect (after about 15 minutes).")
        return 0
