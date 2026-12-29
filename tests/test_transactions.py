"""State and receipt are saved together or not at all."""

import threading

import duckdb
import pytest
from pydantic import BaseModel

from foundry_ontology_local.actions import ActionRegistry, ActionSpec
from foundry_ontology_local.aip_dispatcher import Dispatcher
from foundry_ontology_local.ontology import Ontology
from foundry_ontology_local.refusals import ProposalRefused


class Counter(BaseModel):
    name: str
    value: int


class Nothing(BaseModel):
    pass


def interrupt(counter, _):
    raise KeyboardInterrupt


def add_one(counter, _):
    return Counter(name=counter.name, value=counter.value + 1)


def open_counter(database, new=False):
    ontology = Ontology(database)
    ontology.register("Counter", Counter, "name")
    if new:
        ontology.put("Counter", Counter(name="a", value=1))
    registry = ActionRegistry()
    registry.register(ActionSpec("Interrupt", "Counter", Nothing, interrupt))
    registry.register(ActionSpec("AddOne", "Counter", Nothing, add_one))
    return ontology, Dispatcher(ontology, registry)


def request(action, request_id="r1"):
    return {
        "request_id": request_id,
        "action": action,
        "target_id": "a",
        "expected_revision": 0,
        "parameters": {},
    }


def test_ctrl_c_inside_an_action_does_not_lose_later_writes(tmp_path):
    database = tmp_path / "counter.duckdb"
    ontology, dispatcher = open_counter(database, new=True)
    with pytest.raises(KeyboardInterrupt):
        dispatcher.execute(request("Interrupt"), "agent")
    ontology.put("Counter", Counter(name="b", value=5))
    ontology.close()

    ontology, dispatcher = open_counter(database)
    assert ontology.get("Counter", "b")[0].value == 5
    assert dispatcher.execute(request("AddOne"), "agent")["after"]["value"] == 2
    ontology.close()


class FailingConnection:
    """Pass every statement through, except the first one that holds `text`."""

    def __init__(self, connection, text):
        self.connection = connection
        self.text = text

    def execute(self, statement, *values):
        if self.text in statement:
            raise duckdb.IOException("the disk is full")
        return self.connection.execute(statement, *values)


@pytest.mark.parametrize("statement", ["INSERT INTO audit", "COMMIT"])
def test_without_a_receipt_the_object_keeps_its_old_state(tmp_path, statement):
    ontology, dispatcher = open_counter(tmp_path / "counter.duckdb", new=True)
    real = ontology.connection
    ontology.connection = FailingConnection(real, statement)
    with pytest.raises(duckdb.IOException):
        dispatcher.execute(request("AddOne"), "agent")
    ontology.connection = real
    counter, revision = ontology.get("Counter", "a")
    assert (counter.value, revision) == (1, 0)
    assert dispatcher.verify_audit() == 0
    assert dispatcher.execute(request("AddOne"), "agent")["after"]["value"] == 2
    ontology.close()


def test_an_action_cannot_start_another_one(tmp_path):
    ontology, dispatcher = open_counter(tmp_path / "counter.duckdb", new=True)

    def nested(counter, _):
        with pytest.raises(RuntimeError, match="must not start another action"):
            dispatcher.execute(request("AddOne", "inner"), "agent")
        return add_one(counter, _)

    dispatcher.actions.register(ActionSpec("Nested", "Counter", Nothing, nested))
    assert dispatcher.execute(request("Nested", "outer"), "agent")["after"]["value"] == 2
    assert dispatcher.verify_audit() == 1
    ontology.close()


def put_b(ontology, dispatcher):
    ontology.put("Counter", Counter(name="b", value=5))


def send_nonsense(ontology, dispatcher):
    with pytest.raises(ProposalRefused):
        dispatcher.execute({"nonsense": 1}, "agent")


@pytest.mark.parametrize(
    "write, query",
    [
        (put_b, "SELECT COUNT(*) FROM objects WHERE object_id='b'"),
        (send_nonsense, "SELECT COUNT(*) FROM refusals WHERE code='invalid_proposal'"),
    ],
)
def test_a_write_from_another_thread_is_not_lost_with_a_failing_action(tmp_path, write, query):
    """It must wait. Inside the open transaction it would be rolled back too."""
    ontology, dispatcher = open_counter(tmp_path / "counter.duckdb", new=True)
    other = threading.Thread(target=write, args=(ontology, dispatcher))

    def fail_later(counter, _):
        other.start()
        other.join(0.5)  # a write that does not wait is finished by then
        raise ValueError("not allowed")

    dispatcher.actions.register(ActionSpec("FailLater", "Counter", Nothing, fail_later))
    with pytest.raises(ProposalRefused, match="not allowed"):
        dispatcher.execute(request("FailLater"), "agent")
    other.join()
    assert ontology.connection.execute(query).fetchone() == (1,)
    ontology.close()
