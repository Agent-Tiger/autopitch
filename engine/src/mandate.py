"""Investment mandates: the rules a research run is held to.

A mandate replaces what used to be hardcoded competition rules (BAM 2026:
12-month horizon, $3B floor, 20% expected-return gate, 2000-word memo). The
default `general` mandate is what a PM would use: no return floor (the
probabilities must be honest, not tuned to clear a bar), a horizon that
follows the catalyst path, and no market-cap ceiling.

Select with AUTOPITCH_MANDATE=<preset name> or AUTOPITCH_MANDATE=<path to a
JSON file with the same fields>. Unknown fields are rejected so a typo cannot
silently fall back to a default.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


@dataclass(frozen=True)
class Mandate:
    name: str = "general"
    label: str = "General equity research"
    # Horizon. `horizon_months` is the default the writer is asked to use;
    # `horizon_min`/`horizon_max` bound what the gate accepts.
    horizon_months: int = 12
    horizon_min: int = 3
    horizon_max: int = 24
    # Market cap band in USD (None = no bound). Checked on live price x SEC shares.
    mcap_min_usd: float | None = 1e9
    mcap_max_usd: float | None = None
    # Probability-weighted return floor. None = no floor. A floor makes writers
    # tune scenario probabilities to clear it (seen in 2026: most pitches landed
    # at +19-24% against a 20% gate). Competitions that rank on expected return
    # can set one; the general mandate does not.
    min_expected_return: float | None = None
    # Minimum reward/risk: probability-weighted return / bear-case loss.
    min_reward_risk: float = 0.5
    # Bear case must carry at least this probability (no decorative bears).
    min_bear_probability: float = 0.15
    # Memo word cap for the rendered memo (None = no cap).
    memo_max_words: int | None = 3000
    # Directions allowed: "long", "short".
    directions: tuple[str, ...] = ("long", "short")
    # Sector filter for universe building (names of SIC sets in config), empty = all.
    sectors: tuple[str, ...] = ()
    # Free-text rules appended to the research program and the judge rubric.
    extra_rules: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


PRESETS: dict[str, Mandate] = {
    "general": Mandate(),
    "long-only": Mandate(name="long-only", label="Long-only fundamental", directions=("long",)),
    "bam-2026": Mandate(
        name="bam-2026", label="2026 BAM Fall Stock Pitch",
        horizon_months=12, horizon_min=12, horizon_max=12,
        mcap_min_usd=3e9, mcap_max_usd=30e9, min_expected_return=0.20,
        memo_max_words=2000, sectors=("tmt", "industrial", "consumer"),
        extra_rules=("Competition rules: US-listed 10-K filer, market cap >= $3B, 12-month horizon, ranked on "
                     "12-month expected return. The submission must be the team's own work: this output is "
                     "research input only."),
    ),
    "point72-2026": Mandate(
        name="point72-2026", label="2026 Point72 Academy case",
        horizon_months=12, horizon_min=12, horizon_max=12, mcap_min_usd=None,
        min_expected_return=None, memo_max_words=3000,
        extra_rules="Case study on an assigned ticker; depth beats breadth.",
    ),
}


def load(spec: str | None = None) -> Mandate:
    spec = spec if spec is not None else os.environ.get("AUTOPITCH_MANDATE", "general")
    spec = (spec or "general").strip()
    if spec in PRESETS:
        return PRESETS[spec]
    p = Path(spec)
    if p.suffix.lower() == ".json" and p.exists():
        raw = json.loads(p.read_text(encoding="utf-8"))
        return from_dict(raw)
    if spec.startswith("{"):
        return from_dict(json.loads(spec))
    raise ValueError(f"unknown mandate {spec!r}; presets: {sorted(PRESETS)} or a .json path")


def from_dict(raw: dict) -> Mandate:
    known = {f.name for f in fields(Mandate)}
    bad = sorted(set(raw) - known - {"extends"})
    if bad:
        raise ValueError(f"unknown mandate fields: {bad}")
    base = PRESETS.get(raw.get("extends", ""), Mandate()) if "extends" in raw else Mandate()
    kw = {**asdict(base), **{k: v for k, v in raw.items() if k != "extends"}}
    for k in ("directions", "sectors"):
        kw[k] = tuple(kw.get(k) or ())
    return Mandate(**kw)
