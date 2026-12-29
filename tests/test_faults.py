"""A short run of benchmarks/faults.py: the library must be right and the baselines wrong."""

import duckdb
import faults
import pytest

from foundry_ontology_local.aip_dispatcher import Dispatcher


@pytest.mark.parametrize("fault", ["lost answer", "crash", "same moment", "old number"])
def test_this_library_keeps_stock_and_log_right(tmp_path, fault):
    found = faults.FAULTS[fault](faults.ThisLibrary, tmp_path, 3)
    assert found["cases"] >= 3
    assert found["wrong"] == 0


@pytest.mark.parametrize("fault", ["lost answer", "crash", "same moment", "old number"])
def test_the_script_can_see_a_fault(tmp_path, fault):
    """Without this check, a broken script would also report 0 wrong results."""
    assert faults.FAULTS[fault](faults.PlainSql, tmp_path, 3)["wrong"] > 0


def test_a_raw_database_error_stops_the_script(tmp_path, monkeypatch):
    """The package must say "busy" itself. The script must not hide that it did not."""
    errors = iter([duckdb.TransactionException("Conflict on update!")])
    run = Dispatcher._run

    def fail_once(self, *request):
        for error in errors:
            raise error
        return run(self, *request)

    monkeypatch.setattr(Dispatcher, "_run", fail_once)
    with pytest.raises(duckdb.TransactionException, match="Conflict on update!"):
        faults.same_moment(faults.ThisLibrary, tmp_path, 1)


def test_a_new_request_id_for_the_same_wish_is_not_caught(tmp_path):
    """The limit that the README names. If this ever fails, change the README."""
    found = faults.FAULTS["new ID"](faults.ThisLibrary, tmp_path, 3)
    assert found["wrong"] == found["cases"] == 3
