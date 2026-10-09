"""Demo execution, persisted object summaries and audit verification."""

import argparse
import json
import sys
from pathlib import Path

from .actions import ActionRegistry
from .aip_dispatcher import Dispatcher
from .demo import main as demo_main
from .ontology import Ontology


def main() -> None:
    if len(sys.argv) == 1 or sys.argv[1] == "demo":
        if len(sys.argv) > 1:
            sys.argv.pop(1)
        demo_main()
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["audit", "inspect"])
    parser.add_argument("--database", required=True, type=Path)
    arguments = parser.parse_args()
    if not arguments.database.is_file():
        parser.error("Database does not exist")
    with Ontology(arguments.database) as ontology:
        if arguments.command == "audit":
            result = {"verified_events": Dispatcher(ontology, ActionRegistry()).verify_audit()}
        else:
            result = {
                "objects": [
                    {"type": row[0], "count": row[1]}
                    for row in ontology.connection.execute(
                        "SELECT object_type,COUNT(*) FROM objects GROUP BY object_type ORDER BY object_type"
                    ).fetchall()
                ]
            }
        sys.stdout.write(json.dumps(result, indent=2) + "\n")
