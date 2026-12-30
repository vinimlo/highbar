---
description: Test the tool calls of an agent instrumented with OpenTelemetry, from the spans the Collector writes to a file, without highbar's SDK.
---

# OpenTelemetry traces

An agent already instrumented with OpenTelemetry does not need highbar's SDK: highbar can read the spans it exports. The OpenTelemetry Collector writes them to a file with its `file` exporter, and highbar reads that file as it reads its own [trace contract](/reference/trace-contract), from where it stopped last time.

This works in [attach mode](/guides/attach-mode): the agent and the Collector are already running, and highbar sends messages and reads the file.

```yaml agent
agent:
  endpoint: "http://localhost:8000/chat"
  traces:
    path: var/otel/traces.jsonl
    format: otlp
    tools: [get_order, cancel_order, refund]
  settle_time: 1500
```

`traces.format` is `highbar` unless it says `otlp`, and `traces: <path>` is the same as `traces: {path: <path>}`. `traces.tools` lists the agent's tools: see [list the tools](#list-the-tools).

## The Collector

The agent exports its spans to the Collector over OTLP, and the Collector's `file` exporter writes each export as one line of OTLP JSON:

```yaml collector
receivers:
  otlp:
    protocols:
      http:
        endpoint: 0.0.0.0:4318
processors:
  batch:
    timeout: 100ms
exporters:
  file:
    path: /var/otel/traces.jsonl
    flush_interval: 100ms
service:
  pipelines:
    traces:
      receivers: [otlp]
      processors: [batch]
      exporters: [file]
```

Mount `/var/otel` where highbar reads `var/otel`. Leave the exporter's `format` at its default, `json`: highbar does not read `proto`. Do not turn on rotation for a run.

## How a span finds its test

Each message highbar sends carries a W3C `traceparent` header next to `X-Highbar-Test`, with a new trace id for each test execution. The trace id is the test's: a span that carries it belongs to that test, and a span of any other trace does not.

So the agent's instrumentation must continue the incoming trace: an HTTP server instrumentation (FastAPI, Flask, Express, ASP.NET...) does, with the default `tracecontext` propagator. A test that checks tool calls or a budget and finds no span of its trace is an `error` ("not observed"), never a pass. That is also what you see when the server starts a new trace for each request.

### A span on a trace highbar did not send

A span whose trace id is none that highbar sent in the run belongs to no test: highbar reads it as an untagged record, not as another test's. That is what an agent exports when it runs a tool in a thread pool, a queue worker or a task that starts a new root trace: the request's `invoke_agent` span keeps the test's trace id, and the tool's span gets a fresh one. Such a span counts for no test, and every test whose result it would change is an `error`, never a pass:

- read in a test's window, it errors that test if the test passes without it and fails with it (a `forbid` of that tool, `function_calls: []`), or the other way round;
- read after a test's window, it may be that test's late call: if it would fail it, the test is an `error`;
- with `--jobs`, it may be the call of any test in flight or already ended, and each one it would change is an `error`.

A run with such a span also warns once. The fix is in the agent: carry the OpenTelemetry context into the thread or worker (in Python, `contextvars.copy_context()`, or `opentelemetry.context.attach` with the request's context), so the tool's span continues the request's trace.

A span of a trace highbar did send, read after its own test's window, is that test's late call, as below.

`agent.correlate` cannot be used with `format: otlp`: the trace id is the correlation.

## What highbar reads

A tool call is a span that the [GenAI semantic conventions](https://opentelemetry.io/docs/specs/semconv/gen-ai/) (in Development status, so they may still change) call `execute_tool`, or an OpenInference `TOOL` span. A turn, with its reply text and its tokens, is an `invoke_agent` span or an OpenInference `AGENT` span. The full mapping is in [the trace contract](/reference/trace-contract#opentelemetry-spans-otlp). From an OpenInference `LLM` span, highbar reads only the tools the model was offered and the calls it asked for. Other spans (`chat`, `RETRIEVER`...) are not read yet.

A span with status `ERROR`, or with an `error.type`, is a failed call: it does not satisfy an expected call unless the call declares `error`, and a `forbid` fails on it as on any call.

### LangGraph through OpenInference

Tested with `openinference-instrumentation-langchain` 0.1.94 and LangGraph 1.3.6.

The tool's span does not always name the arguments. A single text argument is the bare text, `1042`, and a single argument called `input` or `output` is its bare value. An object may be the arguments, or a text that holds JSON. So highbar takes the names from the tool's schema, which the span of a model that was offered the tool carries (`bind_tools`, or `create_agent`), and the values from the tool's span, which is what ran. A value without names also needs the model's own call, in the same span, to say the same: LangChain does not check a call to a tool whose schema is a raw JSON Schema, as an MCP tool's, so a model that puts the order's number in `email` runs the tool that way.

| The tool | The call | `params` |
|---|---|---|
| `get_order(order_id: str)` | as the model asked for it | checked |
| `cancel_order(order_id: str, reason: str)` | any | checked |
| `ship_order(order_id: str, carrier: str = "any")` | with `order_id` only | checked |
| | with both | checked when a model asked for exactly these arguments, else `error` |
| `find_customer(email: str = "", order_id: str = "")` | with one of them | `error`: the text could be either |
| `stock(count: int = 1, label: str = "")` | with a `label` like `blue` | checked |
| | with a `label` like `5` | `error`: LangChain would make it the `count` too |

It does not matter whether LangGraph's `ToolNode` runs the tool or your own node does, with `tool.invoke(tool_call["args"])` as in LangGraph's quickstart. When code between the model and the tool changes a call, and the span has the names, highbar reads what the tool got. When the span has no names, the arguments are unknown.

The arguments are also unknown, and a `params` check is an `error`, when:

- no model's span in the trace declares the tool: the model is not traced, or only your code knows the tool;
- the model asked for another field or name than the tool's schema says, and its call would leave the same value: `find_order(email="1042")` when only `order_id` is required;
- your code called the tool, or changed the model's call, and the span has no names;
- the model's reply is hidden (`hide_outputs`, `hide_output_messages`);
- the value has a type the tool does not declare, and LangChain converted it, as `"5"` for a number;
- the call failed, and no model asked for the arguments its span would mean;
- the value is redacted (`hide_inputs`), or was cut short by a length limit.

```text
→ the arguments of 'find_customer' are not known, so `params` was not checked: more than one call would leave what its span holds ('email' or 'order_id'): record the tool with highbar's SDK
```

A test that only names the tool, and `forbid`, do not need the arguments, and work in every case.

**A test that checks tool calls, when no tool was called,** ends in `error`. The instrumentation writes an `AGENT` span only for a graph or a node with "agent" in its name, and a graph is called `LangGraph` unless you name it. With a name, as in `create_agent(model, tools, name="support_agent")`, this test passes.

```text
→ not observed: no span in otel/traces.jsonl carries this test's trace id (…, sent in traceparent). …
```

Where the arguments are not known, highbar's SDK in place of the spans records each one by name. Put LangChain's `@tool` above `@hb.tool`, and see [connecting your agent](/guides/connecting-your-agent) for the rest:

```python
@tool
@hb.tool
def get_order(order_id: str) -> dict:
    """Look an order up."""
    return db.orders.get(order_id)
```

## List the tools

An OTLP file declares no tools. A guardrail rests on the absence of a span: `forbid: [refund]` passes when no `refund` span was read, and that cannot tell a tool that was not called from a tool whose calls emit no span, or from a name typed wrong. So `traces.tools` lists the agent's tools, as highbar's SDK declares them for its own format:

- a name in `forbid`, or in an expected call, that is neither listed nor seen in a span of the run cannot be checked: the test is an `error` that suggests the closest name, unless it fails on something else. `forbid: [refnd]` says `did you mean 'refund'?`;
- every listed tool must emit an `execute_tool` or `TOOL` span: that is what a pass of `forbid`, `function_calls: []` or `exclusive` relies on.

The list is your word, and one span of the tool is the proof. When a guardrail passes on a listed tool with no span anywhere in the file, the run ends with a warning, once per spec:

```
  ! no span of 'refund' is in var/otel.jsonl, so its guardrails rest on agent.traces.tools alone: check that a call to it writes a span there (one from this run or an earlier one is the proof)
```

No test changes: a forbidden tool that was never called is also what a good run looks like. To prove the tool is seen, make the agent call it, against a test account if it does something for real. If the call leaves no span, the tool is not instrumented, and its guardrails cannot fail. If it does, what keeps the proof depends on the file:

- **A file that is kept**, as an attached agent's usually is: a span from before the run counts, so one call is enough for as long as the file is there.
- **A file that is new in each run**, as in a CI that starts the Collector from nothing: a call made earlier is not in it, and the warning comes back in every run. Add a test to the same spec whose message makes the agent call the tool, with the tool in `function_calls`. Its span is then in the file of every run, and the test fails the day the tool stops writing one. Without such a test the warning stays, and it is right: nothing in that run shows that the guardrail can fail.

For this highbar reads the file from its start, once, at the end of the spec, and only when a guardrail relies on a tool the run did not see.

Without `traces.tools`, a test whose pass rests on absence (`forbid`, `function_calls: []`, `exclusive`) is an `error` that asks for the list. A span that is there still fails it: a forbidden call that was read is a failure, list or not. A test of calls that must happen does not need the list.

## Turn on content capture

The GenAI conventions leave a tool's arguments and result out of the span unless content capture is turned on. Without the arguments, highbar cannot check `params`: the test is an `error` that says so, never a pass on empty arguments. An expected call that names only the tool still passes.

Turn it on in the agent's environment while it runs under highbar:

```bash
OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true
```

Some SDKs and frameworks have their own switch for it; use theirs.

## Spans without timestamps

A span with no `startTimeUnixNano` or `endTimeUnixNano` has no place in an order: an `ordered` check that only passes by taking such a span to fit is an `error`, never a pass. Exporters write both times, so this only happens with a hand-written or broken export.

## Export the spans before highbar reads

highbar reads the file `settle_time` after each reply. The default `BatchSpanProcessor` exports every 5 seconds, so for evals:

- use a `SimpleSpanProcessor`, which exports each span when it ends, or set `OTEL_BSP_SCHEDULE_DELAY=100` (milliseconds);
- keep the Collector's batch timeout and the file exporter's `flush_interval` short, as above;
- set `settle_time` to more than the whole path takes, from the agent's export to the line in the file.

A span that arrives after its test was read counts for that test, as any late record does: the test is judged again, and a forbidden call that arrives late fails it. After the last test highbar waits `settle_time` once more and reads once more; a span that arrives after that is never read.

highbar does not wait for a test's `invoke_agent` span before judging it: a test is judged on what was read `settle_time` after the reply. With a slow export, the last test of a run can pass on spans that were still on their way. Set `settle_time` above the whole export path.

## What v0 does not do

- `format: otlp` is for attach mode only.
- A test is judged `settle_time` after its reply, not once its trace's `invoke_agent` span was read (see above).
- `chat`/`LLM` and `RETRIEVER` spans, and so `expect.llm` and `expect.retrieval`, are left for a later version.
