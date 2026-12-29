import hashlib
import json
import subprocess
import sys

import duckdb
import pytest

from foundry_ontology_local.demo import setup
from foundry_ontology_local.ontology import Ontology
from foundry_ontology_local.refusals import ProposalRefused


def run(*arguments):
    return subprocess.run(
        [sys.executable, "-c", "from foundry_ontology_local.cli import main; main()", *arguments],
        capture_output=True,
        text=True,
    )


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def demo_file(tmp_path):
    database = tmp_path / "example.duckdb"
    completed = run("demo", "--database", str(database))
    assert completed.returncode == 0, completed.stderr
    return database


def test_installed_cli(demo_file):
    before = digest(demo_file)
    audit = run("audit", "--database", str(demo_file))
    assert audit.returncode == 0, audit.stderr
    assert json.loads(audit.stdout) == {"verified_events": 1}
    inspect = run("inspect", "--database", str(demo_file))
    assert inspect.returncode == 0, inspect.stderr
    assert json.loads(inspect.stdout)["objects"] == [{"type": "InventoryItem", "count": 1}]
    assert digest(demo_file) == before


def test_inspect_counts_refusals(demo_file):
    with Ontology(demo_file) as ontology:
        with pytest.raises(ProposalRefused):
            setup(ontology).execute({"action": "ReserveStock"}, "agent")
    inspect = run("inspect", "--database", str(demo_file))
    # The demo itself sends two requests that are refused.
    assert json.loads(inspect.stdout)["refusals"] == {
        "id_reused": 1,
        "invalid_proposal": 1,
        "stale_revision": 1,
    }


def test_inspect_reads_a_file_from_before_refusals_were_kept(demo_file):
    with duckdb.connect(str(demo_file)) as connection:
        connection.execute("DROP TABLE refusals")
    inspect = run("inspect", "--database", str(demo_file))
    assert json.loads(inspect.stdout)["refusals"] == {}


def test_audit_reports_a_changed_object_and_fails(demo_file):
    with duckdb.connect(str(demo_file)) as connection:
        connection.execute("DELETE FROM audit")
    audit = run("audit", "--database", str(demo_file))
    assert audit.returncode == 1
    assert "its log ends at 0" in audit.stderr
    assert "Traceback" not in audit.stderr


@pytest.mark.parametrize("command", ["audit", "inspect", "demo"])
@pytest.mark.parametrize("table", ["sales(amount INTEGER)", "audit(note VARCHAR)"])
def test_a_foreign_database_is_refused_and_not_touched(tmp_path, command, table):
    foreign = tmp_path / "warehouse.duckdb"
    with duckdb.connect(str(foreign)) as connection:
        connection.execute(f"CREATE TABLE {table}")
    before = digest(foreign)
    completed = run(command, "--database", str(foreign))
    assert completed.returncode == 2
    assert "not created by foundry-ontology-local" in completed.stderr
    assert "Traceback" not in completed.stderr
    assert digest(foreign) == before
    assert [path.name for path in tmp_path.iterdir()] == ["warehouse.duckdb"]


@pytest.mark.parametrize("command", ["audit", "inspect"])
def test_a_mistyped_file_name_is_an_error_and_creates_nothing(tmp_path, command):
    completed = run(command, "--database", str(tmp_path / "typo.duckdb"))
    assert completed.returncode == 2
    assert "typo.duckdb" in completed.stderr
    assert "Traceback" not in completed.stderr
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("command", [["demo"], ["serve", "--actor", "alice"]])
def test_a_missing_folder_gives_a_short_message(tmp_path, command):
    completed = run(*command, "--database", str(tmp_path / "typo" / "demo.duckdb"))
    assert completed.returncode == 2
    assert "There is no folder" in completed.stderr
    assert "Traceback" not in completed.stderr
    assert list(tmp_path.iterdir()) == []


def test_serve_refuses_a_foreign_database_too(tmp_path):
    foreign = tmp_path / "warehouse.duckdb"
    with duckdb.connect(str(foreign)) as connection:
        connection.execute("CREATE TABLE sales(amount INTEGER)")
    before = digest(foreign)
    completed = run("serve", "--database", str(foreign), "--actor", "alice")
    assert completed.returncode == 2
    assert digest(foreign) == before


def test_serve_without_the_extra_says_what_to_install(tmp_path):
    program = (
        "import sys; sys.modules['mcp'] = None; from foundry_ontology_local.cli import main; main()"
    )
    arguments = ["serve", "--database", str(tmp_path / "x.duckdb"), "--actor", "alice"]
    completed = subprocess.run(
        [sys.executable, "-c", program, *arguments], capture_output=True, text=True
    )
    assert completed.returncode == 2
    assert "python -m pip install -e '.[mcp]'" in completed.stderr
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("command", ["audit", "inspect", "demo"])
def test_a_file_that_is_no_database_gives_a_short_message(tmp_path, command):
    notes = tmp_path / "notes.txt"
    notes.write_text("hello " * 500)
    completed = run(command, "--database", str(notes))
    assert completed.returncode == 2
    assert "not a valid DuckDB database" in completed.stderr
    assert "Traceback" not in completed.stderr
