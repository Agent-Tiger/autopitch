-- Personal workers: a visitor runs their own queued jobs on their own computer.
--
-- Security model (additions)
--   * A personal worker authenticates to the WEBSITE with a random token. Only
--     the token's SHA-256 hash is stored. The worker never holds a database key.
--   * claim_personal_job() hands out only jobs of the token's own user.
--   * claim_job() (the owner/cloud path, service-role key) never returns
--     personal jobs, so a visitor's job can never run on the owner's login.

create table public.worker_tokens (
  id           uuid primary key default gen_random_uuid(),
  user_id      uuid not null references public.profiles (id) on delete cascade,
  token_hash   text not null unique,
  label        text not null default 'my computer',
  created_at   timestamptz not null default now(),
  last_seen_at timestamptz,
  revoked      boolean not null default false
);
create index worker_tokens_user_idx on public.worker_tokens (user_id, created_at desc);
-- no policies: only the web server (service role) reads or writes tokens.
alter table public.worker_tokens enable row level security;

alter table public.ideas add column collection text check (collection in ('showcase', 'community'));
alter table public.ideas add column extras jsonb;
create index ideas_collection_idx on public.ideas (collection, published, created_at desc);

create or replace function public.claim_job(p_runner public.run_runner, p_worker text)
returns setof public.runs
language plpgsql security definer set search_path = public as $$
begin
  return query
  with next_job as (
    select r.id from public.runs r
    join public.profiles p on p.id = r.user_id
    where r.status = 'queued' and r.runner = p_runner and not r.cancel_requested
      and (p_runner = 'cloud' or (p_runner = 'local' and p.is_owner))
    order by r.created_at
    limit 1
    for update of r skip locked
  )
  update public.runs r set status = 'running', worker_id = p_worker, claimed_at = now(),
         started_at = coalesce(r.started_at, now()), heartbeat_at = now()
  from next_job where r.id = next_job.id
  returning r.*;
end $$;

create or replace function public.claim_personal_job(p_user uuid, p_worker text)
returns setof public.runs
language plpgsql security definer set search_path = public as $$
begin
  return query
  with next_job as (
    select r.id from public.runs r
    where r.status = 'queued' and r.runner = 'personal' and r.user_id = p_user and not r.cancel_requested
    order by r.created_at
    limit 1
    for update of r skip locked
  )
  update public.runs r set status = 'running', worker_id = p_worker, claimed_at = now(),
         started_at = coalesce(r.started_at, now()), heartbeat_at = now()
  from next_job where r.id = next_job.id
  returning r.*;
end $$;

-- Stale jobs go back on the queue, cancelled ones close, and expired keys are removed.
create or replace function public.requeue_stale() returns int
language sql security definer set search_path = public as $$
  delete from public.run_secrets where expires_at < now();
  update public.runs set status = 'cancelled', finished_at = now()
    where cancel_requested and (status = 'queued'
      or (status = 'running' and heartbeat_at < now() - interval '15 minutes'));
  with s as (
    update public.runs set status = 'queued', worker_id = null
    where status = 'running' and heartbeat_at < now() - interval '15 minutes'
    returning 1)
  select count(*)::int from s;
$$;

revoke all on function public.claim_job(public.run_runner, text) from public, anon, authenticated;
revoke all on function public.claim_personal_job(uuid, text) from public, anon, authenticated;
revoke all on function public.requeue_stale() from public, anon, authenticated;
grant execute on function public.claim_job(public.run_runner, text) to service_role;
grant execute on function public.claim_personal_job(uuid, text) to service_role;
grant execute on function public.requeue_stale() to service_role;

-- Totals for the landing page, over what is public. security_invoker keeps RLS in force.
create or replace view public.public_stats with (security_invoker = true) as
  select count(*)::int as ideas,
         coalesce(sum((extras -> 'stats' ->> 'sources_read')::int), 0)::int as sources_read,
         coalesce(sum((verify ->> 'n_claims')::int), 0)::int as claims_checked,
         coalesce(sum(case when jsonb_typeof(sources) = 'array' then jsonb_array_length(sources) else 0 end), 0)::int
           as sources_cited,
         count(distinct ticker)::int as companies
  from public.ideas where published and not hidden_by_owner;
grant select on public.public_stats to anon, authenticated;

update storage.buckets set file_size_limit = 15728640 where id = 'run-bundles';
