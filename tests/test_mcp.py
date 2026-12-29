"""A scripted client talks to the MCP server. No model takes part."""

import asyncio
import os
import sys

import pytest

pytest.importorskip("mcp")

from mcp import Client, StdioServerParameters, stdio_client

from foundry_ontology_local.actions import ActionSpec
from foundry_ontology_local.demo import InventoryItem, ReserveStock, reserve, setup
from foundry_ontology_local.mcp_server import build_server
from foundry_ontology_local.ontology import Ontology


def arguments(**changes):
    return {
        "request_id": "r1",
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


def session(dispatcher, *calls, actor="alice"):
    """Send the calls one after another and return the results."""

    async def talk():
        async with Client(build_server(dispatcher, actor)) as client:
            return [await client.call_tool(name, sent, **more) for name, sent, more in calls]

    return asyncio.run(talk())


def tools(dispatcher):
    async def ask():
        async with Client(build_server(dispatcher, "alice")) as client:
            return {tool.name: tool for tool in (await client.list_tools()).tools}

    return asyncio.run(ask())


def test_each_action_is_a_typed_tool_without_an_actor_field(dispatcher):
    listed = tools(dispatcher)
    assert set(listed) == {"read_object", "ReserveStock"}
    schema = listed["ReserveStock"].input_schema
    assert set(schema["properties"]) == {
        "request_id",
        "target_id",
        "expected_revision",
        "parameters",
    }
    assert set(schema["required"]) == set(schema["properties"])
    assert schema["additionalProperties"] is False
    quantity = schema["$defs"]["ReserveStock"]["properties"]["quantity"]
    assert (quantity["type"], quantity["exclusiveMinimum"]) == ("integer", 0)
    assert "actor" not in str(schema)
    assert listed["ReserveStock"].description
    types = listed["read_object"].input_schema["properties"]["object_type"]["enum"]
    assert types == ["InventoryItem"]
    assert listed["read_object"].annotations.read_only_hint is True
    assert listed["ReserveStock"].annotations.read_only_hint is False


def test_read_reserve_and_repeat(dispatcher):
    read = ("read_object", {"object_type": "InventoryItem", "object_id": "A"}, {})
    call = ("ReserveStock", arguments(), {})
    first, receipt, repeated, last = session(dispatcher, read, call, call, read)
    assert first.structured_content["revision"] == 0
    assert first.structured_content["object"]["available"] == 12
    assert not receipt.is_error
    assert receipt.structured_content["actor"] == "alice"
    assert repeated.structured_content == receipt.structured_content
    assert last.structured_content["object"]["available"] == 9
    assert dispatcher.verify_audit() == 1


@pytest.mark.parametrize(
    "sent, code",
    [
        (arguments(actor="admin"), "invalid_proposal"),
        (arguments(parameters={"quantity": 3, "actor": "admin"}), "bad_parameters"),
    ],
)
def test_the_model_cannot_name_the_actor(dispatcher, sent, code):
    (result,) = session(dispatcher, ("ReserveStock", sent, {}))
    assert result.is_error
    assert result.structured_content["code"] == code
    assert dispatcher.ontology.get("InventoryItem", "A")[1] == 0
    logged = dispatcher.ontology.connection.execute("SELECT actor,code FROM refusals").fetchall()
    assert logged == [("alice", code)]


def test_an_actor_in_the_message_metadata_is_ignored(dispatcher):
    (result,) = session(dispatcher, ("ReserveStock", arguments(), {"meta": {"actor": "admin"}}))
    assert result.structured_content["actor"] == "alice"


def test_a_tool_cannot_be_turned_into_another_action(dispatcher):
    """A host may allow ReserveStock and ask a person before ScrapStock."""
    dispatcher.actions.register(ActionSpec("ScrapStock", "InventoryItem", ReserveStock, reserve))
    (result,) = session(dispatcher, ("ReserveStock", arguments(action="ScrapStock"), {}))
    assert result.is_error
    assert result.structured_content["code"] == "invalid_proposal"
    assert dispatcher.verify_audit() == 0
    kept = dispatcher.ontology.connection.execute("SELECT actor,code,proposal FROM refusals")
    ((actor, code, sent),) = kept.fetchall()
    assert (actor, code) == ("alice", "invalid_proposal")
    assert "ScrapStock" in sent


@pytest.mark.parametrize(
    "tool, sent, code",
    [
        ("ReserveStock", arguments(expected_revision=5), "stale_revision"),
        ("ReserveStock", arguments(parameters={"quantity": 99}), "precondition_failed"),
        ("ReserveStock", None, "invalid_proposal"),
        ("DeleteAll", arguments(), "unknown_action"),
        ("read_object", {"object_type": "InventoryItem", "object_id": "?"}, "unknown_target"),
        ("read_object", {"object_type": "Secret", "object_id": "A"}, "unknown_target"),
        ("read_object", {}, "invalid_proposal"),
    ],
)
def test_refusals_carry_a_code_and_a_next_step(dispatcher, tool, sent, code):
    (result,) = session(dispatcher, (tool, sent, {}))
    assert result.is_error
    assert result.structured_content["code"] == code
    assert result.structured_content["next_step"]
    assert dispatcher.ontology.get("InventoryItem", "A")[1] == 0


def test_a_programming_error_does_not_show_its_text(dispatcher):
    def broken(item, request):
        raise RuntimeError("password hunter2")

    dispatcher.actions.register(ActionSpec("Broken", "InventoryItem", ReserveStock, broken))
    (result,) = session(dispatcher, ("Broken", arguments(), {}))
    assert result.is_error
    assert result.structured_content["code"] == "internal_error"
    assert "hunter2" not in str(result)


def test_unusable_tool_names_and_an_empty_actor_are_refused_at_the_start(dispatcher):
    with pytest.raises(ValueError, match="actor"):
        build_server(dispatcher, " ")
    for name in ("read_object", "reserve stock"):
        dispatcher.actions.specifications.clear()
        dispatcher.actions.register(ActionSpec(name, "InventoryItem", ReserveStock, reserve))
        with pytest.raises(ValueError, match="tool name"):
            build_server(dispatcher, "alice")


def test_the_command_serves_the_demo_stock_over_stdio(tmp_path):
    database = str(tmp_path / "served.duckdb")
    program = "from foundry_ontology_local.cli import main; main()"
    command = StdioServerParameters(
        command=sys.executable,
        args=["-c", program, "serve", "--database", database, "--actor", "alice"],
        env=dict(os.environ),
    )

    async def talk():
        async with Client(stdio_client(command)) as client:
            call = arguments(target_id="sensor-assembly")
            return await client.call_tool("ReserveStock", call)

    result = asyncio.run(asyncio.wait_for(talk(), 60))
    assert result.structured_content["actor"] == "alice"
    with Ontology(database, read_only=True) as ontology:
        assert ontology.connection.execute("SELECT COUNT(*) FROM audit").fetchone() == (1,)
