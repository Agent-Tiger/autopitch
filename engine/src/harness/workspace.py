"""Per-ticker workspace: folders, notes, branch state, snapshots, git
keep/discard, results.tsv. The agent's memory lives here, not in the
conversation - every iteration starts a fresh context and reads what it
needs back from disk.

pitches/<TICKER>/
  sources/            content-hashed cache of everything fetched (shared by branches)
  notes/              agent working memory (kpi_tree.md, language_diff.md, ...)
  screen.json         stage-1 screen result for this ticker
  theses.json         divergence output
  branches/<k>/
     pitch.json       the editable artifact (like train.py)
     model.csv
     eval/            verify_NNN.json, attack_NNN.json, pairwise_NNN.json
     history/         iter_NNN/ snapshots of pitch.json + model.csv
     results.tsv      one row per iteration
  best/               winner after the tournament: pitch.json, memo.md, deck_outline.md, ...
  run.log
"""
from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

import config
from harness.sources import SourceCache

def write_atomic(path: Path, text: str) -> None:
    """Write via temp+replace. A half-written state.json or theses.json after a
    power loss otherwise kills the next run at startup."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


RESULTS_FIELDS = ["iter", "time", "branch", "commit", "status", "gates_failed", "verify", "redteam_severity",
                  "judge_conf", "score_new", "score_best", "cost_usd_cum", "move", "note"]


class Workspace:
    def __init__(self, ticker: str) -> None:
        self.ticker = ticker.upper()
        self.root = config.ws_root(self.ticker)
        self.root.mkdir(parents=True, exist_ok=True)
        self.sources = SourceCache(self.root / "sources")
        self.notes_dir = self.root / "notes"
        self.notes_dir.mkdir(exist_ok=True)
        self.branches_dir = self.root / "branches"
        self.branches_dir.mkdir(exist_ok=True)
        self.log_path = self.root / "run.log"
        self.git = Git(config.ROOT) if config.USE_GIT else None

    # -- logging ---------------------------------------------------------------
    def log(self, msg: str) -> None:
        line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        print(line, flush=True)
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    # -- notes -------------------------------------------------------------------
    def write_note(self, name: str, content: str) -> Path:
        name = safe_name(name)
        p = self.notes_dir / f"{name}.md"
        p.write_text(content, encoding="utf-8")
        return p

    def read_note(self, name: str) -> str:
        p = self.notes_dir / f"{safe_name(name)}.md"
        if not p.exists():
            raise FileNotFoundError(f"no note named {name}; available: {self.list_notes()}")
        return p.read_text(encoding="utf-8")

    def list_notes(self) -> list[dict]:
        return [{"name": p.stem, "chars": p.stat().st_size} for p in sorted(self.notes_dir.glob("*.md"))]

    # -- json blobs at root ------------------------------------------------------
    def put_json(self, name: str, data) -> None:
        write_atomic(self.root / f"{name}.json", json.dumps(data, indent=1, ensure_ascii=False))

    def heartbeat(self, **fields) -> None:
        """Rewritten at every phase boundary and every model call so a human at
        8am can tell working from hung from dead."""
        p = self.root / "status.json"
        try:
            cur = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        except (json.JSONDecodeError, OSError):
            cur = {}
        cur.update(fields, ticker=self.ticker, pid=os.getpid(),
                   updated_at=datetime.now().isoformat(timespec="seconds"))
        try:
            write_atomic(p, json.dumps(cur, indent=1, default=str))
        except OSError:
            pass

    def get_json(self, name: str, default=None):
        p = self.root / f"{name}.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default

    # -- branches ----------------------------------------------------------------
    def branch(self, k: int | str) -> "Branch":
        return Branch(self, str(k))


class Branch:
    def __init__(self, ws: Workspace, name: str) -> None:
        self.ws = ws
        self.name = name
        self.dir = ws.branches_dir / name
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "eval").mkdir(exist_ok=True)
        (self.dir / "history").mkdir(exist_ok=True)
        self.pitch_path = self.dir / "pitch.json"
        self.model_path = self.dir / "model.csv"
        self.results_path = self.dir / "results.tsv"
        if not self.results_path.exists():
            with self.results_path.open("w", encoding="utf-8", newline="") as f:
                csv.DictWriter(f, fieldnames=RESULTS_FIELDS, delimiter="\t").writeheader()

    # -- artifacts ---------------------------------------------------------------
    def pitch(self) -> dict | None:
        return json.loads(self.pitch_path.read_text(encoding="utf-8")) if self.pitch_path.exists() else None

    def model_csv(self) -> str | None:
        return self.model_path.read_text(encoding="utf-8") if self.model_path.exists() else None

    def write_pitch(self, pitch: dict) -> None:
        write_atomic(self.pitch_path, json.dumps(pitch, indent=1, ensure_ascii=False))

    def write_model(self, csv_text: str) -> None:
        write_atomic(self.model_path, csv_text)

    def put_eval(self, kind: str, it: int, data) -> None:
        write_atomic(self.dir / "eval" / f"{kind}_{it:03d}.json",
                     json.dumps(data, indent=1, ensure_ascii=False))

    def get_eval(self, kind: str, it: int):
        p = self.dir / "eval" / f"{kind}_{it:03d}.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    # -- snapshots / keep / discard ------------------------------------------------
    def snapshot(self, it: int) -> Path:
        d = self.dir / "history" / f"iter_{it:03d}"
        d.mkdir(parents=True, exist_ok=True)
        for p in (self.pitch_path, self.model_path):
            if p.exists():
                shutil.copy2(p, d / p.name)
        return d

    def restore(self, it: int) -> None:
        d = self.dir / "history" / f"iter_{it:03d}"
        for name in ("pitch.json", "model.csv"):
            src = d / name
            if src.exists():
                shutil.copy2(src, self.dir / name)

    def keep(self, it: int, msg: str) -> str:
        """Git-commit the kept version (autoresearch style). Returns short hash or ''."""
        if self.ws.git and self.ws.git.ok:
            rel = [str(self.pitch_path.relative_to(config.ROOT)), str(self.model_path.relative_to(config.ROOT)),
                   str(self.results_path.relative_to(config.ROOT))]
            return self.ws.git.commit(rel, f"{self.ws.ticker}/{self.name} iter {it}: {msg}")
        return ""

    # -- results.tsv -------------------------------------------------------------
    def log_result(self, **row) -> None:
        row.setdefault("time", datetime.now().strftime("%H:%M:%S"))
        row.setdefault("branch", self.name)
        with self.results_path.open("a", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=RESULTS_FIELDS, delimiter="\t", extrasaction="ignore")
            w.writerow({k: ("" if v is None else v) for k, v in row.items()})

    def results(self) -> list[dict]:
        with self.results_path.open(encoding="utf-8") as f:
            return list(csv.DictReader(f, delimiter="\t"))

    def results_tail(self, n: int = 12) -> str:
        rows = self.results()[-n:]
        if not rows:
            return "(no iterations yet)"
        # v2: no judge scores here. The writer sees what failed and what the red team
        # said, not the numbers the judge gave, so it improves the pitch rather
        # than writing to the score.
        cols = ["iter", "status", "gates_failed", "verify", "redteam_severity", "move", "note"]
        out = ["\t".join(cols)]
        for r in rows:
            out.append("\t".join(str(r.get(c, ""))[:60] for c in cols))
        return "\n".join(out)


class Git:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.ok = shutil.which("git") is not None
        if not self.ok:
            return
        if not (root / ".git").exists():
            self._run("init", "-q")
            self._run("config", "user.email", "autopitch@local")
            self._run("config", "user.name", "autopitch")
            self._run("add", "-A")
            self._run("commit", "-q", "-m", "autopitch: initial", "--allow-empty")

    def _run(self, *args: str) -> str:
        r = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
        return r.stdout.strip()

    def commit(self, paths: list[str], msg: str) -> str:
        try:
            self._run("add", "-f", "--", *paths)
            self._run("commit", "-q", "-m", msg, "--allow-empty")
            return self._run("rev-parse", "--short", "HEAD")
        except RuntimeError as e:
            return f"git-error: {str(e)[:60]}"


def safe_name(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name.strip())[:80] or "note"


def now_tag() -> str:
    return time.strftime("%Y%m%d-%H%M%S")
