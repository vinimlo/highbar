# AGENTS.md — highbar

## What it is

highbar runs evals for AI agents that behave like tests. A YAML spec says what the agent must do for a message: which tools it calls, in which order, with what, and what it answers. highbar sends the message to the running agent, reads the trace records the agent wrote while handling it, and checks them. A green result means the behavior was verified; anything highbar could not verify is an `error`, never a pass.

## Stack

Python ≥ 3.11, uv, typer + rich (CLI), httpx, pyyaml, jsonschema, pytest, ruff, pyright (strict on `src`). The SDK (`import highbar`, `highbar.sdk`, `highbar.asgi`) loads only the standard library, so it can live in an agent's production image.

## Commands

```bash
make test          # unit + integration tests
make lint          # ruff check
make format        # ruff format
make typecheck     # pyright strict on src/
uv run highbar --help
uv run highbar run [spec-or-dir]       # default: every *.highbar.yaml under specs/
uv run highbar validate [spec-or-dir]
make docs-up       # the documentation site in Docker, on http://localhost:4001
make docs-down
```

Before a commit: `make lint`, `uv run ruff format --check src/ tests/`, `make typecheck` and `make test`.

## How a run works

1. **Parse.** `engine/parser.py` reads the spec against `engine/schema.py`: an unknown key, a wrong type, an invalid regex or a test that asserts nothing is a spec error (exit 2) with a "did you mean".
2. **The agent.** Managed mode (`agent.start`): highbar starts the agent in its own process group, sets `HIGHBAR_TRACES_URL` to a fresh trace file, logs its output to `.highbar/logs/`, and stops it at the end. Attach mode (no `start`): the agent is already running and writes `agent.traces` itself; highbar never stops it.
3. **Each test execution** gets an id, sent in the `X-Highbar-Test` header and available as `{{test.id}}`. Session hooks (`agent.session`) open a clean session per execution. The request and the reply path are configurable (`agent.request`, `agent.response`).
4. **Observation.** The collector reads the trace file from a byte offset: `tool`, `turn` and `hello` records (contract v1; v0 lines are read too). `engine/observation.py` keeps the records whose `context` matches `agent.correlate` (default `{test: "{{test.id}}"}`). A test that checks tool calls or a budget needs a record of its own; without one it is `error` ("not observed").
5. **Assertions.** `function_calls` pairs each expectation with a distinct call (bipartite matching), with `error`, `ordered`, `exclusive` and `forbid`; `response` uses the matchers of `params` (`contains`, `matches`, `not_matches`...). A call's `error` field is the only signal that a tool failed. `budget` is held against the `usage` of the turn's records (`engine/usage.py`), per turn in a turn's `expect` and per execution in a test's or in `defaults.budget`: over a limit is `failed`, unknown is `error`, and known parts over a limit are enough to fail. Usage follows the rules of calls: untagged, it counts for no test, and a budget that holds only without it is `error`; late, it counts for its test, which is judged again. In a window with nothing tagged it counts for that window's test, and unlike calls it still leaves the test before it `error` if a budget there holds only without it.
6. **Repetition.** Each phrasing runs `runs` times and must reach `min_pass`. A late call (recorded after its window) fails its own run, and the test is judged again.
7. **Results.** Three states: `passed`, `failed` (the agent did something else), `error` (could not verify). Exit codes: 0 all passed, 1 something failed or errored, 2 could not run at all, 3 `--max-cost` stopped the run, 4 `--max-errors` stopped it (N executions in a row, 5 by default, whose send failed for one `InfraCause`: HTTP status, connection, timeout, transport or empty body, and endpoint; counted in `engine/streak.py` after each execution, across tests and specs, and the test it stops in is an `error` in the result). Interrupted runs stop the agent first and exit with 130 (Ctrl-C), 143 (SIGTERM) or 129 (SIGHUP).
8. **The report.** `TestRunner.snapshot()` builds the result from the gates, never from what went to the reporter, because a late call changes a test after `on_test_result`. `--report json=<file>` (`reporters/json_report.py`) replaces the file before the first message and writes it again on every way out, so it never shows an older run. Its format is `reporters/report.schema.json`; a new field is additive, and `schema_version` changes only on a break.

## Modules

```
src/highbar/
├── __init__.py            # public API: Highbar (SDK), asgi, run
├── api.py                 # highbar.run(): a spec from Python
├── asgi.py                # middleware: a turn record per HTTP request
├── _narrow.py             # as_dict / as_list for values read from YAML or JSON
├── sdk/                   # core.py (Highbar: tool, record, turn), decorator.py, trace.py, context.py
├── domain/                # models.py (frozen dataclasses), protocols.py (extension points)
├── engine/
│   ├── parser.py, schema.py      # spec → domain models, strict
│   ├── run_spec.py               # one spec against its agent (CLI and api)
│   ├── runner.py                 # executions, windows, late calls, runs
│   ├── observation.py            # which records belong to a test
│   ├── records.py                # llm and retrieval records: a test's own, and untagged ones
│   ├── runs.py                   # runs and min_pass
│   ├── usage.py, prices.json     # tokens and cost: prices, sums per level, budgets
│   ├── streak.py                 # --max-errors: errors in a row for one cause
│   ├── placeholders.py, paths.py, templates.py
│   ├── session.py                # session hooks (commands or Python)
│   └── secrets.py                # ${VAR} values masked in every message
├── adapters/              # subprocess_adapter.py, attached.py, http_client.py, file_collector.py, ports.py
├── assertions/            # function_calls.py, response.py, _match.py, schema.py (JSON Schema)
├── variations/            # LLM paraphrases of a trigger, cached in a committed JSON file
├── redteam.py             # highbar redteam: a spec of attacks, judged by a split code word
├── reporters/             # terminal.py, json_report.py, report.schema.json
├── export/                # braintrust.py: highbar export braintrust, a report over REST
└── cli/main.py            # run, validate, init, variations, compare, redteam, export
tests/
├── unit/                  # one directory per package
├── integration/           # the real CLI end to end; test_api.py drives highbar.run()
│   └── fixtures/agent.py  # a FastAPI agent instrumented with the real SDK (test_full_run.py)
├── docs/                  # every spec in README.md and site/ is validated; the quick start runs
└── fixtures/server.py     # a stand-in agent with switches for each failure mode
```

## Before calling a behavior a defect

- Search `site/guides`, `site/reference/cli.md` and the CHANGELOG for it, with the user's words and their synonyms, and run the existing commands on the case. If it is documented, what is left is a design choice for the maintainer, not a defect.

## One suite per machine

- `examples/trace-contract/agent.py` listens on the fixed port 8733, so two suites at once on the same machine fail `tests/integration/test_contract_only.py`. Run one at a time, and run it alone before calling that failure a regression.

## Conventions

- A green that does not mean "verified" is the worst bug this project can have. Every path to a false green gets a regression test named after its finding code (`test_a7_...`, `test_c1_...`): the codes come from the reviews that found them.
- Messages say what happened and what to do next, in one line. They never show a value that came from `${VAR}`.
- Domain models are frozen dataclasses; extension points are `Protocol`s in `domain/protocols.py`.
- Nothing in the SDK may raise into the agent: a trace write that fails is logged and swallowed.
- Code, messages, docs and commits are in English. Commits follow Conventional Commits.

## Workflow

- Branch from `develop` (`feat/`, `fix/`, `docs/`, `chore/`), open the PR against `develop`. `main` receives releases.
- A PR says what changed and shows it: the output before and after, copied from a real run.
- Agent instructions live in this file only; there is no `CLAUDE.md`.
