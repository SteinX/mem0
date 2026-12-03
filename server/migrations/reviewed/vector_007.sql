CREATE FUNCTION reviewed_store.reader_references(uuid,text,text,text)
RETURNS TABLE(ref bytea) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
 SELECT DISTINCT a.reference_digest FROM reviewed_store.reader_binding r
 JOIN reviewed_store.reviewed_credential c USING(digest)
 JOIN reviewed_store.reviewed_approval a USING(digest,backend,environment,app,subject,project)
 WHERE r.principal=$1 AND c.subject=$2 AND c.project=$3 AND c.app=$4
 AND NOT c.revoked AND NOT a.revoked AND c.expires>statement_timestamp()
 AND c.backend='fixture-core' AND c.environment='disposable'
$$;
REVOKE ALL ON FUNCTION reviewed_store.reader_references(uuid,text,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION reviewed_store.reader_references(uuid,text,text,text) TO reviewed_collection_service;
