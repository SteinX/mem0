set local search_path=reviewed_store,public;
alter table binding add column invalidated boolean not null default true;
alter table installation add column enrollment uuid not null default gen_random_uuid();
-- Invalidate only enrolled records; a management re-review is required.
create function reviewed_store.invalidate_ordinary() returns trigger
language plpgsql security definer set search_path=pg_catalog as $$
begin
 if TG_OP in ('DELETE','UPDATE') then
  update reviewed_store.binding set invalidated=true where id=OLD.id and not invalidated;
 end if;
 if TG_OP in ('INSERT','UPDATE') then
  update reviewed_store.binding set invalidated=true where id=NEW.id and not invalidated;
 end if;
 return null;
end $$;
revoke all on function reviewed_store.invalidate_ordinary() from public;
create trigger invalidate_review after insert or update or delete on public.memories
for each row when(current_user <> 'reviewed_runtime') execute function reviewed_store.invalidate_ordinary();
create function reviewed_store.cluster_id() returns text language sql stable security definer
set search_path=pg_catalog as $$select system_identifier::text from pg_catalog.pg_control_system()$$;
revoke all on function reviewed_store.cluster_id() from public;
grant execute on function reviewed_store.cluster_id() to reviewed_runtime;
