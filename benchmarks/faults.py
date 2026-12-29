"""Give three ways of writing the same faults and count the wrong results.

plain SQL    the agent's tool runs one UPDATE and then one INSERT into a log
transaction  the same two statements in one transaction that also checks the stock
this library one ReserveStock action

Every setup gets the same script. No model takes part. In each case the agents
want to reserve parts of an item with 12 pieces, and an agent that gets no
answer sends the same request again. In the case "new ID" it breaks that rule,
and then this library cannot help either.

Run: python benchmarks/faults.py      writes benchmarks/faults.json
"""

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from importlib.metadata import version
from pathlib import Path

import duckdb

from foundry_ontology_local import ProposalRefused
from foundry_ontology_local.demo import InventoryItem, setup
from foundry_ontology_local.ontology import Ontology

STOCK = 12
CRASHED = 9


class PlainSql:
    """What an agent does with a tool that runs any SQL statement."""

    busy = duckdb.TransactionException

    def __init__(self, database):
        self.connection = duckdb.connect(str(database))
        self.connection.execute("CREATE TABLE IF NOT EXISTS stock (sku TEXT, available INT)")
        self.connection.execute("CREATE TABLE IF NOT EXISTS log (sku TEXT, quantity INT)")

    def add(self, sku):
        self.connection.execute("INSERT INTO stock VALUES (?,?)", [sku, STOCK])

    def read(self, sku):
        """Return the stock and the revision. A plain table has no revision."""
        query = "SELECT available FROM stock WHERE sku=?"
        return self.connection.execute(query, [sku]).fetchone()[0], None

    def reserve(self, sku, quantity, request_id, revision):
        self.connection.execute(
            "UPDATE stock SET available=available-? WHERE sku=?", [quantity, sku]
        )
        self.connection.execute("INSERT INTO log VALUES (?,?)", [sku, quantity])
        return True

    def logged(self, sku):
        query = "SELECT quantity FROM log WHERE sku=?"
        return [row[0] for row in self.connection.execute(query, [sku]).fetchall()]

    def close(self):
        self.connection.close()


class SqlTransaction(PlainSql):
    """The same table, used with more care."""

    def reserve(self, sku, quantity, request_id, revision):
        self.connection.execute("BEGIN")
        changed = self.connection.execute(
            "UPDATE stock SET available=available-? WHERE sku=? AND available>=? RETURNING sku",
            [quantity, sku, quantity],
        ).fetchall()
        if changed:
            self.connection.execute("INSERT INTO log VALUES (?,?)", [sku, quantity])
        self.connection.execute("COMMIT")
        return bool(changed)


class ThisLibrary:
    busy = ProposalRefused  # a raw DuckDB error would be a fault of the package

    def __init__(self, database):
        self.ontology = Ontology(database)
        self.dispatcher = setup(self.ontology)

    @property
    def connection(self):
        return self.ontology.connection

    @connection.setter
    def connection(self, value):
        self.ontology.connection = value

    def add(self, sku):
        self.ontology.put("InventoryItem", InventoryItem(sku=sku, available=STOCK, reserved=0))

    def read(self, sku):
        item, revision = self.ontology.get("InventoryItem", sku)
        return item.available, revision

    def reserve(self, sku, quantity, request_id, revision):
        request = {
            "request_id": request_id,
            "action": "ReserveStock",
            "target_id": sku,
            "expected_revision": revision,
            "parameters": {"quantity": quantity},
        }
        try:
            self.dispatcher.execute(request, "agent")
            return True
        except ProposalRefused as refusal:
            if refusal.code == "busy":
                raise
            return False

    def logged(self, sku):
        self.dispatcher.verify_audit()
        rows = self.connection.execute("SELECT receipt FROM audit").fetchall()
        receipts = [json.loads(row[0]) for row in rows]
        return [item["parameters"]["quantity"] for item in receipts if item["target_id"] == sku]

    def close(self):
        self.ontology.close()


SETUPS = {"plain SQL": PlainSql, "transaction": SqlTransaction, "this library": ThisLibrary}


def keep_trying(setup_, *request):
    """Send the same request until no other connection is in the way. Count the collisions."""
    collisions = 0
    while True:
        try:
            setup_.reserve(*request)
            return collisions
        except setup_.busy:
            collisions += 1
            try:
                setup_.connection.execute("ROLLBACK")
            except duckdb.TransactionException:
                pass


def is_right(setup_, sku, expected_log):
    """The log holds exactly the expected reservations, and the stock agrees with it."""
    return setup_.logged(sku) == expected_log and setup_.read(sku)[0] == STOCK - sum(expected_log)


def lost_answer(kind, folder, trials):
    """The answer gets lost, so the agent sends the same request again. It wanted 3 pieces."""
    setup_, wrong = kind(folder / "lost.duckdb"), 0
    for trial in range(trials):
        sku = f"item-{trial}"
        setup_.add(sku)
        _, revision = setup_.read(sku)
        for _ in range(2):
            setup_.reserve(sku, 3, sku, revision)
        wrong += not is_right(setup_, sku, [3])
    setup_.close()
    return {"wrong": wrong, "cases": trials}


def new_id(kind, folder, trials):
    """The answer gets lost, but the agent reads again and makes up a new request ID."""
    setup_, wrong = kind(folder / "new.duckdb"), 0
    for trial in range(trials):
        sku = f"item-{trial}"
        setup_.add(sku)
        for attempt in range(2):
            _, revision = setup_.read(sku)
            setup_.reserve(sku, 3, f"{sku}-{attempt}", revision)
        wrong += not is_right(setup_, sku, [3])
    setup_.close()
    return {"wrong": wrong, "cases": trials}


def old_number(kind, folder, trials):
    """Two agents read 12. One reserves 8, then the other reserves 8 from its old number."""
    setup_, wrong = kind(folder / "old.duckdb"), 0
    for trial in range(trials):
        sku = f"item-{trial}"
        setup_.add(sku)
        _, revision = setup_.read(sku)
        for agent in "ab":
            setup_.reserve(sku, 8, f"{sku}-{agent}", revision)
        wrong += not is_right(setup_, sku, [8])
    setup_.close()
    return {"wrong": wrong, "cases": trials}


def same_moment(kind, folder, trials):
    """As above, but both agents write in the same moment over two connections."""
    database = folder / "moment.duckdb"
    agents, wrong, collisions = [kind(database), kind(database)], 0, 0
    for trial in range(trials):
        sku = f"item-{trial}"
        agents[0].add(sku)
        gate = threading.Barrier(2)

        def act(agent, name):
            _, revision = agent.read(sku)
            gate.wait()
            return keep_trying(agent, sku, 8, f"{sku}-{name}", revision)

        with ThreadPoolExecutor(2) as pool:
            collisions += sum(pool.map(act, agents, "ab"))
        wrong += not is_right(agents[0], sku, [8])
    for agent in agents:
        agent.close()
    return {"wrong": wrong, "cases": trials, "collisions": collisions}


class CrashBefore:
    """Pass SQL through, but end the whole process before statement number `point`."""

    def __init__(self, connection, point):
        self.connection, self.left = connection, point

    def execute(self, *statement):
        self.step()
        return self.connection.execute(*statement)

    def step(self):
        if self.left == 0:
            os._exit(CRASHED)
        self.left -= 1


def crash_child(name, database, point):
    setup_ = SETUPS[name](database)
    _, revision = setup_.read("item")
    setup_.connection = crash = CrashBefore(setup_.connection, point)
    setup_.reserve("item", 3, "r1", revision)
    crash.step()  # the last point: everything is saved, but the answer never arrives


def crash(kind, folder, trials):
    """The process dies before each statement in turn. After a restart the agent tries again."""
    name = next(name for name, value in SETUPS.items() if value is kind)
    wrong = 0
    for point in range(100):
        database = folder / f"crash-{point}.duckdb"
        setup_ = kind(database)
        setup_.add("item")
        _, revision = setup_.read("item")
        setup_.close()
        command = [sys.executable, __file__, "--child", name, str(database), str(point)]
        code = subprocess.run(command).returncode
        if code == 0:  # there was no statement left to crash before
            return {"wrong": wrong, "cases": point}
        if code != CRASHED:
            raise RuntimeError(f"The child process failed with code {code}")
        setup_ = kind(database)
        setup_.reserve("item", 3, "r1", revision)
        wrong += not is_right(setup_, "item", [3])
        setup_.close()
    raise RuntimeError("The action never ended")


FAULTS = {
    "lost answer": lost_answer,
    "new ID": new_id,
    "crash": crash,
    "same moment": same_moment,
    "old number": old_number,
}


def measure(trials):
    results = {}
    for fault, run in FAULTS.items():
        results[fault] = {}
        for name, kind in SETUPS.items():
            with tempfile.TemporaryDirectory() as folder:
                found = run(kind, Path(folder), trials)
            results[fault][name] = found
            print(f"{fault:12} {name:13} {found['wrong']} of {found['cases']} wrong", flush=True)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--trials", type=int, default=100)
    parser.add_argument("--child", nargs=3, help=argparse.SUPPRESS)
    arguments = parser.parse_args()
    if arguments.child:
        name, database, point = arguments.child
        crash_child(name, database, int(point))
        return
    results = measure(arguments.trials)
    record = {
        "measured_on": date.today().isoformat(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "duckdb": version("duckdb"),
        "pydantic": version("pydantic"),
        "results": results,
    }
    target = Path(__file__).with_name("faults.json")
    target.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
