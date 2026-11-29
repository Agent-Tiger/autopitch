# autopitch

An equity research engine and the website that runs it.

- **Screen** any universe of US-listed 10-K filers for free (no AI): how live the debate is, and how the evidence leans long or short.
- **Research one ticker**: AI agents gather filings, the last eight quarters, consensus with analyst counts, positioning, alternative data, competitors and events, then propose long and short theses, build one pitch, and put it through deterministic gates, a claim-by-claim fact-check and a red team that researches against it.
- **Rank** ideas across a universe: screen, triage, research the top N, order them head to head.
- **Track outcomes**: every finished idea is marked to market against its scenarios and catalysts.

It is research input, not investment advice. See [docs/methodology.md](docs/methodology.md) for what it checks and what it cannot do.

## Layout

| Path | What |
|---|---|
| `engine/` | The Python research engine and its `autopitch` command line |
| `worker/` | Job worker: claims runs from the database, runs the engine, uploads results |
| `web/` | Next.js website (Vercel) |
| `supabase/migrations/` | Database schema, row-level security, job queue |
| `docker/`, `fly.toml` | Cloud worker image (Fly.io) |
| `docs/` | Methodology, deployment, security |

## Quick start (command line, your own machine)

Needs Python 3.11+ and either the [Claude Code](https://claude.com/claude-code) CLI signed in to your Claude plan (`--backend cli`, the default) or an Anthropic API key (`--backend api`).

```bash
cd engine
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[api,dev]"
export AUTOPITCH_CONTACT="you@example.com"           # SEC EDGAR asks every client to identify itself

autopitch screen --tickers CROX,DECK,ONON,SKX,NKE    # free quant screen
autopitch research CROX --profile notes              # research file only, no thesis
autopitch research CROX --profile quick              # one gated, fact-checked, red-teamed pitch
autopitch rank --file my_universe.txt --experiments 3
autopitch reprice --run-dir ~/.autopitch/runs/<run>  # mark finished ideas to market
autopitch --mandate long-only research CROX          # mandates: general, long-only, bam-2026, point72-2026, or a .json file
```

Each run writes to its own folder under `~/.autopitch/runs/`. Outputs per idea: `pitches/<T>/branches/<n>/best/` with `memo.md`, `memo_full.md`, `model.csv`, `pitch.json`, `attack.json`, `legwork.md`, `summary.json`.

Tests (offline, no model calls): `cd engine && pytest`.

## The website

Anyone can read published ideas. **Only the owner starts runs**, and they run on the owner's computer: start the local worker (`python worker/worker.py --runner local`) and queue jobs from the site. The database hands that worker only the owner's jobs. The worker also marks published ideas to market.

A cloud worker (so visitors can run screens, or research with their own API key) is optional and **not deployed**. See [docs/deploy.md](docs/deploy.md). Security model: [docs/security.md](docs/security.md).
