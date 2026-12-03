-- Run as the migration owner, in the vector DB, through the versioned migration runner.
-- Deliberately fail on unexpected pre-existing objects.
CREATE SCHEMA reviewed_vectors;
REVOKE ALL ON SCHEMA reviewed_vectors FROM PUBLIC;
CREATE TABLE reviewed_vectors.memories
    (LIKE public.memories INCLUDING CONSTRAINTS INCLUDING INDEXES INCLUDING STORAGE);
REVOKE ALL ON reviewed_vectors.memories FROM PUBLIC;
GRANT USAGE ON SCHEMA reviewed_vectors TO reviewed_collection_service;
GRANT SELECT, INSERT, UPDATE ON reviewed_vectors.memories TO reviewed_collection_service;
