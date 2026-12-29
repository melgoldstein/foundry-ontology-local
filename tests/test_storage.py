"""put() stores exactly what it was given, or refuses."""

import pytest
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, SecretStr, computed_field

from foundry_ontology_local.actions import ActionRegistry, ActionSpec
from foundry_ontology_local.aip_dispatcher import Dispatcher
from foundry_ontology_local.ontology import Ontology


class Aliased(BaseModel):
    sku: str
    unit_price: float = Field(alias="unitPrice")


class Computed(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: str
    price: int
    amount: int

    @computed_field
    @property
    def total(self) -> int:
        return self.price * self.amount


class OneWayAlias(BaseModel):
    sku: str
    price: int = Field(validation_alias="priceIn", serialization_alias="priceOut")


class Secret(BaseModel):
    sku: str
    token: SecretStr


class Excluded(BaseModel):
    sku: str
    note: str = Field(default="", exclude=True)


class Private(BaseModel):
    sku: str
    _note: str = PrivateAttr(default="")


class Price(BaseModel):
    sku: str
    price: float


class Small(BaseModel):
    sku: str


class Large(Small):
    note: str


@pytest.fixture
def ontology():
    with Ontology() as instance:
        for model in (Aliased, Computed, OneWayAlias, Secret, Excluded, Private, Price, Small):
            instance.register(model.__name__, model, "sku")
        yield instance


@pytest.mark.parametrize(
    "instance",
    [Aliased(sku="a", unitPrice=2.5), Computed(sku="a", price=3, amount=4)],
)
def test_aliases_and_computed_fields_come_back_the_same(ontology, instance):
    name = type(instance).__name__
    ontology.put(name, instance)
    assert ontology.get(name, "a") == (instance, 0)


def private():
    instance = Private(sku="a")
    instance._note = "fragile"
    return instance


@pytest.mark.parametrize(
    "instance, field",
    [
        (OneWayAlias(sku="a", priceIn=3), "price"),
        (Secret(sku="a", token="abc123"), "token"),
        (Excluded(sku="a", note="fragile"), "note"),
        (private(), "the object as a whole"),
        (Price(sku="a", price=float("inf")), "price"),
        (Price.model_construct(sku="a", price="much"), "price"),
    ],
)
def test_a_value_that_would_change_is_refused(ontology, instance, field):
    name = type(instance).__name__
    with pytest.raises(ValueError, match=f"cannot be stored exactly.*{field}") as refusal:
        ontology.put(name, instance)
    assert "abc123" not in str(refusal.value)
    with pytest.raises(KeyError):
        ontology.get(name, "a")


def test_another_class_is_refused_because_its_extra_fields_would_be_lost(ontology):
    with pytest.raises(ValueError, match="Expected Small, got Large"):
        ontology.put("Small", Large(sku="a", note="fragile"))


@pytest.mark.parametrize("identifier", ["", 5])
def test_keys_must_be_text(ontology, identifier):
    class Numbered(BaseModel):
        sku: str | int

    ontology.register("Numbered", Numbered, "sku")
    with pytest.raises(ValueError, match="nonempty strings"):
        ontology.put("Numbered", Numbered(sku=identifier))


def test_an_action_cannot_store_a_changed_value_either(ontology):
    class SetNote(BaseModel):
        note: str

    def set_note(item, request):
        return Excluded(sku=item.sku, note=request.note)

    ontology.put("Excluded", Excluded(sku="a"))
    registry = ActionRegistry()
    registry.register(ActionSpec("SetNote", "Excluded", SetNote, set_note))
    request = {
        "request_id": "r1",
        "action": "SetNote",
        "target_id": "a",
        "expected_revision": 0,
        "parameters": {"note": "fragile"},
    }
    with pytest.raises(ValueError, match="cannot be stored exactly"):
        Dispatcher(ontology, registry).execute(request, "agent")
    assert ontology.get("Excluded", "a")[1] == 0
