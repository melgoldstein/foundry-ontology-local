"""Compare audited typed dispatch with an unaudited SQL baseline."""

import json
import platform
import statistics
import time
from pathlib import Path

from foundry_ontology_local.demo import InventoryItem, setup
from foundry_ontology_local.ontology import Ontology


def main():
    elapsed = {"typed_action_with_audit_us": [], "raw_sql_update_us": []}
    with Ontology() as ontology:
        dispatcher = setup(ontology)
        ontology.put("InventoryItem", InventoryItem(sku="A", available=1000, reserved=0))
        for revision in range(100):
            proposal = {
                "request_id": f"bench-{revision}",
                "action": "ReserveStock",
                "target_id": "A",
                "expected_revision": revision,
                "parameters": {"quantity": 1},
            }
            start = time.perf_counter_ns()
            dispatcher.execute(proposal, "benchmark")
            elapsed["typed_action_with_audit_us"].append((time.perf_counter_ns() - start) / 1000)
        ontology.connection.execute("CREATE TABLE baseline (quantity INTEGER)")
        ontology.connection.execute("INSERT INTO baseline VALUES (1000)")
        for _ in range(100):
            start = time.perf_counter_ns()
            ontology.connection.execute("UPDATE baseline SET quantity=quantity-1")
            elapsed["raw_sql_update_us"].append((time.perf_counter_ns() - start) / 1000)
        assert dispatcher.verify_audit() == 100
    Path("benchmarks/results.json").write_text(
        json.dumps(
            {
                "platform": platform.platform(),
                "iterations": 100,
                "median_us": {key: statistics.median(values) for key, values in elapsed.items()},
                "scope": "in-memory database; raw SQL omits validation, revisions, replay and audit",
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
