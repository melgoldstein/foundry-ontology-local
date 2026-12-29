"""Run the demo, look into a database, check its audit log, or serve it over MCP."""

import argparse
import json
import sys
from pathlib import Path

import duckdb

from .actions import ActionRegistry
from .aip_dispatcher import AuditError, Dispatcher
from .demo import open_demo, run_demo
from .ontology import Ontology


def main() -> None:
    parser = argparse.ArgumentParser(prog="ontology-local", description=__doc__)
    commands = parser.add_subparsers(dest="command")
    demo = commands.add_parser("demo", help="reserve invented stock (the default)")
    demo.add_argument("--database", type=Path, help="keep the result in this file")
    audit = commands.add_parser("audit", help="check the log and compare it with the objects")
    audit.add_argument("--database", type=Path, required=True)
    inspect = commands.add_parser("inspect", help="count the objects and the refused proposals")
    inspect.add_argument("--database", type=Path, required=True)
    server = commands.add_parser("serve", help="offer the demo stock to one MCP client over stdio")
    server.add_argument("--database", type=Path, required=True)
    server.add_argument("--actor", required=True, help="who acts in this session")
    arguments = parser.parse_args()
    command = arguments.command or "demo"
    database = getattr(arguments, "database", None)
    if database and not database.absolute().parent.is_dir():
        parser.error(f"There is no folder {database.parent}")

    if command in ("audit", "inspect") or (database and database.exists()):
        # Read-only first: a wrong file name must never add tables to another database.
        try:
            with Ontology(database, read_only=True) as ontology:
                if command == "audit":
                    dispatcher = Dispatcher(ontology, ActionRegistry())
                    show({"verified_events": dispatcher.verify_audit()})
                elif command == "inspect":
                    show(summary(ontology))
        except AuditError as error:
            sys.exit(str(error))
        except (duckdb.Error, ValueError) as error:
            parser.error(str(error))
    if command == "demo":
        run_demo(database or ":memory:")
    elif command == "serve":
        try:
            from .mcp_server import serve
        except ModuleNotFoundError:
            parser.error(
                "serve needs MCP. In the project folder: python -m pip install -e '.[mcp]'"
            )
        with Ontology(database) as ontology:
            serve(open_demo(ontology), arguments.actor)


def summary(ontology: Ontology) -> dict[str, object]:
    query = ontology.connection.execute
    objects = query(
        "SELECT object_type,COUNT(*) FROM objects GROUP BY object_type ORDER BY object_type"
    ).fetchall()
    try:
        refusals = query(
            "SELECT code,COUNT(*) FROM refusals GROUP BY code ORDER BY code"
        ).fetchall()
    except duckdb.CatalogException:  # the file is older than this table
        refusals = []
    return {
        "objects": [{"type": name, "count": count} for name, count in objects],
        "refusals": dict(refusals),
    }


def show(result: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
