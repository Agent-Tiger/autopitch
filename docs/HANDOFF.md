# Handoff — 2026-11-28

## Where things live
- Repo: `c:\Users\hamza\Downloads\Stock Pitches\autopitch` → https://github.com/Agent-Tiger/autopitch (private, branch `main`). Fresh history; the old `5-autopitch-v2/` folder is untouched and its git history was never pushed.
- Site: https://autopitch-one.vercel.app (Vercel project `autopitch`, team agent-tigers-projects). Deploy: `cd web && npx vercel deploy --prod --yes`.
- Database: Supabase project `autopitch`, ref `gfhoqzxqklncfghsmlnh`, us-east-1. Schema: `supabase/migrations/`. Auth URLs: `supabase/config.toml` (`npx supabase config push --yes`).
- Cloud worker: Fly app `autopitch-worker` (iad), volume `autopitch_data`, 4 secrets staged. Deploy: `fly deploy --app autopitch-worker --remote-only --ha=false` from repo root (flyctl at `%USERPROFILE%\.fly\bin\flyctl.exe`).
- Secrets: only in `%USERPROFILE%\.autopitch\secrets\deploy.env` (DB password, RUN_SECRET_KEY, Supabase URL/anon/service-role keys). Never in the repo.
- Engine venv: `engine\.venv` (`pip install -e ".[api,dev]"`). Tests: `cd engine && .venv\Scripts\python -m pytest` (53 pass).

## Open items, in order
1. **Fly worker first deploy** was still building when the session ended; it may have died with the session. Check `fly status --app autopitch-worker`; if no machine, re-run the deploy command above.
2. **Owner flag**: Hamza signs in at /login (email magic link), then run in Supabase SQL editor:
   `update public.profiles set is_owner = true where id = (select id from auth.users where email = '<email>');`
3. **Local worker** on the laptop (owner jobs on the Claude subscription): `cd worker && pip install -r requirements.txt`, set `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `AUTOPITCH_CONTACT` from deploy.env, `python worker.py --runner local`. Launch through Explorer if it must outlive a chat session.
4. **End-to-end test** not done yet: queue a free screen on the site (cloud worker), then a research run with runner "my computer" (local worker); confirm progress streams, ideas upload, publish toggle, `/ideas/[id]` renders.
5. **CROX live smoke run** (`~/.autopitch/runs/smoke-CROX`, log `~/.autopitch/smoke-CROX.log`) reached iteration 3 (extra revision after red-team severity 7) at $13.29 notional; it was a chat child process and likely stopped with the session. Re-run to resume: `autopitch --run-dir %USERPROFILE%\.autopitch\runs\smoke-CROX research CROX --profile quick`. Then review `pitches/CROX/branches/0/best/` against the audit checklist (consensus n, bridge units, model chain, panels, net returns).
6. GitHub sign-in is hidden (`NEXT_PUBLIC_GITHUB_AUTH`); enable after creating a GitHub OAuth app (docs/deploy.md).
7. Not yet verified live: the visitor API-key path (tested only with a mocked SDK).

## Known limits (unchanged)
Judge accuracy unproven (39% on 18 deck pairs); screen weights are hand-set priors with no backtest; US 10-K filers only; borrow cost rarely available.
