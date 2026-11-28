"""Universe builder: TMT, industrial and consumer 10-K filers on a US exchange
with public float inside a loose prefilter band. Entirely SEC-sourced, so it
needs no price feed:

  browse-edgar by SIC  ->  CIKs per SIC code in config.UNIVERSE_SIC
  company_tickers_exchange.json  ->  CIK -> ticker/exchange
  XBRL frames (EntityPublicFloat)  ->  float per CIK
  submissions (only for survivors)  ->  SIC description, last 10-K date, FYE

Float lags and excludes insiders, so it only prefilters. `eligible()` decides
competition eligibility on live market cap (SEC shares x last price) at the
moment a name is about to be screened or researched.
"""
from __future__ import annotations

import csv
import json
from datetime import date, datetime, timedelta

import config
from harness import sources as S
from harness.sources import EDGAR

ELIGIBILITY_JSON = config.SHARED_DIR / "eligibility.json"


def eligible(ticker: str, cik: int | None = None, buffer: float = 1.0, max_age_h: float = 24.0) -> tuple[bool, str, float | None]:
    """(ok, reason, mcap_usd) against the target competition's rules: listed on
    a US exchange, files 10-Ks, market cap inside [MCAP_MIN*buffer, MCAP_MAX].
    Results are cached for a day in data/autopitch/eligibility.json. A failed
    lookup returns ok=False with reason 'lookup failed' so callers can tell a
    data outage from a real disqualification."""
    t = ticker.upper()
    cache = {}
    if ELIGIBILITY_JSON.exists():
        try:
            cache = json.loads(ELIGIBILITY_JSON.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cache = {}
    c = cache.get(t)
    lo, hi = config.MCAP_MIN_USD * buffer, config.MCAP_MAX_USD
    band = [lo, hi if hi != float("inf") else None]
    if c and c.get("buffer") == buffer and c.get("band") == band:
        try:
            age = (datetime.now() - datetime.fromisoformat(c["at"])).total_seconds() / 3600
        except (KeyError, ValueError):
            age = max_age_h + 1
        if age <= max_age_h:
            return c["ok"], c["reason"], c.get("mcap_usd")
    try:
        d = EDGAR.resolve(t)
        cik = cik or d["cik"]
        listings = [x for x in EDGAR.tickers().values() if x.get("cik") == cik]
        exch = {x.get("exchange") for x in listings if x.get("ticker", "").upper() == t} or {x.get("exchange") for x in listings}
        tenk = EDGAR.filings(cik, forms=["10-K"], limit=1)
        mc = S.market_cap(t, cik)
    except Exception as e:  # noqa: BLE001
        return False, f"lookup failed: {type(e).__name__}: {str(e)[:120]}", None
    m = mc.get("mcap_usd")
    qm = S.quote_market_cap(t)
    if m and qm and abs(m / qm - 1) > config.MCAP_CROSSCHECK_MAX_GAP:
        # SEC shares disagree with the quote source (stale count across a
        # split, a big buyback): trust neither blindly, use the smaller.
        m = min(m, qm)
    if not exch & config.EXCHANGES:
        ok, why = False, f"not listed on a US exchange ({sorted(x for x in exch if x)})"
    elif not tenk or tenk[0].filed < (date.today() - timedelta(days=456)).isoformat():
        ok, why = False, "no 10-K in the last 15 months (foreign private issuer or inactive)"
    elif m is None:
        return False, f"lookup failed: no market cap (shares {mc.get('shares')}, price {mc.get('price')})", None
    elif not (lo <= m <= hi):
        ok, why = False, (f"market cap ${m / 1e9:.2f}B outside ${lo / 1e9:.1f}B-"
                          + (f"${hi / 1e9:.0f}B" if hi != float("inf") else "no cap"))
    else:
        ok, why = True, f"market cap ${m / 1e9:.2f}B ({mc.get('price_date')}), {sorted(exch & config.EXCHANGES)[0]}, 10-K {tenk[0].filed}"
    entry = {"ok": ok, "reason": why, "mcap_usd": m, "buffer": buffer, "band": band,
             "at": datetime.now().isoformat(timespec="seconds")}
    try:
        # Threads and processes call this concurrently (quant screen, funnel,
        # autopitch): re-read and merge under a cross-process lock.
        from harness.workspace import write_atomic
        ELIGIBILITY_JSON.parent.mkdir(parents=True, exist_ok=True)
        with S._file_lock(ELIGIBILITY_JSON.with_suffix(".lock")):  # noqa: SLF001
            disk = {}
            if ELIGIBILITY_JSON.exists():
                try:
                    disk = json.loads(ELIGIBILITY_JSON.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    disk = {}
            disk[t] = entry
            write_atomic(ELIGIBILITY_JSON, json.dumps(disk, indent=1))
    except Exception:  # noqa: BLE001
        pass
    return ok, why, m


def from_tickers(tickers: list[str], log=print) -> list[dict]:
    """A user-defined universe: resolve each ticker on EDGAR. Names that are not
    US 10-K filers are reported and dropped (the engine reads EDGAR XBRL)."""
    floats = EDGAR.public_float_frames(8)
    out, seen = [], set()
    for raw in tickers:
        t = raw.strip().upper().replace(".", "-")
        if not t or t in seen:
            continue
        seen.add(t)
        try:
            d = EDGAR.resolve(t)
            prof = EDGAR.profile(d["cik"])
            tenk = EDGAR.filings(d["cik"], forms=["10-K"], limit=1)
        except Exception as e:  # noqa: BLE001
            log(f"[universe] {t}: not resolvable on EDGAR ({type(e).__name__}); skipped")
            continue
        if not tenk:
            log(f"[universe] {t}: no 10-K on file (foreign issuer or new listing); skipped")
            continue
        fl = floats.get(d["cik"]) or {}
        out.append({"ticker": t, "cik": d["cik"], "name": d.get("name") or prof.get("name"),
                    "exchange": d.get("exchange"), "sic": prof.get("sic"), "sic_desc": prof.get("sic_desc"),
                    "fye": prof.get("fye"), "public_float_usd": round(float(fl.get("float_usd") or 0)),
                    "float_asof": fl.get("end"), "last_10k": tenk[0].filed})
    log(f"[universe] {len(out)} of {len(seen)} tickers resolved as US 10-K filers")
    return out


def build(sic_codes: set[int] | None = None, mcap_min: float | None = None, mcap_max: float | None = None,
          log=print) -> list[dict]:
    """Every US-exchange 10-K filer whose SEC public float sits in the band,
    optionally restricted to a set of SIC codes. With no SIC set (the default
    for the `general` mandate) every sector is included."""
    sic_codes = sic_codes if sic_codes is not None else config.UNIVERSE_SIC
    mcap_min = config.FLOAT_MIN_USD if mcap_min is None else mcap_min
    mcap_max = config.FLOAT_MAX_USD if mcap_max is None else mcap_max

    floats = EDGAR.public_float_frames(8)
    log(f"[universe] public float known for {len(floats)} filers")
    cik_sic: dict[int, int | None] = {}
    if sic_codes:
        log(f"[universe] enumerating {len(sic_codes)} SIC codes via EDGAR browse ...")
        for sic in sorted(sic_codes):
            try:
                ciks = EDGAR.browse_by_sic(sic)
            except Exception as e:  # noqa: BLE001
                log(f"[universe] SIC {sic}: {type(e).__name__}: {e}")
                continue
            for c in ciks:
                cik_sic.setdefault(c, sic)
    else:
        cik_sic = {c: None for c in floats}
    log(f"[universe] {len(cik_sic)} candidate CIKs")

    tickers = EDGAR.tickers()
    by_cik: dict[int, list[dict]] = {}
    for t, d in tickers.items():
        by_cik.setdefault(d["cik"], []).append(d)

    rows: list[dict] = []
    for cik, sic in cik_sic.items():
        listings = [d for d in by_cik.get(cik, []) if d.get("exchange") in config.EXCHANGES]
        if not listings:
            continue
        fl = floats.get(cik)
        if not fl or not fl.get("float_usd"):
            continue
        f = float(fl["float_usd"])
        if not (mcap_min <= f <= mcap_max):
            continue
        # prefer the shortest ticker (primary listing) when several exist
        d = sorted(listings, key=lambda x: (len(x["ticker"]), x["ticker"]))[0]
        rows.append({"ticker": d["ticker"], "cik": cik, "name": d["name"] or fl.get("name"),
                     "exchange": d["exchange"], "sic": sic, "public_float_usd": round(f),
                     "float_asof": fl.get("end")})

    log(f"[universe] {len(rows)} survivors in the float band; pulling profiles for SIC text and last 10-K ...")
    cutoff_10k = (date.today() - timedelta(days=456)).isoformat()
    out: list[dict] = []
    for i, r in enumerate(rows):
        try:
            prof = EDGAR.profile(r["cik"])
            tenk = EDGAR.filings(r["cik"], forms=["10-K"], limit=1)
            r["sic_desc"] = prof.get("sic_desc")
            r["sic"] = r.get("sic") or prof.get("sic")
            r["fye"] = prof.get("fye")
            r["last_10k"] = tenk[0].filed if tenk else ""
            r["active"] = bool(tenk and tenk[0].filed >= cutoff_10k)
            out.append(r)
        except Exception as e:  # noqa: BLE001
            log(f"[universe] {r['ticker']}: {type(e).__name__}: {e}")
        if (i + 1) % 100 == 0:
            log(f"[universe] profiled {i + 1}/{len(rows)}")
    out = [r for r in out if r["active"]]
    out.sort(key=lambda r: -r["public_float_usd"])
    return out


FIELDS = ["ticker", "cik", "name", "exchange", "sic", "sic_desc", "fye", "public_float_usd",
          "float_asof", "last_10k"]


def save(rows: list[dict], path=None) -> None:
    path = path or config.UNIVERSE_TSV
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, delimiter="\t", extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def load(path=None) -> list[dict]:
    path = path or config.UNIVERSE_TSV
    with path.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    for r in rows:
        r["cik"] = int(r["cik"])
        r["public_float_usd"] = float(r["public_float_usd"] or 0)
    return rows
