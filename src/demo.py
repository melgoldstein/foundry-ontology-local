"""Supply-chain triage: validate an agent proposal against inventory preconditions."""

import argparse
import json
import sys

from pydantic import BaseModel, ConfigDict, Field

from .actions import ActionRegistry, ActionSpec
from .aip_dispatcher import Dispatcher
from .ontology import LinkType, Ontology


class InventoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sku: str
    available: int = Field(ge=0)
    reserved: int = Field(ge=0)


class ReserveStock(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quantity: int = Field(gt=0, strict=True)


def reserve(item: InventoryItem, request: ReserveStock) -> InventoryItem:
    if item.available < request.quantity:
        raise ValueError("Insufficient available stock")
    return InventoryItem(
        sku=item.sku,
        available=item.available - request.quantity,
        reserved=item.reserved + request.quantity,
    )


def setup(ontology: Ontology) -> Dispatcher:
    ontology.register("InventoryItem", InventoryItem, "sku")
    ontology.register_link(LinkType("substitute", "InventoryItem", "InventoryItem"))
    registry = ActionRegistry()
    registry.register(ActionSpec("ReserveStock", "InventoryItem", ReserveStock, reserve))
    return Dispatcher(ontology, registry)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default=":memory:")
    arguments = parser.parse_args()
    with Ontology(arguments.database) as ontology:
        dispatcher = setup(ontology)
        try:
            ontology.get("InventoryItem", "sensor-assembly")
        except KeyError:
            ontology.put(
                "InventoryItem", InventoryItem(sku="sensor-assembly", available=12, reserved=0)
            )
        proposal = {
            "request_id": "supply-demo-001",
            "action": "ReserveStock",
            "target_id": "sensor-assembly",
            "expected_revision": 0,
            "parameters": {"quantity": 3},
        }
        receipt = dispatcher.execute(proposal, actor="local-agent")
        sys.stdout.write(
            json.dumps(
                {"receipt": receipt, "verified_audit_events": dispatcher.verify_audit()}, indent=2
            )
            + "\n"
        )
