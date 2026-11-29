"""The job worker shared by both ways of running a queued job: claim it, run the
engine, stream progress, upload the results.

Two transports, same job logic:

  SupabaseTransport  talks to the database with the service-role key. Only the
                     site owner (local) or a deployed cloud worker holds that key.
  SiteTransport      talks to the website's /api/worker endpoints with a personal
                     worker token. This is what `autopitch connect` uses on a
                     visitor's own computer: it can only ever see that visitor's
                     jobs, and it runs them on the visitor's own Claude login.
"""
from __future__ import annotations

import base64
import json
import os
import signal
import subprocess
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path

import requests

SRC = Path(__file__).resolve().parent
HEARTBEAT_S = 10
EVENT_FLUSH_S = 4
MAX_SCREEN_TICKERS = int(os.environ.get("MAX_SCREEN_TICKERS", "150"))
PROFILES = {"notes", "quick", "standard", "deep"}
MANDATES = {"general", "long-only", "bam-2026", "point72-2026"}
SECTORS = ("tmt", "industrial", "consumer")
SECRET_ENV = ("SUPABASE_SERVICE_ROLE_KEY", "RUN_SECRET_KEY", "ANTHROPIC_API_KEY", "SUPABASE_URL",
              "AUTOPITCH_WORKER_TOKEN")
SCREEN_FEATURES = ("mcap_usd", "ev_ebitda", "fcf_yield", "revision_breadth", "mom_12_1", "drawdown_52w",
                   "si_pct_float", "analyst_count", "adv_usd", "days_to_next_earnings")


def log(msg: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def home_dir() -> Path:
    return Path(os.environ.get("AUTOPITCH_HOME") or (Path.home() / ".autopitch"))


# ---------------------------------------------------------------------------
# Building the engine command from validated params
# ---------------------------------------------------------------------------
def _clean_ticker(t: str) -> str:
    t = str(t).strip().upper()
    if (not t or len(t) > 10 or not t[0].isalnum()
            or not all(c.isascii() and (c.isalnum() or c in ".-") for c in t)):
        raise ValueError(f"bad ticker {t!r}")
    return t


def _universe_flags(p: dict) -> list[str]:
    out: list[str] = []
    if p.get("sectors"):
        picked = [s for s in p["sectors"] if s in SECTORS]
        if picked:
            out += ["--sectors", ",".join(picked)]
    for k, flag in (("cap_min", "--cap-min"), ("cap_max", "--cap-max")):
        if p.get(k):
            out += [flag, str(float(p[k]))]
    return out


def build_command(run: dict, run_dir: Path) -> list[str]:
    p = run.get("params") or {}
    mandate = p.get("mandate") or "general"
    if mandate not in MANDATES:
        raise ValueError(f"unknown mandate {mandate!r}")
    base = [sys.executable, "-u", str(SRC / "cli.py"), "--run-dir", str(run_dir), "--mandate", mandate]
    if run["backend"] in ("cli", "api"):
        base += ["--backend", run["backend"]]
    kind = run["kind"]
    if kind == "research":
        prof = p.get("profile") or "quick"
        if prof not in PROFILES:
            raise ValueError(f"bad profile {prof!r}")
        cmd = base + ["research", _clean_ticker(p["ticker"]), "--profile", prof]
        if run.get("budget_usd"):
            cmd += ["--budget", str(float(run["budget_usd"]))]
        return cmd
    tickers = [_clean_ticker(t) for t in (p.get("tickers") or [])]
    if len(tickers) > MAX_SCREEN_TICKERS:
        raise ValueError(f"at most {MAX_SCREEN_TICKERS} tickers per run")
    if kind == "screen":
        if tickers:
            cmd = base + ["screen", "--tickers", ",".join(tickers)]
            for k, flag in (("cap_min", "--cap-min"), ("cap_max", "--cap-max")):
                if p.get(k):
                    cmd += [flag, str(float(p[k]))]
        else:
            cmd = base + ["screen", "--all"] + _universe_flags(p)
        return cmd + ["--top", "200"]
    if kind == "rank":
        n = max(1, min(int(p.get("experiments") or 3), 10))
        prof = p.get("profile") or "quick"
        if prof not in PROFILES - {"notes"}:
            raise ValueError(f"bad profile {prof!r}")
        cmd = base + ["rank", "--experiments", str(n), "--profile", prof]
        if tickers:
            return cmd + ["--tickers", ",".join(tickers)]
        return cmd + ["--all"] + _universe_flags(p)
    raise ValueError(f"unknown kind {kind!r}")


# ---------------------------------------------------------------------------
# Turning a finished run into database rows
# ---------------------------------------------------------------------------
def screen_summary(bundle: dict) -> dict | None:
    screen = bundle.get("screen")
    if not screen:
        return None
    return {"generated_at": screen.get("generated_at"),
            "rows": [{k: v for k, v in r.items() if k != "features"}
                     | {"features": {k: (r.get("features") or {}).get(k) for k in SCREEN_FEATURES}}
                     for r in (screen.get("rows") or [])[:300]]}


def idea_rows(bundle: dict) -> list[dict]:
    """One row per finished idea. The transport adds run_id and user_id."""
    ranks = {r["id"]: r["rank"] for r in ((bundle.get("leaderboard") or {}).get("ranked") or [])}
    rows = []
    for idea in bundle.get("ideas", []):
        s = idea.get("summary") or {}
        p = idea["pitch"]
        ticker = idea["ticker"]
        extras = {
            "attack": idea.get("attack"),
            "outcome": idea.get("outcome"),
            "stats": idea.get("stats"),
            "deck_outline_md": idea.get("deck_outline_md"),
            "fact_check": idea.get("fact_check"),
            "status": (bundle.get("status") or {}).get(ticker),
            "cost": (bundle.get("cost") or {}).get(ticker),
        }
        rows.append({
            "idea_key": idea["id"], "ticker": ticker,
            "company": p.get("company"), "direction": p.get("direction"),
            "title": s.get("thesis_title") or p.get("thesis_title"),
            "thesis": p.get("thesis_sentence"), "as_of": (p.get("as_of") or "")[:10] or None,
            "price": p.get("price"), "target_price": p.get("target_price"),
            "horizon_months": p.get("horizon_months"), "returns": s.get("returns"),
            "scenarios": s.get("scenarios") or p.get("scenarios"),
            "catalysts": s.get("catalysts") or p.get("catalysts"), "verify": s.get("verify"),
            "red_team": s.get("red_team"), "gates": s.get("gates"), "pitch": p, "memo_md": idea.get("memo_md"),
            "model_csv": idea.get("model_csv"), "legwork_md": idea.get("legwork_md"),
            "sources": idea.get("sources"), "rank": ranks.get(idea["id"]), "mandate": s.get("mandate"),
            "extras": {k: v for k, v in extras.items() if v is not None},
        })
    return rows


# ---------------------------------------------------------------------------
# Transports
# ---------------------------------------------------------------------------
class SupabaseTransport:
    """Direct database access with the service-role key (owner or cloud worker)."""

    def __init__(self, url: str, key: str, runner: str, worker_id: str) -> None:
        self.url = url.rstrip("/")
        self.runner, self.worker_id = runner, worker_id
        self.s = requests.Session()
        self.s.headers.update({"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"})

    def _r(self, method: str, path: str, **kw):
        r = self.s.request(method, f"{self.url}{path}", timeout=60, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"{method} {path}: {r.status_code} {r.text[:300]}")
        return r.json() if r.text and r.headers.get("content-type", "").startswith("application/json") else None

    def rpc(self, fn: str, args: dict):
        return self._r("POST", f"/rest/v1/rpc/{fn}", json=args)

    def select(self, table: str, query: str):
        return self._r("GET", f"/rest/v1/{table}?{query}")

    def insert(self, table: str, rows, upsert_on: str | None = None):
        h = {"Prefer": "return=minimal" + (",resolution=merge-duplicates" if upsert_on else "")}
        q = f"?on_conflict={upsert_on}" if upsert_on else ""
        return self._r("POST", f"/rest/v1/{table}{q}", json=rows, headers=h)

    def update(self, table: str, query: str, values: dict):
        return self._r("PATCH", f"/rest/v1/{table}?{query}", json=values, headers={"Prefer": "return=minimal"})

    def delete(self, table: str, query: str):
        return self._r("DELETE", f"/rest/v1/{table}?{query}", headers={"Prefer": "return=minimal"})

    def claim(self) -> dict | None:
        self.rpc("requeue_stale", {})
        got = self.rpc("claim_job", {"p_runner": self.runner, "p_worker": self.worker_id}) or []
        return got[0] if got else None

    def secret(self, run: dict) -> str | None:
        sec = self.select("run_secrets", f"run_id=eq.{run['id']}&select=ciphertext")
        return sec[0]["ciphertext"] if sec else None

    def events(self, run: dict, lines: list[str]) -> None:
        self.insert("run_events", [{"run_id": run["id"], "line": line} for line in lines])

    def heartbeat(self, run: dict, progress: dict) -> bool:
        self.update("runs", f"id=eq.{run['id']}", {"heartbeat_at": now(), "progress": progress,
                                                   "cost_usd": progress["cost_usd"]})
        row = self.select("runs", f"id=eq.{run['id']}&select=cancel_requested")
        return bool(row and row[0]["cancel_requested"])

    def upload(self, run: dict, data: bytes) -> str:
        path = f"{run['user_id']}/{run['id']}.json"
        r = self.s.post(f"{self.url}/storage/v1/object/run-bundles/{path}", data=data,
                        headers={"Content-Type": "application/json", "x-upsert": "true"}, timeout=120)
        if r.status_code >= 400:
            raise RuntimeError(f"upload {path}: {r.status_code} {r.text[:200]}")
        return path

    def save_ideas(self, run: dict, rows: list[dict]) -> None:
        if rows:
            self.insert("ideas", [{**r, "run_id": run["id"], "user_id": run["user_id"]} for r in rows],
                        upsert_on="run_id,idea_key")

    def finish(self, run: dict, values: dict) -> None:
        try:
            self.delete("run_secrets", f"run_id=eq.{run['id']}")
        except Exception as e:  # noqa: BLE001
            log(f"[{run['id']}] could not delete secret: {e}")
        self.update("runs", f"id=eq.{run['id']}", {**values, "finished_at": now()})


class AuthError(RuntimeError):
    """The site rejected the worker token. Retrying cannot help."""


class SiteTransport:
    """The website's worker API, authenticated by a personal worker token."""

    def __init__(self, site: str, token: str, worker_id: str) -> None:
        self.site = site.rstrip("/")
        if not (self.site.startswith("https://") or self.site.startswith("http://localhost")
                or self.site.startswith("http://127.0.0.1")):
            raise ValueError("the site URL must start with https:// (the token is sent to it)")
        self.worker_id = worker_id
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}"})

    def _call(self, action: str, body: dict) -> dict:
        r = self.s.post(f"{self.site}/api/worker/{action}", json=body, timeout=90, allow_redirects=False)
        if r.status_code == 401:
            raise AuthError("the site rejected this worker token; create a new one on the Connect page")
        if r.status_code >= 300:
            raise RuntimeError(f"{action}: {r.status_code} {r.text[:300]}")
        return r.json() if r.text else {}

    def claim(self) -> dict | None:
        run = self._call("claim", {"worker": self.worker_id}).get("run")
        if not run:
            return None
        uuid.UUID(str(run["id"]))                  # the id names a folder on this computer
        if run.get("backend") not in ("cli", "none"):
            raise RuntimeError(f"refusing a job with backend {run.get('backend')!r}")
        return run

    def secret(self, run: dict) -> str | None:
        return None

    def events(self, run: dict, lines: list[str]) -> None:
        self._call("events", {"run_id": run["id"], "lines": lines})

    def heartbeat(self, run: dict, progress: dict) -> bool:
        return bool(self._call("heartbeat", {"run_id": run["id"], "progress": progress}).get("cancel"))

    def upload(self, run: dict, data: bytes) -> str:
        got = self._call("upload-url", {"run_id": run["id"]})
        # A one-time signed storage URL; the worker token is not sent to it.
        r = requests.put(got["url"], data=data, headers={"Content-Type": "application/json", "x-upsert": "true"},
                         timeout=180)
        if r.status_code >= 400:
            raise RuntimeError(f"upload: {r.status_code} {r.text[:200]}")
        return got["path"]

    def save_ideas(self, run: dict, rows: list[dict]) -> None:
        for row in rows:                           # one per request: stays under the host's body limit
            self._call("idea", {"run_id": run["id"], "idea": row})

    def finish(self, run: dict, values: dict) -> None:
        self._call("finish", {"run_id": run["id"], **values})


# ---------------------------------------------------------------------------
# Running one job
# ---------------------------------------------------------------------------
def kill_tree(proc: subprocess.Popen) -> None:
    """Stop the engine and everything it started. The command line runs the
    research as a child process, so ending only the parent would leave a run
    spending model usage after a cancel."""
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=60)
        else:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError) as e:
        log(f"could not stop the engine cleanly: {e}")
        proc.kill()


def decrypt_key(ciphertext_b64: str) -> str:
    """base64(iv[12] || tag[16] || ciphertext), AES-256-GCM, key = RUN_SECRET_KEY."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    key = base64.b64decode(os.environ["RUN_SECRET_KEY"])
    blob = base64.b64decode(ciphertext_b64)
    iv, tag, ct = blob[:12], blob[12:28], blob[28:]
    return AESGCM(key).decrypt(iv, ct + tag, None).decode("utf-8")


class Job:
    def __init__(self, transport, run: dict, label: str, worker_id: str) -> None:
        self.t, self.run, self.label, self.worker_id = transport, run, label, worker_id
        self.id = run["id"]
        self.run_dir = home_dir() / "runs" / f"web-{self.id}"
        self.pending: list[str] = []
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.done = False
        self.cancelled = False

    def emit(self, line: str) -> None:
        line = line.rstrip()
        if not line:
            return
        with self.lock:
            self.pending.append(line[:2000])

    def flush(self) -> None:
        with self.lock:
            batch, self.pending = self.pending[:500], self.pending[500:]
        if batch:
            try:
                self.t.events(self.run, batch)
            except Exception as e:  # noqa: BLE001
                log(f"[{self.id}] event flush failed: {e}")

    def env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in SECRET_ENV}
        env["PYTHONIOENCODING"] = "utf-8"
        env.setdefault("AUTOPITCH_CONTACT", "autopitch research worker")
        if self.run["backend"] == "api":
            cipher = self.t.secret(self.run)
            if not cipher:
                raise RuntimeError("no API key stored for this run (it may have expired); start the run again")
            env["ANTHROPIC_API_KEY"] = decrypt_key(cipher)
            env["AUTOPITCH_BACKEND"] = "api"
            if self.run.get("budget_usd"):
                env["AUTOPITCH_HARD_BUDGET_USD"] = str(float(self.run["budget_usd"]))
        elif self.run["backend"] == "cli":
            env["AUTOPITCH_BACKEND"] = "cli"
        return env

    def progress(self) -> dict:
        out = {}
        for p in (self.run_dir / "pitches").glob("*/status.json"):
            try:
                out[p.parent.name] = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
        cost = 0.0
        for p in (self.run_dir / "pitches").glob("*/cost.json"):
            try:
                cost += float(json.loads(p.read_text(encoding="utf-8")).get("usd") or 0)
            except (OSError, json.JSONDecodeError, ValueError):
                pass
        return {"tickers": out, "cost_usd": round(cost, 4)}

    def heartbeat_loop(self) -> None:
        last_flush = last_beat = 0.0
        while not self.done:
            time.sleep(1)
            if time.time() - last_flush >= EVENT_FLUSH_S:
                self.flush()
                last_flush = time.time()
            if time.time() - last_beat < HEARTBEAT_S:
                continue
            last_beat = time.time()
            try:
                if self.t.heartbeat(self.run, self.progress()) and self.proc and self.proc.poll() is None:
                    self.cancelled = True
                    self.emit("[worker] cancel requested; stopping the engine")
                    kill_tree(self.proc)
            except Exception as e:  # noqa: BLE001
                log(f"[{self.id}] heartbeat failed: {e}")

    def execute(self) -> None:
        status, error, extra = "failed", None, {}
        interrupted = False
        hb = threading.Thread(target=self.heartbeat_loop, daemon=True)
        try:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            cmd = build_command(self.run, self.run_dir)
            env = self.env()
            self.emit(f"[worker] {self.label} worker starting: {' '.join(cmd[3:])}")
            hb.start()
            self.proc = subprocess.Popen(cmd, cwd=str(SRC), env=env, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                         start_new_session=os.name != "nt")
            del env
            for line in self.proc.stdout:     # type: ignore[union-attr]
                self.emit(line)
                log(f"  {line.rstrip()}")
            rc = self.proc.wait()
            if self.cancelled:
                status = "cancelled"
            elif rc == 0:
                status = "succeeded"
            else:
                error = f"engine exited {rc}" + (" (resumable infrastructure stop)" if rc == 75 else "")
            extra = self.upload_results()
        except Exception as e:  # noqa: BLE001
            status, error = "failed", f"{type(e).__name__}: {e}"
            self.emit(f"[worker] error: {error}")
            log(traceback.format_exc())
        except BaseException:
            interrupted = True
            raise
        finally:
            self.done = True
            if self.proc:
                kill_tree(self.proc)           # Ctrl+C or a crash must not leave the engine running
            while self.pending:
                before = len(self.pending)
                self.flush()
                if len(self.pending) >= before:
                    break
            if not interrupted:                # on Ctrl+C the job stays "running" and is re-queued later
                prog = self.progress()
                try:
                    self.t.finish(self.run, {"status": status, "error": error, "progress": prog,
                                             "cost_usd": prog["cost_usd"], **extra})
                except Exception as e:  # noqa: BLE001
                    log(f"[{self.id}] could not record the result: {e}")
                log(f"[{self.id}] {status}" + (f": {error}" if error else ""))

    def upload_results(self) -> dict:
        os.environ["AUTOPITCH_RUN_DIR"] = str(self.run_dir)
        if str(SRC) not in sys.path:
            sys.path.insert(0, str(SRC))
        import export  # noqa: E402  (reads files only)
        bundle = export.collect(self.run_dir)
        data = json.dumps(bundle, default=str, ensure_ascii=False).encode("utf-8")
        out: dict = {}
        try:
            out["result_path"] = self.t.upload(self.run, data)
        except Exception as e:  # noqa: BLE001  (the ideas matter more than the raw bundle)
            self.emit(f"[worker] the raw run bundle was not uploaded: {e}")
        summary = screen_summary(bundle)
        if summary:
            out["screen"] = json.loads(json.dumps(summary, default=str))
        rows = json.loads(json.dumps(idea_rows(bundle), default=str))
        self.t.save_ideas(self.run, rows)
        self.emit(f"[worker] uploaded {len(rows)} ideas")
        return out
