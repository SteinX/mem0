"""Explicit operator command. Use libpq credentials for the vector-store owner."""
import hashlib
import os
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent
FILES = ("vector_001.sql", "vector_002.sql", "vector_003.sql", "vector_004.sql",
         "vector_005.sql", "vector_006.sql", "vector_007.sql", "vector_008.sql")


def apply(connection, *, vector_db, app_db, cluster):
    if not vector_db or not app_db or vector_db == app_db or not cluster.isdecimal():
        raise ValueError("separate application and vector databases and a cluster pin are required")
    scripts = [(name, (ROOT / name).read_bytes()) for name in FILES]
    manifest = [(name, hashlib.sha256(body).hexdigest()) for name, body in scripts]
    with connection.transaction():
        connection.execute("set local search_path=pg_catalog")
        actual = connection.execute(
            "select current_database(),system_identifier::text from pg_control_system()"
        ).fetchone()
        if actual != (vector_db, cluster):
            raise ValueError("incorrect database or cluster")
        connection.execute("select pg_advisory_xact_lock(1600943811, 1)")
        owner = connection.execute(
            "select c.relowner::regrole::text=current_user from pg_class c "
            "where c.oid=to_regclass('public.memories')"
        ).fetchone()
        limited = connection.execute(
            "select not (rolsuper or rolcreaterole or rolcreatedb or rolreplication or rolbypassrls) "
            "and not has_database_privilege(oid,current_database(),'CREATE') "
            "and not has_schema_privilege(oid,'public','CREATE') from pg_roles where rolname='reviewed_runtime'"
        ).fetchone()
        if owner != (True,) or limited != (True,):
            raise ValueError("vector collection owner and restricted runtime role required")
        existing = connection.execute("select to_regnamespace('reviewed_store')").fetchone()[0]
        if existing:
            stored = connection.execute("select file,sha256 from reviewed_store.schema_migrations order by file").fetchall()
            if not stored or stored != manifest[:len(stored)]:
                raise ValueError("unrecognized migration history")
            if stored == manifest:
                return "verified"
        else:
            stored = []
        for _, body in scripts[len(stored):]:
            connection.execute(body.decode("utf-8"))
        if not stored:
            connection.execute("create table reviewed_store.schema_migrations(file text primary key, sha256 text not null)")
        with connection.cursor() as cursor:
            cursor.executemany("insert into reviewed_store.schema_migrations values(%s,%s)", manifest[len(stored):])
        return "applied"


if __name__ == "__main__":
    with psycopg.connect(dbname=os.environ["POSTGRES_DB"]) as connection:
        print(apply(connection, vector_db=os.environ["POSTGRES_DB"], app_db=os.environ["APP_DB_NAME"],
                    cluster=os.environ["MEM0_REVIEWED_CLUSTER_ID"]))
