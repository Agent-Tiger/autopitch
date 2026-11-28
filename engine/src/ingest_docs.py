"""Turn documents the user supplies (PDF, TXT, MD, HTML, CSV) into text files the
research agents can search and cite.

  python ingest_docs.py TICKER file1.pdf [file2.txt ...]

Files land in <RUN_DIR>/docs/<TICKER>/; research.py loads them into the
ticker's source cache at start (kind "transcript"). Only supply documents you
have the right to use. They stay inside the run folder and are never published.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import config

MAX_PAGES_PER_CHUNK = 40


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-")[:50] or "doc"


def _pdf_pages(path: Path) -> list[str]:
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    out = []
    for page in reader.pages:
        try:
            out.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 - one bad page must not drop the file
            out.append("")
    return out


def ingest(ticker: str, paths: list[str], log=print) -> int:
    ticker = ticker.upper()
    outdir = config.TRANSCRIPTS_DIR / ticker
    outdir.mkdir(parents=True, exist_ok=True)
    index = ["USER-SUPPLIED DOCUMENTS. Each file below is one document or a block of pages from one. Treat "
             "third-party opinions and estimates as views to test, not facts: a primary filing wins. Quote with "
             "the file's source_id.\n"]
    n = len(list(outdir.glob("*.txt")))
    for arg in paths:
        p = Path(arg)
        if not p.exists():
            log(f"[docs] missing: {p}")
            continue
        suffix = p.suffix.lower()
        if suffix == ".pdf":
            pages = _pdf_pages(p)
            for start in range(0, len(pages), MAX_PAGES_PER_CHUNK):
                chunk = pages[start:start + MAX_PAGES_PER_CHUNK]
                text = "\n\n".join(f"[page {start + i + 1}]\n{t}" for i, t in enumerate(chunk))
                f = outdir / f"{n:02d}_{_slug(p.stem)}_p{start + 1}.txt"
                f.write_text(text, encoding="utf-8")
                index.append(f"{f.name}: {p.name}, pages {start + 1}-{start + len(chunk)}, {len(text)} chars")
                n += 1
        elif suffix in (".txt", ".md", ".csv", ".tsv", ".json"):
            text = p.read_text(encoding="utf-8", errors="replace")
            f = outdir / f"{n:02d}_{_slug(p.stem)}.txt"
            f.write_text(text, encoding="utf-8")
            index.append(f"{f.name}: {p.name}, {len(text)} chars")
            n += 1
        elif suffix in (".html", ".htm"):
            from harness.sources import html_to_text
            text = html_to_text(p.read_text(encoding="utf-8", errors="replace"))
            f = outdir / f"{n:02d}_{_slug(p.stem)}.txt"
            f.write_text(text, encoding="utf-8")
            index.append(f"{f.name}: {p.name}, {len(text)} chars")
            n += 1
        else:
            log(f"[docs] unsupported file type, skipped: {p.name}")
    (outdir / "00_INDEX.txt").write_text("\n".join(index), encoding="utf-8")
    log(f"[docs] {n} text files in {outdir}")
    return n


if __name__ == "__main__":
    ingest(sys.argv[1], sys.argv[2:])
