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
| `worker/` | The site owner's job worker (visitors use `autopitch connect`) |
| `scripts/` | Import of archived pitches into the site |
| `web/` | Next.js website (Vercel) |
| `supabase/migrations/` | Database schema, row-level security, job queue |
| `docker/`, `fly.toml` | Cloud worker image (Fly.io) |
| `docs/` | Methodology, deployment, security |

## Run it yourself, from the website

Browse at https://autopitch-one.vercel.app. To run your own research on your own computer and your own Claude plan:

```bash
pipx install "git+https://github.com/Agent-Tiger/autopitch#subdirectory=engine"
autopitch connect --token <from the Connect page> --contact you@example.com
```

Then queue a screen (free) or a research run on the site. Needs Python 3.11+, git, and for AI runs [Claude Code](https://claude.com/claude-code) signed in to your plan.

## Quick start (command line only, no account)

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

Anyone can read published ideas. A signed-in user's runs execute on that user's own computer; the site only queues them and shows progress. The owner's computer never runs a visitor's job (enforced in the database). Security model: [docs/security.md](docs/security.md). Deployment: [docs/deploy.md](docs/deploy.md).

Everything this produces is AI-generated research input. It is not investment advice.

## License

Source available, all rights reserved. You may read it and run it for personal, non-commercial use. See [LICENSE](LICENSE).
