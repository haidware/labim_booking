begin;

create table if not exists public.google_hotel_mappings (
  hotel_id uuid primary key references public.hotels(id) on delete cascade,
  property_id text not null unique,
  google_hotel_id text,
  eligibility_status text not null default 'pending_review'
    check (eligibility_status in (
      'pending_review', 'approved', 'rejected', 'suspended'
    )),
  match_status text not null default 'unmatched'
    check (match_status in ('unmatched', 'matched', 'needs_review')),
  validation_json jsonb not null default '{}'::jsonb,
  reviewed_by text,
  reviewed_at timestamptz,
  last_synced_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  check (length(trim(property_id)) > 0),
  check (google_hotel_id is null or length(trim(google_hotel_id)) > 0)
);

create unique index if not exists google_hotel_mappings_google_id_idx
  on public.google_hotel_mappings (google_hotel_id)
  where google_hotel_id is not null;

create table if not exists public.google_room_mappings (
  hotel_id uuid not null references public.hotels(id) on delete cascade,
  room_type text not null,
  google_room_id text not null,
  is_active boolean not null default false,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (hotel_id, room_type),
  unique (hotel_id, google_room_id),
  check (length(trim(room_type)) > 0),
  check (length(trim(google_room_id)) > 0)
);

create table if not exists public.google_rate_plan_mappings (
  hotel_id uuid not null references public.hotels(id) on delete cascade,
  source_key text not null,
  google_package_id text not null,
  name text not null,
  description text not null default '',
  refundable boolean,
  breakfast_included boolean,
  is_active boolean not null default false,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (hotel_id, source_key),
  unique (hotel_id, google_package_id),
  check (length(trim(source_key)) > 0),
  check (length(trim(google_package_id)) > 0),
  check (length(trim(name)) > 0)
);

create table if not exists public.google_sync_outbox (
  id uuid primary key default gen_random_uuid(),
  hotel_id uuid references public.hotels(id) on delete set null,
  event_type text not null check (event_type in (
    'property', 'room_data', 'rate', 'availability', 'inventory',
    'full_sync', 'remove_property'
  )),
  dedupe_key text not null unique,
  payload_json jsonb not null default '{}'::jsonb,
  status text not null default 'pending'
    check (status in ('pending', 'processing', 'succeeded', 'failed')),
  attempt_count integer not null default 0 check (attempt_count >= 0),
  next_attempt_at timestamptz not null default now(),
  locked_at timestamptz,
  locked_by text,
  last_error text,
  last_response jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  check (length(trim(dedupe_key)) > 0)
);

create index if not exists google_sync_outbox_ready_idx
  on public.google_sync_outbox (status, next_attempt_at, created_at);
create index if not exists google_sync_outbox_hotel_created_idx
  on public.google_sync_outbox (hotel_id, created_at desc);

create table if not exists public.google_sync_attempts (
  id bigint generated always as identity primary key,
  outbox_id uuid not null
    references public.google_sync_outbox(id) on delete cascade,
  attempt_number integer not null check (attempt_number > 0),
  http_status integer,
  response_body text,
  error_message text,
  attempted_at timestamptz not null default now(),
  unique (outbox_id, attempt_number)
);

alter table public.google_hotel_mappings enable row level security;
alter table public.google_room_mappings enable row level security;
alter table public.google_rate_plan_mappings enable row level security;
alter table public.google_sync_outbox enable row level security;
alter table public.google_sync_attempts enable row level security;

revoke all on public.google_hotel_mappings, public.google_room_mappings,
  public.google_rate_plan_mappings, public.google_sync_outbox,
  public.google_sync_attempts from anon, authenticated;
grant all on public.google_hotel_mappings, public.google_room_mappings,
  public.google_rate_plan_mappings, public.google_sync_outbox,
  public.google_sync_attempts to service_role;
grant usage, select on sequence public.google_sync_attempts_id_seq
  to service_role;

notify pgrst, 'reload schema';
commit;
