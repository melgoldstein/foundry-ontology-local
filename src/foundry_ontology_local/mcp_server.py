"""Offer each registered action as an MCP tool. The session says who acts, never the model."""

from __future__ import annotations

import asyncio
import json
import logging
import re

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from .actions import ActionSpec
from .aip_dispatcher import Dispatcher, Proposal
from .ontology import Ontology
from .refusals import ProposalRefused, explain

READ = "read_object"
INSTRUCTIONS = (
    "Read an object before you change it. Use one request_id for one wish. "
    "If no answer came, send exactly the same request again."
)


class ReadCall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    object_type: str
    object_id: str = Field(min_length=1, max_length=200)


def read_tool(ontology: Ontology) -> types.Tool:
    schema = ReadCall.model_json_schema()
    schema["properties"]["object_type"]["enum"] = sorted(ontology.models)
    return types.Tool(
        name=READ,
        description="Return one object and its revision. An action needs this revision.",
        input_schema=schema,
        annotations=types.ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )


def action_tool(specification: ActionSpec) -> types.Tool:
    """Take the fields of Proposal, but the tool name is the action and parameters are typed."""
    if specification.name == READ or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", specification.name):
        raise ValueError(f"{specification.name!r} cannot be a tool name")
    fields = {name: (field.annotation, field) for name, field in Proposal.model_fields.items()}
    del fields["action"]
    fields["parameters"] = (specification.parameters, ...)
    call = create_model(f"{specification.name}Call", __config__=Proposal.model_config, **fields)
    return types.Tool(
        name=specification.name,
        description=specification.description
        or f"Run {specification.name} on one {specification.object_type}.",
        input_schema=call.model_json_schema(),
        annotations=types.ToolAnnotations(
            read_only_hint=False, idempotent_hint=True, open_world_hint=False
        ),
    )


def read_object(ontology: Ontology, sent: dict[str, object]) -> dict[str, object]:
    try:
        call = ReadCall.model_validate(sent)
    except ValidationError as error:
        raise ProposalRefused("invalid_proposal", explain(error)) from error
    missing = f"No {call.object_type} is called {call.object_id}"
    if call.object_type not in ontology.models:
        raise ProposalRefused("unknown_target", missing)
    try:
        body, revision = ontology.read(call.object_type, call.object_id)
    except KeyError as error:
        raise ProposalRefused("unknown_target", missing) from error
    return {**call.model_dump(), "revision": revision, "object": json.loads(body)}


def run_action(
    dispatcher: Dispatcher, actor: str, name: str, sent: dict[str, object]
) -> dict[str, object]:
    if "action" in sent:  # a host may allow one tool and ask a person about another
        refusal = ProposalRefused("invalid_proposal", "action: the tool name already says it")
        dispatcher.keep_refusal(sent, actor, refusal)
        raise refusal
    return dispatcher.execute({"action": name, **sent}, actor)


def build_server(dispatcher: Dispatcher, actor: str) -> Server:
    """One server is one session. Whoever starts it names the actor."""
    if not actor.strip():
        raise ValueError("Name the actor of this session")
    ontology = dispatcher.ontology
    tools = [read_tool(ontology)]
    tools += [action_tool(item) for item in dispatcher.actions.specifications.values()]

    async def list_tools(context, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tools)

    async def call_tool(context, params: types.CallToolRequestParams) -> types.CallToolResult:
        sent = params.arguments or {}
        try:
            if params.name == READ:
                return answer(read_object(ontology, sent))
            return answer(run_action(dispatcher, actor, params.name, sent))
        except ProposalRefused as refusal:
            return failure(refusal.code, str(refusal), refusal.next_step)
        except Exception:
            logging.exception("Tool %s failed", params.name)  # goes to stderr, not to the model
            return failure("internal_error", "The server failed.", "Tell its developer.")

    return Server(
        "foundry-ontology-local",
        instructions=INSTRUCTIONS,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )


def answer(content: dict[str, object], is_error: bool = False) -> types.CallToolResult:
    text = types.TextContent(type="text", text=json.dumps(content))
    return types.CallToolResult(content=[text], structured_content=content, is_error=is_error)


def failure(code: str, message: str, next_step: str) -> types.CallToolResult:
    return answer({"code": code, "message": message, "next_step": next_step}, is_error=True)


def serve(dispatcher: Dispatcher, actor: str) -> None:
    """Talk to one client over stdin and stdout until it closes the connection."""
    server = build_server(dispatcher, actor)

    async def run() -> None:
        async with stdio_server() as (incoming, outgoing):
            await server.run(incoming, outgoing, server.create_initialization_options())

    asyncio.run(run())
