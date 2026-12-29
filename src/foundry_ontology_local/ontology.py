"""Typed object and link persistence over one serialized DuckDB writer."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

import duckdb
from pydantic import BaseModel, ValidationError

ObjectModel = TypeVar("ObjectModel", bound=BaseModel)


@dataclass(frozen=True)
class LinkType:
    name: str
    source_type: str
    target_type: str


def encode(model: type[BaseModel], instance: BaseModel) -> str:
    """Return the JSON to store, but only if it reads back as the same object."""
    if type(instance) is not model:
        raise ValueError(f"Expected {model.__name__}, got {type(instance).__name__}")
    text = instance.model_dump_json(by_alias=True, round_trip=True, warnings=False)
    try:
        restored = model.model_validate_json(text)
    except ValidationError as error:
        changed = [str(problem["loc"][0]) for problem in error.errors() if problem["loc"]]
    else:
        if restored == instance:
            return text
        changed = [
            name
            for name in model.model_fields
            if getattr(restored, name) != getattr(instance, name)
        ]
    # Name the fields only. Their values can be secret.
    fields = ", ".join(changed) or "the object as a whole"
    raise ValueError(f"{model.__name__} cannot be stored exactly: {fields}")


# Pydantic 2.12 and 2.13 write a pattern that starts like this for every Decimal field.
DECIMAL_PATTERN = "^(?!^[-+.]*$)[+-]?0*"


def comparable(schema: object) -> object:
    """Drop what can differ although the stored data has the same form."""
    if isinstance(schema, list):
        return [comparable(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    kept = {}
    for key, value in schema.items():
        if key in ("title", "description") and isinstance(value, str):
            continue  # a new docstring
        if key == "additionalProperties" and value is True and "properties" not in schema:
            continue  # a dict field; Pydantic 2.10 leaves this out
        if key == "pattern" and str(value).startswith(DECIMAL_PATTERN):
            continue
        kept[key] = comparable(value)
    return kept


TABLES = """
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
    CREATE TABLE IF NOT EXISTS refusals (
        refused_at VARCHAR, actor VARCHAR, code VARCHAR, message VARCHAR, proposal VARCHAR);
"""
# A file with these columns was created by this package.
OWN_COLUMNS = {("schemas", "contract"), ("objects", "revision"), ("audit", "event_hash")}


class Ontology:
    def __init__(self, database: str | Path = ":memory:", read_only: bool = False) -> None:
        """Open a database. With `read_only`, nothing is written and a foreign file is refused."""
        self.connection = duckdb.connect(str(database), read_only=read_only)
        self.lock = threading.RLock()
        self.in_transaction = False
        self.models: dict[str, tuple[type[BaseModel], str]] = {}
        self.links: dict[str, LinkType] = {}
        if not read_only:
            self.connection.execute(TABLES)
            return
        columns = self.connection.execute(
            "SELECT table_name,column_name FROM information_schema.columns"
        ).fetchall()
        if not OWN_COLUMNS <= set(columns):
            self.close()
            raise ValueError(f"{database} was not created by foundry-ontology-local")

    @contextmanager
    def transaction(self) -> Iterator[duckdb.DuckDBPyConnection]:
        """Save everything inside together or not at all."""
        with self.lock:
            if self.in_transaction:
                raise RuntimeError("An action must not start another action or an audit")
            self.in_transaction = True
            try:
                self.connection.execute("BEGIN TRANSACTION")
                yield self.connection
                self.connection.execute("COMMIT")
            except BaseException:  # Ctrl+C is not an Exception
                try:
                    self.connection.execute("ROLLBACK")
                except duckdb.TransactionException:
                    pass  # nothing is open, for example after a COMMIT that failed
                raise
            finally:
                self.in_transaction = False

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
            if existing and comparable(json.loads(existing[0])) != comparable(json.loads(contract)):
                raise ValueError(
                    f"The stored schema of {name} differs, and this package cannot migrate data"
                )
            self.connection.execute(
                "INSERT INTO schemas VALUES (?,?) ON CONFLICT DO NOTHING", [name, contract]
            )
            self.models[name] = (model, primary_key)

    def put(self, object_type: str, instance: BaseModel) -> None:
        model, key = self.models[object_type]
        body = encode(model, instance)
        identifier = getattr(instance, key)
        if not isinstance(identifier, str) or not identifier:
            raise ValueError("Object primary keys must be nonempty strings")
        with self.lock:
            self.connection.execute(
                "INSERT INTO objects VALUES (?,?,?,0)", [object_type, identifier, body]
            )

    def read(self, object_type: str, identifier: str) -> tuple[str, int]:
        """Return the stored JSON and the revision."""
        with self.lock:
            row = self.connection.execute(
                "SELECT body,revision FROM objects WHERE object_type=? AND object_id=?",
                [object_type, identifier],
            ).fetchone()
        if row is None:
            raise KeyError(f"Missing object {object_type}/{identifier}")
        return row[0], int(row[1])

    def get(self, object_type: str, identifier: str) -> tuple[BaseModel, int]:
        model, _ = self.models[object_type]
        body, revision = self.read(object_type, identifier)
        return model.model_validate_json(body), revision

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
