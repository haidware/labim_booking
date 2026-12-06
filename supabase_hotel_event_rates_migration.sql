begin;

alter table public.hotel_flat_rates
  add column if not exists event_start_date date;
alter table public.hotel_flat_rates
  add column if not exists event_end_date date;

update public.hotel_flat_rates
set event_start_date = current_date
where event_start_date is null;
update public.hotel_flat_rates
set event_end_date = current_date
where event_end_date is null;

alter table public.hotel_flat_rates
  alter column event_start_date set default current_date;
alter table public.hotel_flat_rates
  alter column event_start_date set not null;
alter table public.hotel_flat_rates
  alter column event_end_date set default current_date;
alter table public.hotel_flat_rates
  alter column event_end_date set not null;

alter table public.hotel_flat_rates
  drop constraint if exists hotel_flat_rates_event_date_check;
alter table public.hotel_flat_rates
  add constraint hotel_flat_rates_event_date_check
  check (event_start_date <= event_end_date);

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
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_rate bigint;
  v_room_type text;
  v_discount_percent integer;
  v_pricing_mode text;
  v_flat_rate bigint;
  v_expected_rate bigint;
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

  select h.pricing_mode,
    case
      when h.pricing_mode = 'discount'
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

  if v_pricing_mode = 'flat_rate' then
    select f.nightly_rate into v_flat_rate
    from public.hotel_flat_rates f
    where f.hotel_id = p_hotel_id
      and f.room_type = v_room_type
      and p_check_in >= f.event_start_date
      and p_check_out <= f.event_end_date + 1;
  end if;

  v_expected_rate := case
    when v_flat_rate is not null then v_flat_rate
    when v_rate <= 0 or v_discount_percent = 0 then v_rate
    else greatest(
      1,
      round(v_rate * (100 - v_discount_percent)::numeric / 100)::bigint
    )
  end;
  if p_nightly_rate != v_expected_rate then
    raise exception 'The room price changed. Refresh availability and try again.';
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
    booking_source, hold_expires_at
  )
  values (
    p_hotel_id, trim(p_guest_name), trim(p_email), trim(p_phone), p_room_number,
    p_check_in, p_check_out, (p_check_out - p_check_in)::bigint * v_expected_rate,
    0, 'Paystack', 'pending', 'pending_payment', now(), 'online',
    now() + interval '30 minutes'
  )
  returning id into v_reservation_id;

  return v_reservation_id;
end;
$$;

revoke all on function public.create_online_booking(
  uuid, text, text, text, text, date, date, bigint
) from public, anon, authenticated;
grant execute on function public.create_online_booking(
  uuid, text, text, text, text, date, date, bigint
) to service_role;

notify pgrst, 'reload schema';
commit;
