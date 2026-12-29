# foundry-ontology-local

Runs an AI agent's change to a record once, on current data, and keeps a receipt.

**The problem: an agent retries and must not reserve stock twice.** An agent asks a tool to reserve three pieces. The answer gets lost, so the agent asks again. A tool that just runs the SQL reserves six. This Python package sits between the agent and the data and returns the first receipt instead.

**Measured:** after a lost answer, the same request again left wrong data in 0 of 100 cases. With a plain SQL tool it was 100 of 100. **The limit:** if the agent makes up a new request ID for the same wish, 100 of 100 are wrong here too.

It keeps your objects as JSON in its own database file (DuckDB). It does not guard tables that you already have.

```console
$ ontology-local
in stock                             12 pieces
reserve 3 pieces                     receipt 1, 9 left
no answer came, same request again   receipt 1, 9 left
reserve 3 more from the old number   refused: stale_revision
the used ID, but for 4 pieces        refused: id_reused
audit                                stock and log agree, receipts: 1
```

**What is not in here:** no AI model and no agent. The requests above are fixed text, and no real model has used this package yet. The stock is invented.

**About the name:** Foundry is Palantir's data platform. Its "ontology" describes a business as objects, links and the actions that may change them. This project uses that idea on a small scale. It does not come from Palantir, does not connect to Foundry and does not copy its interfaces.

## Stock and log after five faults

A result is wrong if the stock or the log differs from what the agents were allowed to reserve. A script plays the agents.

| What happens | Plain SQL tool | SQL in a transaction, with a stock check | This package |
|---|---|---|---|
| The answer gets lost, the agent sends the same request again | 100 of 100 wrong | 100 of 100 wrong | 0 of 100 wrong |
| The program dies, once before each SQL statement and once before the answer | 2 of 3 wrong | 1 of 5 wrong | 0 of 8 wrong |
| 12 in stock, two agents want 8 each and reserve in the same moment | 100 of 100 wrong | 0 of 100 wrong | 0 of 100 wrong |
| 12 in stock, two agents want 8 each and decide from the same old number | 100 of 100 wrong | 0 of 100 wrong | 0 of 100 wrong |
| The answer gets lost, and the agent makes up a new request ID | 100 of 100 wrong | 100 of 100 wrong | **100 of 100 wrong** |

- A transaction and a stock check already cure the two cases with two agents. The request ID cures the repeats. You can build the same into your own SQL tables. This package is that work, for objects in its own file.
- **The last row is the main limit:** the package knows a wish only by its request ID.
- **Conditions:** 28 December 2026, Windows 11, Python 3.12.16, DuckDB 1.5.6. The crash ends the process. A power cut was not tested.
- **Repeat it:** `python benchmarks/faults.py`. A test compares this table with the [stored result](benchmarks/faults.json).

## Install and try it

You need Python 3.11 or newer.

```bash
git clone https://github.com/melgoldstein/foundry-ontology-local.git
cd foundry-ontology-local
python -m pip install -e '.[dev,mcp]'
ontology-local demo --database demo.duckdb
ontology-local inspect --database demo.duckdb
ontology-local audit --database demo.duckdb
```

`inspect` and `audit` open the file read-only. They refuse a database that this package did not create.

## From a request to a receipt

One database transaction covers all steps. If one fails, or somebody presses Ctrl+C, nothing is saved.

1. **Known request ID?** The same request gets its old receipt back. Any other request with this ID is refused.
2. **Allowed?** The action must be registered, its parameters must fit, and the object must still have the revision that the agent read.
3. **Change.** Your function returns the new object. If JSON cannot hold it exactly, it is refused.
4. **Save.** The object and the receipt are written together.

Refused requests are kept in their own table. Each gets a fixed code: [all codes and what to do next](docs/LIMITS.md#refusal-codes).

## Write an action of your own

An action is a function. It gets the object and the parameters and returns the new object:

```python
def change_city(parcel: Parcel, request: ChangeCity) -> Parcel:
    if parcel.shipped:
        raise ValueError("The parcel has already left")
    return parcel.model_copy(update={"city": request.city})
```

[The whole program](examples/own_action.py) runs as it is. Take the actor from your login, not from the agent. An action must only compute. An email that it sends cannot be rolled back.

## Give the actions to an agent over MCP

MCP is the protocol that many AI programs use to call tools. This command offers the demo stock to one client:

```bash
ontology-local serve --database demo.duckdb --actor alice
```

For your own actions, call `serve(dispatcher, actor="alice")` from `foundry_ontology_local.mcp_server`.

- Each registered action becomes a tool with the fields of your Pydantic model. The tool `read_object` returns an object and its revision.
- **The actor belongs to the session.** It is set when the server starts, and [no tool has a field for it](tests/test_mcp.py).
- The actor is a name, not a login. The client can read every object. No real AI program has been tried. [More on these limits](docs/LIMITS.md#over-mcp).

## What the audit notices and what it cannot know

Each receipt holds the actor, the action, the state before and after, and a hash over the previous receipt. `audit` checks this chain and compares it with the live objects. It notices an edited, added or removed receipt, a deleted log, and an object that was changed or deleted with SQL. It runs only when you start it. An action does not check the old receipts first.

It cannot notice a changed starting value, link or refused request, or a complete forgery by somebody who can write to the file. [Why, and what helps](docs/LIMITS.md#what-the-audit-cannot-know).

## Other limits

There is no migration for changed models. While one process writes, no other can open the file. Refused requests are stored with all their values. A checked action took 16.84 ms, a bare SQL update 1.28 ms. [All other limits](docs/LIMITS.md#other-limits).

## Do the tests notice a missing guard?

`python tests/break_guards.py` removes 54 guards, one at a time. Each time at least one test must fail. CI runs this script and the tests on every push.

## Who wrote this, and when

AI coding tools wrote the code, the tests and this page. The repository holds no record of a line-by-line check by a person.

This repository was created on GitHub on 29 October 2026. Five commits carry earlier dates, from 3 to 28 October 2026.

MIT licence. [How to contribute](CONTRIBUTING.md) · [Portfolio](https://melgoldstein.com/)
