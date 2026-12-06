CREATE OR REPLACE FUNCTION reviewed_store.observe_write() RETURNS trigger LANGUAGE plpgsql SET search_path = reviewed_store, pg_catalog AS $$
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
 IF u.n>u.row_cap OR u.b>u.byte_cap OR u.writes>u.minute_cap THEN RAISE EXCEPTION 'growth budget' USING ERRCODE='23514', SCHEMA='reviewed_store', CONSTRAINT='reviewed_growth_budget'; END IF;
 UPDATE usage SET n=u.n,b=u.b,window_start=bucket,writes=u.writes,adds=adds+(TG_OP='INSERT')::int,edits=edits+(TG_OP='UPDATE' AND NOT same)::int,repeats=repeats+same::int WHERE scope=k.scope AND kind=k.kind AND source=k.source;
 RETURN NULL;
END $$;
