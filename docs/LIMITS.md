# Refusal codes and limits

This page belongs to the [README](../README.md). The main limit stands there, on the first screen: the package knows a wish only by its request ID. An agent that reads again and makes up a new ID for the same wish reserves twice.

## Refusal codes

Every refusal has a fixed code, so an agent can react without reading prose.

| Code | What to do next |
|---|---|
| `no_actor` | The application must say who acts. An agent cannot repair this. |
| `invalid_proposal` | Correct the fields of the request. |
| `unknown_action` | Use a registered action. |
| `bad_parameters` | Correct the parameters. |
| `unknown_target` | Check the target ID. No object has it. |
| `stale_revision` | Read the object again. If the change is still right, send the same request ID with the new revision. |
| `precondition_failed` | The object does not allow this change. Do not repeat it unchanged. |
| `id_reused` | This request ID has already changed an object. Do not repeat the change. Choose a new ID only for a new wish. |
| `bad_result` | The action itself is wrong. Tell its developer. |
| `busy` | Another connection saved at the same moment. Send the same request again. |

## Over MCP

- The actor is a name, not a login. Whoever can start the program can choose it.
- The tools have no field for the actor. [The tests](../tests/test_mcp.py) try to send one in three places: two are refused, and in the message metadata it is ignored.
- The client can read every object of every registered type.
- This was tested with a scripted client only, not with a real AI program.

## What the audit cannot know

- **An object that no action has changed yet.** `put` writes no receipt. A changed starting value stays unseen.
- **Links and refused requests.** A link connects two objects, for example a part and its substitute. Neither links nor refused requests are part of the chain.
- **A complete forgery.** Whoever can write to the file can build a new log and matching objects. Copy the last hash to another place if you need that proof.

## Other limits

- There is no migration. A model with changed fields cannot open old objects. Changed validators are not noticed.
- Pydantic versions do not always describe the same model in the same words. The two differences that were found between 2.10 and 2.14 are handled, for `dict` and for `Decimal` fields. A new difference would look like a changed model. Then the file opens only with the older Pydantic version.
- While one process has a DuckDB file open for writing, no other process can open it. Stop `serve` before you run `audit` or `inspect`.
- `put` refuses values that do not survive JSON, such as `SecretStr` or infinite numbers.
- Refused requests are stored as text, with all their values.
- A checked action took 16.84 ms (median of 300, file on disk), a bare SQL update 1.28 ms. Other programs were running on the PC, so take this as a rough size. `python benchmarks/bench_actions.py` repeats it and replaces the stored times. A test then fails until this page shows the new ones.
