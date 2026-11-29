"""autopitch job worker: claims runs from the database queue, runs the engine,
streams progress back, and uploads the results.

Two kinds of worker, same code:

  local  runs on the owner's computer with the Claude Code CLI (their own
         Claude subscription). It only ever receives jobs created by an owner
         profile (enforced in the database by claim_job), so nobody else's
         research runs on the owner's login.
  cloud  runs in a container with the api backend. Each job brings the
         visitor's own Anthropic API key, encrypted by the web server; the key
         is decrypted in memory, passed only to that job's engine process, and
         deleted from the database when the job ends. Free screen jobs need no
         key.

  python worker.py --runner local
  python worker.py --runner cloud --concurrency 2

Environment:
  SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY   database + storage (service role: keep it on the worker only)
  RUN_SECRET_KEY                           base64 32-byte key shared with the web server (cloud only)
  AUTOPITCH_HOME                           engine state folder (default ~/.autopitch)
  AUTOPITCH_CONTACT                        contact string for SEC EDGAR's User-Agent rule
  ENGINE_SRC                               path to engine/src (default ../engine/src)
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
ENGINE_SRC = Path(os.environ.get("ENGINE_SRC") or (HERE.parent / "engine" / "src")).resolve()
POLL_S = 15
HEARTBEAT_S = 10
EVENT_FLUSH_S = 4
MAX_SCREEN_TICKERS = int(os.environ.get("MAX_SCREEN_TICKERS", "150"))
PROFILES = {"notes", "quick", "standard", "deep"}
MANDATES = {"general", "long-only", "bam-2026", "point72-2026"}
REPRICE_EVERY_S = 6 * 3600


def log(msg: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


# ---------------------------------------------------------------------------
# Supabase (PostgREST + Storage) over plain HTTPS
# ---------------------------------------------------------------------------
class DB:
    def __init__(self, url: str, key: str) -> None:
        self.url = url.rstrip("/")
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

    def upload(self, bucket: str, path: str, data: bytes, content_type: str = "application/json"):
        r = self.s.post(f"{self.url}/storage/v1/object/{bucket}/{path}", data=data,
                        headers={"Content-Type": content_type, "x-upsert": "true"}, timeout=120)
        if r.status_code >= 400:
            raise RuntimeError(f"upload {path}: {r.status_code} {r.text[:200]}")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Secrets
# ---------------------------------------------------------------------------
def decrypt_key(ciphertext_b64: str) -> str:
    """base64(iv[12] || tag[16] || ciphertext), AES-256-GCM, key = RUN_SECRET_KEY."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    key = base64.b64decode(os.environ["RUN_SECRET_KEY"])
    blob = base64.b64decode(ciphertext_b64)
    iv, tag, ct = blob[:12], blob[12:28], blob[28:]
    return AESGCM(key).decrypt(iv, ct + tag, None).decode("utf-8")


# ---------------------------------------------------------------------------
# Building the engine command from validated params
# ---------------------------------------------------------------------------
def _clean_ticker(t: str) -> str:
    t = str(t).strip().upper()
    if not t or len(t) > 10 or not all(c.isalnum() or c in ".-" for c in t):
        raise ValueError(f"bad ticker {t!r}")
    return t


def build_command(run: dict, run_dir: Path) -> list[str]:
    p = run.get("params") or {}
    mandate = p.get("mandate") or "general"
    if mandate not in MANDATES:
        raise ValueError(f"unknown mandate {mandate!r}")
    base = [sys.executable, "-u", str(ENGINE_SRC / "cli.py"), "--run-dir", str(run_dir), "--mandate", mandate]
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
    if kind == "screen":
        if tickers:
            if len(tickers) > MAX_SCREEN_TICKERS:
                raise ValueError(f"at most {MAX_SCREEN_TICKERS} tickers per screen")
            cmd = base + ["screen", "--tickers", ",".join(tickers)]
        else:
            cmd = base + ["screen", "--all"]
            if p.get("sectors"):
                cmd += ["--sectors", ",".join(s for s in p["sectors"] if s in ("tmt", "industrial", "consumer"))]
        for k, flag in (("cap_min", "--cap-min"), ("cap_max", "--cap-max")):
            if p.get(k):
                cmd += [flag, str(float(p[k]))]
        return cmd + ["--top", "200"]
    if kind == "rank":
        n = max(1, min(int(p.get("experiments") or 3), 10))
        prof = p.get("profile") or "quick"
        if prof not in PROFILES - {"notes"}:
            raise ValueError(f"bad profile {prof!r}")
        cmd = base + ["rank", "--experiments", str(n), "--profile", prof]
        if tickers:
            cmd += ["--tickers", ",".join(tickers)]
        else:
            cmd += ["--all"]
            if p.get("sectors"):
                cmd += ["--sectors", ",".join(s for s in p["sectors"] if s in ("tmt", "industrial", "consumer"))]
            for k, flag in (("cap_min", "--cap-min"), ("cap_max", "--cap-max")):
                if p.get(k):
                    cmd += [flag, str(float(p[k]))]
        return cmd
    raise ValueError(f"unknown kind {kind!r}")


# ---------------------------------------------------------------------------
# Running one job
# ---------------------------------------------------------------------------
class Job:
    def __init__(self, db: DB, run: dict, runner: str, worker_id: str) -> None:
        self.db, self.run, self.runner, self.worker_id = db, run, runner, worker_id
        self.id = run["id"]
        home = Path(os.environ.get("AUTOPITCH_HOME") or (Path.home() / ".autopitch"))
        self.run_dir = home / "runs" / f"web-{self.id}"
        self.events: list[dict] = []
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.done = False

    def emit(self, line: str) -> None:
        line = line.rstrip()
        if not line:
            return
        with self.lock:
            self.events.append({"run_id": self.id, "line": line[:2000]})

    def flush(self) -> None:
        with self.lock:
            batch, self.events = self.events, []
        if batch:
            try:
                self.db.insert("run_events", batch)
            except Exception as e:  # noqa: BLE001
                log(f"[{self.id}] event flush failed: {e}")

    def env(self) -> dict:
        env = {k: v for k, v in os.environ.items()
               if k not in ("SUPABASE_SERVICE_ROLE_KEY", "RUN_SECRET_KEY", "ANTHROPIC_API_KEY", "SUPABASE_URL")}
        env["PYTHONIOENCODING"] = "utf-8"
        env.setdefault("AUTOPITCH_CONTACT", "autopitch research worker")
        if self.run["backend"] == "api":
            sec = self.db.select("run_secrets", f"run_id=eq.{self.id}&select=ciphertext")
            if not sec:
                raise RuntimeError("no API key stored for this run (it may have expired); start the run again")
            env["ANTHROPIC_API_KEY"] = decrypt_key(sec[0]["ciphertext"])
            env["AUTOPITCH_BACKEND"] = "api"
            if self.run.get("budget_usd"):
                env["AUTOPITCH_HARD_BUDGET_USD"] = str(float(self.run["budget_usd"]))
        elif self.run["backend"] == "cli":
            env["AUTOPITCH_BACKEND"] = "cli"
        return env

    def _progress(self) -> dict:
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
        last_flush = 0.0
        while not self.done:
            time.sleep(1)
            if time.time() - last_flush >= EVENT_FLUSH_S:
                self.flush()
                last_flush = time.time()
            if int(time.time()) % HEARTBEAT_S:
                continue
            try:
                prog = self._progress()
                self.db.update("runs", f"id=eq.{self.id}", {"heartbeat_at": now(), "progress": prog,
                                                            "cost_usd": prog["cost_usd"]})
                row = self.db.select("runs", f"id=eq.{self.id}&select=cancel_requested")
                if row and row[0]["cancel_requested"] and self.proc and self.proc.poll() is None:
                    self.emit("[worker] cancel requested; stopping the engine")
                    self.proc.terminate()
            except Exception as e:  # noqa: BLE001
                log(f"[{self.id}] heartbeat failed: {e}")

    def execute(self) -> None:
        status, error = "failed", None
        hb = threading.Thread(target=self.heartbeat_loop, daemon=True)
        try:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            cmd = build_command(self.run, self.run_dir)
            env = self.env()
            self.emit(f"[worker] {self.runner} worker {self.worker_id} starting: {' '.join(cmd[3:])}")
            hb.start()
            self.proc = subprocess.Popen(cmd, cwd=str(ENGINE_SRC), env=env, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
            del env
            for line in self.proc.stdout:     # type: ignore[union-attr]
                self.emit(line)
            rc = self.proc.wait()
            cancelled = bool((self.db.select("runs", f"id=eq.{self.id}&select=cancel_requested") or [{}])[0]
                             .get("cancel_requested"))
            if cancelled:
                status = "cancelled"
            elif rc == 0:
                status = "succeeded"
            else:
                status = "failed"
                error = f"engine exited {rc}" + (" (resumable infrastructure stop)" if rc == 75 else "")
            self.upload_results()
        except Exception as e:  # noqa: BLE001
            error = f"{type(e).__name__}: {e}"
            self.emit(f"[worker] error: {error}")
            log(traceback.format_exc())
        finally:
            self.done = True
            self.flush()
            try:
                self.db.delete("run_secrets", f"run_id=eq.{self.id}")
            except Exception as e:  # noqa: BLE001
                log(f"[{self.id}] could not delete secret: {e}")
            prog = self._progress()
            self.db.update("runs", f"id=eq.{self.id}", {"status": status, "error": error, "finished_at": now(),
                                                        "progress": prog, "cost_usd": prog["cost_usd"]})
            log(f"[{self.id}] {status}" + (f": {error}" if error else ""))

    def upload_results(self) -> None:
        sys.path.insert(0, str(ENGINE_SRC))
        os.environ["AUTOPITCH_RUN_DIR"] = str(self.run_dir)
        import export  # noqa: E402  (engine module; reads files only)
        bundle = export.collect(self.run_dir)
        data = json.dumps(bundle, default=str, ensure_ascii=False).encode("utf-8")
        path = f"{self.run['user_id']}/{self.id}.json"
        self.db.upload("run-bundles", path, data)
        upd = {"result_path": path}
        if bundle.get("screen"):
            upd["screen"] = {"generated_at": bundle["screen"].get("generated_at"),
                             "rows": [{k: v for k, v in r.items() if k != "features"} | {
                                 "features": {k: (r.get("features") or {}).get(k) for k in (
                                     "mcap_usd", "ev_ebitda", "fcf_yield", "revision_breadth", "mom_12_1",
                                     "drawdown_52w", "si_pct_float", "analyst_count", "adv_usd",
                                     "days_to_next_earnings")}}
                                 for r in bundle["screen"]["rows"][:300]]}
        self.db.update("runs", f"id=eq.{self.id}", upd)
        ranks = {r["id"]: r["rank"] for r in ((bundle.get("leaderboard") or {}).get("ranked") or [])}
        rows = []
        for idea in bundle.get("ideas", []):
            s = idea.get("summary") or {}
            p = idea["pitch"]
            rows.append({
                "run_id": self.id, "user_id": self.run["user_id"], "idea_key": idea["id"], "ticker": idea["ticker"],
                "company": p.get("company"), "direction": p.get("direction"),
                "title": s.get("thesis_title") or p.get("thesis_title"),
                "thesis": p.get("thesis_sentence"), "as_of": (p.get("as_of") or "")[:10] or None,
                "price": p.get("price"), "target_price": p.get("target_price"),
                "horizon_months": p.get("horizon_months"), "returns": s.get("returns"),
                "scenarios": s.get("scenarios"), "catalysts": s.get("catalysts"), "verify": s.get("verify"),
                "red_team": s.get("red_team"), "gates": s.get("gates"), "pitch": p, "memo_md": idea.get("memo_md"),
                "model_csv": idea.get("model_csv"), "legwork_md": idea.get("legwork_md"),
                "sources": idea.get("sources"), "rank": ranks.get(idea["id"]), "mandate": s.get("mandate")})
        if rows:
            self.db.insert("ideas", rows, upsert_on="run_id,idea_key")
        self.emit(f"[worker] uploaded {len(rows)} ideas and the run bundle")


# ---------------------------------------------------------------------------
# Outcome tracking for published ideas (cloud worker, free: price data only)
# ---------------------------------------------------------------------------
def reprice_published(db: DB) -> None:
    sys.path.insert(0, str(ENGINE_SRC))
    import reprice  # noqa: E402
    from harness import sources as S  # noqa: E402
    ideas = db.select("ideas", "published=eq.true&select=id,ticker,direction,price,target_price,as_of,"
                               "horizon_months,scenarios,catalysts&limit=500") or []
    for i in ideas:
        try:
            px = S.last_price(i["ticker"]).get("price")
            o = reprice.outcome({**i, "price": float(i["price"])}, price=px,
                                spy_ret=reprice._spy_return(str(i.get("as_of"))[:10]))
            db.insert("price_snapshots", {"idea_id": i["id"], "price": px,
                                          "return_since_pitch": o["return_since_pitch"],
                                          "return_vs_spy": o["return_vs_spy"],
                                          "nearest_scenario": o["nearest_scenario"], "detail": o})
        except Exception as e:  # noqa: BLE001
            log(f"[reprice] {i.get('ticker')}: {e}")
    log(f"[reprice] {len(ideas)} published ideas marked to market")


# ---------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description="autopitch job worker")
    ap.add_argument("--runner", choices=["local", "cloud"], required=True)
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--once", action="store_true", help="claim at most one job, then exit")
    a = ap.parse_args()
    db = DB(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"])
    if a.runner == "cloud" and not os.environ.get("RUN_SECRET_KEY"):
        sys.exit("RUN_SECRET_KEY is required for the cloud worker")
    worker_id = f"{a.runner}-{socket.gethostname()}-{os.getpid()}"
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
    active: list[threading.Thread] = []
    last_reprice = 0.0
    log(f"worker {worker_id} polling for {a.runner} jobs (concurrency {a.concurrency})")
    while not stop.is_set():
        active = [t for t in active if t.is_alive()]
        try:
            # Housekeeping runs on either worker: with no cloud worker, the owner's computer does it.
            db.rpc("requeue_stale", {})
            if time.time() - last_reprice > REPRICE_EVERY_S:
                last_reprice = time.time()
                threading.Thread(target=reprice_published, args=(db,), daemon=True).start()
            if len(active) < a.concurrency:
                got = db.rpc("claim_job", {"p_runner": a.runner, "p_worker": worker_id}) or []
                if got:
                    job = Job(db, got[0], a.runner, worker_id)
                    log(f"claimed {job.id}: {got[0]['kind']} {got[0].get('title')}")
                    t = threading.Thread(target=job.execute, daemon=False)
                    t.start()
                    active.append(t)
                    if a.once:
                        t.join()
                        return
                    continue
        except Exception as e:  # noqa: BLE001
            log(f"poll error: {e}")
        stop.wait(POLL_S)
    log("stopping: waiting for running jobs to finish")
    for t in active:
        t.join()


if __name__ == "__main__":
    main()
