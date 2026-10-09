"""Validate untrusted proposals, commit one transition, and verify audit-chain integrity."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field

from .actions import ActionRegistry
from .ontology import Ontology


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    request_id: str = Field(min_length=1, max_length=100)
    action: str = Field(min_length=1, max_length=100)
    target_id: str = Field(min_length=1, max_length=200)
    expected_revision: int = Field(ge=0)
    parameters: dict[str, object]


def canonical(payload: object) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


class Dispatcher:
    def __init__(self, ontology: Ontology, actions: ActionRegistry) -> None:
        self.ontology = ontology
        self.actions = actions

    def execute(self, proposal: Proposal | dict[str, object], actor: str) -> dict[str, object]:
        proposal = Proposal.model_validate(proposal)
        if not actor.strip():
            raise ValueError("Actor must be supplied by the calling application")
        fingerprint = hashlib.sha256(
            canonical({"proposal": proposal.model_dump(), "actor": actor}).encode()
        ).hexdigest()
        ontology = self.ontology
        with ontology.lock:
            connection = ontology.connection
            connection.execute("BEGIN TRANSACTION")
            try:
                existing = connection.execute(
                    "SELECT fingerprint,receipt FROM audit WHERE request_id=?",
                    [proposal.request_id],
                ).fetchone()
                if existing:
                    if existing[0] != fingerprint:
                        raise ValueError(
                            "Request ID already used with different arguments or actor"
                        )
                    connection.execute("COMMIT")
                    return json.loads(existing[1])
                if proposal.action not in self.actions.specifications:
                    raise ValueError("Action is not registered")
                specification = self.actions.specifications[proposal.action]
                parameters = specification.parameters.model_validate(proposal.parameters)
                current, revision = ontology.get(specification.object_type, proposal.target_id)
                if revision != proposal.expected_revision:
                    raise ValueError("Object revision changed; re-read before proposing an action")
                model, key = ontology.models[specification.object_type]
                before = current.model_dump(mode="json")
                updated = specification.transition(current, parameters)
                validated = model.model_validate(updated.model_dump())
                if getattr(validated, key) != proposal.target_id:
                    raise ValueError("Action cannot change object identity")
                previous = connection.execute(
                    "SELECT sequence,event_hash FROM audit ORDER BY sequence DESC LIMIT 1"
                ).fetchone()
                sequence, previous_hash = (
                    (previous[0] + 1, previous[1]) if previous else (1, "0" * 64)
                )
                receipt = {
                    "sequence": sequence,
                    "request_id": proposal.request_id,
                    "actor": actor,
                    "action": proposal.action,
                    "object_type": specification.object_type,
                    "target_id": proposal.target_id,
                    "revision": revision + 1,
                    "parameters": parameters.model_dump(mode="json"),
                    "before": before,
                    "after": validated.model_dump(mode="json"),
                    "committed_at": datetime.now(timezone.utc).isoformat(),
                }
                encoded = canonical(receipt)
                event_hash = hashlib.sha256(
                    (previous_hash + fingerprint + encoded).encode()
                ).hexdigest()
                connection.execute(
                    "UPDATE objects SET body=?,revision=? WHERE object_type=? AND object_id=?",
                    [
                        validated.model_dump_json(),
                        revision + 1,
                        specification.object_type,
                        proposal.target_id,
                    ],
                )
                connection.execute(
                    "INSERT INTO audit VALUES (?,?,?,?,?,?)",
                    [
                        sequence,
                        proposal.request_id,
                        fingerprint,
                        encoded,
                        previous_hash,
                        event_hash,
                    ],
                )
                connection.execute("COMMIT")
                return receipt
            except Exception:
                connection.execute("ROLLBACK")
                raise

    def verify_audit(self) -> int:
        previous_hash = "0" * 64
        expected_sequence = 1
        with self.ontology.lock:
            rows = self.ontology.connection.execute(
                "SELECT sequence,receipt,previous_hash,event_hash,fingerprint FROM audit ORDER BY sequence"
            ).fetchall()
        for sequence, receipt, parent, event_hash, fingerprint in rows:
            actual = hashlib.sha256(
                (previous_hash + fingerprint + canonical(json.loads(receipt))).encode()
            ).hexdigest()
            if sequence != expected_sequence or parent != previous_hash or event_hash != actual:
                raise ValueError("Audit chain integrity failure")
            previous_hash = event_hash
            expected_sequence += 1
        return len(rows)
