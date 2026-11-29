"""autopitch job worker for the site owner: claims runs from the database queue,
runs the engine, streams progress back, and uploads the results.

Two kinds of worker, same code (the job logic is in engine/src/worker_core.py):

  local  runs on the owner's computer with the Claude Code CLI (their own
         Claude subscription). It only ever receives jobs created by an owner
         profile (enforced in the database by claim_job), so nobody else's
         research runs on the owner's login.
  cloud  optional container with the api backend. Each job brings the visitor's
         own Anthropic API key, encrypted by the web server; the key is
         decrypted in memory, passed only to that job's engine process, and
         deleted from the database when the job ends. Not deployed.

Visitors do not use this script. They run `autopitch connect`, which talks to
the website with a personal token and never holds the service-role key.

  python worker.py --runner local
  python worker.py --runner cloud --concurrency 2
  python worker.py --runner local --reprice      # mark published ideas to market, then exit

Environment:
  SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY   database + storage (service role: keep it on the worker only)
  RUN_SECRET_KEY                            base64 32-byte key shared with the web server (cloud only)
  AUTOPITCH_HOME                            engine state folder (default ~/.autopitch)
  AUTOPITCH_CONTACT                         contact string for SEC EDGAR's User-Agent rule
  ENGINE_SRC                                path to engine/src (default ../engine/src)
"""
from __future__ import annotations

import argparse
import os
import signal
import socket
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENGINE_SRC = Path(os.environ.get("ENGINE_SRC") or (HERE.parent / "engine" / "src")).resolve()
sys.path.insert(0, str(ENGINE_SRC))

import worker_core as W  # noqa: E402

POLL_S = 15
REPRICE_EVERY_S = 6 * 3600


def reprice_published(db: W.SupabaseTransport) -> None:
    """Mark published ideas to market (free: price data only)."""
    import reprice  # noqa: E402
    from harness import sources as S  # noqa: E402
    ideas = db.select("ideas", "published=eq.true&hidden_by_owner=eq.false&order=created_at.desc&limit=500"
                               "&select=id,ticker,direction,price,target_price,as_of,horizon_months,scenarios,"
                               "catalysts") or []
    done = 0
    for i in ideas:
        try:
            px = S.last_price(i["ticker"]).get("price")
            o = reprice.outcome({**i, "price": float(i["price"])}, price=px,
                                spy_ret=reprice._spy_return(str(i.get("as_of"))[:10]))
            db.insert("price_snapshots", {"idea_id": i["id"], "price": px,
                                          "return_since_pitch": o["return_since_pitch"],
                                          "return_vs_spy": o["return_vs_spy"],
                                          "nearest_scenario": o["nearest_scenario"], "detail": o})
            done += 1
        except Exception as e:  # noqa: BLE001
            W.log(f"[reprice] {i.get('ticker')}: {e}")
    W.log(f"[reprice] {done} of {len(ideas)} published ideas marked to market")


def main() -> None:
    ap = argparse.ArgumentParser(description="autopitch job worker")
    ap.add_argument("--runner", choices=["local", "cloud"], required=True)
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--once", action="store_true", help="claim at most one job, then exit")
    ap.add_argument("--reprice", action="store_true", help="mark published ideas to market, then exit")
    a = ap.parse_args()
    if a.runner == "cloud" and not os.environ.get("RUN_SECRET_KEY"):
        sys.exit("RUN_SECRET_KEY is required for the cloud worker")
    worker_id = f"{a.runner}-{socket.gethostname()}-{os.getpid()}"
    db = W.SupabaseTransport(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"], a.runner, worker_id)
    if a.reprice:
        reprice_published(db)
        return
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
    active: list[threading.Thread] = []
    last_reprice = 0.0
    W.log(f"worker {worker_id} polling for {a.runner} jobs (concurrency {a.concurrency})")
    while not stop.is_set():
        active = [t for t in active if t.is_alive()]
        try:
            if time.time() - last_reprice > REPRICE_EVERY_S:
                last_reprice = time.time()
                threading.Thread(target=reprice_published, args=(db,), daemon=True).start()
            if len(active) < a.concurrency:
                run = db.claim()
                if run:
                    job = W.Job(db, run, a.runner, worker_id)
                    W.log(f"claimed {job.id}: {run['kind']} {run.get('title')}")
                    t = threading.Thread(target=job.execute, daemon=False)
                    t.start()
                    active.append(t)
                    if a.once:
                        t.join()
                        return
                    continue
        except Exception as e:  # noqa: BLE001
            W.log(f"poll error: {e}")
        stop.wait(POLL_S)
    W.log("stopping: waiting for running jobs to finish")
    for t in active:
        t.join()


if __name__ == "__main__":
    main()
