from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from foundry_ontology_local.aip_dispatcher import Proposal
from foundry_ontology_local.demo import InventoryItem, setup
from foundry_ontology_local.ontology import LinkType, Ontology
from foundry_ontology_local.refusals import ProposalRefused


@pytest.fixture
def ontology():
    with Ontology() as instance:
        yield instance


def proposal(request_id="reserve-1", quantity=3, revision=0):
    return {
        "request_id": request_id,
        "action": "ReserveStock",
        "target_id": "A",
        "expected_revision": revision,
        "parameters": {"quantity": quantity},
    }


def seed(ontology):
    dispatcher = setup(ontology)
    ontology.put("InventoryItem", InventoryItem(sku="A", available=12, reserved=0))
    return dispatcher


def test_replay_and_revision(ontology):
    dispatcher = seed(ontology)
    first = dispatcher.execute(proposal(), "agent")
    assert dispatcher.execute(proposal(), "agent") == first
    assert ontology.get("InventoryItem", "A")[0].available == 9
    with pytest.raises(ValueError):
        dispatcher.execute(proposal("new"), "agent")
    with pytest.raises(ValueError):
        dispatcher.execute(proposal(quantity=4), "agent")
    assert dispatcher.verify_audit() == 1


def test_a_repeat_gets_its_own_receipt_after_others_have_acted(ontology):
    """The answer got lost, and other requests were saved before the agent asks again."""
    dispatcher = seed(ontology)
    ontology.put("InventoryItem", InventoryItem(sku="B", available=12, reserved=0))
    first = dispatcher.execute(proposal(), "agent")
    dispatcher.execute(proposal("other-item") | {"target_id": "B"}, "agent")
    dispatcher.execute(proposal("same-item", quantity=2, revision=1), "agent")
    assert dispatcher.execute(proposal(), "agent") == first
    assert ontology.get("InventoryItem", "A")[0].available == 7
    assert dispatcher.verify_audit() == 3


def test_precondition_rollback(ontology):
    dispatcher = seed(ontology)
    with pytest.raises(ValueError):
        dispatcher.execute(proposal(quantity=20), "agent")
    assert ontology.get("InventoryItem", "A")[1] == 0
    assert dispatcher.verify_audit() == 0


def test_links_and_missing_endpoint(ontology):
    seed(ontology)
    ontology.put("InventoryItem", InventoryItem(sku="B", available=5, reserved=0))
    ontology.link("substitute", "A", "B")
    assert ontology.neighbors("substitute", "A")[0].sku == "B"
    with pytest.raises(KeyError):
        ontology.link("substitute", "A", "missing")


def test_neighbors_follow_only_the_named_link(ontology):
    seed(ontology)
    ontology.put("InventoryItem", InventoryItem(sku="B", available=5, reserved=0))
    ontology.register_link(LinkType("part_of", "InventoryItem", "InventoryItem"))
    ontology.link("part_of", "A", "B")
    assert ontology.neighbors("substitute", "A") == []
    assert ontology.neighbors("part_of", "A")[0].sku == "B"


def test_an_action_name_cannot_be_taken_twice(ontology):
    actions = seed(ontology).actions
    with pytest.raises(ValueError, match="already registered"):
        actions.register(actions.specifications["ReserveStock"])


def test_concurrent_replay(ontology):
    dispatcher = seed(ontology)
    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(lambda _: dispatcher.execute(proposal(), "agent"), range(8)))
    assert all(receipt == receipts[0] for receipt in receipts)
    assert dispatcher.verify_audit() == 1


def test_tampering_detected(ontology):
    dispatcher = seed(ontology)
    dispatcher.execute(proposal(), "agent")
    ontology.connection.execute("UPDATE audit SET receipt='{}'")
    with pytest.raises(ValueError, match="integrity"):
        dispatcher.verify_audit()


def test_restart(tmp_path):
    database = tmp_path / "ontology.duckdb"
    with Ontology(database) as ontology:
        dispatcher = seed(ontology)
        original = dispatcher.execute(proposal(), "agent")
    with Ontology(database) as ontology:
        dispatcher = setup(ontology)
        assert dispatcher.execute(proposal(), "agent") == original
        assert dispatcher.verify_audit() == 1


def test_untrusted_fields_and_unknown_action(ontology):
    dispatcher = seed(ontology)
    with pytest.raises(ValidationError):
        Proposal.model_validate(dict(proposal(), actor="admin"))
    with pytest.raises(ValueError):
        dispatcher.execute(dict(proposal(), action="DeleteAll"), "agent")
    with pytest.raises(ProposalRefused, match="quantity"):
        dispatcher.execute(proposal(quantity=-1), "agent")
    assert dispatcher.verify_audit() == 0


def test_fingerprint_tampering_detected(ontology):
    dispatcher = seed(ontology)
    dispatcher.execute(proposal(), "agent")
    ontology.connection.execute("UPDATE audit SET fingerprint='changed'")
    with pytest.raises(ValueError):
        dispatcher.verify_audit()


def test_link_schema_rejects_changed_endpoints(ontology):
    seed(ontology)
    with pytest.raises(ValueError):
        ontology.register_link(LinkType("substitute", "InventoryItem", "Unknown"))
