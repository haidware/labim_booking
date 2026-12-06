begin;

create table if not exists public.hotel_events (
  id uuid primary key default gen_random_uuid(),
  hotel_id uuid not null references public.hotels(id) on delete cascade,
  title text not null,
  description text not null default '',
  image_url text not null,
  read_more_url text not null default '',
  start_date date not null,
  end_date date not null,
  premium_packages jsonb not null default '[]'::jsonb,
  is_active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint hotel_events_date_check check (start_date <= end_date)
);

alter table public.hotel_events
  add column if not exists premium_packages jsonb not null default '[]'::jsonb;

create index if not exists hotel_events_hotel_dates_idx
  on public.hotel_events (hotel_id, is_active, start_date, end_date);

create table if not exists public.hotel_event_room_rates (
  event_id uuid not null references public.hotel_events(id) on delete cascade,
  room_type text not null,
  nightly_rate bigint not null check (nightly_rate > 0),
  primary key (event_id, room_type)
);

alter table public.reservations
  add column if not exists event_id uuid
  references public.hotel_events(id) on delete set null;

alter table public.reservations
  add column if not exists event_package jsonb not null default '{}'::jsonb;

alter table public.hotel_events enable row level security;
alter table public.hotel_event_room_rates enable row level security;
revoke all on public.hotel_events, public.hotel_event_room_rates
  from anon, authenticated;
grant all on public.hotel_events, public.hotel_event_room_rates
  to service_role;

create or replace function public.create_online_booking(
  p_hotel_id uuid,
  p_guest_name text,
  p_email text,
  p_phone text,
  p_room_number text,
  p_check_in date,
  p_check_out date,
  p_nightly_rate bigint,
  p_event_id uuid,
  p_event_package_id text,
  p_expected_amount bigint
)
returns uuid
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_rate bigint;
  v_room_type text;
  v_discount_percent integer;
  v_pricing_mode text;
  v_event_rate bigint;
  v_event_start date;
  v_event_end date;
  v_event_packages jsonb;
  v_event_package jsonb;
  v_expected_rate bigint;
  v_ticket_fee bigint := 0;
  v_partner_fee bigint := 0;
  v_additional_fee bigint := 0;
  v_total_amount bigint;
  v_reservation_id uuid;
begin
  if p_guest_name is null or length(trim(p_guest_name)) = 0
     or length(trim(p_guest_name)) > 160
     or p_phone is null or length(trim(p_phone)) = 0
     or length(trim(p_phone)) > 40
     or p_email is null or length(trim(p_email)) > 254
     or position('@' in p_email) < 2
     or p_hotel_id is null
     or p_room_number is null or length(trim(p_room_number)) = 0
     or p_check_in is null or p_check_out is null
     or p_nightly_rate is null or p_nightly_rate < 0
     or p_check_in < current_date
     or p_check_out <= p_check_in then
    raise exception 'Invalid guest details or stay dates.';
  end if;
  if p_event_package_id is not null and p_event_id is null then
    raise exception 'A premium package requires an event.';
  end if;

  select h.pricing_mode,
    case
      when p_event_id is null
        and h.pricing_mode = 'discount'
        and h.discount_percent between 1 and 99
        and h.discount_cancelled_at is null
        and h.discount_start_date <= current_date
        and h.discount_end_date >= current_date
      then h.discount_percent
      else 0
    end
  into v_pricing_mode, v_discount_percent
  from public.hotels h
  where h.id = p_hotel_id and h.is_active
  for share;

  if not found then
    raise exception 'That hotel is no longer accepting bookings.';
  end if;

  if p_event_id is not null then
    select e.start_date, e.end_date, e.premium_packages
    into v_event_start, v_event_end, v_event_packages
    from public.hotel_events e
    where e.id = p_event_id
      and e.hotel_id = p_hotel_id
      and e.is_active
      and e.end_date >= current_date
    for share;

    if not found
       or p_check_in < v_event_start
       or p_check_out > v_event_end + 1 then
      raise exception 'That event is not available for the selected dates.';
    end if;

    if p_event_package_id is not null then
      select package
      into v_event_package
      from jsonb_array_elements(coalesce(v_event_packages, '[]'::jsonb))
        as packages(package)
      where package->>'id' = p_event_package_id;

      if not found then
        raise exception 'That premium package is not available for this event.';
      end if;

      v_ticket_fee := coalesce((v_event_package->>'ticket_fee')::bigint, 0);
      v_partner_fee := coalesce((v_event_package->>'partner_fee')::bigint, 0);
      select coalesce(sum((charge->>'amount')::bigint), 0)
      into v_additional_fee
      from jsonb_array_elements(
        coalesce(v_event_package->'additional_charges', '[]'::jsonb)
      ) as charges(charge);
    end if;
  end if;

  select r.rate, r.name into v_rate, v_room_type
  from public.rooms r
  join public.online_room_listings l
    on l.hotel_id = r.hotel_id and l.room_number = r.number
  where r.hotel_id = p_hotel_id
    and r.number = p_room_number
    and l.enabled
    and lower(trim(r.status)) = 'available'
    and (
      coalesce(l.photo_path, '') <> ''
      or coalesce(l.video_path, '') <> ''
      or coalesce(l.photo_paths, '[]'::jsonb) <> '[]'::jsonb
    )
    and exists (
      select 1 from public.online_booking_settings s
      where s.hotel_id = r.hotel_id
        and length(trim(s.bank_name)) > 0
        and length(trim(s.account_name)) > 0
        and length(trim(s.account_number)) > 0
        and length(trim(s.reception_whatsapp)) > 0
    )
  for update of r;

  if not found then
    raise exception 'That room is no longer listed or available.';
  end if;

  if p_event_id is not null then
    select er.nightly_rate into v_event_rate
    from public.hotel_event_room_rates er
    where er.event_id = p_event_id
      and er.room_type = v_room_type;
  end if;

  v_expected_rate := case
    when v_event_rate is not null then v_event_rate
    when v_rate <= 0 or v_discount_percent = 0 then v_rate
    else greatest(
      1,
      round(v_rate * (100 - v_discount_percent)::numeric / 100)::bigint
    )
  end;
  if p_nightly_rate != v_expected_rate then
    raise exception 'The room price changed. Refresh availability and try again.';
  end if;
  v_total_amount :=
    (p_check_out - p_check_in)::bigint * v_expected_rate
    + v_ticket_fee + v_partner_fee + v_additional_fee;
  if v_total_amount <= 0 or v_total_amount > 1000000000000 then
    raise exception 'The total booking amount is outside the supported range.';
  end if;
  if p_expected_amount is not null and v_total_amount != p_expected_amount then
    raise exception 'The booking total changed. Refresh availability and try again.';
  end if;

  if exists (
    select 1 from public.reservations b
    where b.hotel_id = p_hotel_id
      and b.room_number = p_room_number
      and b.status in ('booked', 'checked_in', 'pending_payment')
      and (b.status != 'pending_payment' or b.payment_status = 'paid'
           or b.hold_expires_at > now())
      and b.check_in < p_check_out
      and b.check_out > p_check_in
  ) then
    raise exception 'That room already has a booking during the selected dates.';
  end if;

  insert into public.reservations (
    hotel_id, guest_name, email, phone, room_number, check_in, check_out, amount,
    amount_paid, payment_method, payment_status, status, created_at,
    booking_source, hold_expires_at, event_id, event_package
  )
  values (
    p_hotel_id, trim(p_guest_name), trim(p_email), trim(p_phone), p_room_number,
    p_check_in, p_check_out, v_total_amount,
    0, 'Paystack', 'pending', 'pending_payment', now(), 'online',
    now() + interval '30 minutes', p_event_id,
    case
      when v_event_package is null then '{}'::jsonb
      else v_event_package || jsonb_build_object('ticket_quantity', 1)
    end
  )
  returning id into v_reservation_id;

  return v_reservation_id;
end;
$$;

create or replace function public.create_online_booking(
  p_hotel_id uuid,
  p_guest_name text,
  p_email text,
  p_phone text,
  p_room_number text,
  p_check_in date,
  p_check_out date,
  p_nightly_rate bigint,
  p_event_id uuid
)
returns uuid
language sql
security definer
set search_path = ''
as $$
  select public.create_online_booking(
    p_hotel_id, p_guest_name, p_email, p_phone, p_room_number,
    p_check_in, p_check_out, p_nightly_rate, p_event_id, null, null
  );
$$;

revoke all on function public.create_online_booking(
  uuid, text, text, text, text, date, date, bigint, uuid, text, bigint
) from public, anon, authenticated;
grant execute on function public.create_online_booking(
  uuid, text, text, text, text, date, date, bigint, uuid, text, bigint
) to service_role;

create or replace function public.create_online_booking(
  p_hotel_id uuid,
  p_guest_name text,
  p_email text,
  p_phone text,
  p_room_number text,
  p_check_in date,
  p_check_out date,
  p_nightly_rate bigint
)
returns uuid
language sql
security definer
set search_path = ''
as $$
  select public.create_online_booking(
    p_hotel_id, p_guest_name, p_email, p_phone, p_room_number,
    p_check_in, p_check_out, p_nightly_rate, null, null, null
  );
$$;

revoke all on function public.create_online_booking(
  uuid, text, text, text, text, date, date, bigint, uuid
) from public, anon, authenticated;
grant execute on function public.create_online_booking(
  uuid, text, text, text, text, date, date, bigint, uuid
) to service_role;

revoke all on function public.create_online_booking(
  uuid, text, text, text, text, date, date, bigint
) from public, anon, authenticated;
grant execute on function public.create_online_booking(
  uuid, text, text, text, text, date, date, bigint
) to service_role;

notify pgrst, 'reload schema';
commit;
