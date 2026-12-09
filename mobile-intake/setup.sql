create table if not exists public.mobile_requests (
  id uuid primary key,
  created_at timestamptz not null default now(),
  received_at timestamptz,
  draft jsonb not null,
  photo_type text check (photo_type in ('image/png', 'image/jpeg'))
);
alter table public.mobile_requests enable row level security;
revoke all on public.mobile_requests from anon, authenticated;
grant select, insert, update, delete on public.mobile_requests to service_role;
create index if not exists mobile_requests_pending_idx
  on public.mobile_requests (created_at, id) where received_at is null;

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('mobile-references', 'mobile-references', false, 10485760, array['image/png', 'image/jpeg'])
on conflict (id) do update set public = false, file_size_limit = excluded.file_size_limit,
  allowed_mime_types = excluded.allowed_mime_types;
