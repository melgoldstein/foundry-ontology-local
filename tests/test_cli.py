import subprocess
import sys


def test_installed_cli(tmp_path):
    database = tmp_path / "example.duckdb"
    for arguments in (
        ["demo", "--database", str(database)],
        ["audit", "--database", str(database)],
        ["inspect", "--database", str(database)],
    ):
        completed = subprocess.run(
            [
                sys.executable,
                "-c",
                "from foundry_ontology_local.cli import main; main()",
                *arguments,
            ],
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 0, completed.stderr
