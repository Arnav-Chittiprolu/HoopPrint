-- event_labels: the user's own answer for what happened in a clip.
-- Training data for the learned shot classifier, and ground truth for scoring the
-- rules. Kept apart from clip_events because those rows are deleted and rebuilt
-- every time a clip is reprocessed. Shots only for now: one answer per clip.

create table public.event_labels (
  id uuid primary key default gen_random_uuid(),
  clip_id uuid not null references public.clips (id) on delete cascade,
  user_id uuid not null references public.profiles (id) on delete cascade,
  role_dimension public.role_dimension not null,
  label text not null check (
    label in ('catch_and_shoot', 'pull_up', 'form_shot', 'not_a_shot')
  ),

  -- What the detector said when the user answered. predicted_label is null when it
  -- could not decide.
  predicted_label text check (
    predicted_label is null
    or predicted_label in ('catch_and_shoot', 'pull_up', 'form_shot', 'not_a_shot')
  ),
  predicted_confidence double precision check (
    predicted_confidence is null
    or (predicted_confidence >= 0 and predicted_confidence <= 1)
  ),
  rejection_reason text,
  event_time_s double precision check (event_time_s is null or event_time_s >= 0),
  signal_values jsonb not null default '{}'::jsonb,
  detector_version text not null,

  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (clip_id, role_dimension)
);

create index event_labels_user_id_idx on public.event_labels (user_id);

create trigger event_labels_set_updated_at
  before update on public.event_labels
  for each row execute function public.set_updated_at();

alter table public.event_labels enable row level security;

-- Read-only for users; writes go through the API with the service role.
create policy "Users can view own event labels"
  on public.event_labels for select
  using (auth.uid() = user_id);

notify pgrst, 'reload schema';
