"""Exercise SQL PREPARE without parameters, interruption, retry and a new snapshot."""
import contextlib
import tempfile
import threading

import duckdb
from hybrid import binary, observed, select_mode

assert __debug__ and duckdb.__version__ == "2.0.1"
with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp), duckdb.connect(
    config={"threads": 1, "allow_unsigned_extensions": True}
) as db:
    db.execute(f"LOAD '{binary}'; LOAD ducklake")
    db.execute("""ATTACH 'ducklake:demo.db' AS lake (DATA_PATH 'files/'); USE lake;
        CREATE SCHEMA sales;
        CREATE TABLE sales.events AS SELECT (i%400)::INTEGER AS k, (hash(i)%100000)::BIGINT AS amount
        FROM range(4800000) t(i)""")
    query = "SELECT k, SUM(amount) AS total FROM sales.events GROUP BY k ORDER BY k"
    for mode in ("grouped", "hybrid", "shared"):
        select_mode(db, mode, "trusted_instance")
        with db.cursor() as peer:
            select_mode(peer, mode, "trusted_instance")
            peer.execute("SET stacktakt_optimizer_scope='off'")
            expected, _ = observed(peer, query)
            _, preparing = observed(db, "PREPARE report AS " + query)
            # A one-shot timer can fire before execution starts or after it
            # finishes on fast runners. Interrupt until this attempt exits.
            ready = threading.Event()
            done = threading.Event()

            def cancel():
                ready.set()
                while not done.wait(0.0005):
                    db.interrupt()

            interrupter = threading.Thread(target=cancel)
            interrupter.start()
            ready.wait()
            try:
                db.execute("EXECUTE report").fetchall()
            except duckdb.InterruptException:
                pass
            else:
                raise AssertionError("execution was too fast to interrupt")
            finally:
                done.set()
                interrupter.join()
            answer, retry = observed(db, "EXECUTE report")
            assert answer == expected
            select_mode(peer, mode, "trusted_instance")
            filled, events = observed(peer, query)
            assert filled == expected and "fill" in events, (mode, events)
            again, hot = observed(peer, query)
            assert again == expected and any(e.endswith("hit") for e in hot)
            db.execute("DEALLOCATE report")
            _, warm_prepare = observed(db, "PREPARE report AS " + query)
            warm, warm_execute = observed(db, "EXECUTE report")
            assert warm == expected
            peer.execute("BEGIN; INSERT INTO sales.events VALUES (0, 19); COMMIT")
            peer.execute("SET stacktakt_optimizer_scope='off'")
            after, _ = observed(peer, query)
            actual, changed = observed(db, "EXECUTE report")
            assert actual == after and actual != expected
            db.execute("DEALLOCATE report")
            print(mode, preparing, retry, warm_prepare, warm_execute, changed, flush=True)
            assert not (preparing or retry or warm_prepare or warm_execute or changed)
            select_mode(peer, mode, "trusted_instance")
            fresh, trace = observed(peer, query)
            assert fresh == after and "fill" in trace
            peer.execute("INSERT INTO sales.events VALUES (1, 20)")
    print("PASS interrupted prepared read, retry, trusted peer, warm prepare and committed write")
