"""Public data layer: one caching fetcher plus EDGAR / price / news / Wayback
helpers. Alternative and market-structure sources live in altdata.py.

Policy (config.py carries the reasoning):
- config.RESPECT_ROBOTS gates robots.txt checking; the project owner has it off
- requests identify themselves honestly; config.BROWSER_UA_HOSTS is the small
  explicit list of hosts that gate ordinary public market data on a browser UA
- hosts behind a login wall or an active anti-bot challenge are out of scope
  (config.BLOCKED_HOSTS) - the agent is told to find a public alternative
- every fetched document is cached under a content hash; citations in a pitch
  can only refer to those hashes, so the verifier can always re-open the text
"""
from __future__ import annotations

import contextlib
import csv
import hashlib
import io
import json
import os
import re
import threading
import time
import urllib.robotparser
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote_plus, urlparse

import requests
import warnings
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

import config


# ---------------------------------------------------------------------------
# HTTP with robots + per-host pacing + on-disk JSON cache
# ---------------------------------------------------------------------------
class FetchBlocked(RuntimeError):
    pass


class Http:
    def __init__(self) -> None:
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": config.USER_AGENT,
                               "Accept-Encoding": "gzip, deflate"})
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()
        self._bootstrapped: set[str] = set()
        config.CACHE_DIR.mkdir(parents=True, exist_ok=True)

    def ua_for(self, host: str) -> str:
        return config.BROWSER_UA if host in config.BROWSER_UA_HOSTS else config.USER_AGENT

    # -- robots ----------------------------------------------------------------
    def _robots_for(self, host: str) -> urllib.robotparser.RobotFileParser | None:
        if host in self._robots:
            return self._robots[host]
        rp = urllib.robotparser.RobotFileParser()
        try:
            r = self.s.get(f"https://{host}/robots.txt", timeout=15)
            if r.status_code == 200:
                rp.parse(r.text.splitlines())
            else:
                rp = None  # no robots -> allowed
        except requests.RequestException:
            rp = None
        self._robots[host] = rp
        return rp

    def allowed(self, url: str) -> tuple[bool, str]:
        host = urlparse(url).netloc.lower()
        if host in config.BLOCKED_HOSTS:
            return False, (f"{host} sits behind a login wall or an active anti-bot challenge and is out of "
                           "scope. Use a public alternative: the company's own IR site, an SEC filing, a "
                           "government dataset, or a primary source quoted in the press.")
        if config.RESPECT_ROBOTS:
            rp = self._robots_for(host)
            if rp is not None and not rp.can_fetch(config.USER_AGENT, url) and not rp.can_fetch("*", url):
                return False, f"robots.txt on {host} disallows this path"
        return True, ""

    # -- pacing ----------------------------------------------------------------
    def _pace(self, host: str) -> None:
        per_s = config.HOST_RATE_PER_S.get(host, config.DEFAULT_RATE_PER_S)
        gap = 1.0 / max(per_s, 0.01)
        with self._lock:
            last = self._last.get(host, 0.0)
            now = time.time()
            start = max(now, last + gap)
            self._last[host] = start           # reserve the slot, then release
        wait = start - time.time()
        if wait > 0:
            time.sleep(wait)                   # sleeping outside the lock keeps
                                               # a slow host from serializing all others

    # -- GET -------------------------------------------------------------------
    def get(self, url: str, *, check_robots: bool = True, timeout: int = config.FETCH_TIMEOUT_S,
            headers: dict | None = None) -> requests.Response:
        if check_robots:
            ok, why = self.allowed(url)
            if not ok:
                raise FetchBlocked(why)
        h = {}
        r = None
        # Redirects are followed by hand so every hop is checked against the
        # SSRF guard (a public URL that 302s to 169.254.169.254 is refused).
        for _hop in range(6):
            ok, why = public_url(url)
            if not ok:
                raise FetchBlocked(why)
            host = urlparse(url).netloc.lower()
            self._pace(host)
            h = {"User-Agent": self.ua_for(host)}
            h.update(headers or {})
            r = self.s.get(url, timeout=timeout, headers=h, stream=True, allow_redirects=False)
            if r.is_redirect or r.status_code in (301, 302, 303, 307, 308):
                loc = r.headers.get("location")
                r.close()
                if not loc:
                    break
                from urllib.parse import urljoin
                url = urljoin(url, loc)
                if check_robots:
                    ok, why = self.allowed(url)
                    if not ok:
                        raise FetchBlocked(why)
                continue
            break
        else:
            raise FetchBlocked("too many redirects")
        r.raise_for_status()
        buf = io.BytesIO()
        for chunk in r.iter_content(65536):
            buf.write(chunk)
            if buf.tell() > config.FETCH_MAX_BYTES:
                raise RuntimeError(f"response over {config.FETCH_MAX_BYTES} bytes")
        r._content = buf.getvalue()  # noqa: SLF001
        return r

    def bootstrap(self, url: str) -> None:
        """Visit a page once to pick up cookies (Yahoo's crumb flow needs this)."""
        host = urlparse(url).netloc.lower()
        if host in self._bootstrapped:
            return
        try:
            self.get(url, check_robots=False, timeout=20)
        except Exception:  # noqa: BLE001
            pass
        self._bootstrapped.add(host)

    def post_json(self, url: str, payload: dict, *, ttl_hours: float = 12,
                  headers: dict | None = None) -> dict:
        """POST with a disk cache (USAspending and friends need POST).
        FINRA's API answers CSV unless the request says Accept: application/json."""
        key = hashlib.sha256((url + json.dumps(payload, sort_keys=True)).encode()).hexdigest()[:20]
        p = config.CACHE_DIR / f"post_{key}.json"
        if p.exists() and (time.time() - p.stat().st_mtime) < ttl_hours * 3600:
            return json.loads(p.read_text(encoding="utf-8"))
        ok, why = self.allowed(url)
        if not ok:
            raise FetchBlocked(why)
        ok, why = public_url(url)
        if not ok:
            raise FetchBlocked(why)
        host = urlparse(url).netloc.lower()
        self._pace(host)
        h = {"User-Agent": self.ua_for(host), "Content-Type": "application/json"}
        h.update(headers or {})
        r = self.s.post(url, json=payload, timeout=config.FETCH_TIMEOUT_S, headers=h, allow_redirects=False)
        r.raise_for_status()
        data = r.json()
        _atomic_text(p, json.dumps(data))
        return data

    def get_json(self, url: str, *, ttl_hours: float = 24, check_robots: bool = True) -> dict:
        """GET with a disk cache keyed by URL (for API-style endpoints)."""
        key = hashlib.sha256(url.encode()).hexdigest()[:20]
        p = config.CACHE_DIR / f"json_{key}.json"
        if p.exists() and (time.time() - p.stat().st_mtime) < ttl_hours * 3600:
            return json.loads(p.read_text(encoding="utf-8"))
        r = self.get(url, check_robots=check_robots)
        data = r.json()
        _atomic_text(p, json.dumps(data))
        return data

    def get_text(self, url: str, *, ttl_hours: float = 24, check_robots: bool = True) -> str:
        key = hashlib.sha256(url.encode()).hexdigest()[:20]
        p = config.CACHE_DIR / f"txt_{key}.txt"
        if p.exists() and (time.time() - p.stat().st_mtime) < ttl_hours * 3600:
            return p.read_text(encoding="utf-8")
        r = self.get(url, check_robots=check_robots)
        r.encoding = r.encoding or "utf-8"
        _atomic_text(p, r.text)
        return r.text


def _atomic_text(p: Path, text: str) -> None:
    """Shared HTTP cache: parallel processes write here, so write-then-rename."""
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)


HTTP = Http()


def public_url(url: str) -> tuple[bool, str]:
    """SSRF guard: only http(s) to hosts that resolve to public addresses.
    Refuses loopback, private (RFC 1918), link-local (cloud metadata at
    169.254.169.254), carrier-grade NAT, multicast, reserved and unspecified
    addresses, for IPv4 and IPv6, and every address a name resolves to."""
    import ipaddress
    import socket
    p = urlparse(url)
    if p.scheme not in ("http", "https"):
        return False, f"only http(s) URLs are fetched (got {p.scheme!r})"
    host = (p.hostname or "").strip("[]").lower()
    if not host or host in ("localhost",) or host.endswith((".local", ".internal", ".localhost")):
        return False, f"{host or 'empty host'} is not a public host"
    try:
        infos = socket.getaddrinfo(host, p.port or (443 if p.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        return False, f"cannot resolve {host}: {e}"
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0].split("%")[0])
        except ValueError:
            return False, f"unparseable address for {host}"
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
                or ip.is_unspecified or (ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"))
                or (ip.version == 6 and ip.ipv4_mapped is not None and not ip.ipv4_mapped.is_global)):
            return False, f"{host} resolves to a non-public address ({ip}); refused"
    return True, ""


# ---------------------------------------------------------------------------
# Document -> text
# ---------------------------------------------------------------------------
def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "iframe", "ix:header"]):
        tag.decompose()
    for tag in soup.find_all(style=re.compile(r"display\s*:\s*none", re.I)):
        tag.decompose()
    # keep table cells separated so financial tables stay readable
    for td in soup.find_all(["td", "th"]):
        td.append(" | ")
    for br in soup.find_all(["br", "tr", "p", "div", "li", "h1", "h2", "h3", "h4"]):
        br.append("\n")
    text = soup.get_text()
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r" *\| *\n", "\n", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def pdf_to_text(data: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    parts = []
    for i, page in enumerate(reader.pages):
        try:
            parts.append(f"\n\n[page {i + 1}]\n" + (page.extract_text() or ""))
        except Exception:  # noqa: BLE001
            parts.append(f"\n\n[page {i + 1}: extraction failed]")
    return "".join(parts).strip()


def response_to_text(r: requests.Response) -> tuple[str, str]:
    ctype = (r.headers.get("Content-Type") or "").lower()
    if "pdf" in ctype or r.url.lower().endswith(".pdf"):
        return pdf_to_text(r.content), "pdf"
    if "xml" in ctype and "html" not in ctype and not r.url.lower().endswith((".htm", ".html")):
        return r.content.decode(r.encoding or "utf-8", errors="replace"), "xml"
    if "json" in ctype:
        return json.dumps(r.json(), indent=1), "json"
    r.encoding = r.encoding or "utf-8"
    body = r.text
    if "<html" in body[:2000].lower() or "html" in ctype:
        return html_to_text(body), "html"
    return body, "text"


# ---------------------------------------------------------------------------
# Per-pitch source cache: the only thing citations may point at
# ---------------------------------------------------------------------------
@contextlib.contextmanager
def _file_lock(path: Path, timeout: float = 60.0):
    """Blocking cross-process lock on a sidecar file (msvcrt on Windows,
    fcntl elsewhere). Released when the holder exits, even on a crash."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")
    deadline = time.time() + timeout
    try:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() > deadline:
                    raise TimeoutError(f"could not lock {path} in {timeout:.0f}s")
                time.sleep(0.05)
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        fh.close()


class SourceCache:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.root / "manifest.json"
        self.manifest: dict[str, dict] = {}
        if self.manifest_path.exists():
            self.manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        self._lock = threading.Lock()

    def _save(self) -> None:
        # Several MCP subprocesses may write this manifest at once (parallel
        # agents on one ticker). Each holds its own in-memory copy, so a plain
        # overwrite loses the other writers' entries and later fails citation
        # gates. Under a cross-process lock: re-read, merge, write atomically.
        with _file_lock(self.root / "manifest.lock"):
            disk = {}
            if self.manifest_path.exists():
                try:
                    disk = json.loads(self.manifest_path.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    disk = {}
            disk.update(self.manifest)
            self.manifest = disk
            tmp = self.manifest_path.with_suffix(f".tmp{os.getpid()}")
            tmp.write_text(json.dumps(self.manifest, indent=1), encoding="utf-8")
            os.replace(tmp, self.manifest_path)

    def put(self, text: str, *, url: str, title: str, kind: str, extra: dict | None = None) -> str:
        sid = hashlib.sha256((url + "\n" + text[:5000]).encode("utf-8", "replace")).hexdigest()[:12]
        with self._lock:
            (self.root / f"{sid}.txt").write_text(text, encoding="utf-8")
            self.manifest[sid] = {"url": url, "title": title[:200], "kind": kind,
                                  "chars": len(text), "fetched_at": datetime.utcnow().isoformat() + "Z",
                                  **(extra or {})}
            self._save()
        return sid

    def reload(self) -> None:
        """Re-read the manifest from disk.

        Critical for the CLI backend: every tool call runs inside the spawned
        MCP *subprocess*, which has its own SourceCache. Sources the agent
        fetched land on disk but are invisible to the parent's in-memory
        manifest, so without this every citation gate in the parent would fail
        for sources that plainly exist.
        """
        with self._lock:
            if self.manifest_path.exists():
                try:
                    self.manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    pass

    def has(self, sid: str) -> bool:
        if sid in self.manifest:
            return (self.root / f"{sid}.txt").exists()
        # Unknown id: it may have been written by the MCP subprocess since we
        # last looked. Refresh once before declaring a citation invalid.
        self.reload()
        return sid in self.manifest and (self.root / f"{sid}.txt").exists()

    def text(self, sid: str) -> str:
        if not self.has(sid):
            raise KeyError(f"unknown source id {sid}")
        return (self.root / f"{sid}.txt").read_text(encoding="utf-8")

    def meta(self, sid: str) -> dict:
        if sid not in self.manifest:
            self.reload()
        return dict(self.manifest[sid], id=sid)

    def find_by_url(self, url: str) -> str | None:
        with self._lock:                       # put() mutates this dict concurrently
            for sid, m in list(self.manifest.items()):
                if m.get("url") == url:
                    return sid
        return None

    def listing(self) -> list[dict]:
        with self._lock:
            return [dict(m, id=sid) for sid, m in list(self.manifest.items())]


def fetch_url(url: str, cache: SourceCache, *, kind: str = "web", title: str = "",
              force: bool = False) -> tuple[str, str, dict]:
    """Fetch a public URL through the robots gate, convert to text, cache it.
    Returns (source_id, text, meta)."""
    if not force:
        sid = cache.find_by_url(url)
        if sid and cache.has(sid):
            return sid, cache.text(sid), cache.meta(sid)
    r = HTTP.get(url)
    text, fmt = response_to_text(r)
    if not title:
        m = re.search(r"<title[^>]*>(.*?)</title>", r.text[:20000] if fmt == "html" else "", re.I | re.S)
        title = re.sub(r"\s+", " ", m.group(1)).strip() if m else url
    sid = cache.put(text, url=url, title=title, kind=kind, extra={"format": fmt, "status": r.status_code})
    return sid, text, cache.meta(sid)


# ---------------------------------------------------------------------------
# EDGAR
# ---------------------------------------------------------------------------
@dataclass
class Filing:
    form: str
    filed: str
    report_date: str
    accession: str
    primary_doc: str
    description: str
    items: str
    cik: int

    @property
    def acc_nodash(self) -> str:
        return self.accession.replace("-", "")

    @property
    def url(self) -> str:
        return f"https://www.sec.gov/Archives/edgar/data/{self.cik}/{self.acc_nodash}/{self.primary_doc}"

    @property
    def folder(self) -> str:
        return f"https://www.sec.gov/Archives/edgar/data/{self.cik}/{self.acc_nodash}/"

    def as_dict(self) -> dict:
        return {"form": self.form, "filed": self.filed, "report_date": self.report_date,
                "accession": self.accession, "primary_doc": self.primary_doc,
                "description": self.description, "items": self.items, "url": self.url}


class Edgar:
    TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
    TICKERS_EXCH_URL = "https://www.sec.gov/files/company_tickers_exchange.json"

    def __init__(self) -> None:
        self._tickers: dict[str, dict] | None = None
        self._by_cik: dict[int, dict] | None = None

    # -- identity --------------------------------------------------------------
    def tickers(self) -> dict[str, dict]:
        if self._tickers is None:
            raw = HTTP.get_json(self.TICKERS_EXCH_URL, ttl_hours=24 * 7)
            fields = raw["fields"]
            tickers, by_cik = {}, {}
            for row in raw["data"]:
                d = dict(zip(fields, row))
                d["cik"] = int(d["cik"])
                tickers[str(d["ticker"]).upper()] = d
                by_cik.setdefault(d["cik"], d)
            # Publish only once fully built: a second thread entering resolve()
            # mid-fill would otherwise see a non-None but partial dict.
            self._by_cik, self._tickers = by_cik, tickers
        return self._tickers

    def resolve(self, ticker_or_cik: str | int) -> dict:
        t = self.tickers()
        if isinstance(ticker_or_cik, int) or str(ticker_or_cik).isdigit():
            d = (self._by_cik or {}).get(int(ticker_or_cik))
            if d:
                return d
            return {"cik": int(ticker_or_cik), "ticker": "", "name": "", "exchange": ""}
        key = str(ticker_or_cik).upper().replace("-", ".")
        if key not in t and "." in key:
            key = key.replace(".", "-")
        if key not in t:
            raise KeyError(f"ticker {ticker_or_cik} not in SEC ticker file")
        return t[key]

    # -- submissions -----------------------------------------------------------
    def submissions(self, cik: int) -> dict:
        return HTTP.get_json(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json", ttl_hours=12)

    def filings(self, cik: int, forms: list[str] | None = None, limit: int = 40,
                since: str | None = None) -> list[Filing]:
        sub = self.submissions(cik)
        rec = sub["filings"]["recent"]
        out: list[Filing] = []
        n = len(rec["accessionNumber"])
        for i in range(n):
            form = rec["form"][i]
            if forms and form not in forms:
                continue
            filed = rec["filingDate"][i]
            if since and filed < since:
                continue
            out.append(Filing(form=form, filed=filed, report_date=rec.get("reportDate", [""] * n)[i] or "",
                              accession=rec["accessionNumber"][i], primary_doc=rec["primaryDocument"][i],
                              description=rec.get("primaryDocDescription", [""] * n)[i] or "",
                              items=rec.get("items", [""] * n)[i] or "", cik=int(cik)))
            if len(out) >= limit:
                break
        return out

    def profile(self, cik: int) -> dict:
        sub = self.submissions(cik)
        return {"cik": int(cik), "name": sub.get("name"), "sic": sub.get("sic"),
                "sic_desc": sub.get("sicDescription"), "tickers": sub.get("tickers"),
                "exchanges": sub.get("exchanges"), "fye": sub.get("fiscalYearEnd"),
                "state": sub.get("stateOfIncorporation"), "category": sub.get("category")}

    # -- documents -------------------------------------------------------------
    def folder_index(self, cik: int, accession: str) -> list[dict]:
        acc = accession.replace("-", "")
        data = HTTP.get_json(f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/index.json",
                             ttl_hours=24 * 30)
        return data.get("directory", {}).get("item", [])

    def exhibit_urls(self, f: Filing, prefix: str = "ex99") -> list[str]:
        """URLs of exhibits (e.g. EX-99.1 earnings releases) in a filing folder."""
        out = []
        items = self.folder_index(f.cik, f.accession)
        # Match on the filing-index TYPE first: filename conventions vary and a
        # regex on the name silently missed issuers whose release is called
        # something like "q2fy26share.htm".
        for item in items:
            name = item.get("name", "")
            itype = str(item.get("type") or "")
            if itype.upper().startswith("EX-99") and name.lower().endswith((".htm", ".html", ".pdf", ".txt")):
                out.append(f.folder + name)
        if not out:
            for item in items:
                name = item.get("name", "")
                if re.search(prefix.replace("ex", "ex-?"), name.lower()) and \
                        name.lower().endswith((".htm", ".html", ".pdf", ".txt")):
                    out.append(f.folder + name)
        if not out:
            # Last resort: the primary document of an earnings 8-K is often the
            # release itself.
            out = [f.url]
        return out

    def fetch_filing(self, f: Filing, cache: SourceCache) -> tuple[str, str, dict]:
        return fetch_url(f.url, cache, kind=f"edgar:{f.form}",
                         title=f"{f.form} filed {f.filed} ({f.description or f.primary_doc})")

    # -- XBRL --------------------------------------------------------------------
    def companyfacts(self, cik: int) -> dict:
        return HTTP.get_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json",
                             ttl_hours=24)

    def concepts(self, cik: int, keyword: str = "") -> list[dict]:
        facts = self.companyfacts(cik).get("facts", {})
        out = []
        for taxo, concepts in facts.items():
            for name, body in concepts.items():
                if keyword and keyword.lower() not in name.lower() and keyword.lower() not in (body.get("label") or "").lower():
                    continue
                units = list(body.get("units", {}).keys())
                n = sum(len(v) for v in body.get("units", {}).values())
                out.append({"taxonomy": taxo, "concept": name, "label": body.get("label"),
                            "units": units, "n_points": n})
        return sorted(out, key=lambda d: -d["n_points"])

    def series(self, cik: int, concept: str, taxonomy: str | None = None, unit: str | None = None,
               frames_only: bool = True) -> list[dict]:
        """Values for a concept. With frames_only, returns the deduplicated
        calendar-period frames (CY2024Q3, CY2024) the SEC computes — the clean
        way to get a quarterly/annual time series without double counting."""
        facts = self.companyfacts(cik).get("facts", {})
        taxos = [taxonomy] if taxonomy else list(facts.keys())
        for taxo in taxos:
            body = facts.get(taxo, {}).get(concept)
            if not body:
                continue
            units = body.get("units", {})
            u = unit or (next(iter(units)) if units else None)
            pts = units.get(u, [])
            rows = []
            for p in pts:
                if frames_only and not p.get("frame"):
                    continue
                rows.append({"frame": p.get("frame"), "start": p.get("start"), "end": p.get("end"),
                             "val": p.get("val"), "fy": p.get("fy"), "fp": p.get("fp"),
                             "form": p.get("form"), "filed": p.get("filed"), "unit": u})
            # Off-calendar filers have quarters the SEC never assigns a frame to,
            # so frames_only quietly drops their most recent periods while the
            # series still LOOKS current (annual frames keep arriving). Fall back
            # to deduplicated raw periods when frames lose recent data.
            if frames_only:
                def _is_q(x) -> bool:
                    try:
                        a = date.fromisoformat(x["start"])
                        b = date.fromisoformat(x["end"])
                        return 60 <= (b - a).days <= 120
                    except (TypeError, ValueError, KeyError):
                        return False
                raw = [p for p in pts if p.get("end")]
                if raw:
                    # Compare the newest QUARTERLY period, not the newest of any
                    # length. An annual frame arriving on time otherwise masks
                    # the fact that an off-calendar filer's recent quarters were
                    # silently dropped - the series looks current but is a year
                    # stale, and says nothing about it.
                    newest_raw = max((x["end"] for x in raw if _is_q(x)), default="")
                    newest_framed = max((r["end"] for r in rows if r["end"] and _is_q(r)), default="")
                    if newest_raw and newest_raw > newest_framed:
                        seen, merged = set(), []
                        for p in sorted(raw, key=lambda x: (x.get("end") or "", x.get("filed") or "")):
                            key = (p.get("start"), p.get("end"))
                            if key in seen:
                                continue
                            seen.add(key)
                            merged.append({"frame": p.get("frame"), "start": p.get("start"), "end": p.get("end"),
                                           "val": p.get("val"), "fy": p.get("fy"), "fp": p.get("fp"),
                                           "form": p.get("form"), "filed": p.get("filed"), "unit": u,
                                           "note": "unframed period (off-calendar fiscal year); "
                                                   "use fy/fp, not frame, as the fiscal label"})
                        rows = merged
            rows.sort(key=lambda r: (r["end"] or "", r["frame"] or ""))
            return rows
        return []

    def shares_outstanding(self, cik: int) -> tuple[float | None, str | None]:
        """Latest share count by PERIOD END, not filing date.

        The 2026 audit found ALIT passing a $3B market-cap gate at $0.2B: the
        cover-page (dei) count used was dated 2021, from before a 1-for-20
        reverse split, because rows were sorted by filing date. Cover-page and
        basic weighted-average counts are both read; the one with the newest
        period end wins, and a cover-page count more than ~15 months older than
        the weighted-average one is ignored as stale."""
        dei = self.series(cik, "EntityCommonStockSharesOutstanding", "dei", "shares", frames_only=False)
        wa = self.series(cik, "WeightedAverageNumberOfSharesOutstandingBasic", "us-gaap", "shares",
                         frames_only=False)
        return pick_shares(dei, wa)

    # -- universe helpers ------------------------------------------------------------
    def browse_by_sic(self, sic: int, max_pages: int = 40) -> list[int]:
        """CIKs of all filers with a given SIC code (EDGAR company browse, atom)."""
        ciks: list[int] = []
        for page in range(max_pages):
            url = (f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&SIC={sic}"
                   f"&owner=include&count=100&start={page * 100}&output=atom")
            xml = HTTP.get_text(url, ttl_hours=24 * 7)
            found = [int(c) for c in re.findall(r"<cik>(\d+)</cik>", xml)]
            if not found:
                break
            ciks.extend(found)
            if len(found) < 100:
                break
        return sorted(set(ciks))

    def public_float_frames(self, n_quarters: int = 8) -> dict[int, dict]:
        """Latest EntityPublicFloat per CIK from the XBRL frames API - one
        request per calendar quarter, covering every filer. Public float is
        a market-cap proxy (excludes affiliate holdings) as of each filer's
        last fiscal-year Q2; good enough for a band filter."""
        today = date.today()
        frames = []
        y, q = today.year, (today.month - 1) // 3 + 1
        for _ in range(n_quarters):
            frames.append(f"CY{y}Q{q}I")
            q -= 1
            if q == 0:
                y, q = y - 1, 4
        out: dict[int, dict] = {}
        for fr in frames:
            try:
                data = HTTP.get_json(f"https://data.sec.gov/api/xbrl/frames/dei/EntityPublicFloat/USD/{fr}.json",
                                     ttl_hours=24 * 3)
            except requests.HTTPError:
                continue
            for row in data.get("data", []):
                cik = int(row["cik"])
                if cik not in out or (row.get("end") or "") > (out[cik].get("end") or ""):
                    out[cik] = {"float_usd": row.get("val"), "end": row.get("end"),
                                "name": row.get("entityName"), "frame": fr}
        return out

    REVENUE_CONCEPTS = ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                        "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet",
                        "SalesRevenueServicesNet", "RevenuesNetOfInterestExpense"]

    @staticmethod
    def _is_quarter(r: dict) -> bool:
        try:
            a = date.fromisoformat(r["start"])
            b = date.fromisoformat(r["end"])
            return 60 <= (b - a).days <= 120
        except (TypeError, ValueError, KeyError):
            return False

    def revenue_series(self, cik: int) -> tuple[str, list[dict]]:
        """Revenue history, choosing the tag with the freshest QUARTERLY data.

        Picking on overall recency is a trap: an issuer can keep an annual
        figure current under one tag while its quarterly series under that same
        tag stopped a year ago, so the series looks up to date and is not. When
        the chosen tag's quarters lag its annual, that is stated rather than
        left for the reader to notice.
        """
        best: tuple[str, list[dict]] = ("", [])
        best_q = ""
        for c in self.REVENUE_CONCEPTS:
            rows = self.series(cik, c, "us-gaap", "USD")
            if not rows:
                continue
            newest_q = max((r["end"] for r in rows if r["end"] and self._is_quarter(r)), default="")
            if newest_q > best_q or (not best[1] and newest_q == best_q):
                best, best_q = (c, rows), newest_q
        if not best[1]:      # nothing had quarters; fall back to overall recency
            for c in self.REVENUE_CONCEPTS:
                rows = self.series(cik, c, "us-gaap", "USD")
                if rows and (not best[1] or (rows[-1]["end"] or "") > (best[1][-1]["end"] or "")):
                    best = (c, rows)
        concept, rows = best
        newest_any = max((r["end"] for r in rows if r["end"]), default="")
        if best_q and newest_any and newest_any > best_q:
            for r in rows:
                r.setdefault("series_note",
                             f"quarterly data under {concept} stops at {best_q} while annual runs to "
                             f"{newest_any}; later quarters may be tagged under a different concept "
                             f"(check xbrl_concepts) - do NOT present this as a current quarterly series")
        return concept, rows

    # -- full text search --------------------------------------------------------
    def fulltext(self, query: str, forms: list[str] | None = None, start: str | None = None,
                 end: str | None = None, size: int = 40, exclude_cik: int | None = None) -> list[dict]:
        # v2: v1 called https://efts.sec.gov/LatestSearch/index, which does not
        # exist and returns 403, so every agent was told full-text search was
        # blocked. The real endpoint (the one efts serves to sec.gov's own
        # search page) is /LATEST/search-index; it answers scripted requests
        # that carry the declared User-Agent. exclude_cik drops the company's
        # own filings, which turns this into "who else names this company":
        # customers, suppliers and competitors that disclose it.
        url = f"https://efts.sec.gov/LATEST/search-index?q={quote_plus(query)}"
        if forms:
            url += "&forms=" + ",".join(forms)
        if start or end:
            url += f"&dateRange=custom&startdt={start or '2001-01-01'}&enddt={end or date.today().isoformat()}"
        try:
            data = HTTP.get_json(url, ttl_hours=6)
        except requests.HTTPError as e:
            code = e.response.status_code if e.response is not None else "?"
            return [{"error": f"SEC full-text search returned {code}. "
                              f"Retry once; if it fails again, use web_search with: site:sec.gov {query}"}]
        except Exception as e:  # noqa: BLE001  (timeouts, bad JSON)
            return [{"error": f"SEC full-text search failed ({type(e).__name__}). "
                              f"Use web_search with: site:sec.gov {query}"}]
        hits = []
        for h in data.get("hits", {}).get("hits", [])[:size]:
            src = h.get("_source", {})
            _id = h.get("_id", "")
            acc, _, fname = _id.partition(":")
            ciks = src.get("ciks") or []
            cik = int(ciks[0]) if ciks else None
            if exclude_cik is not None and cik == int(exclude_cik):
                continue
            u = (f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{fname}"
                 if cik and acc and fname else "")
            hits.append({"company": (src.get("display_names") or [""])[0], "cik": cik,
                         "form": src.get("form"), "filed": src.get("file_date"),
                         "period": src.get("period_ending"), "url": u})
        return hits

    # -- Form 4 --------------------------------------------------------------------
    def insider_transactions(self, cik: int, months: int = 12, limit: int = 60) -> list[dict]:
        since = (date.today() - timedelta(days=30 * months)).isoformat()
        out = []
        for f in self.filings(cik, forms=["4"], limit=limit, since=since):
            raw_name = f.primary_doc.split("/")[-1]
            url = f.folder + raw_name
            try:
                xml = HTTP.get_text(url, ttl_hours=24 * 90)
                out.extend(parse_form4(xml, f.filed))
            except Exception as e:  # noqa: BLE001
                out.append({"filed": f.filed, "error": f"{type(e).__name__}: {e}", "url": url})
        return out


def parse_form4(xml: str, filed: str) -> list[dict]:
    try:
        root = ET.fromstring(xml.encode("utf-8", "replace"))
    except ET.ParseError:
        return []
    def tx(el, path):
        n = el.find(path)
        return (n.text or "").strip() if n is not None else ""
    owner = tx(root, ".//reportingOwner/reportingOwnerId/rptOwnerName")
    title = tx(root, ".//reportingOwner/reportingOwnerRelationship/officerTitle")
    is_dir = tx(root, ".//reportingOwner/reportingOwnerRelationship/isDirector")
    rows = []
    for t in root.findall(".//nonDerivativeTable/nonDerivativeTransaction"):
        code = tx(t, "./transactionCoding/transactionCode")
        rows.append({
            "filed": filed, "owner": owner, "title": title or ("Director" if is_dir == "1" else ""),
            "date": tx(t, "./transactionDate/value"), "code": code,
            "shares": tx(t, "./transactionAmounts/transactionShares/value"),
            "price": tx(t, "./transactionAmounts/transactionPricePerShare/value"),
            "acq_disp": tx(t, "./transactionAmounts/transactionAcquiredDisposedCode/value"),
            "owned_after": tx(t, "./postTransactionAmounts/sharesOwnedFollowingTransaction/value"),
        })
    return rows


def summarize_insiders(rows: list[dict]) -> dict:
    buys = [r for r in rows if r.get("code") == "P"]
    sells = [r for r in rows if r.get("code") == "S"]
    def usd(rs):
        tot = 0.0
        for r in rs:
            try:
                tot += float(r["shares"]) * float(r["price"])
            except (TypeError, ValueError):
                pass
        return round(tot)
    return {"n_open_market_buys": len(buys), "usd_bought": usd(buys),
            "n_open_market_sells": len(sells), "usd_sold": usd(sells),
            "buyers": sorted({r["owner"] for r in buys}), "sellers": sorted({r["owner"] for r in sells})}


EDGAR = Edgar()


# ---------------------------------------------------------------------------
# Prices. Free feeds that permit bots are rare (Stooq, Yahoo and Twelve Data
# all disallow "*" in robots.txt), so providers are keyed or user-supplied:
#   csv     -> data/prices/<TICKER>.csv with columns date,close[,volume]
#   tiingo  -> TIINGO_API_KEY   (free tier; robots.txt clean)
#   finnhub -> FINNHUB_API_KEY  (free tier; candles may be restricted)
#   none    -> no price history; the agent must cite a public quote page
# ---------------------------------------------------------------------------
PRICES_DIR = config.SHARED_DIR / "prices"


def prices(ticker: str, years: int = 3) -> list[dict]:
    t = ticker.upper()
    p = PRICES_DIR / f"{t}.csv"
    if p.exists():
        rows = []
        for r in csv.DictReader(p.open(encoding="utf-8")):
            try:
                rows.append({"date": r["date"][:10], "close": float(r["close"]),
                             "volume": float(r.get("volume") or 0)})
            except (KeyError, ValueError):
                continue
        rows.sort(key=lambda r: r["date"])
        return rows
    cutoff = (date.today() - timedelta(days=365 * years)).isoformat()
    if config.TIINGO_API_KEY:
        data = HTTP.get_json(f"https://api.tiingo.com/tiingo/daily/{t.lower()}/prices?startDate={cutoff}"
                             f"&token={config.TIINGO_API_KEY}", ttl_hours=12)
        return [{"date": r["date"][:10], "close": float(r.get("adjClose") or r["close"]),
                 "volume": float(r.get("volume") or 0)} for r in data]
    if config.FINNHUB_API_KEY:
        end = int(time.time())
        start = end - years * 365 * 86400
        data = HTTP.get_json(f"https://finnhub.io/api/v1/stock/candle?symbol={t}&resolution=D"
                             f"&from={start}&to={end}&token={config.FINNHUB_API_KEY}", ttl_hours=12)
        if data.get("s") != "ok":
            return []
        return [{"date": datetime.utcfromtimestamp(ts).date().isoformat(), "close": c, "volume": v}
                for ts, c, v in zip(data["t"], data["c"], data["v"])]
    return []


def last_price(ticker: str) -> dict:
    """Cheapest current-price lookup available."""
    px = prices(ticker, years=1)
    if px:
        return {"price": px[-1]["close"], "date": px[-1]["date"], "source": "price_provider"}
    if config.FINNHUB_API_KEY:
        q = HTTP.get_json(f"https://finnhub.io/api/v1/quote?symbol={ticker.upper()}&token={config.FINNHUB_API_KEY}",
                          ttl_hours=1)
        if q.get("c"):
            return {"price": q["c"], "date": datetime.utcfromtimestamp(q.get("t", time.time())).date().isoformat(),
                    "source": "finnhub_quote"}
    try:
        from harness import altdata as A     # local: altdata imports this module
        y = A.yahoo_prices(ticker, "5d")
        if (y.get("last") or {}).get("close"):
            return {"price": y["last"]["close"], "date": y["last"]["date"], "source": "yahoo/chart"}
    except Exception:  # noqa: BLE001
        pass
    return {"price": None, "date": None, "source": "none"}


def price_stats(rows: list[dict], bench: list[dict] | None = None) -> dict:
    if not rows:
        return {}
    closes = [r["close"] for r in rows]
    last = closes[-1]
    def ret(days):
        if len(closes) <= days:
            return None
        return round(last / closes[-1 - days] - 1, 4)
    hi52 = max(closes[-252:]) if len(closes) >= 20 else max(closes)
    lo52 = min(closes[-252:]) if len(closes) >= 20 else min(closes)
    out = {"last_date": rows[-1]["date"], "last_close": last,
           "ret_1m": ret(21), "ret_3m": ret(63), "ret_6m": ret(126), "ret_12m": ret(252),
           "high_52w": hi52, "low_52w": lo52, "drawdown_from_52w_high": round(last / hi52 - 1, 4),
           "avg_volume_3m": round(sum(r["volume"] for r in rows[-63:]) / max(1, len(rows[-63:])))}
    if bench:
        b = {r["date"]: r["close"] for r in bench}
        def rel(days):
            if len(rows) <= days:
                return None
            d0, d1 = rows[-1 - days]["date"], rows[-1]["date"]
            if d0 in b and d1 in b:
                return round((last / closes[-1 - days]) / (b[d1] / b[d0]) - 1, 4)
            return None
        out.update({"rel_3m_vs_bench": rel(63), "rel_12m_vs_bench": rel(252)})
    return out


def pick_shares(dei: list[dict], wa: list[dict]) -> tuple[float | None, str | None]:
    """Choose a share count from cover-page (dei) and weighted-average rows.
    Pure function so it can be tested without the network."""
    def newest(rows):
        rows = [r for r in rows if r.get("val") and r.get("end")]
        if not rows:
            return None
        rows.sort(key=lambda r: (r["end"] or "", r.get("filed") or ""))
        return rows[-1]
    d, w = newest(dei or []), newest(wa or [])
    if d and w:
        try:
            gap = (date.fromisoformat(w["end"][:10]) - date.fromisoformat(d["end"][:10])).days
        except ValueError:
            gap = 0
        r = w if gap > 450 else d
    else:
        r = d or w
    if not r:
        return None, None
    return float(r["val"]), r["end"]


def quote_market_cap(ticker: str) -> float | None:
    """Market cap from the quote source (Yahoo), used only as a cross-check on
    price x SEC shares. None when unavailable."""
    try:
        from harness import altdata as A     # local: altdata imports this module
        q = A.yahoo_quote(ticker)
        v = q.get("marketCap") if isinstance(q, dict) else None
        return float(v) if v else None
    except Exception:  # noqa: BLE001
        return None


def market_cap(ticker: str, cik: int) -> dict:
    """Market cap the honest way: shares x price if a price is available,
    else the SEC-reported public float (a proxy that excludes affiliates)."""
    sh, asof = EDGAR.shares_outstanding(cik)
    lp = last_price(ticker)
    flt = EDGAR.series(cik, "EntityPublicFloat", "dei", "USD", frames_only=False)
    flt.sort(key=lambda r: (r["end"] or ""))
    float_usd, float_asof = (flt[-1]["val"], flt[-1]["end"]) if flt else (None, None)
    mc = sh * lp["price"] if (sh and lp["price"]) else None
    note = None
    # Some filers tag share counts in thousands (TEM: 179,404 "shares"). If
    # the result is absurdly small against the SEC public float and x1000
    # lands in a plausible band, rescale and say so.
    if mc and float_usd and mc < 0.05 * float_usd and 0.5 * float_usd <= mc * 1000 <= 20 * float_usd:
        sh, mc, note = sh * 1000, mc * 1000, "shares tagged in thousands by the filer; rescaled x1000"
    return {"shares": sh, "shares_asof": asof, "price": lp["price"], "price_date": lp["date"],
            "price_source": lp["source"], "mcap_usd": mc, "public_float_usd": float_usd,
            "public_float_asof": float_asof, **({"note": note} if note else {})}


# ---------------------------------------------------------------------------
# News (Google News RSS — public feed) and Wayback
# ---------------------------------------------------------------------------
_GDELT_LAST = [0.0]


def news(query: str, n: int = 25, days: int = 90) -> list[dict]:
    """Headlines via the GDELT DOC API (public, no key, ~1 request / 5 s).
    Google News RSS is not used: its robots.txt disallows /rss/search."""
    wait = _GDELT_LAST[0] + 6.0 - time.time()
    if wait > 0:
        time.sleep(wait)
    _GDELT_LAST[0] = time.time()
    url = (f"https://api.gdeltproject.org/api/v2/doc/doc?query={quote_plus(query)}&mode=artlist"
           f"&maxrecords={min(n, 75)}&format=json&timespan={days}d&sort=datedesc")
    try:
        data = HTTP.get_json(url, ttl_hours=6, check_robots=False)
    except Exception as e:  # noqa: BLE001
        return [{"error": f"GDELT unavailable: {type(e).__name__}: {e}"}]
    out = []
    for a in data.get("articles", [])[:n]:
        out.append({"title": a.get("title", ""), "link": a.get("url", ""),
                    "published": a.get("seendate", ""), "source": a.get("domain", "")})
    return out


def wayback_available(url: str, timestamp: str = "") -> dict:
    q = f"https://archive.org/wayback/available?url={quote_plus(url)}"
    if timestamp:
        q += f"&timestamp={timestamp}"
    data = HTTP.get_json(q, ttl_hours=24 * 30, check_robots=False)
    snap = data.get("archived_snapshots", {}).get("closest") or {}
    return {"available": bool(snap.get("available")), "url": snap.get("url"), "timestamp": snap.get("timestamp")}


# ---------------------------------------------------------------------------
# Optional consensus (Finnhub free tier). Absent -> the pitch must derive
# "what's priced in" from guidance + reverse DCF and say so.
# ---------------------------------------------------------------------------
def consensus(ticker: str) -> dict:
    if not config.FINNHUB_API_KEY:
        return {"available": False, "note": "no FINNHUB_API_KEY; derive consensus from guidance, "
                                            "reverse DCF, and any public analyst commentary you can cite"}
    base = "https://finnhub.io/api/v1"
    out = {"available": True}
    try:
        out["recommendation"] = HTTP.get_json(f"{base}/stock/recommendation?symbol={ticker}&token={config.FINNHUB_API_KEY}",
                                              ttl_hours=24, check_robots=False)[:2]
        out["price_target"] = HTTP.get_json(f"{base}/stock/price-target?symbol={ticker}&token={config.FINNHUB_API_KEY}",
                                            ttl_hours=24, check_robots=False)
        out["eps_surprises"] = HTTP.get_json(f"{base}/stock/earnings?symbol={ticker}&token={config.FINNHUB_API_KEY}",
                                             ttl_hours=24, check_robots=False)[:8]
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    return out


# ---------------------------------------------------------------------------
# Transcripts drop folder: transcripts/<TICKER>/*.txt|*.pdf  (you supply these)
# ---------------------------------------------------------------------------
def ingest_transcripts(ticker: str, cache: SourceCache) -> list[dict]:
    d = config.TRANSCRIPTS_DIR / ticker.upper()
    out = []
    if not d.exists():
        return out
    for p in sorted(d.iterdir()):
        if p.suffix.lower() not in (".txt", ".md", ".pdf"):
            continue
        text = pdf_to_text(p.read_bytes()) if p.suffix.lower() == ".pdf" else p.read_text(encoding="utf-8", errors="replace")
        url = f"file://transcripts/{ticker.upper()}/{p.name}"
        sid = cache.find_by_url(url) or cache.put(text, url=url, title=f"transcript: {p.name}", kind="transcript",
                                                  extra={"format": "text", "note": "user-supplied public transcript"})
        out.append({"id": sid, "file": p.name, "chars": len(text)})
    return out


# ---------------------------------------------------------------------------
# 10-K section slicing (best effort; iXBRL text is messy)
# ---------------------------------------------------------------------------
_ITEM_RE = re.compile(r"\n\s*item\s+(1a|1b|1c|1|2|3|4|5|6|7a|7|8|9a|9b|9)\s*[\.\:\-–—]?\s*", re.I)


def slice_10k(text: str) -> dict[str, str]:
    """Return {item: text} for the main 10-K items. Handles the table of
    contents by taking the *last* occurrence of each item header that is
    followed by a large body."""
    idx = [(m.start(), m.group(1).lower()) for m in _ITEM_RE.finditer(text)]
    out: dict[str, str] = {}
    for i, (pos, item) in enumerate(idx):
        end = idx[i + 1][0] if i + 1 < len(idx) else len(text)
        body = text[pos:end]
        if len(body) > len(out.get(item, "")):
            out[item] = body
    return out
