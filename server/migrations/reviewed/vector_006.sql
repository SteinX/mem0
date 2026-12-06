-- Apply after reviewed_store and reviewed_vectors exist, only on a fresh deployment.
DO $$
BEGIN
 IF EXISTS(SELECT FROM reviewed_store.binding WHERE ver<>0) OR EXISTS(SELECT FROM reviewed_store.receipt)
 THEN RAISE EXCEPTION 'Existing reviewed inventory requires a separate migration'; END IF;
END $$;
UPDATE reviewed_store.installation SET collection='reviewed_vectors.memories'::regclass WHERE singleton;
GRANT USAGE ON SCHEMA reviewed_store TO reviewed_collection_service;
GRANT SELECT ON reviewed_store.installation,reviewed_store.binding,reviewed_store.reviewed,reviewed_store.receipt,reviewed_store.usage TO reviewed_collection_service;
GRANT UPDATE(ver) ON reviewed_store.binding TO reviewed_collection_service;
GRANT INSERT ON reviewed_store.receipt TO reviewed_collection_service;
GRANT UPDATE ON reviewed_store.usage TO reviewed_collection_service;
GRANT EXECUTE ON FUNCTION reviewed_store.cluster_id(),reviewed_store.current_reader(uuid,bytea),reviewed_store.reviewed_live(bytea,text,text),reviewed_store.resolve_reviewed(bytea,bytea,text,text) TO reviewed_collection_service;
CREATE TRIGGER reviewed_growth AFTER INSERT OR UPDATE ON reviewed_vectors.memories FOR EACH ROW EXECUTE FUNCTION reviewed_store.observe_write();
