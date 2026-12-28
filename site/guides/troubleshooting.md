---
description: What highbar's error messages mean and what to do, such as a port already in use, an agent that writes no trace or a missing trace file.
---

# Troubleshooting

Every message below is copied from a real run, with long paths shortened to `…`. The first line of each tells you what happened; the rest says what to do.

## The run stops before any test (exit code 2)

**The port is taken.**

```text
  ✗ specs/quickstart.highbar.yaml: could not start the agent: port 8731 is already in use by Python (pid 2152). Stop it first: tests would talk to it instead of the agent highbar starts.
```

highbar refuses to start the agent on a busy port, because the tests would reach whatever is listening there. Stop that process, or change the port in `start`, `endpoint` and `health`.

**The agent dies while starting.** highbar shows the end of the agent's log:

```text
  ✗ specs/dies.highbar.yaml: could not start the agent: agent exited with code 1 before it was ready
--- last lines of .highbar/logs/dies-20261026-001531.log ---
Traceback (most recent call last):
ModuleNotFoundError: No module named 'fastapi'
```

The whole log stays in `.highbar/logs/`. When a run has failures, the last line of the output names it too.

**The agent answers but writes no trace.**

```text
  ✗ specs/untraced.highbar.yaml: the agent answered, but nothing was written to /var/folders/yy/jp01z9wn1zl6d_qzyyb5z5v40000gn/T/highbar-traces-55u9g9a8.jsonl: another process on the port, or Highbar() was never created (it reads HIGHBAR_TRACES_URL when constructed)
```

The agent must create `highbar.Highbar()` after `HIGHBAR_TRACES_URL` is in its environment. A start script that resets the environment, or a `Highbar(traces=...)` pointing elsewhere, gives this message.

**The attached agent's trace file does not exist.**

```text
  ✗ specs/support.highbar.yaml: the trace file …/support/var/trace.jsonl does not exist, so no test could see what the agent does; nothing was sent. Check agent.traces (a relative path starts where highbar runs). If the path is right, the file was removed after the agent started, or its writer creates it only with its first record: create it empty before the run
```

`agent.traces` is relative to where you run highbar, not to the spec. Compare the path in the message with the file the agent writes. If they match, the file was deleted or rotated away while the agent ran: highbar's SDK writes it again only with its next record. Create it empty (`: > var/traces.jsonl`), or empty it instead of deleting it.

**The attached agent's trace file is a directory.**

```text
  ✗ specs/support.highbar.yaml: agent.traces …/support/var/traces.jsonl is a directory, not a file, so no test can see what the agent does. Docker makes one when a bind mount names a file that does not exist yet: remove it, create the file and start the agent again
```

A bind mount such as `-v ./var/traces.jsonl:/app/traces.jsonl`, or a compose `volumes:` line, with no file at `./var/traces.jsonl` yet, makes an empty directory there. Stop the agent's container, remove the directory, create the file (`: > var/traces.jsonl`) and start it again. A trace file highbar cannot read for another reason, such as its permissions, is named the same way, with the reason.

**The spec is invalid.** The message names the key and the likely fix: `unknown key 'orderd' — did you mean 'ordered'?`. Run `highbar validate` to check every spec without running anything.

## A test is `error`, not `failed`

`error` means highbar could not check the behavior. It is never a pass, and it fails the run like `failed` does, but it points at the setup rather than at the agent.

- **`not observed`**: no trace record shows the agent handled this message. In attach mode the message says whether nothing was written, the records had no context, or they had context without the keys of `agent.correlate`. See [attach mode](/guides/attach-mode#which-records-belong-to-a-test).
- **`cannot tell which test made get_order`**: a call with no test id would decide the result. The call was made outside the request's context, typically in a thread the agent started. Start it with `contextvars.copy_context().run(...)`, or pass the tag to `hb.record()`.
- **`HTTP 307 … redirected to …`**, **`no response in 60s (agent.timeout)`**, **an empty body**: the request did not get an answer to check. Fix the endpoint, or raise `agent.timeout`.
- **`the reply is empty, so not_contains had no text to check`**: the agent answered with an empty text, or only spaces, and the test only says what the reply must not have. Find out why the agent said nothing. If silence is a right answer, [say so in the spec](/guides/guardrails#a-reply-that-says-nothing).
- **`session.setup …`**: the session hook failed, and the message is the hook's own.

## The run stops after errors in a row (exit code 4)

```console
  ✗ 5 executions in a row failed with HTTP 500 from http://localhost:8000/chat (last: 'refund policy'); the infrastructure failed, not the agent, so the run stopped. Exits with 4.
```

Every one of the last executions got no reply to check, for the same cause, from the same endpoint: the agent, or what it depends on, is down. The tests above the line show each error in full, the body of the reply included, which usually says why. Check the agent's log (`.highbar/logs/` when highbar started it), fix what is down, and run again. To run every execution anyway, pass [`--max-errors 0`](/reference/cli#max-errors).

## A warning about calls without a test context

```text
  ! some tool calls carry no test context, so each counts for the test whose window it falls in, and a call that ends after the response can land in the next test; tag them with the test id: highbar.asgi.Middleware, or hb.turn(test=<the X-Highbar-Test header>); a thread the agent starts itself needs contextvars.copy_context() to keep the tag
```

The tests still run, but a slow call can be counted for the wrong test. Add `highbar.asgi.Middleware`, or wrap message handling in `hb.turn()`. Against an attached agent, a test that checks tool calls and has no tagged record is an `error` instead, and says what its records lack.

When the agent tags some records and not others, typically a call made in a thread it started, the untagged calls count for no test:

```text
  ! some tool calls carry none of agent.correlate's keys (conversation_id), so they count for no test, and a test whose result they would change is an error; give their context conversation_id (agent.correlate): hb.turn(conversation_id=...) around the handling of each message, or a `context` field from another writer; a thread the agent starts itself needs contextvars.copy_context() to keep the tag
```

A `turn` with usage gets the same warning when nothing around it is tagged, and the same fix applies. Its usage counts for the test whose window it falls in, but it may have been spent by the test before, so that test is an `error` when its budget holds only without it:

```text
  ! some `turn` records with usage carry no test context, so each counts for the test whose window it falls in, and the test before it, which may have spent it, is an error if its budget holds only without it; tag them with the test id: highbar.asgi.Middleware, or hb.turn(test=<the X-Highbar-Test header>); a thread the agent starts itself needs contextvars.copy_context() to keep the tag
```

Nothing has to be late for this: an agent that tags nothing gets that `error` whenever two neighbouring tests, or two runs of a test, together pass the limit. Once its records are tagged, each counts for the test that spent it.

These warnings name the keys of `agent.correlate`. See [connecting your agent](/guides/connecting-your-agent#tag-each-message-with-its-test).

## A call recorded after the test's window closed

highbar reads the trace file `settle_time` milliseconds (500 by default) after the reply arrives. A tool call that ends later, such as a background task, is still found when the next test reads the file: it fails the run it belongs to, with a message that says it was recorded after the window closed. Raise `agent.settle_time` when the agent legitimately finishes work after it replies.

The last test has no next test to read for it. When a test forbids a call (`forbid`, `function_calls: []` or `exclusive`), the run keeps reading the trace file until `agent.watch` (2000 ms by default) after the last reply, and an agent highbar started is stopped only after that, with one more read once it exits. The summary says how long the calls were watched, and the report has `watched_ms` for each such test. A call later than `agent.watch` is not seen: raise it for an agent whose background work takes longer.

## Looking at the trace file

`highbar run --keep-traces` keeps the file highbar created for a started agent and prints its path. Each line is one record of the [trace contract](/reference/trace-contract).
