-- Job queue, part 1: new status value.
-- Kept in its own file: Postgres rejects using a new enum value in the same
-- transaction that adds it, and the SQL editor runs each file as one transaction.
alter type public.clip_status add value if not exists 'queued' before 'processing';
