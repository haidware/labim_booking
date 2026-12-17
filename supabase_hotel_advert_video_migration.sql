begin;

alter table public.hotels
  add column if not exists advert_video_path text not null default '';

notify pgrst, 'reload schema';

commit;
