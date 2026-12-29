"""Time one checked action against one bare SQL update.

The bare update has no checks, no log and no protection against repeats. The
difference is the price of those guards, not a race between equals.

Run: python benchmarks/bench_actions.py      writes benchmarks/results.json
"""

import json
import os
import platform
import statistics
import tempfile
import time
from datetime import date
from importlib.metadata import version
from pathlib import Path

from foundry_ontology_local.demo import InventoryItem, setup
from foundry_ontology_local.ontology import Ontology

OPERATIONS = 300


def timed(call, *arguments):
    start = time.perf_counter_ns()
    call(*arguments)
    return (time.perf_counter_ns() - start) / 1_000_000


def summary(milliseconds):
    return {
        "median_ms": round(statistics.median(milliseconds), 2),
        "p95_ms": round(statistics.quantiles(milliseconds, n=20)[-1], 2),
    }


def measure(database):
    with Ontology(database) as ontology:
        dispatcher = setup(ontology)
        ontology.put("InventoryItem", InventoryItem(sku="A", available=OPERATIONS, reserved=0))
        actions = []
        for revision in range(OPERATIONS):
            proposal = {
                "request_id": f"bench-{revision}",
                "action": "ReserveStock",
                "target_id": "A",
                "expected_revision": revision,
                "parameters": {"quantity": 1},
            }
            actions.append(timed(dispatcher.execute, proposal, "benchmark"))
        assert dispatcher.verify_audit() == OPERATIONS

        run_sql = ontology.connection.execute
        run_sql("CREATE TABLE baseline (quantity INTEGER)")
        run_sql("INSERT INTO baseline VALUES (?)", [OPERATIONS])
        updates = [
            timed(run_sql, "UPDATE baseline SET quantity=quantity-1") for _ in range(OPERATIONS)
        ]
    return {"checked action": summary(actions), "bare SQL update": summary(updates)}


def main():
    with tempfile.TemporaryDirectory() as folder:
        results = {
            "file on disk": measure(Path(folder) / "bench.duckdb"),
            "in memory": measure(":memory:"),
        }
    record = {
        "measured_on": date.today().isoformat(),
        "platform": platform.platform(),
        "processors": os.cpu_count(),
        "python": platform.python_version(),
        "duckdb": version("duckdb"),
        "pydantic": version("pydantic"),
        "operations": OPERATIONS,
        "results": results,
    }
    text = json.dumps(record, indent=2) + "\n"
    Path(__file__).with_name("results.json").write_text(text, encoding="utf-8", newline="\n")
    print(text, end="")


if __name__ == "__main__":
    main()
