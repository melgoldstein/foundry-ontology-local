"""Typed object and link persistence over one serialized DuckDB writer."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

import duckdb
from pydantic import BaseModel

ObjectModel = TypeVar("ObjectModel", bound=BaseModel)


@dataclass(frozen=True)
class LinkType:
    name: str
    source_type: str
    target_type: str


class Ontology:
    def __init__(self, database: str | Path = ":memory:") -> None:
        self.connection = duckdb.connect(str(database))
        self.lock = threading.RLock()
        self.models: dict[str, tuple[type[BaseModel], str]] = {}
        self.links: dict[str, LinkType] = {}
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS schemas (name VARCHAR PRIMARY KEY, contract VARCHAR NOT NULL);
            CREATE TABLE IF NOT EXISTS link_schemas (name VARCHAR PRIMARY KEY, source_type VARCHAR,
                target_type VARCHAR);
            CREATE TABLE IF NOT EXISTS objects (
                object_type VARCHAR, object_id VARCHAR, body JSON NOT NULL, revision BIGINT NOT NULL,
                PRIMARY KEY (object_type, object_id));
            CREATE TABLE IF NOT EXISTS links (
                link_type VARCHAR, source_type VARCHAR, source_id VARCHAR,
                target_type VARCHAR, target_id VARCHAR,
                PRIMARY KEY (link_type, source_type, source_id, target_type, target_id));
            CREATE TABLE IF NOT EXISTS audit (
                sequence BIGINT PRIMARY KEY, request_id VARCHAR UNIQUE NOT NULL,
                fingerprint VARCHAR NOT NULL, receipt JSON NOT NULL, previous_hash VARCHAR NOT NULL,
                event_hash VARCHAR NOT NULL);
        """)

    def register(self, name: str, model: type[ObjectModel], primary_key: str) -> None:
        if primary_key not in model.model_fields:
            raise ValueError("Primary key is not a model field")
        contract = json.dumps(
            {"schema": model.model_json_schema(), "primary_key": primary_key}, sort_keys=True
        )
        with self.lock:
            existing = self.connection.execute(
                "SELECT contract FROM schemas WHERE name=?", [name]
            ).fetchone()
            if existing is not None and existing[0] != contract:
                raise ValueError("Persisted object schema differs; migrate explicitly")
            self.connection.execute(
                "INSERT INTO schemas VALUES (?,?) ON CONFLICT DO NOTHING", [name, contract]
            )
            self.models[name] = (model, primary_key)

    def put(self, object_type: str, instance: BaseModel) -> None:
        model, key = self.models[object_type]
        validated = model.model_validate(instance.model_dump())
        identifier = getattr(validated, key)
        if not isinstance(identifier, str) or not identifier:
            raise ValueError("Object primary keys must be nonempty strings")
        with self.lock:
            self.connection.execute(
                "INSERT INTO objects VALUES (?,?,?,0)",
                [object_type, identifier, validated.model_dump_json()],
            )

    def get(self, object_type: str, identifier: str) -> tuple[BaseModel, int]:
        model, _ = self.models[object_type]
        with self.lock:
            row = self.connection.execute(
                "SELECT body,revision FROM objects WHERE object_type=? AND object_id=?",
                [object_type, identifier],
            ).fetchone()
        if row is None:
            raise KeyError(f"Missing object {object_type}/{identifier}")
        return model.model_validate_json(row[0]), int(row[1])

    def register_link(self, link: LinkType) -> None:
        with self.lock:
            if link.source_type not in self.models or link.target_type not in self.models:
                raise ValueError("Register endpoint types before defining a link")
            existing = self.connection.execute(
                "SELECT source_type,target_type FROM link_schemas WHERE name=?", [link.name]
            ).fetchone()
            if existing is not None and existing != (link.source_type, link.target_type):
                raise ValueError("Persisted link endpoints differ")
            self.connection.execute(
                "INSERT INTO link_schemas VALUES (?,?,?) ON CONFLICT DO NOTHING",
                [link.name, link.source_type, link.target_type],
            )
            self.links[link.name] = link

    def link(self, link_type: str, source: str, target: str) -> None:
        specification = self.links[link_type]
        with self.lock:
            self.get(specification.source_type, source)
            self.get(specification.target_type, target)
            self.connection.execute(
                "INSERT INTO links VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
                [link_type, specification.source_type, source, specification.target_type, target],
            )

    def neighbors(self, link_type: str, source: str) -> list[BaseModel]:
        specification = self.links[link_type]
        with self.lock:
            identifiers = self.connection.execute(
                "SELECT target_id FROM links WHERE link_type=? AND source_id=? ORDER BY target_id",
                [link_type, source],
            ).fetchall()
            return [self.get(specification.target_type, row[0])[0] for row in identifiers]

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> Ontology:
        return self

    def __exit__(self, *exception: object) -> None:
        self.close()
