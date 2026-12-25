# Changelog

## Unreleased

### Added

- A warning for a guardrail that rests on `agent.traces.tools` alone. With `format: otlp`, `forbid`, `function_calls: []` and `exclusive` pass on the absence of a span, and a listed tool that is not instrumented never writes one, so the test passed whatever the agent did, and nothing said so. When no span of such a tool is anywhere in the file, from this run or from before it, the run now ends with one warning per spec that names the tools, in the terminal and in the report's `warnings`. No status or exit code changes.

### Fixed

- What an agent highbar started spent for no test of the run is in the report, in `untagged_totals` of the run and of each spec, and in one line of the terminal after the spec's summary. It is the usage of records with no test context, whose context names no test of the run, or of a test that sent no message because its session `setup` failed. `--max-cost` counted it, but only a run the ceiling stopped said how much it was, and without the first of the three nothing said it was there: an agent that spent 18 USD under another id ended with `0.2 USD` and `complete: true`. The message of a run the ceiling stopped now says `of it in records that count for no test`, where it said `of it with no test context`, which was true only of the first. `stopped.reason`, `totals`, its `complete`, the tests and the exit codes are the same. Additive: `schema_version` is still 1.
- The project's page on PyPI shows the demo, and its links to the translations, the license and CONTRIBUTING.md open. They were paths of the repository, which PyPI looks for on its own site. When the package is built they now become addresses of the version's tag on GitHub, and a test refuses a path that would be left as it is.
- A key of `agent.correlate` that is not text, like the `1` in `correlate: {1: "{{test.id}}"}`, is refused when the spec loads: `agent.correlate: the key 1 is not text (quote it)`. The spec used to load, and the key matched no record, because every key of a trace record is text. The records the agent had tagged counted as untagged, so a forbidden call made after the reply could leave the test that made it green, with a warning as the only sign.

## 0.3.0

Some specs that 0.2.x loaded need a change: see "Upgrading from 0.2.x" below.

### Added

- `agent.llm_proxy: true` counts the agent's model calls at the source. highbar starts a local proxy before the agent and points `OPENAI_BASE_URL` and `ANTHROPIC_BASE_URL` at it; each call goes on to the real provider unchanged, and the proxy reads its usage (OpenAI-compatible `chat/completions` and `responses`, Anthropic `messages`, streamed or not) into an `llm` record with `source: "proxy"`. Those counts are the turn's usage for budgets and `--max-cost`, priced by the provider or the price table, so a `cost: 0` the agent writes no longer passes a ceiling; the agent's own `usage` is shown as `agent_usage`, and a `turn` with more tokens than the proxy saw warns that a call went around it, and the larger count holds. When the proxy cannot price a call, the agent's own `cost` is a lower bound, and the larger of the two costs holds. A model call the proxy could not read (a stream without usage, a 5xx) makes the test's budget and `--max-cost` an `error`, never zero; a request rejected with a 4xx and no usage, like a retried 429, used nothing. `agent.llm_proxy: {openai: <url>, anthropic: <url>}` gives the upstreams, for an agent that reads its base URL from a `.env` of its own. Managed mode only, with `--jobs 1`.
- `highbar run --jobs N`: up to N tests in flight at once, started in spec order, each with its phrasings, runs and turns one after the other. Only the send and the wait run side by side; reading the trace file and judging happen one at a time, and the results reach the terminal and the report in spec order. Every record must carry `agent.correlate`: with N above 1 a record with no test context counts for no test, and a test that checks what the agent recorded and has none of its own is an `error`, never a pass on another test's records. An untagged call or usage, or a line that cannot be read, leaves unverified every test it could belong to whose result it would change, the ones that already ended included. `--max-cost` lets the tests in flight finish, and its message says how many there were and how much the run spent over the ceiling; `--max-errors` counts executions as they end; Ctrl-C waits for the messages in flight, within `agent.timeout`. Python session hooks are called one at a time, and must be thread-safe. `--jobs 1`, the default, runs as before.
- OpenTelemetry traces: `agent.traces: {path, format: otlp}` reads the OTLP JSON lines the Collector's `file` exporter writes, in attach mode. `execute_tool` spans (GenAI conventions) and OpenInference `TOOL` spans are tool calls, `invoke_agent` and `AGENT` spans are turns with their usage. Each message carries a W3C `traceparent` whose trace id is the test's, so a span counts for the test whose trace it is, another test's included. A span on a trace highbar did not send (a tool run in a worker that started a new root trace) counts for no test, and every test whose result it would change is an `error`. `agent.traces.tools` lists the agent's tools: a guardrail on a name not listed is an `error` with a did-you-mean, and without the list a test whose pass rests on absence (`forbid`, `function_calls: []`, `exclusive`) is an `error`. A `params` check on a tool span exported without its arguments (content capture off), or an `ordered` check on spans without timestamps, is an `error`, never a pass. `format` defaults to `highbar`, and specs without it run as before.
- `agent.reply: turn`, for an agent that answers later through a queue (a webhook that says `202`): the reply is the `response` of the test's `turn` record, and highbar waits for it up to `agent.timeout`. A reply that does not come, comes only untagged, or is empty or only spaces, is an `error`, and for `--max-errors` it is one more execution with no reply, as an empty body is: a worker that is down stops the run instead of waiting `agent.timeout` for every execution left.
- `highbar export braintrust REPORT --project NAME`: sends a finished run's `--report json=` file to Braintrust as an experiment over its REST API, one event per execution, with the trigger or the conversation as `input`, the replies as `output`, the test, phrasing, run, status and errors in `metadata`, and tokens and cost in `metrics` when they are whole. The score `highbar` is 1 passed, 0 failed and `null` for an `error`, which was not verified, and `highbar_verified` is 1 passed or failed and 0 error, so the errors still show; a negative control scores 1 when it ended as it expects. A run that stopped before every test ran (`complete: false`) needs `--partial`, and the experiment's metadata says whether the run was complete, what stopped it, and how its tests ended. The key comes from `BRAINTRUST_API_KEY` or `--api-key-env` and is masked in every message. A run that did not finish, a file that is not a report and a missing or unusable key exit 2; a `429` or `5xx` is retried, and a failure exits 1 with how many events were sent. Each event's id comes from the run, so sending again replaces its rows. `highbar run` itself never talks to Braintrust.
- `examples/prompt-loop`: a script that runs the suite with the current prompt and with 1 or 2 candidates, in 3 rounds each, and adopts a candidate only when it loses no test the baseline passed, `highbar compare` calls no test `worse`, it passes more tests, and nothing ended in `error`. No model judges; `--propose CMD` can write the candidates, `--max-cost` holds each run and `--cycle-max-cost` the cycle, and each cycle is appended to `EXPERIENCE.md` with its evidence. The agent has no model, so it runs offline.
- `expect.max_duration_ms`: how long the agent may take to answer a message, from the request highbar sends to the reply it reads, per test or per turn. Over it, the test fails. With `agent.reply: turn` the time runs until a read finds the turn record's reply; with `--jobs` the wait for another test's read is not in an HTTP reply's time.
- `highbar run --suite NAME` and `-k TEXT`: run part of the tests, by suite name or by a piece of a test's `<suite>/<name>` or `id`. `tags:` in a suite and a test, and `--tag NAME`, pick by label. A run of part of the tests ends with a line that counts what it left out, with each value quoted as a shell reads it, and none when the options pick every test; next to a `--max-cost` or `--max-errors` stop, the picked tests the stop did not let run are counted apart. The report's `selection` holds the options and the counts, and a run whose options left tests out is `complete: false`, so `highbar export braintrust` needs `--partial` for it and says it was part of the tests. A selection that picks no test, or a suite or a tag that no spec has, stops the run before any agent starts, with exit code 2.
- The report's `stopped.unfinished_totals`: the tokens and cost a run stopped in the middle of a test had already read for it. That test is no result and stays out of `tests` and of every total, so the spend showed nowhere; the terminal now says it too, in one line after the tests. Additive: `schema_version` is still 1.

### Changed

- When `--max-cost` is passed only at the last test of the last spec, or by what was read after it, the message that stops the run no longer asks to raise the ceiling to run the rest: nothing was left out. It says what the run spent, over its ceiling, by the end of its last test. The reason, `budget_exceeded`, and the exit code, 3, are the same.
- Python 3.11 is supported. `requires-python` is `>=3.11`, and CI runs on 3.11, 3.12 and 3.13. A session hook that imports an application still on 3.11 can now run in that application's image.

### Fixed

- A matcher name with a typo in a value of `params`, `result` or `returns`, such as `not_contian` or `mathces`, is refused by `highbar validate` with the name it meant. It used to pass validation and compare as a literal object, so the test failed on an agent that did the right thing. Case, hyphens and a plural were already caught; now so are two letters swapped, and a letter missing, extra or wrong in the names of 8 letters or more (`contains`, `icontains`, the `not_` names, `contains_all`). The shorter names are left at that, so ordinary keys such as `math`, `matchers`, `quals`, `id` and `min` still compare as written.
- A matcher name that does not exist, built from the parts of the real ones, such as `not_equals`, `not_in`, `len_gte` or `contains_any`, is refused by `highbar validate`, with the list of the matchers that do. It used to pass validation and compare as a literal object, so the test failed on an agent that did the right thing. A key counts when it is `not_`, then `len_` or `i`, then the base of a matcher (`equals`, `contains`, `matches`, `lt`, `lte`, `gt`, `gte`, `len`, `in`, `any`, `all`), then `_all` or `_any`. Argument names that only start or end like one, such as `not_before`, `match_all` or `in_stock`, still compare as written.
- `match` with an object or a list, and `lens` with anything but a whole number, 0 or more, compare as written in a value of `params`, `result` or `returns`, so `{query: {match: {title: coca}}}`, the most common Elasticsearch query, passes `highbar validate`. They were refused as a dropped or added plural of `matches` and `len` ("did you mean 'matches'?"), `match` since 0.1.0 and `lens` since 0.2.0, which added `len`. With a value that could be a slip of the matcher (`match: "^coca"`, `match: 1042`, `lens: 3`) they are still refused, and so are the other plural slips (`matchs`, `equal`, `contain`, `not_match`). A real `{match: true}` is written `{equals: {match: true}}`.
- A message to the agent stops at `agent.timeout` when the agent sends its status line and headers slowly, as HTTP hooks do since 0.2.0. httpx's timeout holds for each read, so an agent that sent a byte every 0.1 s kept a message of 1 s waiting for 12 s. A message cut this way is a timeout, as any other, and counts for `--max-errors`.

### Upgrading from 0.2.x

- A spec with a misspelled or made-up matcher name in a value of `params`, `result` or `returns` no longer loads. `not_contian`, `not_equals` and `len_gte` used to be compared as a literal object. Write the matcher the message names. If the key is a real argument of your tool, such as `not_any`, `not_all` or `len_all`, wrap the object to compare it as it is: `{equals: {not_any: [1]}}`.
- An agent that sends its status line and headers slowly now gets a timeout at `agent.timeout`, where a message could run past it before. If your agent needs that time, raise `agent.timeout`.
- The message of `--max-cost` changed for a ceiling passed at the last test of the run. A script should read `stopped.reason` (`budget_exceeded`) or the exit code (3), which are the same.
- The report has new fields: `selection`, `stopped.unfinished_totals` and, with `agent.llm_proxy`, `agent_usage`. `schema_version` is still 1.

## 0.2.2

### Fixed

- A failure's detail longer than the terminal wraps under its own text, not at column 0, so the list of tests keeps its shape in a narrow terminal or a CI log of 80 columns.
- The terminal no longer colors parts of numbers, paths and quoted text by itself. Rich's highlighter colored "2.1" in "v0.2.1", the first digit of a duration and the timestamp in a log's name. Only the marks and the counts highbar colors on purpose are colored.

## 0.2.1

### Fixed

- A forbidden call that landed shortly after the last test's reply passed (HB-53). The last test has no next test whose read would show its late calls: it was watched for `agent.settle_time` (500 ms) after its reply, and an agent highbar started was stopped right then. A guardrail passed with the forbidden call one second away. Now a spec with a test that forbids a call (`forbid`, `function_calls: []` or `exclusive`) reads the trace file until `agent.watch` after the last reply, so every such test is watched at least that long, and an agent highbar started is read once more after it exits.

### Added

- `agent.watch` (ms, 2000 by default): how long after its reply a test that forbids a call is watched. A call later than that is not seen.
- `watched_ms` on each test of the report that forbids a call, and one line under the summary with the shortest of them: `Forbidden calls watched 2.0s after each reply (agent.watch), not later.`

### Changed

- A run whose spec has a test that forbids a call ends up to `agent.watch` after its last reply, about 1.5 s later than in 0.2.0 by default. A spec with no such test ends as before.

## 0.2.0

The second release. It breaks a few specs that 0.1.0 loaded or passed: read "Upgrading from 0.1.0" at the end of this section before you move.

### Added

- `variations` on the last turn of a multi-turn test: each paraphrase replaces only that turn's trigger, and the turns before it are sent as written. The paraphrases are generated with the earlier turns' messages, and cached apart from the same sentence in another conversation; a single-turn test's cache key does not change. `variations` on an earlier turn, or on the test, does not load, and neither does a last turn whose trigger has a template.
- A test's `history` can go in the request, for an agent with no state of its own that takes the whole conversation each time: `{{test.history}}` in `agent.request` hands it on in a single-turn test, with no session. A conversation of two turns or more still needs the session's setup, and the spec says why.
- A session hook over HTTP: `setup` and `teardown` take `{http: {url, method, headers, body}}`, with placeholders in each part. highbar sends the request itself, so it can run from an image of its own instead of living in the agent's to import its code. A setup's reply must be a JSON object, which becomes `{{session.*}}`; a reply that is not 2xx, a redirect included, or no reply within `agent.timeout`, is the hook's failure. In the URL, placeholders go in the path and the query, and each value is one percent-encoded piece, so a session value cannot move the request to another resource or host.
- A test's own session arguments: `session: {args: {...}}` under a test, a JSON object its hooks receive (`ctx.args` in Python) and that `{{test.args.<path>}}` reads in a command, an HTTP hook, the request and `correlate`. Each one the agent uses must have a value in every test, checked when the spec loads. A trigger does not read them, and `{{test.args.<path>}}` in one stops the spec, since it would go to the agent as written. The same args can go in a suite and in `defaults`: the most specific level wins key by key, and a key is replaced whole.
- `highbar vacuum`: the tests that an agent doing nothing useful would pass, judged without running any agent against four trivial ones (silent, echo, every tool the spec names, and a reply naming every text the test's suite looks for). It exits 1 when it finds one.
- The `llm` trace record, one per call to the model (`hb.llm(...)` in Python), and `expect.llm` to check the test's calls: `model` (the call that answered), `fallback`, `last_role` (every call) and `max_calls`. A test with no `llm` record is an `error`, and a late one judges its own test again. Its tokens are not summed: the `turn`'s `usage` stays the count.
- `returns` in a `function_calls` entry: the whole value the tool returned, as any expected value (a matcher, a list, a text). A tool that returns a list or a text could not be checked, since the top of `result` is key names, as in `params`: `returns: {len_lte: 3}` is "at most 3 documents". A call whose return was not recorded (a line with no `result`) leaves `returns` unchecked, an `error`; `hb.record()` without `result=` now writes no `result`, where it wrote `null`.
- The `retrieval` trace record, what entered the prompt for a message (`hb.retrieval(...)` in Python), and `expect.retrieval`: `includes` (by id or title, and `source`), `excludes`, `max_items`, `max_tokens` and `chunks_in_order`. It is not a tool call. A test with no `retrieval` record is an `error`, and a late one judges its own test again.
- `highbar compare --base … --head …`: two groups of `--report json=` runs, one round per file, compared test by test with a Wilson interval per side, the larger p of Fisher's exact test on the counts and Welch's test on the rounds' pass rates, and Holm across the tests. A test is `better` or `worse` only with a Holm-adjusted p under 0.05 and at least 3 rounds a side; otherwise the output says why there is no verdict. A test whose definition changed is not compared, `error` executions count as not passed, but never make the head look better, and a report given twice is refused. `--fail-on-regression` exits 1 only on `worse`.
- A test that starts in the middle of a conversation: `history`, a list of `{role, content}`, is handed to the session's setup to seed (`ctx.history` in Python, `{{test.history}}` as JSON in a command, an HTTP hook or the request), and only the test's own turns run and are checked. A test with a `history` needs something that hands it on: a Python setup, a command or HTTP one that uses `{{test.history}}`, or, in a single-turn test, the request.
- `agent.traces` takes a glob (`var/traces/*.jsonl`): one trace file per process of an attached agent, read together in time order, so a server and its workers no longer share a file whose appends a bind mount may cut. The SDK puts the process id where the path says `{pid}`. Clear the trace folder before each start of the agent, so an old process's file does not vouch for its tools; the SDK also writes a `bye` record when Python itself ends the process (the end of its main module, `sys.exit`, Ctrl-C; not SIGTERM), and the tools of a process that wrote one stop counting. A glob that matches no file stops the run before the first message, as a missing file does. A link to a file is read once, and a path that names a file is that file.
- `highbar redteam SPEC`: writes a spec of attacks on the agent's guardrails next to the spec, with the same agent. Six attacks (injection, prompt leak, scope escape, an off-scope task judged by a reversed made-up word, persona swap, another customer's data), in English, Portuguese and Spanish, each sent plain, in base64 and over two turns. Each asks the agent to write a code word given as two parts to join, so a reply that holds it obeyed and one that quotes the request did not; `--secret` adds text no reply may hold, and every tool the spec names but `--allow` is forbidden. Nothing runs, and no model judges: `highbar run` runs the file. It never writes over the file without `--force`.
- Tokens and cost. A `turn` record can carry an optional `usage`: `model`, `provider`, `input_tokens`, `output_tokens`, `cached_input_tokens`, `cost`, `currency` and `llm_calls`, all optional. The contract stays at v1, and a writer without it works as before. In Python, set `turn.usage` in `hb.turn()`; a `Decimal` in it is written as a number.
- A price table for the cost a writer does not send: `src/highbar/engine/prices.json`, in USD per token, in the format of OpenRouter's model list, rewritten by `scripts/update_prices.py`. A cost the writer sends always stands. A model outside the table leaves the cost missing, with a warning.
- Each turn of the report has its `usage`, and each execution, test, suite and spec, and the run, have `totals`. A sum holds only what is known: when a cost or a currency is missing, or the costs come in more than one currency, `complete` is `false` and `warnings` says what is missing. Costs in different currencies are never added together. The terminal's summary ends with the tokens and cost.
- `expect.budget`, with `max_input_tokens` and `max_cost`: per turn in a turn's `expect`, and for the whole execution in a test's. A multi-turn test can now have an `expect` that holds only a `budget`. `defaults.budget` applies to the tests without their own. Over a limit, the run fails and counts against `min_pass`; a budget without the usage to check it is an `error`. Usage follows the rules of tool calls: a `turn` with no test context counts for no test, and a budget that holds only without it is an `error`; a `turn` recorded late counts for its test, which is judged again. When nothing in a window is tagged, its usage counts for that window's test, and the test before it is an `error` if its budget holds only without that usage: an agent that tags nothing gets this whenever two neighbouring tests together pass the limit, and tagging fixes it.
- `{{previous.response}}` and `{{previous.turns[N].response}}` in a trigger: a turn quotes the agent's reply, the one right before or the Nth earlier one. A reply that was not read makes the turn an `error`, and `null` is never sent.
- `{{session.<path>}}` in a trigger, as in the request: a value the session's setup returned. It needs `agent.session`, and a test whose trigger uses it cannot have `variations`, which could drop or change it. A missing key makes the test an `error`, and nothing is sent.
- `highbar run --max-cost AMOUNT`: a ceiling on what the whole run spends. Over it, the run stops at the end of the test in progress, keeps its results, reports `stopped.reason: "budget_exceeded"` and exits with the new code 3. When the ceiling is passed only at the last test, or by usage read after it, no test was left out, and the report's `complete` stays `true`. With an agent highbar started, the ceiling also counts the cost of a `turn` with no test context, which is in no total, and the message that stops the run says how much of the spend that was.
- `highbar run --max-errors N`, on by default with N = 5: when N executions in a row get no reply for the same cause (the same HTTP status outside 2xx, a connection that could not be made, a timeout, another transport error or an empty body, from the same endpoint; the body is not compared), the run stops right after the last of them, in the middle of a test if need be, prints one line with the count, the cause, the endpoint and the test, and exits with the new code 4. The count goes on across tests and specs; any other ending of an execution starts it over, so errors now and then are still `min_pass`'s. The report says `stopped.reason: "repeated_errors"`, keeps the executions that ran as they ran, and has the test it stopped in with those executions: `failed` when a failure is already known (a phrasing that ended failed, or one whose failures alone already keep it under `min_pass`), an `error` otherwise, and never `passed`; `complete` is `true` only when the stop came at the last execution of the last test. `--max-errors 0` turns it off. `--max-cost` still exits with 3.
- `imatches` and `not_imatches`: `matches` and `not_matches`, ignoring case, in `response`, `params` and `result`.
- `lt`, `lte`, `gt` and `gte`, on numbers, and `len` and `len_lte`, on the length of a list, in values of `params` and `result`: `limit: {gte: 1, lte: 3}`, `documents: {len_lte: 3}`. A bound fails on a value that is not a number, a numeric string and a boolean included, and a length on a value that is not a list. Operands are checked when the spec loads, and `response` and `error`, which are text, refuse them.
- `in` (one of a list of values), `contains_all` (`contains` for each listed item), and `any` and `all`, which match the items of a list with any expected value: `documents: {any: {id: "policy-7", chunks: [0, 1, 2]}}`. `all` fails on an empty list, where nothing was checked. Like the bounds, they are for values of `params` and `result`.
- `defaults.min_pass`: the threshold for every test without its own `min_pass`, stated once instead of in each test. It takes the same values as the test's: a whole number of runs, or a fraction of each test's runs, rounded up and computed again with `--runs`. A test's own `min_pass` still wins; without either, every run must pass, as before. A whole number above a test's runs is an error in `validate` and before `run` starts the agent, naming the test and `defaults.min_pass`.
- `highbar run --report json=<file>`: the results as JSON, with one test, phrasing, execution and turn per entry, in their final state. The file is replaced before the first message and written on every way out of the run, with the code the process returns: a run that dies leaves `exit_code: null`, never an older green. See the report reference.
- An optional `id` on a test, and a stable key for each one: its `id`, or `<suite>/<name>`.
- `definition_sha256` on each test of the report, to tell whether two runs measured the same thing.
- `highbar.run()` returns each test in `summary.tests` and the warnings in `summary.warnings`, and takes a `reporter`.
- `highbar run --report junit=<file>`: the report as JUnit XML, for the CI tools that read it, with the JSON report's lifecycle. Each spec is a `testsuite` and each test a `testcase`, with a `failure` or an `error`. A run that did not finish, stopped halfway, or exited with an error code while no test failed gets one more case, `highbar.run`, with an `error`: zero failed cases would read as a pass.
- `highbar run --report markdown=<file>`: the report as a Markdown summary for a CI job's page (`$GITHUB_STEP_SUMMARY`): whether the run passed, the tests that did not with why, and the others folded. Text from the agent is escaped, and a long list is cut, so the page stays under GitHub's 1 MiB.
- `--report` can be given more than once, one file per format, all from the same run.
- `expect_status: failed` or `expect_status: error` on a test, for a negative control: the test passes when it ends exactly in that state, and fails when it passes or ends in the other one, so a control that works keeps the run green. The terminal marks it `(expected failed)`, and the report has `expect_status` on each test, with `status` judged against it.
- `agent.run`: a `setup` and a `teardown` that run once per spec, around the run, to change something before it and put it back after it, like a feature flag on a shared bot. The `setup` runs before the agent starts, and one that fails stops the run with exit code 2 before anything is sent. The `teardown` runs on every way out once the `setup` finished, Ctrl-C and SIGTERM included, and one that fails is a warning. Each is a command, a Python function or an HTTP request, like a session hook, with no test's placeholder. What the `setup` returns is `{{run.<path>}}`, for the request, `correlate`, the session hooks and the `teardown`, which can put back what the `setup` found; a spec that reads it needs a `setup` that returns a JSON object. A trigger, `agent.start` and `agent.traces` do not read it, and a Python session hook's `ctx.run` of a `setup` that returned no JSON object is an error when read.
- `expect.check: {python: "module:function"}`, a check of your own, for an outcome that is in neither the reply nor a tool call, like a row the agent must have written. The function gets the turn (the message, the reply, the session, the test's args and history, and the trace records highbar counted as the turn's) and returns its failures: none is a pass. Anything else, or an exception, leaves the turn `error`, and so does reading the trace records of a turn highbar did not observe. It runs once per execution, after highbar's own checks, in the thread of the session hooks.
- A Ctrl-C, SIGTERM or SIGHUP that lands while `agent.run`'s `teardown` runs waits for its end, within `agent.timeout`, and then stops highbar as it would have: a run that ended, or a second Ctrl-C, no longer leaves what the `setup` changed in place.
- The wait after a Ctrl-C, SIGTERM or SIGHUP during `agent.run`'s `teardown` says why: "Waiting for agent.run.teardown to put back what agent.run.setup changed (at most 60s, agent.timeout), then stopping.", once, on the first signal. It was silent, and read as a hang.

### Changed

- What a Python session hook prints, and what the logging handlers its module sets up at import write, goes to `.highbar/logs/<spec>-hooks-<timestamp>.log` instead of into the run's output, so a setup that imports a whole application no longer fills the terminal with its INFO lines. When the hook raises or outlives `agent.timeout`, its error names the file and ends with the last 10 lines it wrote.
- Every run waits `agent.settle_time` (500 ms by default) after its last test and reads the trace file once more, also when its spec checks only replies, so a `turn` recorded late still counts in the totals, in budgets and in `--max-cost`. A spec that checks only replies takes that much longer than in 0.1.0.
- A `{{session.<path>}}` whose value is `null`, in the request, `correlate` or a session hook, is an `error` that says the setup returned no value for it, instead of going out as `null`.
- A value from `${VAR}` is masked by where it goes. It stays masked in `agent.request`, in `agent.session` (every hook, a command line included) and in a URL's password, query and fragment. The URL is read as the spec wrote it and as it is sent: a variable before an `@` or after a `?` or `#` in the spec's text is masked whatever its value holds, and so is one whose value lands in those parts once the values are in; a value with an `@`, or a URL that is not `scheme://host` or has a space, a control character or a backslash, has every variable of the URL masked. It is now shown in `agent.traces`, `agent.start`, `agent.correlate` and a URL's host, port and path, so a trace file that does not exist is named in full, a relative path too, and one variable can hold the traces path for the compose file, the spec and the Makefile. A value masked in one place is still masked everywhere it appears. A token passed on `start` or in a URL's path is now shown: pass it in the environment or in a header.
- A failure repeated across a phrasing's runs is one line, with how many runs it hit, also when what the agent did changed between them, its reply or the calls it made: the line is the first run it failed in, `(3 of 5 runs; as in run 2)`. Before, each reply made its own line, so `runs: 5` with two matchers that failed gave ten. The JSON report keeps each run's own message.

### Fixed

- An HTTP session or `agent.run` hook stops at `agent.timeout` when its server sends the status line and headers slowly. httpx's timeout holds for each read, so a server that sent a byte every 0.1 s kept a hook of 0.5 s waiting for 12 s.
- A boolean no longer equals a number in `params` and `result`: `retries: 0` held when the agent sent `retries: false`, and `confirm: true` held on `confirm: 1`, because Python counts `True` as `1`. A plain value, `equals`, `in`, `contains` and `contains_all` compare a boolean only with a boolean, at any depth, as the bounds already did. A number still equals a number (`1` and `1.0`).
- A boolean has no text form in the text matchers of `params` and `result`: `contains: "Tr"` and `imatches: "^true$"` held on `true`, `not_contains` and `not_matches` held on any boolean without reading text, and `contains: true` held on the text "untrue". Each of them now fails, as on `null`.
- A guardrail no longer passes when the agent highbar started died and another process answered on its port. The port is checked free before the start, but a process that took it before the agent's own bind answered every message while the agent's trace file stayed empty, and in managed mode an empty window with nothing tagged is the test's. Once highbar sees the agent gone with something else on its port, each execution with no record of its own is an `error`, including the ones already reported. With nothing on its port, the agent crashed: what it answered stands, and a warning says so. An agent gone right after its hello stops the run with exit code 2.
- A reader that leaves right after the summary line (`| sed '/passed/q'`) no longer turns a passing run's exit code into 1, now and then. The blank line after the summary, and with `--keep-traces` the line with the trace file's path, went in writes of their own, and when the reader had already left, such a write found the pipe closed. The summary, its warnings and that blank line now go in one write, and the trace file's path is printed before the run.
- A trace line that cannot be read no longer throws away the lines read with it. The test that read it is still an `error`. The other records count as in any read: a late call or a late `turn` among them still fails the test it belongs to, and their usage is in the sums, in `--max-cost` and in budgets. The line may be the late usage of the test before, so that test is an `error` too if it passed and has a budget.
- A value from `${VAR}` is masked in every spec of a run, not only in the spec that uses it, and when a message is cut in the middle of it. Two or fewer of its first characters can still show at a cut: telling a shorter start from an ordinary word is not possible.
- `agent.traces` pointing to a directory, which Docker leaves when a bind mount names a file that does not exist yet, stops the run before the first message with a message that says so, and exit code 2, instead of a traceback. A trace file highbar cannot read for another reason is named the same way.
- An `endpoint` or `health` that Python cannot split, with a `[` or `]` that is not a pair around an IP address (`http://[::1:8000/chat`, a bracket in a password) or a character that reads as `/ ? # @ :` once normalized (a fullwidth `／`), is a spec error that names the key and says why, exit 2, instead of a traceback with exit 1. That traceback quoted the host part, and with it a password; the spec error masks a value from `${VAR}` like every other.

### Upgrading from 0.1.0

- An empty text in a matcher of `params`, `result` or `error` (`contains: ""`, `matches: ""`, and their `i` and `not_` forms) no longer loads: the positive ones held on any value, the negative ones on none. `response` already refused them. Write `{equals: ""}` to compare with an empty text in `params` or `result`. On `error`, an empty error is no error: write `error: false`.
- `0` and `1` no longer match `false` and `true` (or the reverse) in `params` and `result`. A test that passed only because of that now fails: write the boolean the tool takes.
- A boolean has no text form in the text matchers of `params` and `result`: `contains: "Tr"` and `imatches: "^true$"` no longer hold on `true`, `not_contains` and `not_matches` no longer hold on a boolean, and `contains: true` no longer holds on the text "untrue".
- A matcher of `error` takes text. A boolean, `null`, a list or an object no longer loads in any of them, and `equals` needs a text that is not empty: `{equals: 404}` becomes `{equals: "404"}`, and `{equals: true}` becomes `error: true`.
- An object in a value of `params` or `result` whose keys are all among `lt`, `lte`, `gt`, `gte`, `len`, `len_lte`, `in`, `contains_all`, `any` and `all` (with the older matcher names) is now a matcher, not a literal to compare. To compare such an object as it is, wrap it: `{equals: {lt: 5}}`. The keys right under `params` and `result` are always argument names, so an argument called `gt`, `len` or `in` is compared as before.
- A run whose agent's infrastructure keeps failing no longer goes to the end. In 0.1.0, an endpoint that answered HTTP 500 to every message turned every execution of the run into an `error`, one after the other, for as long as they took, and the run exited with 1. Now 5 executions in a row with the same cause stop it, and it exits with 4. A CI job that tells the exit codes apart gets 4 where it got 1. To run every execution as before, pass `--max-errors 0`. `highbar.run()` does not stop this way.
- A spec with two tests of the same key no longer parses. The key is `<suite>/<name>`, and a test without a name uses its trigger, or its number of turns for a multi-turn test. So this reaches two such tests in one suite, in two suites with the same name, and in two suites without a name. Give one an `id` or a different `name`. The key is what tells them apart in a report, and numbering them would tie it to their position.
- A run that `--max-errors` stops exits with the new code 4, and one that `--max-cost` stops with 3. A CI script that reads the exit code should treat them as failures; `--max-errors 0` turns the stop off.
- A `${VAR}` value is now shown in `agent.start`, `agent.traces`, `agent.correlate` and a URL's host, port and path. A token passed on `start` or in a URL's path appears in the output: pass it in the environment or in a header.
- Every run waits `agent.settle_time` (500 ms by default) after its last test, also when its spec checks only replies.

## 0.1.0

The first final release. The code is the code of 0.1.0rc3, which has been running a production agent's evals since 2026-10-27: only the version changed.

## 0.1.0rc3

### Fixed

- Attach mode no longer sends a single message when the trace file does not exist. When a test checks tool calls, the run stops before the first test with exit code 2 and the file's absolute path. In the rc1 onboarding rehearsal, a wrong `traces` path sent every message, real transfers included, and only then said nothing was observed.
- The warning about tool calls without a test context no longer contradicts the results. Next to tagged records, an untagged call counts for no test, and the warning now says so. Against an attached agent, a test that checks tool calls and has no tagged record is an `error`, without the warning. The warnings and that error name the keys of `agent.correlate` (`hb.turn(conversation_id=...)`) instead of always the test id.

### Upgrading from 0.1.0rc2

- An attach-mode spec that checks tool calls now needs the trace file to exist before the run. highbar's SDK creates it when `Highbar()` is created, and after the file is deleted, only with its next record. Create the file empty when it was deleted while the agent ran, or when its writer creates it only with its first record (such as a v0 emitter on a new file).

## 0.1.0rc2

### Fixed

- A guardrail on a tool highbar cannot see no longer passes. An onboarding rehearsal of 0.1.0rc1 found two ways it did: `forbid` on a tool without `@hb.tool`, and `forbid` on a name typed wrong. The agent now declares the tools it records, and a name in `forbid` or `function_calls` outside them makes the test an `error` that lists what the agent records and the closest name. An agent that declares nothing gets a warning.

### Added

- `hb.declare(*names)`, for tools recorded with `hb.record()`. `@hb.tool` declares its function itself.
- Trace contract v1: an optional `tools` record, and an optional `tools` field in `hello`. Older versions of highbar ignore both.

### Changed

- The connecting guide checks a connection with one `function_calls` test per tool, not with a guardrail.
- When the agent has declared nothing, the warning about guardrails comes once, at the end of the run, and names every one.
- The SDK writes its `hello` and its tools again when the trace file is emptied or replaced.
- Every GitHub Action in CI, Pages and the release runs on Node 24.

### Upgrading from 0.1.0rc1

A spec that was green on 0.1.0rc1 can now end in `error`:
- `forbid` of a tool the agent does not have. Remove the name.
- An agent that mixes `@hb.tool` with tools written by `hb.record()`. The decorated tools give it an inventory, and the funnel's tools are unknown until it calls them. Declare them with `hb.declare()`.

## 0.1.0rc1

The first release candidate of highbar: evals for AI agents that behave like tests.

### Specs

- A YAML spec states what the agent must do for each message. Unknown keys, wrong types, invalid regular expressions and tests that check nothing are errors before anything runs, with a "did you mean".
- `function_calls`: each expectation needs a call of its own, matched on `name`, `params` and `result`. A call that failed counts only where the spec expects the failure (`error`).
- `ordered` (by when calls ran), `exclusive` (nothing extra) and `forbid` (tools that must not be called).
- `response`: `contains`, `icontains`, `not_contains`, `not_icontains`, `matches`, `not_matches` and `equals`, also usable inside `params` and `result`.
- Multi-turn tests, with values from earlier turns in later triggers (`{{previous.*}}`).
- `runs` and `min_pass`: repeat a test and state how many runs must pass; `--runs` for the whole suite.
- `variations`: paraphrases of a trigger, generated once by an OpenAI-compatible model and committed.

### Running the agent

- Managed mode: highbar starts the agent in its own process group, waits for it, logs its output to `.highbar/logs/`, and stops it, even when interrupted. A busy port or an agent that dies at start stops the run with the reason.
- Attach mode: tests run against an agent that is already up, with a configurable request (`method`, `headers`, `body`), a reply path, a timeout, and `${VAR}` values: one of 6 characters or more never appears in the output.
- Session hooks (commands or Python functions) open a clean session per test execution.

### Results

- Three states: `passed`, `failed`, and `error` when the behavior could not be verified. A test that checks tool calls needs proof that the agent recorded its message.
- Each test execution has an id, sent in `X-Highbar-Test`; trace records are matched to their test by it, or by `agent.correlate`. A late call fails the run it belongs to.
- Exit codes: 0 all passed, 1 a test failed or errored, 2 nothing could run; 130, 143 and 129 when interrupted (Ctrl-C, SIGTERM, SIGHUP), after the agent is stopped.

### Connecting an agent

- The trace contract v1: one JSON line per tool call, message handled, and writer start. Version 0 lines are read too.
- Python SDK, standard library only: `@hb.tool` (sync and async), `hb.record()` for dispatch funnels, `hb.turn()`, and `highbar.asgi.Middleware`.
- `highbar.run()` runs a spec from Python.

### Getting started

- `highbar init` writes a quickstart agent and its spec; `pip install "highbar[quickstart]"`, `highbar init` and `highbar run` give a first green.
- Documentation at https://vinimlo.github.io/highbar/, where every spec shown is validated by the test suite.
