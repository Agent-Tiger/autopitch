# Methodology

The website's home page (`/#method` and `/#limits`) is the reader-facing version. This file adds the engineering detail.

## Pipeline

1. **Universe.** US-exchange 10-K filers from SEC EDGAR (company tickers file, XBRL public-float frames, submissions). A run can bring its own ticker list (`--tickers`, `--file`) or filter by sector and market-cap band.
2. **Screen** (`engine/src/harness/quant_screen.py`, free). Per name: estimate and target dispersion (EPS dispersion uses a floored denominator so breakeven names do not dominate), revision size and breadth, revisions against price, earnings-day abnormal return and volume, non-routine 8-K items, insider buying weighted by dollars, analyst coverage, EV/EBITDA and FCF yield, 12-1 momentum, short interest. Outputs a direction-agnostic `composite` ("is there a debate") and `long_setup` / `short_setup`. Names below `MIN_ADV_USD` average daily dollar volume are ineligible. A short setup is discounted by 40% after a drawdown of more than 35%. Weights are priors; there is no backtest.
3. **Funnel** (`funnel.py`, rank runs only). Sonnet triage of the top 80, full screening cards for the top 16, an Opus + Sonnet group tournament, a research queue of 6.
4. **Research** (`research.py`). Base tasks in fresh contexts write notes; divergence mandates propose theses (long and short are each sampled); a ranker picks; a prior-art web check demotes published theses; the writer builds the pitch and model.
5. **Gates** (`harness/schema.py: hard_gates`). Deterministic. Highlights: mandate horizon and market-cap band; market cap from SEC shares by period end cross-checked against a quote source; consensus items with analyst counts, thin ones labelled; bridge deltas recomputed in percentage points for percent metrics; model EPS chain recomputed; model price row equals scenario prices; bear case at least 8% adverse and at least 15% probability; reward/risk net of carry; panel disclosure for cross-sectional claims; catalysts that test the thesis variable, including one beyond the next print; the market's reaction to the key disclosure checked. No return floor unless the mandate sets one.
6. **Fact-check** (`harness/judge.py: verify`). Every claim, bridge row, consensus item, decomposition part and positioning figure is re-checked against its cached source. Struck claims are removed. At least 60% of FACT claims must be fully supported.
7. **Red team.** An agent with the same tools researches against the pitch and names a kill shot. The next revision must answer it with new evidence or concede. A severity of 7 or more earns one extra revision.
8. **Judge.** Pairwise, both orderings, two model families, on the full memo. Within a ticker the incumbent wins ties; across ideas the comparison is symmetric and feeds a Bradley-Terry fit.
9. **Outcomes** (`reprice.py`). Price snapshots, direction-adjusted return, return against SPY, nearest scenario, catalysts passed.

## Mandates

`engine/src/mandate.py`. `general` (default): 3-24 month horizon, market cap at least $1B, no return floor, bear probability at least 15%, reward/risk at least 0.5, memo cap 3000 words. Presets for the 2026 BAM and Point72 rules are kept for reference. Custom mandates are JSON files with the same fields (`"extends": "general"` to start from a preset). Unknown fields are rejected.

## Known limits

- The judge's agreement with human placings is unproven (39% on 18 deck pairs in 2026). Rankings are provisional.
- Free consensus can be thin; the gates force disclosure, they cannot add analysts.
- Borrow fees are rarely available from free sources.
- Financial companies (banks, insurers) use the same model template, which fits them poorly.
- The screen's weights are not validated against forward returns.
