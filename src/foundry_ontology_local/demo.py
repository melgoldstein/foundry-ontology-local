"""A small invented stock: one item, one action, and a demo that needs no model."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from .actions import ActionRegistry, ActionSpec
from .aip_dispatcher import Dispatcher
from .ontology import LinkType, Ontology
from .refusals import ProposalRefused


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
    registry.register(
        ActionSpec(
            "ReserveStock",
            "InventoryItem",
            ReserveStock,
            reserve,
            description="Reserve some of the available stock of one item.",
        )
    )
    return Dispatcher(ontology, registry)


def open_demo(ontology: Ontology) -> Dispatcher:
    """Set up the demo and add its one invented item, if the database does not hold it yet."""
    dispatcher = setup(ontology)
    try:
        ontology.read("InventoryItem", "sensor-assembly")
    except KeyError:
        ontology.put(
            "InventoryItem", InventoryItem(sku="sensor-assembly", available=12, reserved=0)
        )
    return dispatcher


def run_demo(database: str | Path = ":memory:") -> None:
    """Send a request, its repeat and two wrong ones. All four are fixed; no model takes part."""
    with Ontology(database) as ontology:
        dispatcher = open_demo(ontology)
        item, _ = ontology.get("InventoryItem", "sensor-assembly")
        print(f"{'in stock':36} {item.available} pieces")
        request = {
            "request_id": "r-001",
            "action": "ReserveStock",
            "target_id": "sensor-assembly",
            "expected_revision": 0,
            "parameters": {"quantity": 3},
        }
        for text, changes in (
            ("reserve 3 pieces", {}),
            ("no answer came, same request again", {}),
            ("reserve 3 more from the old number", {"request_id": "r-002"}),
            ("the used ID, but for 4 pieces", {"parameters": {"quantity": 4}}),
        ):
            try:
                receipt = dispatcher.execute(request | changes, actor="demo-agent")
                outcome = f"receipt {receipt['sequence']}, {receipt['after']['available']} left"
            except ProposalRefused as refusal:
                outcome = f"refused: {refusal.code}"
            print(f"{text:36} {outcome}")
        print(f"{'audit':36} stock and log agree, receipts: {dispatcher.verify_audit()}")
