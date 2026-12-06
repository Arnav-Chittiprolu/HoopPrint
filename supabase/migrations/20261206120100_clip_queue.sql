-- Job queue, part 2: claim columns, claim + recovery functions.
-- The API worker claims one clip at a time with FOR UPDATE SKIP LOCKED, refreshes
-- locked_at as a heartbeat while it runs, and requeues clips whose heartbeat stopped
-- (server slept, redeployed or crashed mid-job).

alter table public.clips
  add column if not exists attempts integer not null default 0 check (attempts >= 0),
  add column if not exists locked_at timestamptz,
  add column if not exists next_run_at timestamptz not null default now();

create index if not exists clips_queue_idx
  on public.clips (next_run_at, created_at)
  where status = 'queued';

-- Claim the oldest runnable queued clip, or return no rows.
create or replace function public.claim_next_clip()
returns setof public.clips
language plpgsql
security definer
set search_path = public
as $$
begin
  return query
  update public.clips c
     set status = 'processing',
         locked_at = now(),
         attempts = c.attempts + 1,
         error_message = null
   where c.id = (
     select q.id
       from public.clips q
      where q.status = 'queued'
        and q.next_run_at <= now()
      order by q.next_run_at, q.created_at
      limit 1
      for update skip locked
   )
  returning c.*;
end;
$$;

-- Requeue clips whose worker stopped heartbeating; fail them after max_attempts.
-- Rows stuck in 'processing' from before this migration have locked_at null and count as stale.
create or replace function public.recover_stale_clips(
  stale_after interval default interval '2 minutes',
  max_attempts integer default 3
)
returns integer
language plpgsql
security definer
set search_path = public
as $$
declare
  touched integer;
begin
  update public.clips c
     set status = case when c.attempts < max_attempts then 'queued' else 'failed' end::public.clip_status,
         locked_at = null,
         next_run_at = now(),
         error_message = case
           when c.attempts < max_attempts then null
           else 'Processing was interrupted ' || c.attempts || ' times. Try again with a shorter clip.'
         end
   where c.status = 'processing'
     and (c.locked_at is null or c.locked_at < now() - stale_after);
  get diagnostics touched = row_count;
  return touched;
end;
$$;

-- Only the backend (service role) may drive the queue.
revoke all on function public.claim_next_clip() from public, anon, authenticated;
revoke all on function public.recover_stale_clips(interval, integer) from public, anon, authenticated;
grant execute on function public.claim_next_clip() to service_role;
grant execute on function public.recover_stale_clips(interval, integer) to service_role;
