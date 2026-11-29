# Handoff — 2026-11-28 (second session: public showcase)

## Where things live
- Repo: `autopitch/` → https://github.com/Agent-Tiger/autopitch (branch `main`). Private until the owner flips it. Visitor install (`pipx install "git+..."`) needs it public.
- Site: https://autopitch-one.vercel.app (Vercel project `autopitch`). Deploy: `cd web && npx vercel deploy --prod --yes`.
- Database: Supabase project `autopitch`, ref `gfhoqzxqklncfghsmlnh`. Schema: `supabase/migrations/` (apply with `npx supabase db push --remote`).
- Secrets: only in `~/.autopitch/secrets/deploy.env`. Never in the repo.
- Local web dev: `web/.env.local` (ignored) holds the same values.
- Engine tests: `cd engine && .venv\Scripts\python -m pytest` (68 pass).

## How it works now
- Browsing is public. Visitors sign in, create a token on `/connect`, and run `autopitch connect` on their own computer with their own Claude login. See `docs/security.md`.
- The owner's jobs still go to the owner's local worker (`~/.autopitch/worker.cmd`, start through Explorer). It also marks published ideas to market; nothing else does.
- Showcase: VSH, AAON, KRMN, RBA, MIR, imported from the old program by `scripts/import_showcase.py`.

## Open items for the owner
1. **GitHub sign-in:** create a GitHub OAuth app (callback `https://gfhoqzxqklncfghsmlnh.supabase.co/auth/v1/callback`), enter its ID and secret in Supabase → Authentication → Providers → GitHub, then turn the Email provider off. Until then `/login` falls back to the email link by itself. If the new GitHub account is a different user, set `is_owner` on it.
2. **Make the repo public.** Commit metadata contains the owner's personal email.
3. **License:** none chosen.
4. **Source links on showcase ideas (optional):** `python scripts/import_showcase.py --archive ../5-autopitch-v2 --publish --with-sources`. It reads the archive's `sources/manifest.json` files, which a Claude Code permission rule blocks Claude from reading, so the owner runs it. Without it, sources show as fingerprints and "sources read" is blank.
5. **LinkedIn link:** set `LINKEDIN_URL` in `web/lib/site.ts`.
6. **Vercel Git deploys fail** on each push (E-OPS-8): set the project's Root Directory to `web`, or disconnect Git. Deploys from the command line work.
7. Set Vercel variables from a file without a byte-order mark, never a PowerShell pipe (E-OPS-7).

## Not verified
- A live **research** run through either worker (no model calls were made in this session). Tested end to end with free screens and with hand-posted ideas.
- GitHub sign-in (needs item 1).
- Concession handling (offline test only), the cloud worker and API-key path (not deployed).
- The FTAI deep dive was left out: its pitch and notes quote licensed broker and Bloomberg material.

## Known limits (unchanged)
Judge accuracy unproven (39% on 18 deck pairs); screen weights have no backtest; US 10-K filers only; borrow cost rarely available.
