"""Every refusal has a fixed code and is kept in its own table."""

import json
from decimal import Decimal

import pytest
from pydantic import BaseModel, ValidationError

from foundry_ontology_local.actions import ActionRegistry, ActionSpec
from foundry_ontology_local.aip_dispatcher import Dispatcher
from foundry_ontology_local.demo import InventoryItem, ReserveStock, reserve, setup
from foundry_ontology_local.ontology import Ontology
from foundry_ontology_local.refusals import NEXT_STEP, ProposalRefused


def proposal(**changes):
    return {
        "request_id": "r1",
        "action": "ReserveStock",
        "target_id": "A",
        "expected_revision": 0,
        "parameters": {"quantity": 3},
    } | changes


@pytest.fixture
def dispatcher():
    with Ontology() as ontology:
        dispatcher = setup(ontology)
        ontology.put("InventoryItem", InventoryItem(sku="A", available=12, reserved=0))
        yield dispatcher


def rename(item, request):
    return InventoryItem(sku="B", available=item.available, reserved=item.reserved)


def go_negative(item, request):
    return InventoryItem.model_construct(sku=item.sku, available=-1, reserved=0)


class Weight(BaseModel):
    kilos: float


CASES = [
    ("no_actor", proposal(), " "),
    ("invalid_proposal", proposal(actor="admin"), "agent"),
    ("invalid_proposal", proposal(expected_revision=-1), "agent"),
    ("invalid_proposal", proposal(parameters={"quantity": Decimal(3)}), "agent"),
    ("invalid_proposal", proposal(parameters={"quantity": float("nan")}), "agent"),
    ("unknown_action", proposal(action="DeleteAll"), "agent"),
    ("bad_parameters", proposal(parameters={"quantity": -1}), "agent"),
    ("bad_parameters", proposal(parameters={"quantity": 3, "actor": "admin"}), "agent"),
    ("bad_parameters", proposal(action="Weigh", parameters={"kilos": "inf"}), "agent"),
    ("unknown_target", proposal(target_id="nope"), "agent"),
    ("stale_revision", proposal(expected_revision=4), "agent"),
    ("precondition_failed", proposal(parameters={"quantity": 20}), "agent"),
    ("bad_result", proposal(action="Rename"), "agent"),
    ("bad_result", proposal(action="GoNegative"), "agent"),
]


@pytest.mark.parametrize("code, request_, actor", CASES)
def test_each_refusal_has_its_code_and_changes_nothing(dispatcher, code, request_, actor):
    for name, transition in (("Rename", rename), ("GoNegative", go_negative)):
        dispatcher.actions.register(ActionSpec(name, "InventoryItem", ReserveStock, transition))
    dispatcher.actions.register(ActionSpec("Weigh", "InventoryItem", Weight, reserve))
    with pytest.raises(ProposalRefused) as refusal:
        dispatcher.execute(request_, actor)
    assert refusal.value.code == code
    assert dispatcher.ontology.get("InventoryItem", "A")[1] == 0
    assert dispatcher.verify_audit() == 0
    rows = dispatcher.ontology.connection.execute(
        "SELECT actor,code,message,proposal FROM refusals"
    ).fetchall()
    assert [row[:3] for row in rows] == [(actor, code, str(refusal.value))]
    assert json.loads(rows[0][3])["target_id"] == request_["target_id"]


@pytest.mark.parametrize(
    "second, actor",
    [
        (proposal(parameters={"quantity": 4}), "agent"),
        (proposal(expected_revision=1), "agent"),
        (proposal(), "somebody else"),
    ],
)
def test_a_used_request_id_cannot_carry_another_request(dispatcher, second, actor):
    dispatcher.execute(proposal(), "agent")
    with pytest.raises(ProposalRefused) as refusal:
        dispatcher.execute(second, actor)
    assert refusal.value.code == "id_reused"
    assert dispatcher.ontology.get("InventoryItem", "A")[0].available == 9


def test_a_refused_request_id_is_still_free(dispatcher):
    with pytest.raises(ProposalRefused):
        dispatcher.execute(proposal(expected_revision=4), "agent")
    dispatcher.execute(proposal(), "agent")
    assert dispatcher.ontology.get("InventoryItem", "A")[0].available == 9


@pytest.mark.parametrize("target, next_answer", [("A", "stale_revision"), ("B", "saved")])
def test_two_writers_on_one_file_get_busy_and_can_go_on(tmp_path, target, next_answer):
    """The second connection commits while the first one is inside its action.

    DuckDB reports a change of the same object (A) with another error class than
    a change of another object (B), where only the numbers in the log collide.
    """
    database = tmp_path / "two.duckdb"
    with Ontology(database) as first, Ontology(database) as second:
        other = setup(second)
        for sku in ("A", "B"):
            second.put("InventoryItem", InventoryItem(sku=sku, available=12, reserved=0))

        def slow_reserve(item, request):
            if other.verify_audit() == 0:
                other.execute(proposal(request_id="r2", target_id=target), "agent")
            return reserve(item, request)

        first.register("InventoryItem", InventoryItem, "sku")
        registry = ActionRegistry()
        registry.register(ActionSpec("ReserveStock", "InventoryItem", ReserveStock, slow_reserve))
        dispatcher = Dispatcher(first, registry)
        with pytest.raises(ProposalRefused) as refusal:
            dispatcher.execute(proposal(), "agent")
        assert refusal.value.code == "busy"
        assert dispatcher.verify_audit() == 1
        if next_answer == "saved":
            assert first.get("InventoryItem", "A")[1] == 0
            assert dispatcher.execute(proposal(), "agent")["sequence"] == 2
        else:
            with pytest.raises(ProposalRefused) as refusal:
                dispatcher.execute(proposal(), "agent")
            assert refusal.value.code == next_answer


def test_a_programming_error_is_no_refusal(dispatcher):
    def broken(item, request):
        raise ZeroDivisionError

    dispatcher.actions.register(ActionSpec("Broken", "InventoryItem", ReserveStock, broken))
    with pytest.raises(ZeroDivisionError):
        dispatcher.execute(proposal(action="Broken"), "agent")
    assert dispatcher.verify_audit() == 0


def test_messages_leave_out_the_refused_value(dispatcher):
    with pytest.raises(ProposalRefused) as refusal:
        dispatcher.execute(proposal(parameters={"quantity": "hunter2"}), "agent")
    assert "quantity" in str(refusal.value)
    assert "hunter2" not in str(refusal.value)
    assert isinstance(refusal.value.__cause__, ValidationError)


@pytest.mark.parametrize(
    "hostile",
    [
        {"\ud800": 1},  # half of a character pair: Python can hold it, a database cannot
        {"x" * 100_000: 1},
        {f"field{number}": 1 for number in range(10_000)},
        {"request_id": "\ud800"},
        {"parameters": {"quantity": "\ud800"}},
    ],
)
def test_hostile_text_is_refused_and_kept_in_short(dispatcher, hostile):
    with pytest.raises(ProposalRefused) as refusal:
        dispatcher.execute(proposal(**hostile), "agent")
    assert refusal.value.code in ("invalid_proposal", "bad_parameters")
    query = "SELECT message,proposal FROM refusals"
    ((message, kept),) = dispatcher.ontology.connection.execute(query).fetchall()
    assert len(message) <= 1000
    assert len(kept) <= 4000


def test_the_tests_reach_every_code():
    assert {case[0] for case in CASES} | {"id_reused", "busy"} == set(NEXT_STEP)
