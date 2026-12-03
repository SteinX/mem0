"""Run only against an explicitly provisioned disposable CI database."""
import importlib.util
import os
from pathlib import Path

import psycopg
import pytest


def test_reviewed_migration():
    if os.environ.get("REVIEWED_DISPOSABLE_TEST") != "1":
        pytest.skip("requires isolated reviewed migration database")
    spec = importlib.util.spec_from_file_location(
        "migration", Path(__file__).resolve().parents[2] / "migrations/reviewed/apply.py"
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with psycopg.connect(dbname="reviewed_vector_ci", autocommit=True) as conn:
        assert conn.info.host.startswith("/") and conn.info.dbname == "reviewed_vector_ci"
        assert 170000 <= conn.info.server_version < 180000
        conn.execute("create extension vector version '0.8.6'")
        conn.execute("create role reviewed_runtime nologin")
        conn.execute("create role reviewed_collection_service login")
        conn.execute("create table public.memories (id uuid primary key, vector vector(3), payload jsonb)")
        conn.execute("""insert into public.memories values(gen_random_uuid(), '[1,0,0]', '{"data":"fixture"}')""")
        def snapshot():
            return conn.execute("select xmin::text, id, vector::text, payload from public.memories").fetchall()
        old = snapshot()
        cluster = conn.execute("select system_identifier::text from pg_control_system()").fetchone()[0]
        args = dict(vector_db=conn.info.dbname, app_db="reviewed_app_ci", cluster=cluster)
        assert migration.apply(conn, **args) == "applied"
        assert migration.apply(conn, **args) == "verified"
        assert snapshot() == old
        assert not conn.execute("select has_schema_privilege('reviewed_runtime','reviewed_store','create')").fetchone()[0]
        assert not conn.execute("select has_table_privilege('reviewed_runtime','reviewed_store.reviewed_credential','insert')").fetchone()[0]
        assert not conn.execute("select has_table_privilege('reviewed_runtime','reviewed_store.reader_binding','insert')").fetchone()[0]
        assert not conn.execute("select has_table_privilege('reviewed_runtime','reviewed_store.reader_binding','update')").fetchone()[0]
        assert conn.execute("select * from reviewed_store.current_reader(gen_random_uuid(),decode('00','hex'))").fetchall()==[]
        with psycopg.connect(dbname=args["app_db"], autocommit=True) as other:
            with pytest.raises(ValueError, match="incorrect database"):
                migration.apply(other, **args)
            assert other.execute("select to_regnamespace('reviewed_store')").fetchone() == (None,)
