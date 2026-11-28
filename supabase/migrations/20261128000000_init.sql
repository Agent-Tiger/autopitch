-- autopitch: runs, ideas, outcomes, and the job queue the workers claim from.
--
-- Security model
--   * Anyone (anon) can read PUBLISHED ideas and their outcome snapshots.
--   * A signed-in user can read and create their own runs, and read and
--     publish/unpublish their own ideas.
--   * Only the service role (the workers and the web server) writes results.
--   * The LOCAL runner (the owner's laptop, Claude subscription) can only
--     claim jobs created by a profile with is_owner = true. That rule lives in
--     claim_job(), so no client setting can route a stranger's job onto the
--     owner's Claude login.
--   * Visitor API keys live only in run_secrets, encrypted by the web server
--     (AES-256-GCM, key never stored in the database), readable by the service
--     role only, and deleted when the job ends.

create extension if not exists pgcrypto;

-- ------------------------------------------------------------------ profiles
create table public.profiles (
  id          uuid primary key references auth.users (id) on delete cascade,
  display_name text,
  is_owner    boolean not null default false,
  created_at  timestamptz not null default now()
);

create or replace function public.handle_new_user() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  insert into public.profiles (id, display_name)
  values (new.id, coalesce(new.raw_user_meta_data ->> 'user_name', new.raw_user_meta_data ->> 'name', split_part(new.email, '@', 1)));
  return new;
end $$;

create trigger on_auth_user_created after insert on auth.users
  for each row execute function public.handle_new_user();

-- ------------------------------------------------------------------ runs (jobs)
create type public.run_kind as enum ('research', 'screen', 'rank');
create type public.run_runner as enum ('local', 'cloud');
create type public.run_status as enum ('queued', 'running', 'succeeded', 'failed', 'cancelled');

create table public.runs (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid not null references public.profiles (id) on delete cascade,
  kind          public.run_kind not null,
  runner        public.run_runner not null,
  backend       text not null check (backend in ('cli', 'api', 'none')),
  params        jsonb not null default '{}'::jsonb,     -- ticker / tickers / profile / mandate / experiments ...
  title         text not null,
  status        public.run_status not null default 'queued',
  progress      jsonb not null default '{}'::jsonb,     -- latest status.json heartbeat
  budget_usd    numeric(10, 2),
  cost_usd      numeric(10, 4) not null default 0,
  error         text,
  result_path   text,                                   -- storage path of the run bundle
  screen        jsonb,                                  -- screen results (rows), for screen runs
  worker_id     text,
  claimed_at    timestamptz,
  heartbeat_at  timestamptz,
  started_at    timestamptz,
  finished_at   timestamptz,
  cancel_requested boolean not null default false,
  created_at    timestamptz not null default now()
);
create index runs_queue_idx on public.runs (status, runner, created_at);
create index runs_user_idx on public.runs (user_id, created_at desc);

create table public.run_events (
  id         bigserial primary key,
  run_id     uuid not null references public.runs (id) on delete cascade,
  at         timestamptz not null default now(),
  line       text not null
);
create index run_events_run_idx on public.run_events (run_id, id);

create table public.run_secrets (
  run_id      uuid primary key references public.runs (id) on delete cascade,
  ciphertext  text not null,          -- base64(iv || tag || ciphertext), AES-256-GCM
  expires_at  timestamptz not null default now() + interval '2 days'
);

-- ------------------------------------------------------------------ ideas
create table public.ideas (
  id            uuid primary key default gen_random_uuid(),
  run_id        uuid not null references public.runs (id) on delete cascade,
  user_id       uuid not null references public.profiles (id) on delete cascade,
  idea_key      text not null,                          -- TICKER-bN inside the run
  ticker        text not null,
  company       text,
  direction     text not null check (direction in ('long', 'short')),
  title         text,
  thesis        text,
  as_of         date,
  price         numeric,
  target_price  numeric,
  horizon_months int,
  returns       jsonb,                                  -- scenario_math(): gross/net, reward/risk
  scenarios     jsonb,
  catalysts     jsonb,
  verify        jsonb,
  red_team      jsonb,
  gates         jsonb,
  pitch         jsonb not null,
  memo_md       text,
  model_csv     text,
  legwork_md    text,
  sources       jsonb,
  rank          int,                                    -- position on the run's leaderboard, if ranked
  mandate       text,
  published     boolean not null default false,
  hidden_by_owner boolean not null default false,
  created_at    timestamptz not null default now(),
  unique (run_id, idea_key)
);
create index ideas_public_idx on public.ideas (published, created_at desc);
create index ideas_ticker_idx on public.ideas (ticker);

create table public.price_snapshots (
  id          bigserial primary key,
  idea_id     uuid not null references public.ideas (id) on delete cascade,
  at          timestamptz not null default now(),
  price       numeric,
  return_since_pitch numeric,
  return_vs_spy numeric,
  nearest_scenario text,
  detail      jsonb
);
create index price_snapshots_idea_idx on public.price_snapshots (idea_id, at);

-- ------------------------------------------------------------------ RLS
alter table public.profiles enable row level security;
alter table public.runs enable row level security;
alter table public.run_events enable row level security;
alter table public.run_secrets enable row level security;
alter table public.ideas enable row level security;
alter table public.price_snapshots enable row level security;

create policy "own profile" on public.profiles for select using (auth.uid() = id);

create policy "read own runs" on public.runs for select using (auth.uid() = user_id);
create policy "request cancel of own run" on public.runs for update using (auth.uid() = user_id)
  with check (auth.uid() = user_id);
-- inserts go through the web server (service role) so params, budgets and runner are validated there.

create policy "read events of own runs" on public.run_events for select
  using (exists (select 1 from public.runs r where r.id = run_id and r.user_id = auth.uid()));

-- run_secrets: no policies at all = no access for anon or authenticated; service role bypasses RLS.

create policy "read published ideas" on public.ideas for select
  using ((published and not hidden_by_owner) or auth.uid() = user_id);
create policy "publish own ideas" on public.ideas for update using (auth.uid() = user_id)
  with check (auth.uid() = user_id);

create policy "read snapshots of visible ideas" on public.price_snapshots for select
  using (exists (select 1 from public.ideas i where i.id = idea_id
                 and ((i.published and not i.hidden_by_owner) or i.user_id = auth.uid())));

-- Users may change only the cancel flag on runs and the publish flag on ideas.
revoke update on public.runs from authenticated;
grant update (cancel_requested) on public.runs to authenticated;
revoke update on public.ideas from authenticated;
grant update (published) on public.ideas to authenticated;

-- ------------------------------------------------------------------ the queue
-- claim_job: atomically hand the oldest queued job of a runner type to one worker.
-- The local runner only ever receives jobs whose owner profile has is_owner = true.
create or replace function public.claim_job(p_runner public.run_runner, p_worker text)
returns setof public.runs
language plpgsql security definer set search_path = public as $$
begin
  return query
  with next_job as (
    select r.id from public.runs r
    join public.profiles p on p.id = r.user_id
    where r.status = 'queued' and r.runner = p_runner and not r.cancel_requested
      and (p_runner = 'cloud' or p.is_owner)
    order by r.created_at
    limit 1
    for update of r skip locked
  )
  update public.runs r set status = 'running', worker_id = p_worker, claimed_at = now(),
         started_at = coalesce(r.started_at, now()), heartbeat_at = now()
  from next_job where r.id = next_job.id
  returning r.*;
end $$;

-- requeue_stale: a job whose worker stopped heart-beating for 15 minutes goes back on the queue
-- (research resumes where it stopped: every phase checkpoints).
create or replace function public.requeue_stale() returns int
language sql security definer set search_path = public as $$
  with s as (
    update public.runs set status = 'queued', worker_id = null
    where status = 'running' and heartbeat_at < now() - interval '15 minutes'
    returning 1)
  select count(*)::int from s;
$$;

revoke all on function public.claim_job(public.run_runner, text) from public, anon, authenticated;
revoke all on function public.requeue_stale() from public, anon, authenticated;

-- Per-user daily limits, enforced by the web server before insert.
create or replace view public.runs_today with (security_invoker = true) as
  select user_id, kind, count(*) as n from public.runs
  where created_at > now() - interval '1 day' group by user_id, kind;

-- ------------------------------------------------------------------ storage
insert into storage.buckets (id, name, public) values ('run-bundles', 'run-bundles', false)
  on conflict (id) do nothing;
