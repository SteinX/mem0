"""Run against a fresh disposable stock_fixture database in the PG17 integration job."""
import importlib.util
import os
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

pytestmark = pytest.mark.skipif(os.getenv("REVIEWED_DISPOSABLE_TEST") != "1", reason="disposable PG17 required")
module = Path(__file__).resolve().parents[3] / "scripts/stock_inventory/report.py"
spec = importlib.util.spec_from_file_location("stock_inventory", module)
stock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stock)


def test_offline_inventory():
    socket = os.environ["PGHOST"]
    assert Path(socket).is_absolute() and "," not in socket
    with psycopg.connect(host=socket, dbname="stock_fixture", autocommit=True) as owner:
        assert owner.execute("SELECT inet_server_addr() IS NULL AND current_database()='stock_fixture'").fetchone() == (True,)
        assert owner.info.server_version // 10000 == 17
        owner.execute("CREATE EXTENSION vector VERSION '0.8.6'")
        owner.execute("CREATE TABLE public.memories (id UUID PRIMARY KEY, vector vector(3), payload JSONB)")
        owner.execute("CREATE ROLE stock_reader LOGIN")
        owner.execute("GRANT SELECT ON public.memories TO stock_reader")
        uid = lambda i: str(UUID(int=i))
        markers = [uid(12), uid(3), uid(12), "new", uid(5), None, False, 0, [], {}, "", None]
        for i, marker in enumerate(markers, 1):
            payload = {"user_id": "synthetic-a" if i != 12 else "synthetic-b", "data": "fixture"}
            if i != 12:
                payload["superseded_by"] = marker
            owner.execute("INSERT INTO memories VALUES (%s,'[1,0,0]',%s)", (uid(i), Jsonb(payload)))
        before = owner.execute("SELECT id,xmin FROM memories ORDER BY id").fetchall()
        for batch in (1, 5):
            result = stock.report(socket, batch, 12, 3000)
            assert result == dict(status="complete", rows=12, pages=(12+batch-1)//batch,
                                  counts=dict(target_present_unverified=2, chain_hold=1,
                                              unresolved_hold=2, no_truthy_marker=7))
        partial = stock.report(socket, 2, 3, 3000)
        assert partial["status"] == "row_cap" and partial["rows"] == 3
        assert partial["counts"] == {"target_present_unverified": 2, "chain_hold": 1}
        with owner.transaction():
            owner.execute("LOCK public.memories IN ACCESS EXCLUSIVE MODE")
            assert stock.report(socket, 2, 12, 75) == dict(status="deadline", rows=0, pages=0, counts={})
        assert owner.execute("SELECT id,xmin FROM memories ORDER BY id").fetchall() == before
