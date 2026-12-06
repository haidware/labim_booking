begin;

alter table public.reservations
  drop constraint if exists reservations_payment_method_check;
alter table public.reservations
  add constraint reservations_payment_method_check
  check (payment_method in ('Cash', 'POS', 'Transfer', 'Paystack'));

alter table public.payments
  drop constraint if exists payments_method_check;
alter table public.payments
  add constraint payments_method_check
  check (method in ('Cash', 'POS', 'Transfer', 'Paystack'));

alter table public.hotels
  add column if not exists pricing_mode text not null default 'discount'
  check (pricing_mode in ('discount', 'flat_rate'));

create table if not exists public.hotel_flat_rates (
  hotel_id uuid not null references public.hotels(id) on delete cascade,
  room_type text not null,
  nightly_rate bigint not null check (nightly_rate > 0),
  event_start_date date not null default current_date,
  event_end_date date not null default current_date,
  updated_at timestamptz not null default now(),
  primary key (hotel_id, room_type),
  constraint hotel_flat_rates_event_date_check
    check (event_start_date <= event_end_date)
);

create table if not exists public.hotel_booking_payments (
  reference text primary key,
  hotel_id uuid not null references public.hotels(id) on delete cascade,
  reservation_id uuid not null references public.reservations(id) on delete cascade,
  amount bigint not null check (amount > 0),
  status text not null default 'pending'
    check (status in ('pending', 'success', 'failed', 'refund_required', 'refunded')),
  paystack_transaction_id text,
  payout_status text not null default 'awaiting_approval'
    check (payout_status in ('awaiting_approval', 'awaiting_remittance', 'remitted', 'refund_required')),
  remitted_by text,
  remitted_at timestamptz,
  created_at timestamptz not null default now(),
  paid_at timestamptz
);

create unique index if not exists hotel_booking_transaction_idx
  on public.hotel_booking_payments (paystack_transaction_id)
  where paystack_transaction_id is not null;
create index if not exists hotel_booking_payment_status_idx
  on public.hotel_booking_payments (hotel_id, status, payout_status, created_at);

alter table public.hotel_flat_rates enable row level security;
revoke all on public.hotel_flat_rates from anon, authenticated;
grant all on public.hotel_flat_rates to service_role;
alter table public.hotel_booking_payments enable row level security;
revoke all on public.hotel_booking_payments from anon, authenticated;
grant all on public.hotel_booking_payments to service_role;

drop function if exists public.create_online_booking(
  uuid, text, text, text, text, date, date, bigint
);

create function public.create_online_booking(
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

create or replace function public.confirm_paystack_hotel_booking(
  p_reference text,
  p_transaction_id text,
  p_amount bigint
)
returns text
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_payment public.hotel_booking_payments%rowtype;
  v_reservation public.reservations%rowtype;
begin
  select * into v_payment
  from public.hotel_booking_payments
  where reference = p_reference
  for update;
  if not found or p_amount is null or p_amount != v_payment.amount
     or p_transaction_id is null or length(trim(p_transaction_id)) = 0 then
    raise exception 'The Paystack transaction does not match this booking.';
  end if;
  if v_payment.status = 'success' then
    return 'success';
  end if;
  if v_payment.status != 'pending' then
    return v_payment.status;
  end if;

  select * into v_reservation
  from public.reservations
  where id = v_payment.reservation_id
    and hotel_id = v_payment.hotel_id
    and booking_source = 'online'
  for update;

  if not found
     or v_reservation.status != 'pending_payment'
     or v_reservation.payment_status != 'pending'
     or v_reservation.amount * 100 != v_payment.amount
     or v_reservation.hold_expires_at is null
     or v_reservation.hold_expires_at <= now() then
    update public.hotel_booking_payments
      set status = 'refund_required',
          payout_status = 'refund_required',
          paystack_transaction_id = p_transaction_id,
          paid_at = now()
      where reference = p_reference;
    return 'refund_required';
  end if;

  update public.reservations
    set payment_method = 'Paystack',
        payment_status = 'paid',
        amount_paid = amount
    where id = v_reservation.id;
  update public.hotel_booking_payments
    set status = 'success',
        payout_status = 'awaiting_approval',
        paystack_transaction_id = p_transaction_id,
        paid_at = now()
    where reference = p_reference;
  return 'success';
end;
$$;

revoke all on function public.confirm_paystack_hotel_booking(text, text, bigint)
  from public, anon, authenticated;
grant execute on function public.confirm_paystack_hotel_booking(text, text, bigint)
  to service_role;

create or replace function public.confirm_online_booking(
  p_reservation_id uuid,
  p_received_by text
)
returns boolean
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_reservation public.reservations%rowtype;
  v_role text;
begin
  v_role := coalesce(auth.jwt() -> 'app_metadata' ->> 'role', '');
  if v_role != 'reception'
     and coalesce(auth.jwt() ->> 'role', '') != 'service_role' then
    raise exception 'Only Reception can approve online bookings.';
  end if;

  select * into v_reservation
  from public.reservations
  where id = p_reservation_id
    and (
      hotel_id = (select public.current_user_hotel_id())
      or coalesce(auth.jwt() ->> 'role', '') = 'service_role'
    )
    and booking_source = 'online'
    and status = 'pending_payment'
    and payment_status = 'paid'
    and amount_paid = amount
  for update;
  if not found then
    return false;
  end if;
  if exists (
    select 1 from public.reservations b
    where b.hotel_id = v_reservation.hotel_id
      and b.room_number = v_reservation.room_number
      and b.id != v_reservation.id
      and b.status in ('booked', 'checked_in', 'pending_payment')
      and (b.status != 'pending_payment' or b.payment_status = 'paid'
           or b.hold_expires_at > now())
      and b.check_in < v_reservation.check_out
      and b.check_out > v_reservation.check_in
  ) then
    return false;
  end if;

  update public.reservations
    set status = 'booked', hold_expires_at = null
    where id = p_reservation_id;
  insert into public.payments (
    hotel_id, reservation_id, room_number, amount, balance, method, received_by, created_at
  )
  values (
    v_reservation.hotel_id, v_reservation.id, v_reservation.room_number,
    v_reservation.amount, 0, 'Paystack',
    left(trim(coalesce(p_received_by, 'Reception')), 120), now()
  );
  update public.hotel_booking_payments
    set payout_status = 'awaiting_remittance'
    where reservation_id = v_reservation.id
      and hotel_id = v_reservation.hotel_id
      and status = 'success'
      and payout_status = 'awaiting_approval';
  return true;
end;
$$;

revoke all on function public.confirm_online_booking(uuid, text)
  from public, anon;
grant execute on function public.confirm_online_booking(uuid, text)
  to authenticated, service_role;

notify pgrst, 'reload schema';
commit;
