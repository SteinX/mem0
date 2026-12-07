"""Aggregate supersession markers in a disposable, offline PGVector stock_fixture."""
import argparse
import json
import time
from collections import Counter
from pathlib import Path

import psycopg

PAGE = (Path(__file__).with_name("page.sql")).read_text()


def report(socket, batch, cap, budget_ms):
    if not (1 <= batch <= 128 and 1 <= cap <= 10_000 and 1 <= budget_ms <= 3000):
        raise ValueError("limits outside the supported range")
    if not Path(socket).is_absolute() or "," in socket:
        raise ValueError("one absolute Unix socket directory is required")
    counts = Counter()
    pages = rows = 0
    status = "complete"
    with psycopg.connect(host=socket, dbname="stock_fixture", user="stock_reader",
                         connect_timeout=2, options="-c default_transaction_read_only=on") as db:
        start = time.monotonic()
        try:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            def deadline():
                remaining = int(budget_ms - (time.monotonic() - start) * 1000)
                if remaining < 1:
                    raise TimeoutError
                db.execute("SELECT set_config('statement_timeout', %s, true)", (str(remaining),))
            deadline()
            if db.execute("SELECT inet_server_addr() IS NULL AND current_database()='stock_fixture' "
                          "AND current_user='stock_reader'").fetchone() != (True,):
                raise ValueError("unexpected fixture connection")
            deadline()
            last = db.execute("SELECT id FROM public.memories ORDER BY id DESC LIMIT 1").fetchone()
            cursor = None
            while last:
                deadline()
                predicate = "id <= %s" if cursor is None else "id > %s AND id <= %s"
                limit = min(batch, cap - rows)
                params = (*last, limit) if cursor is None else (cursor, *last, limit)
                page = db.execute(PAGE.replace("{predicate}", predicate), params).fetchall()
                if (time.monotonic() - start) * 1000 >= budget_ms:
                    raise TimeoutError
                if not page:
                    raise RuntimeError("unexpected gap within snapshot")
                pages += 1
                rows += len(page)
                counts.update(label for _, label in page)
                cursor = page[-1][0]
                if cursor == last[0]:
                    break
                if rows == cap:
                    status = "row_cap"
                    break
        except (TimeoutError, psycopg.errors.QueryCanceled):
            status = "deadline"
        finally:
            db.rollback()
    return dict(status=status, rows=rows, pages=pages, counts=dict(counts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", required=True)
    parser.add_argument("--batch", type=int, default=32)
    parser.add_argument("--cap", type=int, default=1000)
    parser.add_argument("--budget-ms", type=int, default=1000)
    args = parser.parse_args()
    print(json.dumps(report(args.socket, args.batch, args.cap, args.budget_ms), sort_keys=True))
