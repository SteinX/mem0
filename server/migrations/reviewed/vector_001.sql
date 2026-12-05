create schema reviewed_store;
set local search_path=reviewed_store,public;
create table installation(singleton boolean primary key check(singleton), collection regclass not null);
insert into installation values(true,'public.memories');
grant usage on schema reviewed_store to reviewed_runtime;
grant select on installation to reviewed_runtime;
-- Disposable fixture only. The authoritative classifier is a TEST operator registry.
CREATE TABLE binding(id uuid PRIMARY KEY, scope text NOT NULL, kind text NOT NULL CHECK(kind IN ('knowledge','experience')), source text NOT NULL CHECK(source IN ('review','manual')));
CREATE TABLE usage(scope text,kind text,source text, n bigint NOT NULL DEFAULT 0, b bigint NOT NULL DEFAULT 0, adds bigint NOT NULL DEFAULT 0, edits bigint NOT NULL DEFAULT 0, repeats bigint NOT NULL DEFAULT 0,
 window_start timestamptz, writes bigint NOT NULL DEFAULT 0, row_cap bigint, byte_cap bigint, minute_cap bigint,
 PRIMARY KEY(scope,kind,source));
CREATE VIEW metrics AS SELECT kind,source,sum(n) AS records,sum(b) AS body_bytes,sum(adds) AS inserts,sum(edits) AS updates,sum(repeats) AS identical_updates FROM usage GROUP BY kind,source;
CREATE FUNCTION observe_write() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE k binding%ROWTYPE; u usage%ROWTYPE; delta int; same boolean; bucket timestamptz;
BEGIN
 SELECT * INTO STRICT k FROM binding WHERE id=NEW.id FOR SHARE;
 IF TG_OP='UPDATE' AND NEW.id<>OLD.id THEN RAISE EXCEPTION 'identity change'; END IF;
 IF jsonb_typeof(NEW.payload->'data') IS DISTINCT FROM 'string' THEN RAISE EXCEPTION 'unknown body size'; END IF;
 delta=octet_length(NEW.payload->>'data');
 same=false;
 IF TG_OP='UPDATE' THEN
   delta=delta-octet_length(OLD.payload->>'data');
   same=NEW.payload=OLD.payload AND NEW.vector::text=OLD.vector::text;
 END IF;
 SELECT * INTO STRICT u FROM usage WHERE scope=k.scope AND kind=k.kind AND source=k.source FOR UPDATE;
 bucket=date_trunc('minute',clock_timestamp());
 IF bucket<u.window_start THEN RAISE EXCEPTION 'clock regression'; END IF;
 IF bucket IS DISTINCT FROM u.window_start THEN u.writes=0; END IF;
 u.writes=u.writes+(NOT same)::int;
 u.n=u.n+(TG_OP='INSERT')::int;
 u.b=u.b+delta;
 IF u.n>u.row_cap OR u.b>u.byte_cap OR u.writes>u.minute_cap THEN RAISE EXCEPTION 'growth budget' USING ERRCODE='23514'; END IF;
 UPDATE usage SET n=u.n,b=u.b,window_start=bucket,writes=u.writes,adds=adds+(TG_OP='INSERT')::int,edits=edits+(TG_OP='UPDATE' AND NOT same)::int,repeats=repeats+same::int WHERE scope=k.scope AND kind=k.kind AND source=k.source;
 RETURN NULL;
END $$;

alter table binding add column ver integer not null default 0;
create table reviewed(id uuid,ver integer,body text not null,embedding vector not null,primary key(id,ver));
create table receipt(token text primary key,outcome text not null);
alter function observe_write() set search_path=reviewed_store,pg_catalog;
create trigger reviewed_growth after insert or update on public.memories for each row when (current_user='reviewed_runtime') execute function observe_write();
create table reviewed_credential (
 digest bytea primary key, backend text not null, environment text not null,
 app text not null, subject text not null, project text not null,
 expires timestamptz not null, revoked boolean not null default false,
 unique(digest,backend,environment,app,subject,project)
);
create table reviewed_approval (
 digest bytea not null, backend text not null, environment text not null,
 app text not null, subject text not null, project text not null,
 reference_digest bytea not null, record uuid not null, version bigint not null check(version>0),
 revoked boolean not null default false, primary key(digest,reference_digest),
 foreign key(digest,backend,environment,app,subject,project)
 references reviewed_credential(digest,backend,environment,app,subject,project)
);


create function reviewed_store.resolve_reviewed(bytea,bytea,text,text)
returns table(scope text,id uuid,ver bigint,project text,app text)
language sql volatile security definer set search_path=pg_catalog as $$
 select c.subject,g.record,g.version,c.project,c.app
 from reviewed_store.reviewed_credential c join reviewed_store.reviewed_approval g
 using(digest,backend,environment,app,subject,project)
 join reviewed_store.reviewed fact on fact.id=g.record and fact.ver=g.version
 where c.digest=$1 and g.reference_digest=$2 and c.backend=$3 and c.environment=$4
 and not c.revoked and not g.revoked and c.expires>clock_timestamp()
 for share of c,g,fact
$$;
revoke all on function reviewed_store.resolve_reviewed(bytea,bytea,text,text) from public;
grant execute on function reviewed_store.resolve_reviewed(bytea,bytea,text,text) to reviewed_runtime;
grant select on public.memories,binding,receipt,reviewed to reviewed_runtime;
grant update(ver) on binding to reviewed_runtime;
grant insert,update on public.memories to reviewed_runtime;
grant insert on receipt to reviewed_runtime;
grant select,update on usage to reviewed_runtime;
