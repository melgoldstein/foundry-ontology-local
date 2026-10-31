# foundry-ontology-local

[Portfolio: melgoldstein.com](https://melgoldstein.com/)

Typed object graphs and deterministic agent actions using Pydantic and DuckDB.
Validate a proposal against current state, commit it atomically, and retain a verifiable
audit chain. MIT licensed; Python 3.11+.

## Quickstart (30 Seconds)

```bash
git clone https://github.com/melgoldstein/foundry-ontology-local.git
cd foundry-ontology-local
python -m pip install -e '.[dev]'
ontology-local demo --database demo.duckdb
ontology-local inspect --database demo.duckdb
ontology-local audit --database demo.duckdb
```

The demo reserves three sensor assemblies. Repeating it returns the original receipt
without reserving more stock. See [the complete example](examples/supply_chain_triage.py).

## Define an object and action

```python
from pydantic import BaseModel, ConfigDict, Field
from foundry_ontology_local import Ontology, ActionRegistry, ActionSpec, Dispatcher


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sku: str
    stock: int = Field(ge=0)


class Reserve(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quantity: int = Field(gt=0, strict=True)


def reserve(part: Part, request: Reserve) -> Part:
    if request.quantity > part.stock:
        raise ValueError("Insufficient stock")
    return Part(sku=part.sku, stock=part.stock - request.quantity)


with Ontology("inventory.duckdb") as ontology:
    ontology.register("Part", Part, primary_key="sku")
    ontology.put("Part", Part(sku="sensor", stock=10))
    registry = ActionRegistry()
    registry.register(ActionSpec("Reserve", "Part", Reserve, reserve))
    dispatcher = Dispatcher(ontology, registry)
    receipt = dispatcher.execute(
        {
            "request_id": "reservation-001",
            "action": "Reserve",
            "target_id": "sensor",
            "expected_revision": 0,
            "parameters": {"quantity": 2},
        },
        actor="authenticated-agent",
    )
    assert dispatcher.verify_audit() == 1
```

`put` inserts and rejects duplicates; subsequent updates use actions. This example
assumes a fresh database. Register user-defined Pydantic models and read existing state
with `get` before reseeding. Nonempty string primary keys identify objects.

## Typed links

```python
from foundry_ontology_local import LinkType

ontology.register_link(LinkType("substitute", "Part", "Part"))
ontology.link("substitute", source="sensor", target="backup-sensor")
alternatives = ontology.neighbors("substitute", source="sensor")
```

Create both endpoint objects first. Endpoint types and existence are checked; duplicate
links are idempotent. Object/link schema contracts persist and reject incompatible
re-registration. Schema migration is explicit.

## Agent action boundary

`Proposal` accepts only request ID, registered action, target ID, expected revision and
parameters. Extra fields are rejected. Parameters are validated against the action's
Pydantic model. The application supplies actor identity separately from the agent JSON.
Handlers return replacement state and should perform no external I/O.

One transaction covers the state read, precondition, revision update and audit append.
Stale revisions fail. An identical replay returns its original receipt; reusing an ID
with changed arguments or actor fails. Failed actions leave state and audit unchanged.
A reentrant lock serializes callers sharing one `Ontology` instance.

## Audit integrity

Receipts record actor, action, parameters, before/after state, revision and UTC time.
Each hash covers the previous hash, request fingerprint and canonical receipt.
The dispatcher exposes no audit-edit operation. Verification detects modifications to
recorded events, fingerprints, sequence numbers and chain links.

The interface is append-only and the chain is tamper-evident. Physical immutability is
outside this local framework: a database administrator can rewrite a chain or remove
its tail. Anchor the final hash externally for independent evidence and restrict file access.
Direct SQL access remains available for development and testing.

## Benchmark comparison

Windows x64, in-memory DuckDB, median across 100 operations:

| Operation | Median, us | Validation | Replay/revision | Audit chain |
| --- | ---: | --- | --- | --- |
| Typed transactional action | 9,035.05 | Yes | Yes | Yes |
| Raw SQL decrement | 206.90 | No | No | No |

This measures the overhead of the framework's guarantees. The raw baseline omits
those guarantees and is not equivalent. Run `python benchmarks/bench_actions.py`;
[raw results](benchmarks/results.json) record the scope, platform and iteration count.

## Compatibility and development

This models ontology concepts locally, with no proprietary runtime dependency. It does
not reproduce Foundry APIs, permissions or distributed indexing. Deploying to Foundry
requires an adapter and enrollment-specific definitions. DuckDB use assumes one writing
process, not a distributed graph server.

Tests cover rollback, replay, concurrent callers, restarts, links, untrusted proposals,
CLI use and audit tampering. CI tests Python 3.11/3.12 and the installed CLI outside the
checkout. See [CONTRIBUTING.md](CONTRIBUTING.md).
