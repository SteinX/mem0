"""Reject unsafe ordinary identities using PostgreSQL's effective privilege checks."""
from fastapi import HTTPException

def require_reader_isolation(conn, logins):
    if len(logins) != 3 or not all(isinstance(name, str) and name for name in logins):
        raise HTTPException(503, "Ordinary login inventory incomplete")
    result = conn.execute("""
        WITH ordinary AS (
            SELECT oid FROM pg_catalog.pg_roles
            WHERE rolcanlogin AND rolname = ANY(%s)
        ), reachable AS (
            SELECT DISTINCT r.* FROM ordinary o JOIN pg_catalog.pg_roles r
            ON pg_catalog.pg_has_role(o.oid,r.oid,'SET')
        )
        SELECT (SELECT count(*) FROM ordinary) = %s AND NOT EXISTS (
            SELECT FROM reachable r
            WHERE r.rolsuper OR r.rolcreaterole OR r.rolreplication
            OR pg_catalog.has_any_column_privilege(r.oid,'reviewed_store.reviewed','SELECT')
            OR pg_catalog.has_any_column_privilege(r.oid,'reviewed_vectors.memories','SELECT')
        )
    """, (list(logins), len(set(logins)))).fetchone()
    if result != (True,):
        raise HTTPException(503, "Ordinary login has unsafe reviewed privileges")
