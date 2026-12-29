from pydantic import BaseModel, ConfigDict

from foundry_ontology_local import ActionRegistry, ActionSpec, Dispatcher, Ontology


class Parcel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    number: str
    city: str
    shipped: bool


class ChangeCity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    city: str


def change_city(parcel: Parcel, request: ChangeCity) -> Parcel:
    if parcel.shipped:
        raise ValueError("The parcel has already left")
    return parcel.model_copy(update={"city": request.city})


with Ontology() as ontology:  # give a file name to keep the data
    ontology.register("Parcel", Parcel, primary_key="number")
    ontology.put("Parcel", Parcel(number="P-1", city="Graz", shipped=False))
    actions = ActionRegistry()
    actions.register(ActionSpec("ChangeCity", "Parcel", ChangeCity, change_city))
    dispatcher = Dispatcher(ontology, actions)
    request = {
        "request_id": "wish-1",
        "action": "ChangeCity",
        "target_id": "P-1",
        "expected_revision": 0,
        "parameters": {"city": "Linz"},
    }
    receipt = dispatcher.execute(request, actor="alice")  # from your login, not from the agent
    print(receipt["before"]["city"], "->", receipt["after"]["city"])
