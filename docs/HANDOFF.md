# Handoff — 2026-11-28

## Where things live
- Repo: `c:\Users\hamza\Downloads\Stock Pitches\autopitch` → https://github.com/Agent-Tiger/autopitch (private, branch `main`). Fresh history; the old `5-autopitch-v2/` folder is untouched and its git history was never pushed.
- Site: https://autopitch-one.vercel.app (Vercel project `autopitch`, team agent-tigers-projects). Deploy: `cd web && npx vercel deploy --prod --yes`.
- Database: Supabase project `autopitch`, ref `gfhoqzxqklncfghsmlnh`, us-east-1. Schema: `supabase/migrations/`. Auth URLs: `supabase/config.toml` (`npx supabase config push --yes`).
- Cloud worker: none. The Fly app and its disk were deleted (Hamza does not need it). Only the owner starts runs, on the local worker. `NEXT_PUBLIC_CLOUD_WORKER=1` re-enables visitor runs if a worker is ever deployed.
- Secrets: only in `%USERPROFILE%\.autopitch\secrets\deploy.env` (DB password, RUN_SECRET_KEY, Supabase URL/anon/service-role keys). Never in the repo.
- Engine venv: `engine\.venv` (`pip install -e ".[api,dev]"`). Tests: `cd engine && .venv\Scripts\python -m pytest` (54 pass).

## Open items, in order
1. **Owner flag**: sign in at /login (email magic link), then run in the Supabase SQL editor:
   `update public.profiles set is_owner = true where id = (select id from auth.users where email = '<email>');`
2. **Local worker**: see docs/deploy.md section 3 (install into `engine\.venv`; variables from deploy.env). Launch through Explorer if it must outlive a chat session.
3. **End-to-end test** not done yet: queue a free screen, then a research run; confirm progress streams, ideas upload, publish toggle, `/ideas/[id]` renders.
4. **CROX smoke run** was stopped by choice at $14.36 notional, mid iteration 4. Verdict from iteration 3: no trade (honest return +7.7%, reward/risk 0.36). The saved iteration-2 pitch contains a margin-squeeze claim that iteration 3 retracted: do not use it. The writer-refusal bug it exposed is fixed (status `conceded`, memo marked withdrawn).
5. GitHub sign-in is hidden (`NEXT_PUBLIC_GITHUB_AUTH`).
6. Not verified live: concession handling (offline test only), the visitor API-key path.

## Known limits (unchanged)
Judge accuracy unproven (39% on 18 deck pairs); screen weights are hand-set priors with no backtest; US 10-K filers only; borrow cost rarely available.
