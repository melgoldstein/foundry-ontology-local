"""The README and docs/LIMITS.md must show what the project really does."""

import json
import re
import subprocess
import sys
from pathlib import Path

import break_guards
import pytest

from foundry_ontology_local.demo import run_demo
from foundry_ontology_local.refusals import NEXT_STEP

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
LIMITS = (ROOT / "docs" / "LIMITS.md").read_text(encoding="utf-8")


def stored(name):
    return json.loads((ROOT / "benchmarks" / name).read_text(encoding="utf-8"))


def test_the_console_block_is_the_real_output(capsys):
    run_demo()
    assert f"$ ontology-local\n{capsys.readouterr().out}```" in README


@pytest.mark.parametrize(
    "fault, words",
    [
        ("lost answer", "the agent sends the same request again"),
        ("crash", "The program dies"),
        ("same moment", "in the same moment"),
        ("old number", "from the same old number"),
        ("new ID", "makes up a new request ID"),
    ],
)
def test_the_fault_table_shows_the_stored_result(fault, words):
    (row,) = [line for line in README.splitlines() if line.startswith("|") and words in line]
    result = stored("faults.json")["results"][fault]
    expected = [
        f"{result[name]['wrong']} of {result[name]['cases']} wrong"
        for name in ("plain SQL", "transaction", "this library")
    ]
    assert re.findall(r"\d+ of \d+ wrong", row) == expected


def test_the_first_screen_shows_the_result_and_its_limit():
    first_screen = README.partition("\n## ")[0]
    results = stored("faults.json")["results"]
    plain, own = results["lost answer"]["plain SQL"], results["lost answer"]["this library"]
    new_id = results["new ID"]["this library"]
    assert f"wrong data in {own['wrong']} of {own['cases']} cases" in first_screen
    assert f"plain SQL tool it was {plain['wrong']} of {plain['cases']}" in first_screen
    assert (
        f"new request ID for the same wish, {new_id['wrong']} of {new_id['cases']}" in first_screen
    )
    assert "no real model has used this package" in first_screen


def test_versions_and_times_are_the_stored_ones():
    faults, speed = stored("faults.json"), stored("results.json")
    assert f"Python {faults['python']}, DuckDB {faults['duckdb']}" in README
    on_disk = speed["results"]["file on disk"]
    for page in (README, LIMITS):
        assert f"took {on_disk['checked action']['median_ms']} ms" in page
        assert f"SQL update {on_disk['bare SQL update']['median_ms']} ms" in page
    assert f"median of {speed['operations']}, file on disk" in LIMITS


def test_the_table_of_codes_is_complete():
    rows = re.findall(r"^\| `(\w+)` \| (.+) \|$", README + LIMITS, re.MULTILINE)
    assert sorted(rows) == sorted(NEXT_STEP.items())


def test_the_readme_links_to_each_part_of_the_limits():
    headings = re.findall(r"^## (.+)$", LIMITS, re.MULTILINE)
    anchors = {heading.lower().replace(" ", "-") for heading in headings}
    assert set(re.findall(r"\(docs/LIMITS\.md#([^)]+)\)", README)) == anchors


def test_the_example_is_from_the_file_and_it_runs():
    example = ROOT / "examples" / "own_action.py"
    assert "](examples/own_action.py)" in README
    (shown,) = re.findall(r"^```python\n(.+?)^```$", README, re.MULTILINE | re.DOTALL)
    assert f"\n\n\n{shown}\n\n" in example.read_text(encoding="utf-8")  # one whole function
    done = subprocess.run([sys.executable, str(example)], capture_output=True, text=True)
    assert done.stdout == "Graz -> Linz\n", done.stderr


def test_the_number_of_breakages_is_right():
    assert f"removes {len(break_guards.BREAKAGES)} guards" in README
