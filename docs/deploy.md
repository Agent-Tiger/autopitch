# Deploying

Three pieces: a Supabase project (database, auth, storage), the website on Vercel, and one or two workers.

## 1. Supabase

1. Create a project at supabase.com. Note the project URL, the anon key and the service-role key (Project Settings → API).
2. Apply the schema: `npx supabase link --project-ref <ref>` then `npx supabase db push` (or paste `supabase/migrations/*.sql` into the SQL editor).
3. Auth → Providers: enable Email (magic link) and, optionally, GitHub (create a GitHub OAuth app whose callback is `https://<ref>.supabase.co/auth/v1/callback`).
4. Auth → URL configuration: set the site URL to your Vercel domain and add `https://<your-domain>/auth/callback` as a redirect URL.
5. Sign in once on the deployed site, then make yourself the owner:
   `update public.profiles set is_owner = true where id = (select id from auth.users where email = '<your email>');`

## 2. Website (Vercel)

```bash
cd web
npx vercel link
npx vercel env add NEXT_PUBLIC_SUPABASE_URL
npx vercel env add NEXT_PUBLIC_SUPABASE_ANON_KEY
npx vercel env add SUPABASE_SERVICE_ROLE_KEY      # server only
npx vercel env add RUN_SECRET_KEY                 # openssl rand -base64 32
npx vercel --prod
```

## 3. Local worker (this is the normal setup)

On the owner's computer, with Claude Code installed and signed in:

```bash
cd engine && python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e . -r ../worker/requirements.txt
export SUPABASE_URL=... SUPABASE_SERVICE_ROLE_KEY=... AUTOPITCH_CONTACT=...
python ../worker/worker.py --runner local
```

Leave it running while jobs are queued. Free screens, research, rank runs and daily outcome tracking all go through it. A job that loses its worker for 15 minutes is re-queued and resumes where it stopped. Only jobs created by an owner profile are ever handed to this worker.

## 4. Optional: cloud worker (not deployed)

Only needed if visitors should run screens, or research with their own API key. Build `docker/worker.Dockerfile` on any container host (`fly.toml` is a starting point for Fly.io; a 2-CPU, 2 GB machine with a 10 GB disk is about $15 a month). Give it `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `RUN_SECRET_KEY` (same as the website) and `AUTOPITCH_CONTACT`, then set `NEXT_PUBLIC_CLOUD_WORKER=1` on Vercel and redeploy the site.

## Costs

- Supabase and Vercel free tiers cover light use. There is no server to pay for in the normal setup.
- Model usage is the owner's subscription (local worker). Approximate API-equivalent per ticker: research file $5-8, quick $10-15, standard $30-50, deep $90-150.
