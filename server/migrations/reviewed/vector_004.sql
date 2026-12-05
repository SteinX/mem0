-- Operator-only link from a write grant to a verified ordinary Core account.
create table reviewed_store.reader_binding (
 digest bytea primary key references reviewed_store.reviewed_credential,
 principal uuid not null
);
create function reviewed_store.current_reader(uuid,bytea)
returns table(record uuid,ver bigint,subject text,project text,app text)
language sql stable security definer set search_path=pg_catalog as $$
 select a.record,a.version,c.subject,c.project,c.app
 from reviewed_store.reader_binding r
 join reviewed_store.reviewed_credential c using (digest)
 join reviewed_store.reviewed_approval a using (digest,backend,environment,app,subject,project)
 join reviewed_store.binding b on b.id=a.record and b.scope=c.subject and b.ver=a.version
 where r.principal=$1 and a.reference_digest=$2 and not b.invalidated
 and not c.revoked and not a.revoked and c.expires>statement_timestamp()
 and c.backend='fixture-core' and c.environment='disposable'
$$;
revoke all on function reviewed_store.current_reader(uuid,bytea) from public;
grant execute on function reviewed_store.current_reader(uuid,bytea) to reviewed_runtime;
