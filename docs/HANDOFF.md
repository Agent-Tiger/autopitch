# Handoff — 2026-11-28 (second session: public showcase)

## Where things live
- Repo: `autopitch/` -> https://github.com/Agent-Tiger/autopitch (branch `main`), public since 11-28. License: all rights reserved, personal non-commercial use (`LICENSE`).
- Site: https://autopitch-one.vercel.app (Vercel project `autopitch`). Deploy: `cd web && npx vercel deploy --prod --yes`.
- Database: Supabase project `autopitch`, ref `gfhoqzxqklncfghsmlnh`. Schema: `supabase/migrations/` (apply with `npx supabase db push --remote`).
- Secrets: only in `~/.autopitch/secrets/deploy.env`. Never in the repo.
- Local web dev: `web/.env.local` (ignored) holds the same values.
- Engine tests: `cd engine && .venv\Scripts\python -m pytest` (68 pass).

## How it works now
- Browsing is public. Visitors sign in, create a token on `/connect`, and run `autopitch connect` on their own computer with their own Claude login. See `docs/security.md`.
- The owner's jobs still go to the owner's local worker (`~/.autopitch/worker.cmd`, start through Explorer). It also marks published ideas to market; nothing else does.
- Showcase: VSH, AAON, KRMN, RBA, MIR, imported from the old program by `scripts/import_showcase.py --archive ../_archive/autopitch-v2` (the old folders were archived 11-28).

## Site design (11-28, third session)
The site is framed as a research project, not a product, in the style of the owner's site hamzau.xyz (dark, orange accent, Space Mono with Inter, `~/` tabs, dot art). The home page is the write-up (overview, method, results, who it helps, limits, run it, author). `/try` is the single run page (sign in, install, connect, start); `/connect` and `/how-it-works` redirect. Contact links live in `web/lib/site.ts`. Keep the copy plain: no startup or sales language.

## Open items for the owner
1. GitHub sign-in on, Email provider off (done and verified 11-28).
2. Repo is public (done). Visitor install from the public repo verified.
3. License added (done).
4. Source links imported with `--with-sources` (done 11-28: 389 sources read, links checked for private items). Rerun the same command if the showcase is re-imported.
5. Contact links added (done).
6. **Vercel Git deploys fail** on each push (E-OPS-8): set the project's Root Directory to `web`, or disconnect Git. Deploys from the command line work.
7. Set Vercel variables from a file without a byte-order mark, never a PowerShell pipe (E-OPS-7).

## Not verified
- A live **research** run through either worker (no model calls were made in this session). Tested end to end with free screens and with hand-posted ideas.
- Concession handling (offline test only), the cloud worker and API-key path (not deployed).
- The FTAI deep dive was left out: its pitch and notes quote licensed broker and Bloomberg material.

## Known limits (unchanged)
Judge accuracy unproven (39% on 18 deck pairs); screen weights have no backtest; US 10-K filers only; borrow cost rarely available.
