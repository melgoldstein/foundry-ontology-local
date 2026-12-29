"""Validate untrusted proposals, commit one transition, and verify audit-chain integrity."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

import duckdb
from pydantic import BaseModel, ConfigDict, Field

from .actions import ActionRegistry
from .ontology import Ontology, encode
from .refusals import ProposalRefused, explain


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    request_id: str = Field(
        min_length=1,
        max_length=100,
        description="One ID for one wish. Keep it when you send the request again.",
    )
    action: str = Field(min_length=1, max_length=100)
    target_id: str = Field(min_length=1, max_length=200, description="The object to change.")
    expected_revision: int = Field(ge=0, description="The revision you read last.")
    parameters: dict[str, object]


class AuditError(ValueError):
    """The log was edited, or it does not match the live objects."""


FIRST_HASH = "0" * 64


def canonical(payload: object) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


def load(text: str) -> object:
    """Read JSON, but show equal keys. SQL reads the first of them, json.loads only the last."""

    def build(pairs: list[tuple[str, object]]) -> dict[str, object]:
        found = dict(pairs)
        return found if len(found) == len(pairs) else {"equal keys": pairs}

    return json.loads(text, object_pairs_hook=build)


def differ(one: object, other: object) -> bool:
    """Compare as text, because Python takes 1, 1.0 and true for equal."""
    return json.dumps(one, sort_keys=True) != json.dumps(other, sort_keys=True)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def hash_event(previous_hash: str, fingerprint: str, receipt: str) -> str:
    return hashlib.sha256((previous_hash + fingerprint + receipt).encode()).hexdigest()


class Dispatcher:
    def __init__(self, ontology: Ontology, actions: ActionRegistry) -> None:
        self.ontology = ontology
        self.actions = actions

    def execute(self, proposal: Proposal | dict[str, object], actor: str) -> dict[str, object]:
        """Run one action once and return its receipt, or raise ProposalRefused."""
        try:
            return self._run(proposal, actor)
        except ProposalRefused as refusal:
            self.keep_refusal(proposal, actor, refusal)
            raise

    def _run(self, raw: Proposal | dict[str, object], actor: str) -> dict[str, object]:
        if not actor.strip():
            raise ProposalRefused("no_actor", "The calling application must supply the actor")
        try:
            proposal = Proposal.model_validate(raw)
            fingerprint = hashlib.sha256(
                canonical({"proposal": proposal.model_dump(), "actor": actor}).encode()
            ).hexdigest()
        except (TypeError, ValueError) as error:  # TypeError: a parameter that JSON cannot hold
            raise ProposalRefused("invalid_proposal", explain(error)) from error
        try:
            with self.ontology.transaction() as connection:
                return self._apply(connection, proposal, fingerprint, actor)
        except (duckdb.TransactionException, duckdb.ConstraintException) as error:
            raise ProposalRefused("busy", "Another connection saved first") from error

    def keep_refusal(self, proposal: object, actor: str, refusal: ProposalRefused) -> None:
        if isinstance(proposal, Proposal):
            proposal = proposal.model_dump()
        text = json.dumps(proposal, default=str)[:4000]  # an agent can send any amount of text
        with self.ontology.lock:
            self.ontology.connection.execute(
                "INSERT INTO refusals VALUES (?,?,?,?,?)",
                [now(), actor, refusal.code, str(refusal), text],
            )

    def _apply(
        self,
        connection: duckdb.DuckDBPyConnection,
        proposal: Proposal,
        fingerprint: str,
        actor: str,
    ) -> dict[str, object]:
        existing = connection.execute(
            "SELECT fingerprint,receipt FROM audit WHERE request_id=?", [proposal.request_id]
        ).fetchone()
        if existing:
            if existing[0] != fingerprint:
                raise ProposalRefused(
                    "id_reused", "Request ID already used with different arguments or actor"
                )
            return json.loads(existing[1])

        specification = self.actions.specifications.get(proposal.action)
        if specification is None:
            raise ProposalRefused("unknown_action", f"No action is called {proposal.action}")
        try:
            parameters = specification.parameters.model_validate(proposal.parameters)
            logged_parameters = parameters.model_dump(mode="json")
            canonical(logged_parameters)  # refuses an infinite number
        except ValueError as error:
            raise ProposalRefused("bad_parameters", explain(error)) from error

        object_type, target_id = specification.object_type, proposal.target_id
        model, key = self.ontology.models[object_type]
        try:
            before, revision = self.ontology.read(object_type, target_id)
        except KeyError as error:
            raise ProposalRefused(
                "unknown_target", f"No {object_type} is called {target_id}"
            ) from error
        if revision != proposal.expected_revision:
            raise ProposalRefused(
                "stale_revision",
                f"{target_id} is at revision {revision}, not {proposal.expected_revision}",
            )
        current = model.model_validate_json(before)
        try:
            updated = specification.transition(current, parameters)
        except ValueError as error:
            raise ProposalRefused("precondition_failed", explain(error)) from error
        try:
            after = encode(model, updated)
        except ValueError as error:
            raise ProposalRefused("bad_result", str(error)) from error
        if getattr(updated, key) != target_id:
            raise ProposalRefused("bad_result", "Action cannot change object identity")

        previous = connection.execute(
            "SELECT sequence,event_hash FROM audit ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        sequence, previous_hash = (previous[0] + 1, previous[1]) if previous else (1, FIRST_HASH)
        receipt = {
            "sequence": sequence,
            "request_id": proposal.request_id,
            "actor": actor,
            "action": proposal.action,
            "object_type": object_type,
            "target_id": target_id,
            "revision": revision + 1,
            "parameters": logged_parameters,
            "before": load(before),
            "after": json.loads(after),
            "committed_at": now(),
        }
        encoded = canonical(receipt)
        event_hash = hash_event(previous_hash, fingerprint, encoded)
        connection.execute(
            "UPDATE objects SET body=?,revision=? WHERE object_type=? AND object_id=?",
            [after, revision + 1, object_type, target_id],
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
        return receipt

    def verify_audit(self) -> int:
        """Check the log and compare it with the live objects. Return the number of receipts."""
        with self.ontology.transaction() as connection:
            rows = connection.execute(
                "SELECT sequence,request_id,fingerprint,receipt,previous_hash,event_hash "
                "FROM audit ORDER BY sequence"
            ).fetchall()
            objects = connection.execute(
                "SELECT object_type,object_id,body,revision FROM objects"
            ).fetchall()
        problems = []
        latest: dict[tuple[str, str], dict[str, object]] = {}
        previous_hash = FIRST_HASH
        for expected, row in enumerate(rows, start=1):
            sequence, request_id, fingerprint, text, parent, event_hash = row
            receipt = json.loads(text)
            if (
                sequence != expected
                or parent != previous_hash
                or event_hash != hash_event(previous_hash, fingerprint, text)
                or request_id != receipt["request_id"]
            ):
                raise AuditError(f"Audit integrity failure at receipt {expected}")
            previous_hash = event_hash
            identity = (receipt["object_type"], receipt["target_id"])
            earlier = latest.get(identity)
            logged = earlier["revision"] if earlier else 0
            if receipt["revision"] != logged + 1 or (
                earlier and differ(receipt["before"], earlier["after"])
            ):
                problems.append(
                    "/".join(identity) + f" was changed outside the log before receipt {expected}"
                )
            latest[identity] = receipt
        for object_type, object_id, body, revision in objects:
            name = f"{object_type}/{object_id}"
            last = latest.pop((object_type, object_id), None)
            logged = last["revision"] if last else 0
            if revision != logged:
                problems.append(f"{name} is at revision {revision}, but its log ends at {logged}")
            elif last and differ(load(body), last["after"]):
                problems.append(f"{name} was changed outside the log")
        problems += ["/".join(identity) + " has receipts but is missing" for identity in latest]
        if problems:
            raise AuditError("Audit integrity failure: " + "; ".join(problems))
        return len(rows)
