# Development

Install the project in a virtual environment with `python -m pip install -e '.[dev,mcp]'`.

Before you submit a change, run:

- `python -m pytest`
- `python -m ruff check .` and `python -m ruff format --check .`
- `python tests/break_guards.py`, which takes a few minutes

A change in behaviour needs a test that fails without it. A new guard also needs an entry in `tests/break_guards.py`.

If you change how an action is saved, run `python benchmarks/faults.py` and `python benchmarks/bench_actions.py` again. Both write their results into `benchmarks/`. Then correct the numbers in the README and in [docs/LIMITS.md](docs/LIMITS.md). A test compares them.
