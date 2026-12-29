"""Remove one guard at a time and check that a test notices.

Each breakage runs in its own copy of the project, so your files stay as they are.
Run: python tests/break_guards.py [--jobs 4]      (needs the extras "dev" and "mcp")
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DISPATCHER, ONTOLOGY = "aip_dispatcher.py", "ontology.py"
CLI, MCP = "cli.py", "mcp_server.py"

# What is broken, in which file, and the text to replace.
BREAKAGES = [
    # The transaction
    (
        "no transaction at all",
        ONTOLOGY,
        {
            'self.connection.execute("BEGIN TRANSACTION")': "pass",
            'self.connection.execute("COMMIT")': "pass",
            'self.connection.execute("ROLLBACK")': "pass",
        },
    ),
    ("a failure is committed", ONTOLOGY, {'execute("ROLLBACK")': 'execute("COMMIT")'}),
    ("Ctrl+C is not rolled back", ONTOLOGY, {"except BaseException:": "except Exception:"}),
    ("an action may start another", ONTOLOGY, {"if self.in_transaction:": "if False:"}),
    (
        "no lock around a transaction",
        ONTOLOGY,
        {
            "        with self.lock:\n            if self.in_tr": "        if True:\n            if self.in_tr"
        },
    ),
    (
        "no lock around put",
        ONTOLOGY,
        {
            '        with self.lock:\n            self.connection.execute(\n                "INSERT INTO objects': '        if True:\n            self.connection.execute(\n                "INSERT INTO objects'
        },
    ),
    ("no lock around a kept refusal", DISPATCHER, {"with self.ontology.lock:": "if True:"}),
    # A repeated request
    (
        "only the newest receipt is found again",
        DISPATCHER,
        {
            'audit WHERE request_id=?"': 'audit WHERE request_id=? AND sequence=(SELECT MAX(sequence) FROM audit)"'
        },
    ),
    (
        "a repeat returns the live object",
        DISPATCHER,
        {
            "return json.loads(existing[1])": "return json.loads(existing[1]) | {'after': json.loads(self.ontology.read('InventoryItem', proposal.target_id)[0])}"
        },
    ),
    # Checks before an action runs
    (
        "revision not checked",
        DISPATCHER,
        {"if revision != proposal.expected_revision:": "if False:"},
    ),
    ("used ID accepts other requests", DISPATCHER, {"if existing[0] != fingerprint:": "if False:"}),
    ("actor not part of the request", DISPATCHER, {'"actor": actor}).enc': '"actor": ""}).enc'}),
    ("empty actor accepted", DISPATCHER, {"if not actor.strip():": "if False:"}),
    (
        "action may rename its object",
        DISPATCHER,
        {"if getattr(updated, key) != target_id:": "if False:"},
    ),
    (
        "result of an action not checked",
        DISPATCHER,
        {"after = encode(model, updated)": "after = updated.model_dump_json()"},
    ),
    (
        "collision shown as a DuckDB error",
        DISPATCHER,
        {
            "except (duckdb.TransactionException, duckdb.ConstraintException)": "except ZeroDivisionError"
        },
    ),
    (
        "conflict on update shown as an error",
        DISPATCHER,
        {
            "except (duckdb.TransactionException, duckdb.ConstraintException)": "except duckdb.ConstraintException"
        },
    ),
    (
        "infinite parameter accepted",
        DISPATCHER,
        {"            canonical(logged_parameters)  # refuses an infinite number\n": ""},
    ),
    (
        "refused proposals not kept",
        DISPATCHER,
        {"self.keep_refusal(proposal, actor, refusal)": "pass"},
    ),
    # The audit
    (
        "audit: hash without its parent",
        DISPATCHER,
        {"(previous_hash + fingerprint + receipt)": "(fingerprint + receipt)"},
    ),
    ("audit: order not checked", DISPATCHER, {"sequence != expected\n": "False\n"}),
    ("audit: parent not checked", DISPATCHER, {"or parent != previous_hash\n": "\n"}),
    ("audit: receipts not linked", DISPATCHER, {"            previous_hash = event_hash\n": ""}),
    (
        "audit: request ID not checked",
        DISPATCHER,
        {'or request_id != receipt["request_id"]\n': "\n"},
    ),
    (
        "audit: object state not compared",
        DISPATCHER,
        {'elif last and differ(load(body), last["after"]):': "elif False:"},
    ),
    (
        "audit: hash of the parsed receipt",
        DISPATCHER,
        {"fingerprint, text)": "fingerprint, canonical(receipt))"},
    ),
    (
        "audit: equal keys in an object",
        DISPATCHER,
        {"differ(load(body)": "differ(json.loads(body)"},
    ),
    (
        "audit: equal keys before an action",
        DISPATCHER,
        {'"before": load(before)': '"before": json.loads(before)'},
    ),
    (
        "audit: 1 and true are equal",
        DISPATCHER,
        {"json.dumps(one, sort_keys=True) != json.dumps(other, sort_keys=True)": "one != other"},
    ),
    ("audit: object revision not compared", DISPATCHER, {"if revision != logged:": "if False:"}),
    (
        "audit: missing object not reported",
        DISPATCHER,
        {" for identity in latest]": " for identity in ()]"},
    ),
    (
        "audit: gap between receipts",
        DISPATCHER,
        {'if receipt["revision"] != logged + 1 or (': "if False or ("},
    ),
    (
        "audit: gap before the first receipt",
        DISPATCHER,
        {
            'if receipt["revision"] != logged + 1 or (': 'if earlier and receipt["revision"] != logged + 1 or ('
        },
    ),
    (
        "audit: change between receipts",
        DISPATCHER,
        {'earlier and differ(receipt["before"], earlier["after"])': "False"},
    ),
    # Storage
    (
        "changed object schema accepted",
        ONTOLOGY,
        {"if existing and comparable(": "if False and comparable("},
    ),
    (
        "changed primary key accepted",
        ONTOLOGY,
        {'"primary_key": primary_key}': '"primary_key": ""}'},
    ),
    (
        "changed link types accepted",
        ONTOLOGY,
        {"existing != (link.source_type, link.target_type):": "False:"},
    ),
    (
        "link source not checked",
        ONTOLOGY,
        {"            self.get(specification.source_type, source)\n": ""},
    ),
    (
        "links of another type returned",
        ONTOLOGY,
        {"WHERE link_type=? AND source_id=?": "WHERE ?<>'' AND source_id=?"},
    ),
    (
        "an action replaces another one",
        "actions.py",
        {"if specification.name in self.specifications:": "if False:"},
    ),
    (
        "empty or numeric keys accepted",
        ONTOLOGY,
        {"if not isinstance(identifier, str) or not identifier:": "if False:"},
    ),
    ("changed values accepted", ONTOLOGY, {"if restored == instance:": "if True:"}),
    (
        "a model that drops fields accepted",
        ONTOLOGY,
        {' and "properties" not in schema:': ":"},
    ),
    ("any pattern accepted", ONTOLOGY, {"startswith(DECIMAL_PATTERN)": "startswith('^')"}),
    ("other classes accepted", ONTOLOGY, {"if type(instance) is not model:": "if False:"}),
    # The commands
    ("audit command checks nothing", CLI, {"dispatcher.verify_audit()": "1"}),
    ("audit opens the file for writing", CLI, {"read_only=True": "read_only=False"}),
    ("audit creates a missing file", CLI, {"read_only=True": "read_only=database.exists()"}),
    ("foreign files accepted", ONTOLOGY, {"if not OWN_COLUMNS <= set(columns):": "if False:"}),
    # The MCP server
    (
        "the client may name the actor",
        MCP,
        {
            'dispatcher.execute({"action": name, **sent}, actor)': "dispatcher.execute({\"action\": name, **sent}, str(sent.pop('actor', actor)))"
        },
    ),
    ("a tool may run another action", MCP, {'if "action" in sent:': "if False:"}),
    (
        "a call for another action not kept",
        MCP,
        {"dispatcher.keep_refusal(sent, actor, refusal)": "pass"},
    ),
    ("an action is called read-only", MCP, {"read_only_hint=False": "read_only_hint=True"}),
    (
        "errors show their text",
        MCP,
        {
            '"The server failed."': "str(sys.exc_info()[1])",
            "import re\n": "import re\nimport sys\n",
        },
    ),
]


def run_tests(source: str = "", changes: dict[str, str] | None = None) -> tuple[bool, str]:
    """Copy the project, change one file and run the tests. Return (passed, first failure)."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        copy = Path(folder) / "project"
        copy.mkdir()
        folders = ("src", "tests", "benchmarks", "examples", "docs")
        for name in (*folders, "pyproject.toml", "README.md"):
            path = ROOT / name
            if path.is_dir():
                shutil.copytree(path, copy / name, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy(path, copy / name)
        if changes:
            target = copy / "src" / "foundry_ontology_local" / source
            text = target.read_text(encoding="utf-8")
            for old, new in changes.items():
                if old not in text:
                    raise SystemExit(f"{source} no longer holds this text, update me: {old!r}")
                text = text.replace(old, new)
            target.write_text(text, encoding="utf-8", newline="\n")
        environment = os.environ | {"PYTHONPATH": str(copy / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
        command = [sys.executable, "-m", "pytest", "-x", "-q", "--tb=no", "-p", "no:cacheprovider"]
        try:
            done = subprocess.run(
                command, cwd=copy, env=environment, capture_output=True, text=True, timeout=300
            )
        except subprocess.TimeoutExpired:
            return False, "the tests hang"
        found = re.search(r"^(?:FAILED|ERROR) \S*?(\w+\.py(?:::\w+)?)", done.stdout, re.MULTILINE)
        return done.returncode == 0, found.group(1) if found else done.stdout[-300:]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--jobs", type=int, default=4)
    jobs = parser.parse_args().jobs
    passed, output = run_tests()
    if not passed:
        raise SystemExit(f"The tests must pass before anything is broken: {output}")
    unnoticed = 0
    with ThreadPoolExecutor(jobs) as pool:
        results = pool.map(lambda item: run_tests(item[1], item[2]), BREAKAGES)
        for (name, _, _), (passed, test) in zip(BREAKAGES, results):
            unnoticed += passed
            print(f"{'NOT NOTICED' if passed else 'noticed':12} {name:36} {'' if passed else test}")
    print(f"{len(BREAKAGES) - unnoticed} of {len(BREAKAGES)} breakages noticed")
    raise SystemExit(1 if unnoticed else 0)


if __name__ == "__main__":
    main()
