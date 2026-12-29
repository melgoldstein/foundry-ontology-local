"""What a database remembers about types and links after a restart."""

from decimal import Decimal
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, Field

from foundry_ontology_local.demo import InventoryItem, setup
from foundry_ontology_local.ontology import LinkType, Ontology


def register_part(database, model, primary_key="sku"):
    with Ontology(database) as ontology:
        ontology.register("Part", model, primary_key)
        return ontology.get("Part", "a")[1]


@pytest.fixture
def part_file(tmp_path):
    class Part(BaseModel):
        sku: str
        title: int = 0

    database = tmp_path / "parts.duckdb"
    with Ontology(database) as ontology:
        ontology.register("Part", Part, "sku")
        ontology.put("Part", Part(sku="a", title=5))
    return database


def test_a_new_docstring_does_not_lock_the_database(part_file):
    class Part(BaseModel):
        """One kind of part."""

        sku: str = Field(description="The number on the box", title="Number")
        title: int = 0

    assert register_part(part_file, Part) == 0


def test_a_changed_field_is_refused_also_when_it_is_called_title(part_file):
    class Part(BaseModel):
        sku: str
        title: str = ""

    with pytest.raises(ValueError, match="stored schema of Part differs"):
        register_part(part_file, Part)


# What Pydantic 2.10, 2.11, 2.12 and 2.14 wrote for the two fields of Bag.
FREE_DICTS = ['{"type": "object"}', '{"additionalProperties": true, "type": "object"}']
DECIMALS = [
    '{"anyOf": [{"type": "number"}, {"type": "string"}]}',
    '{"anyOf": [{"type": "number"}, '
    r'{"pattern": "^(?!^[-+.]*$)[+-]?0*\\d*\\.?\\d*$", "type": "string"}]}',
]


@pytest.mark.parametrize("details", FREE_DICTS)
@pytest.mark.parametrize("price", DECIMALS)
def test_another_pydantic_version_does_not_lock_the_database(tmp_path, details, price):
    class Bag(BaseModel):
        sku: str
        details: dict[str, Any]
        price: Decimal

    database = tmp_path / "bags.duckdb"
    with Ontology(database) as ontology:
        ontology.register("Bag", Bag, "sku")
        contract = (
            '{"primary_key": "sku", "schema": {"properties": {"sku": {"type": "string"}, '
            f'"details": {details}, "price": {price}}}, '
            '"required": ["sku", "details", "price"], "type": "object"}}'
        )
        ontology.connection.execute("UPDATE schemas SET contract=?", [contract])
    with Ontology(database) as ontology:
        ontology.register("Bag", Bag, "sku")


def test_a_model_that_would_drop_stored_fields_is_refused(tmp_path):
    """Without extra="allow", the next action would delete `note` and say nothing."""

    class Open(BaseModel):
        model_config = ConfigDict(extra="allow")
        sku: str

    class Closed(BaseModel):
        sku: str

    database = tmp_path / "parts.duckdb"
    with Ontology(database) as ontology:
        ontology.register("Part", Open, "sku")
        ontology.put("Part", Open(sku="a", note="fragile"))
    with pytest.raises(ValueError, match="stored schema of Part differs"):
        register_part(database, Closed)


def test_a_changed_pattern_is_refused(part_file):
    class Part(BaseModel):
        sku: str = Field(pattern="^[a-z]+$")
        title: int = 0

    with pytest.raises(ValueError, match="stored schema of Part differs"):
        register_part(part_file, Part)


def test_another_primary_key_is_refused(part_file):
    class Part(BaseModel):
        sku: str
        title: int = 0

    with pytest.raises(ValueError, match="stored schema of Part differs"):
        register_part(part_file, Part, primary_key="title")


def test_a_link_keeps_its_types_after_a_restart(tmp_path):
    database = tmp_path / "links.duckdb"
    with Ontology(database) as ontology:
        setup(ontology)
    with Ontology(database) as ontology:
        for name in ("InventoryItem", "Supplier"):
            ontology.register(name, InventoryItem, "sku")
        with pytest.raises(ValueError, match="link endpoints differ"):
            ontology.register_link(LinkType("substitute", "InventoryItem", "Supplier"))


@pytest.mark.parametrize("source, target", [("missing", "A"), ("A", "missing")])
def test_both_ends_of_a_link_must_exist(source, target):
    with Ontology() as ontology:
        setup(ontology)
        ontology.put("InventoryItem", InventoryItem(sku="A", available=1, reserved=0))
        with pytest.raises(KeyError):
            ontology.link("substitute", source, target)
        assert ontology.neighbors("substitute", "A") == []
