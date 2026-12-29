"""What verify_audit() must notice. Every test edits the tables with plain SQL."""

import pytest

from foundry_ontology_local.aip_dispatcher import FIRST_HASH, hash_event
from foundry_ontology_local.demo import InventoryItem, setup
from foundry_ontology_local.ontology import Ontology


def reserve(request_id, revision, quantity=1):
    return {
        "request_id": request_id,
        "action": "ReserveStock",
        "target_id": "A",
        "expected_revision": revision,
        "parameters": {"quantity": quantity},
    }


@pytest.fixture
def three_receipts():
    with Ontology() as ontology:
        dispatcher = setup(ontology)
        for sku in ("A", "B"):
            ontology.put("InventoryItem", InventoryItem(sku=sku, available=12, reserved=0))
        for revision in range(3):
            dispatcher.execute(reserve(f"r{revision}", revision), "agent")
        assert dispatcher.verify_audit() == 3
        yield dispatcher


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit SET sequence=99 WHERE sequence=2",
        "UPDATE audit SET sequence=99 WHERE sequence=3",
        "UPDATE audit SET request_id='other' WHERE sequence=2",
        "UPDATE audit SET fingerprint='other' WHERE sequence=2",
        "UPDATE audit SET previous_hash='other' WHERE sequence=2",
        "UPDATE audit SET event_hash='other' WHERE sequence=2",
        "UPDATE audit SET event_hash='other' WHERE sequence=3",
        'UPDATE audit SET receipt=json_merge_patch(receipt,\'{"actor":"x"}\') WHERE sequence=2',
        # SQL reads the first of two equal keys, Python the last.
        'UPDATE audit SET receipt=\'{"actor":"x",\' || substr(receipt::VARCHAR, 2) WHERE sequence=2',
        "UPDATE audit SET receipt=receipt::VARCHAR || ' ' WHERE sequence=2",
        "DELETE FROM audit WHERE sequence=1",
        "DELETE FROM audit WHERE sequence=2",
    ],
)
def test_an_edited_log_is_noticed(three_receipts, statement):
    three_receipts.ontology.connection.execute(statement)
    with pytest.raises(ValueError, match="receipt"):
        three_receipts.verify_audit()


@pytest.mark.parametrize(
    "statement, message",
    [
        (
            'UPDATE objects SET body=\'{"sku":"A","available":900,"reserved":0}\' '
            "WHERE object_id='A'",
            "InventoryItem/A was changed outside the log",
        ),
        ("UPDATE objects SET revision=4 WHERE object_id='A'", "revision 4, but its log ends at 3"),
        ("UPDATE objects SET revision=1 WHERE object_id='B'", "revision 1, but its log ends at 0"),
        ("DELETE FROM objects WHERE object_id='A'", "InventoryItem/A has receipts but is missing"),
        ("DELETE FROM audit WHERE sequence=3", "revision 3, but its log ends at 2"),
        ("DELETE FROM audit", "revision 3, but its log ends at 0"),
    ],
)
def test_a_log_that_does_not_match_the_objects_is_noticed(three_receipts, statement, message):
    three_receipts.ontology.connection.execute(statement)
    with pytest.raises(ValueError, match=message):
        three_receipts.verify_audit()


@pytest.mark.parametrize(
    "body",
    [
        '{"sku":"A","available":900,"reserved":0}',
        # Python alone takes these three for the logged state, but SQL reads another value.
        '{"available":900,"sku":"A","available":11,"reserved":1}',
        '{"sku":"A","available":11,"reserved":true}',
        '{"sku":"A","available":11,"reserved":1.0}',
    ],
)
@pytest.mark.parametrize("acts_again", [False, True])
def test_an_object_changed_with_sql_stays_visible(body, acts_again):
    with Ontology() as ontology:
        dispatcher = setup(ontology)
        ontology.put("InventoryItem", InventoryItem(sku="A", available=12, reserved=0))
        dispatcher.execute(reserve("r0", 0), "agent")
        ontology.connection.execute("UPDATE objects SET body=?", [body])
        if acts_again:
            dispatcher.execute(reserve("r1", 1), "agent")
        message = "InventoryItem/A was changed outside the log" + " before receipt 2" * acts_again
        with pytest.raises(ValueError, match=message):
            dispatcher.verify_audit()


@pytest.mark.parametrize("sku", ["A", "B"])  # A has three receipts, B has none
def test_a_skipped_revision_stays_visible(three_receipts, sku):
    three_receipts.ontology.connection.execute(
        "UPDATE objects SET revision=7 WHERE object_id=?", [sku]
    )
    three_receipts.execute(reserve("r3", 7) | {"target_id": sku}, "agent")
    with pytest.raises(ValueError, match=f"InventoryItem/{sku} was changed outside the log before"):
        three_receipts.verify_audit()


def test_a_forged_receipt_breaks_the_hash_of_the_next_one(three_receipts):
    """So the last hash cannot stay the same, and a copy of it in another place is a proof."""
    execute = three_receipts.ontology.connection.execute
    query = "SELECT fingerprint,receipt FROM audit WHERE sequence=1"
    fingerprint, receipt = execute(query).fetchone()
    forged = receipt.replace('"actor":"agent"', '"actor":"mallory"')
    assert forged != receipt
    new_hash = hash_event(FIRST_HASH, fingerprint, forged)
    execute("UPDATE audit SET receipt=?,event_hash=? WHERE sequence=1", [forged, new_hash])
    execute("UPDATE audit SET previous_hash=? WHERE sequence=2", [new_hash])
    with pytest.raises(ValueError, match="failure at receipt 2"):
        three_receipts.verify_audit()
