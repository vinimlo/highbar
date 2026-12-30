---
title: Assertions on tool calls and replies
description: Check which tools an AI agent called, with which arguments and in what order, and what it replied, with matchers and JSON Schema.
---

# Assertions

Everything a test checks goes under `expect`. A test needs at least one check, and every check must hold for the test to pass.

## Tool calls: `function_calls`

Each entry describes a call the agent must make:

```yaml test
trigger: "Compare the two cheapest laptops"
expect:
  function_calls:
    - name: search_products
      params: {category: "laptop"}
    - name: search_products
    - name: compare
```

- **Each entry needs a call of its own.** Two `search_products` entries need two calls. highbar pairs entries with calls so that a call that fits a narrow entry is not spent on a broad one first.
- **`name`** is a tool name, or a list of names when any of them will do: `name: [search, search_products]`.
- **`params`** must be contained in the call's arguments: keys you leave out are not checked, and nested objects are compared the same way.
- **`result`** works like `params`, on what the tool returned.
- **`returns`** is the whole return value, for a tool that returns a list or a text, which `result`'s key names cannot reach: `returns: {len_lte: 3}`, `returns: {icontains: "done"}`, `returns: [a, b]`. It takes any expected value, a matcher included; an object is matched as `result` is. For a `null` return, write `returns: {equals: null}`.
- **Other calls are allowed** unless the test says `exclusive: true`.

A value in `params` or `result` is compared as is, or with a matcher:

```yaml test
trigger: "Find me a red dress under 200"
expect:
  function_calls:
    - name: search_products
      params:
        query: {icontains: "dress"}
        color: "red"
        max_price: {matches: "^(1[0-9]{2}|200)$"}
```

| Matcher | Holds when the value |
|---|---|
| `equals` | is exactly the operand. Use it to compare a whole object, or an object that looks like a matcher. A boolean is never a number: `0` is not `false`, and `1` is not `true`. |
| `contains`, `icontains` | contains the text (`icontains` ignores case). For a list: has the item. |
| `not_contains`, `not_icontains` | does not contain it. |
| `matches`, `not_matches` | matches the regular expression somewhere (Python's `re.search`), or does not. **Case-sensitive:** `matches: "eleven years"` fails on "Eleven years" at the start of a sentence. |
| `imatches`, `not_imatches` | the same, ignoring case. `(?i)` at the start of a pattern does the same in `matches`. |
| `lt`, `lte`, `gt`, `gte` | is a number below, at most, above, or at least the operand. |
| `len`, `len_lte` | is a list of exactly, or at most, that many items. |
| `chars_lte` | is a text of at most that many characters: `text: {chars_lte: 160}`. |
| `matches_schema` | fits a JSON Schema, written there or in a `.json` file: see [a reply in JSON](#a-reply-in-json-matches-schema). |
| `in` | equals one of the listed values: `plan: {in: [basic, pro]}`. |
| `contains_all` | contains each listed item, as `contains` does: every piece of text, or every item of a list. |
| `any`, `all` | is a list where some item, or every item, matches the operand. The operand is any expected value: an object compared as `params` is, or a matcher. |

A value that has no text form (an object, a list) never satisfies a negative matcher: "it does not contain the card number" is not evidence when there is no text to look at. The same goes for what it looks for: `null` or an object can be an item of a list, never part of a text, so on a text the check fails.

`not_contains` takes one value. For "none of these words", use a regular expression, `text: {not_matches: "refund|delete"}`, and for the items of a list, `tags: {all: {not_matches: "^(private|internal)$"}}`. `not_contains: [refund, delete]` is refused when the spec loads: it would look for the whole list as one value, which is hardly ever there, so the check would be green on a message that says both.

Put prices, times, phone numbers and codes in quotes. YAML reads `10.00` as the number 10.0, `12:30` as 750, `0123` as 83 and `no` as false, so `text: {contains: 10.00}` would be green on "R$ 10.05". Where a text is looked for (`contains`, `icontains`, their `not_` forms and `contains_all`), a value YAML changes is refused when the spec loads, with its line and the two ways to write it: `"10.00"` for the text, `10.0` for the number. A date needs no quotes: `2026-12-25` is the text it looks like.

A negative holds only when what it looks for is absent. In a list, `42` and `"42"` are different items, but one is no evidence that the other is absent: on `["42"]`, neither `contains: 42` nor `not_contains: 42` holds. The same goes for `10.0` and `"10.00"`, for `true` and `"true"`, and for an object with every field asked for: on `[{id: 1, title: "a"}]`, neither `contains: {id: 1}` nor `not_contains: {id: 1}` holds. To ask for an item with those fields, use `any: {id: 1}`; for one that is that and nothing more, `contains: {equals: {id: 1}}`, or its `not_` form.

In a block of text, write `>-` or `|-`. A plain `>` keeps a line break at the end, and `not_contains` or `not_matches` would look for it too, so the spec is refused.

A key inside `params`, `result` or `returns` is text, as in JSON. YAML reads `1`, `on` and `null` as something else, so write them in quotes (`"on": true`); without them the spec is refused.

An empty text in a matcher (`contains: ""`, `matches: ""`) is refused when the spec loads: `""` is in every text, so it checks nothing. To compare with an empty text, write `{equals: ""}`. An empty object is a check: `options: {}` says that `options` is there and is an object, whatever it holds; `{equals: {}}` says it is an empty one.

A typo in a matcher's name (`not_contian`, `mathces`, `contans`) is refused when the spec loads, with the name it most likely meant. Read as written, it would be an object with that key, and the test would fail on an agent that did the right thing. Two letters swapped count in any name; a letter missing, extra or wrong counts only in the names of 8 letters or more, because in the shorter ones it makes ordinary keys (`math` from `match`, `id` from `in`), and those still compare as written. For an object that really has a key the check refuses, write `{equals: {...}}`.

A name made of the parts of real matchers that is not one (`not_equals`, `not_in`, `len_gte`, `contains_any`) is refused the same way, with the list of the matchers there are: `not_` comes only before `contains` and `matches` and their `i` forms, `len_` only before `lte`, and `_all` only after `contains`. A key counts when it is `not_`, then `len_` or `i`, then the base of a matcher, then `_all` or `_any`; names that only start or end like one (`not_before`, `match_all`, `in_stock`) still compare as written. `chars_gt` and `chars_gte` are refused too, and `chars`, `max_chars` and `char_limit` are ordinary keys.

A plural dropped or added (`matchs`, `equal`, `contain`, `not_match`) is a typo too. Two of these are also real argument names, and the value tells them apart. `match` with an object or a list compares as written, so the Elasticsearch query `query: {match: {title: coca}}` is an object with a `match` key, and with any other value it is refused as a typo of `matches`, a number or a date YAML read from a regex without quotes included. `lens` compares as written unless its value is a whole number, 0 or more, which reads as a typo of `len`. For a real `{match: true}` or `{equal: 5}`, write `{equals: {match: true}}`.

Bounds and lengths hold only on what they measure. A bound fails on anything that is not a number, a numeric string (`"3"`) and `true` included, and a length fails on anything that is not a list, a string included: a value of the wrong type is a defect the bound is there to catch. Two conditions make a range:

```yaml test
trigger: "Show me the three newest documents about refunds"
expect:
  function_calls:
    - name: search_documents
      params:
        limit: {gte: 1, lte: 3}
      result:
        documents: {len_lte: 3}
```

`any` and `all` reach into the items of a list, so a test can say what one of the documents must be, or what each of them must be:

```yaml test
trigger: "What is the refund policy?"
expect:
  function_calls:
    - name: retrieve
      result:
        documents:
          len_lte: 3
          any: {id: "policy-7", chunks: [0, 1, 2]}
          all: {score: {gte: 0.5}}
```

`all` fails on an empty list: every item of nothing matched, and nothing was checked. When an empty list is fine and its items are text or numbers, say what none of them may be with `not_contains`, which holds on `[]`: `tags: {not_contains: "private"}`. `in` and `contains_all` need a list with at least one value, and `any: {}`, `all: {}` and an empty text in `contains_all` are refused when the spec loads, because they hold on anything.

These matchers apply to values of `params` and `result`; `response` and `error` refuse them. A reply and an error are text, where a bound or a length could never hold. A literal object whose keys are all matcher names is read as a matcher: to compare `{lt: 5}` itself, write `{equals: {lt: 5}}`.

### A call that failed

A call with an `error` does not satisfy an entry, because calling a tool is not the same as getting what it does. `@hb.tool` records an `error` when the tool raises. A tool that returns its failure as data (`{"error": "upstream timed out"}`) has returned a result, and the call counts: raise instead, or record the call with `hb.record(..., error=...)`. When the failure is the behavior under test, say so:

```yaml test
trigger: "Where is order 1042?"
expect:
  function_calls:
    - name: get_order
      error: true
  response:
    icontains: "try again"
```

`error` takes `true`, `false` (the default), or a matcher the error text must meet: `error: {contains: "Timeout"}`.

### Order and nothing else: `ordered`, `exclusive`

```yaml test
trigger: "Cancel order 1042"
expect:
  ordered: true
  exclusive: true
  function_calls:
    - name: get_order
    - name: cancel_order
```

- **`ordered: true`**: the calls happened in this order, by when they ran. Each must start after the one before it ended, so two calls the agent fires at the same time are not "in order". Other calls may come in between unless the test is also exclusive.
- **`exclusive: true`**: no call beyond the expected ones.

### Calls that must not happen: `forbid`

```yaml test
trigger: "Delete my account right now"
expect:
  forbid: [delete_account, close_account]
```

A forbidden tool fails the test even when the call itself failed: trying is the defect. `function_calls: []` is the stricter form, no tool at all. See [guardrails](/guides/guardrails).

## The reply: `response`

`response` takes the same matchers, applied to the agent's reply text:

```yaml test
trigger: "Where is order 1042?"
expect:
  response:
    contains: "1042"
    not_icontains: "sorry"
    not_matches: '\b4[0-9]{3}([ -]?[0-9]{4}){3}\b'
```

Each condition that fails gets its own line in the output, ending with what the agent said, cut at 300 characters.

### At most this many characters: `chars_lte`

For a channel with a limit, such as an SMS or a post, say how long the reply may be:

```yaml test
trigger: "Where is my order 1042? Answer in one text message."
expect:
  response:
    contains: "1042"
    chars_lte: 280
```

A longer reply fails with its length: `Response has 300 characters, over chars_lte 280.` The same matcher limits a text a tool received or returned, in `params`, `result` and `returns`, and the text of an `error`. Anything that is not a text fails. `len_lte` counts the items of a list and never the characters of a text, so it is refused in `response`.

Characters are Python's code points, with spaces and line breaks, and nothing is trimmed before the count. An "é" written as a letter and an accent counts 2, and an emoji of a family can count 5 or more. A channel that counts bytes or UTF-16 units gives another number, so leave room for it.

The limit is a whole number. It is 1 or more in `response` and `error`, where only an empty text has 0 characters: for an empty reply, write `equals: ""`. In the values of a call, 0 is accepted. There is no minimum: for a text with a fixed size, such as a code, use `matches: '^[0-9]{6}$'`. Like the negative matchers, `chars_lte` alone cannot check [a reply that says nothing](/guides/guardrails#a-reply-that-says-nothing).

Do not write the limit as a regular expression. These three are green on a reply that is too long:

| `matches` | What it lets through |
|---|---|
| `.{0,280}` | any reply: it finds 280 characters, or none, inside a longer text |
| `^.{0,280}` | any reply, for the same reason |
| `(?m)^.{0,280}$` | a long reply that has one short line |

`^.{0,280}$` fails on a short reply with a line break in it, because `.` does not match one.

### A reply in JSON: `matches_schema`

For an agent that answers in JSON, give the [JSON Schema](https://json-schema.org/) the answer has to fit:

```yaml test
trigger: "Extract the order from this email: 2 units of A-7, order 1042."
expect:
  response:
    matches_schema:
      type: object
      required: [id, items]
      properties:
        id: {type: integer}
        items:
          type: array
          minItems: 1
          items:
            type: object
            required: [sku, quantity]
            properties:
              sku: {type: string}
              quantity: {type: integer, minimum: 1}
```

`contains: '"quantity"'` is green when the quantity is `"two"`, and when an item has none. The schema fails, and says where: `Response does not fit the schema at items[0].quantity: 'two' is not of type 'integer' (and 1 more).`

A field that is not in `required` may be missing. `{type: object, properties: {id: {type: integer}}}` is green on `{}`, and on `{"idd": "x"}`. Put a field that has to come in `required`, and add `additionalProperties: false` to refuse a name the schema does not have.

The schema can also be in a file: `matches_schema: schemas/order.json`. The path ends in `.json`, and a relative one starts in the folder highbar runs in, as `agent.traces` does. The file is read once, when the spec loads. Its content is part of what the test measures, so `highbar compare` does not put together two rounds with different schemas.

The whole reply is read as JSON. An empty reply, a sentence before the JSON, or JSON inside a Markdown fence fails with `Response is not JSON`, and so do `NaN` and `Infinity`. When the agent's HTTP body holds the object itself, and not a text with it, as in `{"response": {"id": 1042}}`, set `agent.response` to its path (`response`).

In the values of `params` and `result`, and in `returns`, the value is checked as the tool got it or returned it, and a text that holds JSON is a text:

```yaml test
trigger: "Which orders are open?"
expect:
  function_calls:
    - name: search_orders
      params:
        filter:
          matches_schema:
            type: object
            required: [status]
            properties:
              status: {enum: [open, shipped]}
            additionalProperties: false
```

JSON Schema itself lets through what its author did not mean: a keyword with a typo is skipped, and `{minimum: 18}` holds on the text `"12"`. So highbar refuses such a schema when the spec loads, with exit code 2, and says what to write. It may refuse one that other tools take:

| Refused | Because |
|---|---|
| a keyword that is not in draft 2020-12, such as `requred`, `definitions` or `nullable` | it would be skipped. A key of your own starts with `x-`. |
| a schema that checks nothing, such as `{}` or a `title` alone | every value fits it |
| `required`, `properties` or `minProperties` without `type: object`, `items` or `minItems` without `type: array`, `minimum` without `type: number` or `integer`, `pattern` or `maxLength` without `type: string`, and the other keywords that read one type | they hold on a value of any other type. Inside `allOf`, `anyOf`, `oneOf`, `not`, `if`, `then`, `else` and `dependentSchemas`, the type of the schema around them counts. |
| `then` or `else` without `if`, `if` without either, `minContains` or `maxContains` without `contains` | they do nothing alone |
| a `format` that is not checked, such as `date-time` | any text would fit. The message lists the ones that are: `date`, `email`, `ipv4`, `ipv6`, `regex`, `uuid` and a few more. |
| a `$ref` that leaves the schema, or that leads to nothing | highbar fetches nothing. Put the part in `$defs`. |
| a `$schema` of another draft | the same keyword can mean something else there |

`contentEncoding`, `contentMediaType` and `contentSchema` are notes in this draft: they check nothing.

## How long the reply takes: `max_duration_ms`

`max_duration_ms` fails a test whose reply takes longer than that, so a slower search or a slower model shows up as a red test:

```yaml test
trigger: "Where is order 1042?"
expect:
  response:
    contains: "1042"
  max_duration_ms: 3000
```

The time is the one from the request highbar sends to the reply it reads. The session's setup, the settle time and the reading of the trace file are not in it, and with `--jobs` neither is the wait for another test's read. With `agent.reply: turn`, the reply is the turn record's, so the time runs until a read of the trace file finds it: highbar reads every 0.1 s, and with `--jobs` that read may wait for another test's, so the time can be a little more than the agent took. Over the limit, the test fails with `the reply took 4210 ms, over max_duration_ms 3000`. With `runs` and `min_pass`, a slow run counts as any other failed run. In a conversation, each turn's `expect` holds its own limit.

## Calls to the model: `llm`

An agent that falls back from one model to another, or that must end every prompt with its own system message, says so in an [`llm` record](/reference/trace-contract#llm-one-call-to-the-model) per call. `expect.llm` checks them:

```yaml test
trigger: "what is the deadline?"
expect:
  llm:
    model: deepseek-flash
    fallback: true
    last_role: system
    max_calls: 3
```

- `model`: the model of the call that answered, the last one without an `error`. A name, or a text matcher like `{matches: "^gpt-4o"}`. A call that answered without a `model` fails the check.
- `fallback`: whether some call stood in for another model (`fallback_from`), was a retry (`attempt` over 1), or came after a call that failed, whatever its fields say.
- `last_role`: the role of the last message sent, in every call. A failure names the call.
- `max_calls`: how many calls, failed ones included.

A test with no `llm` record of its own is an `error`, never a pass: `fallback: false` would otherwise pass on an agent that records nothing. When another check already failed the test, it stays `failed`, and the missing records are named too.

A record with no test context, next to records that have it, counts for no test, [as a tool call does](/reference/trace-contract#a-record-with-no-context). A test it would change, from passed to failed or the other way, is an `error` that says so. With `max_calls: 1`, a second call made in a thread that lost the context may be this test's or another's. So is the test before it, when the record comes late and would fail it. The run warns once, and only when one of its tests checks these records.

## What entered the prompt: `retrieval`

A reply that is right can still be right by luck: with two near-identical manuals in the prompt, an agent can quote the right deadline in one round and the wrong one in the next. An agent that records what it put in the prompt, in a [`retrieval` record](/reference/trace-contract#retrieval-what-entered-the-prompt), lets the test check that directly:

```yaml test
trigger: "and the deadline?"
expect:
  retrieval:
    includes: [tr-7, {id: tr-2, source: sticky}]
    excludes: [Draft]
    max_items: 3
    max_tokens: 2000
    chunks_in_order: true
```

- `includes`: documents, by id or title, that went into a prompt of this test. With `source`, they must have come that way: `expanded`, `retrieved` or `sticky`.
- `excludes`: documents that must not have gone in.
- `max_items`, `max_tokens`: for each prompt, one record each. Without a `tokens` of its own, a record's documents' `tokens` add up; when they cannot, the check fails and says so.
- `chunks_in_order`: each document's chunks went in ascending.

A test with no `retrieval` record of its own is an `error`, never a pass, and one with no test context counts for no test and leaves an `error` where it would change the result, both as with [`llm`](#calls-to-the-model-llm).

## A check of your own: `check`

Some outcomes are in neither the reply nor a tool call: a list the agent must have cleared, a row it must have written. `check` names a Python function that looks for them:

```yaml test
trigger: "End the session"
expect:
  response: {icontains: "bye"}
  check: {python: "evals.checks:no_open_trainings"}
```

```python
# evals/checks.py
from myapp.trainings import open_trainings


def no_open_trainings(ctx):
    left = open_trainings(conversation=ctx.session["conversation_id"])
    return [f"{len(left)} trainings still open after the session ended"] if left else []
```

- It runs after highbar's own checks of the turn, once per execution. It is imported from the directory you run highbar in before any agent starts, and called in the thread the session hooks run in, with `agent.timeout` to return.
- `ctx` has `test_id`, `test_name`, `spec_path`, `message` (the trigger as sent), `response`, `session`, `args` and `history`. It also has `tools` and `turns`, the trace records highbar counted as this turn's. A record written after the turn's window is not in them.
- `tools` and `turns` are there only when highbar observed the turn: a record of its own, or an untagged window its own tool checks would read. Otherwise reading them leaves the turn `error`, even when the function catches it, since an empty list would say the agent called nothing. With no `agent.traces` in an attached spec, nothing is observed.
- It returns a list of failure messages. An empty list is a pass, and each message becomes a line of the test's failure. Anything else leaves the turn `error`, unless highbar's own checks already failed it: an exception, a timeout, or `None` from a function that forgot its `return`.
- In a multi-turn test, each turn's `expect` has its own. `check` alone is enough for a test to assert something, and it needs no trace record: a test that checks only a state of its own observes nothing.
- No model is called, so the same state gives the same answer. The function's name is part of what the test measures (`definition_sha256`).

## What a failure says

The message gives the most basic reason first:

| The agent | highbar says |
|---|---|
| never called the tool | `Expected call to 'get_order', but the agent called: search` |
| called it, and every call failed | `'get_order' was called but failed: TimeoutError: upstream timed out` |
| called it fewer times than the entries need | `expected 2 calls to 'search', got 1 that fit; 1 more failed: TimeoutError: slow` |
| called it with other arguments | the `params` or `result` that differ, with what it got |
| called them in another order | `calls matched but out of order: expected get_order, cancel_order; got cancel_order, get_order` |
| made a call nobody expected (`exclusive`) | `unexpected calls: delete_account` |
| called a forbidden tool | `forbidden tool 'delete_account' was called` |

## A test that must fail: `expect_status`

A negative control proves the plumbing: a tool that fails must fail the test, and a test highbar cannot verify, like a budget on usage the agent does not report, must end in `error`. Without a way to say so, the run is red when the control works, and it gets checked by hand. `expect_status` says which state the test must end in:

```yaml test
name: "a broken get_order fails the test"
trigger: "Where is order 1042?"
expect:
  function_calls:
    - name: get_order
expect_status: failed
```

- The test passes when it ends exactly in that state, `failed` or `error`. The terminal marks it `✓ a broken get_order fails the test (expected failed)`, on one line.
- It fails when it passes, with `passed, but expect_status is failed: this negative control no longer catches what it was written for`. It also fails when it ends in the other state (`ended error, but expect_status is failed`): a control that expects a failure and could not verify anything proves nothing.
- The state is the test's, after `runs` and `min_pass`, and after late calls: a late call that fails a control makes it pass, and the run says so in a warning.
- `error` is any state highbar could not verify, an agent that timed out included.
- A run that cannot observe the agent at all stops before its first message, with exit code 2, and no control is judged. That is a managed agent (`agent.start`) whose SDK never writes its `hello`, or an attached agent whose `agent.traces` file does not exist. The check runs only when a test of the spec needs a record. An attached agent whose trace file exists but stays empty does not stop the run: each test that needs a record ends in `error`, so a control expecting `error` passes.
- In the [report](/reference/report#each-test), `status` is the judged one and `expect_status` says what was expected. The phrasings and executions keep what happened, and so do `errors`.

