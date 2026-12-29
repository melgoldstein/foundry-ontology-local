"""Deterministic typed transitions; handlers return state without external I/O."""

from dataclasses import dataclass
from typing import Callable

from pydantic import BaseModel


@dataclass(frozen=True)
class ActionSpec:
    name: str
    object_type: str
    parameters: type[BaseModel]
    transition: Callable[[BaseModel, BaseModel], BaseModel]
    description: str = ""


class ActionRegistry:
    def __init__(self) -> None:
        self.specifications: dict[str, ActionSpec] = {}

    def register(self, specification: ActionSpec) -> None:
        if specification.name in self.specifications:
            raise ValueError("Action name already registered")
        self.specifications[specification.name] = specification
