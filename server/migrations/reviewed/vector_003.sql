create function reviewed_store.reviewed_live(bytea,text,text) returns boolean
language sql volatile security definer set search_path=pg_catalog as $$
 select exists(select 1 from reviewed_store.reviewed_credential where digest=$1
 and backend=$2 and environment=$3 and not revoked and expires>clock_timestamp())
$$;
revoke all on function reviewed_store.reviewed_live(bytea,text,text) from public;
grant execute on function reviewed_store.reviewed_live(bytea,text,text) to reviewed_runtime;
