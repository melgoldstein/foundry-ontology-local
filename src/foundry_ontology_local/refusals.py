"""Fixed codes for refused proposals. An agent can act on a code without reading prose."""

from pydantic import ValidationError

# Each code and what the sender should do next.
NEXT_STEP = {
    "no_actor": "The application must say who acts. An agent cannot repair this.",
    "invalid_proposal": "Correct the fields of the request.",
    "unknown_action": "Use a registered action.",
    "bad_parameters": "Correct the parameters.",
    "unknown_target": "Check the target ID. No object has it.",
    "stale_revision": "Read the object again. If the change is still right, send the same "
    "request ID with the new revision.",
    "precondition_failed": "The object does not allow this change. Do not repeat it unchanged.",
    "id_reused": "This request ID has already changed an object. Do not repeat the change. "
    "Choose a new ID only for a new wish.",
    "bad_result": "The action itself is wrong. Tell its developer.",
    "busy": "Another connection saved at the same moment. Send the same request again.",
}


class ProposalRefused(ValueError):
    """Nothing was changed. `code` is one of the keys of NEXT_STEP."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.next_step = NEXT_STEP[code]


def explain(error: Exception) -> str:
    """Say which field is wrong. Leave out its value, because it can be secret."""
    if not isinstance(error, ValidationError):
        return str(error)
    text = "; ".join(
        ".".join(str(part) for part in problem["loc"] or ["request"]) + ": " + problem["msg"]
        for problem in error.errors()
    )
    return text[:1000]  # the sender chooses the field names, so they can be very long
