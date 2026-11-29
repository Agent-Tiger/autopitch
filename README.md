# autopitch

**An autoresearch loop for equity research.** It writes a stock pitch, checks every claim against its source, attacks its own thesis, and keeps a revision only when it is better.

**[Read the write-up](https://autopitch-one.vercel.app)** · **[Browse the pitches](https://autopitch-one.vercel.app/ideas)** · **[Run it yourself](https://autopitch-one.vercel.app/try)**

![The autopitch home page](docs/images/home.png)

## Why

A stock pitch is an argument that the market has something wrong. Most of the work is not writing it. It is gathering evidence, checking that the numbers are true, and finding the reason you are mistaken before someone else does. This project asks how much of that work can become a process that checks itself.

It borrows Andrej Karpathy's *autoresearch* pattern: let an agent change something, score the change with a test it cannot edit, and keep it only if the score improves. Here the thing being changed is an investment thesis. **The agent may rewrite the pitch. It may not rewrite the tests.**

## The research process

| Step | What happens |
|---|---|
| 1. Read | Separate agents cover filings, eight quarters of calls, consensus, positioning, alternative data, competitors and events. Every fetched page is cached, and claims may cite only that cache. |
| 2. Argue | Agents with different instructions propose long and short theses. Already-published theses are demoted. |
| 3. Write | One pitch: what is priced in, why that is wrong, a consensus bridge, a model, scenarios with probabilities, dated catalysts and falsifiers. |
| 4. Gate | Ordinary code recomputes market cap, the bridge, the earnings chain and the scenarios. |
| 5. Fact-check | A different model reopens each cited source and rules on every claim. |
| 6. Red team | An adversary searches for contrary evidence and names the question that would end the thesis. |
| 7. Revise | The writer answers with new evidence or concedes. Only an improvement survives. Back to step 4. |

Around this sit two more loops: a free quantitative screen that decides what deserves research (no AI), and a head-to-head ranking of finished ideas. Details: [docs/methodology.md](docs/methodology.md).

![Claim-by-claim fact-check on a published pitch](docs/images/fact-check.png)

## Limits

- **The ranking judge is unproven.** It agreed with human placings 39% of the time across 18 pairs of competition decks, which is no better than chance.
- **No backtest.** The screen's weights are hand-set priors.
- **Free data only.** US companies that file 10-Ks. Consensus can rest on very few analysts.
- **No primary research.** It lists the calls a person should make; it never makes them.
- **Models check models.** Verify anything you would act on.

Everything it produces is AI-generated research input. **It is not investment advice.**

## Run it

The research runs on your own computer, on your own Claude plan. You need Python 3.11+, git, and for AI runs [Claude Code](https://claude.com/claude-code) signed in. The screen needs no AI.

**From the website** (queue jobs there, watch progress; results stay private until you publish them):

```bash
pipx install "git+https://github.com/Agent-Tiger/autopitch#subdirectory=engine"
autopitch connect --token <from the Run it page> --contact you@example.com
```

**Command line only, no account** (install with the same `pipx` line):

```bash
export AUTOPITCH_CONTACT="you@example.com"           # SEC EDGAR asks for this. PowerShell: $env:AUTOPITCH_CONTACT="..."

autopitch screen --tickers CROX,DECK,ONON,SKX,NKE    # free quantitative screen
autopitch research CROX --profile notes              # research file only, no thesis
autopitch research CROX --profile quick              # one gated, fact-checked, red-teamed pitch
autopitch rank --file my_universe.txt --experiments 3
autopitch reprice --run-dir ~/.autopitch/runs/<run>  # mark finished ideas to market
```

A quick pitch is roughly $10 to $15 of usage at API prices, which can take most of a Pro plan's 5-hour window. The engine pauses at the limit and resumes. `--backend api` uses an Anthropic API key instead (install the `api` extra). Output goes to `~/.autopitch/runs/`.

## Architecture

| Path | What |
|---|---|
| `engine/` | Python research engine and the `autopitch` command line |
| `web/` | Next.js website on Vercel |
| `supabase/migrations/` | Database, row-level security, job queue |
| `worker/` | The site owner's job worker |
| `scripts/` | Import of archived pitches |
| `docker/`, `fly.toml` | Optional cloud worker, not deployed |
| `docs/` | [Methodology](docs/methodology.md), [security](docs/security.md), [deployment](docs/deploy.md) |

A visitor's computer connects with a personal token and can only see that visitor's jobs. The owner's computer never runs a visitor's job (enforced in the database). Research agents get no shell or file tools.

Development: `cd engine && pip install -e ".[api,dev]" && pytest` (offline, no model calls).

## Author

Built by Hamza Usman, a student at UT Austin working across finance and code. If you work in research or investing and think it is wrong somewhere, I would like to hear it: [hamzau.xyz](https://www.hamzau.xyz/) · [LinkedIn](https://linkedin.com/in/hamza~usman/) · [X](https://x.com/hamzzausman)

## License

Source available, all rights reserved. You may read it and run it for personal, non-commercial use. See [LICENSE](LICENSE).
