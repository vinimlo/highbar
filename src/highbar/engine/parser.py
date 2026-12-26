"""YAML spec parser — converts .highbar.yaml files to domain models.

Every node is checked against the schema (``engine/schema.py``) with its path in the
spec, so an error says where it is: ``suites[0].tests[2].expect: unknown key ...``.
"""

from __future__ import annotations

import difflib
import math
import os
import re
import shlex
from dataclasses import replace
from datetime import date
from typing import IO, Any, cast
from urllib.parse import urlsplit

import yaml

from highbar._narrow import as_dict, as_list
from highbar.assertions._match import (
    CHARACTER_KEYS,
    LENGTH_KEYS,
    MATCHER_KEYS,
    NEGATIVE_KEYS,
    NUMBER_KEYS,
    ONE_VALUE_NEGATIVES,
    REGEX_KEYS,
    RESPONSE_KEYS,
    SUBSTRING_KEYS,
    TEXT_MATCHER_KEYS,
    is_length,
    read_schemas,
    validate_expected,
)
from highbar.assertions.schema import SCHEMA_KEY, read_schema
from highbar.domain.models import (
    TRACE_FORMATS,
    AgentConfig,
    Budget,
    CommandHook,
    Expect,
    FunctionCallExpect,
    Hook,
    HttpHook,
    ItemRef,
    LlmExpect,
    PythonHook,
    RequestConfig,
    ResponseExpect,
    RetrievalExpect,
    RunConfig,
    SessionConfig,
    Spec,
    Status,
    Suite,
    Test,
    Turn,
    stable_key,
)
from highbar.engine import placeholders
from highbar.engine.paths import PathError, get_path
from highbar.engine.placeholders import args_used, check_placeholders, uses_placeholder
from highbar.engine.schema import SpecError, check_keys, require_type, user_keys
from highbar.engine.secrets import redact
from highbar.engine.templates import no_path_message, pathless_templates, session_placeholders


def parse_spec(path: str) -> Spec:
    """Parse a .highbar.yaml file into a Spec model.

    Raises ``SpecError`` whose message starts with ``path``, for any problem: missing
    file, invalid YAML, unknown key, wrong type, or a test that checks nothing.
    """
    try:
        with open(path, encoding="utf-8") as f:
            raw = read_document(f)
    except FileNotFoundError:
        raise SpecError(f"{path}: no such file") from None
    except UnicodeDecodeError as e:
        raise SpecError(f"{path}: cannot read: not UTF-8 text (byte {e.start})") from None
    except OSError as e:
        raise SpecError(f"{path}: cannot read: {e.strerror or e}") from None
    except yaml.YAMLError as e:
        raise SpecError(f"{path}: invalid YAML: {_one_line(str(e))}") from None
    except SpecError as e:
        raise SpecError(f"{path}: {e}") from None
    except ValueError as e:
        # `0b_` has the form of a number to YAML and is none to Python.
        raise SpecError(f"{path}: invalid YAML: a value that cannot be read: {e}") from None
    except RecursionError:
        raise SpecError(
            f"{path}: invalid YAML: too many levels, or an anchor that holds itself"
        ) from None

    try:
        return _parse_spec(raw)
    except SpecError as e:
        raise SpecError(f"{path}: {e}") from None


def _check_trigger_sessions(suites: list[Suite], *, has_session: bool) -> None:
    """A trigger's ``{{session.*}}`` needs a session, and no variations (HB-20).

    ``{{session}}`` or ``{{previous}}`` with no path names no value, and is refused.

    Without agent.session the raw ``{{...}}`` would go to the agent. A paraphrase can
    drop the placeholder or change it, and then its phrasing tests another message.
    """
    for i, suite in enumerate(suites):
        for j, test in enumerate(suite.tests):
            where = f"suites[{i}].tests[{j}]"
            triggers = [(f"{where}.trigger", test.trigger)] if test.trigger is not None else []
            triggers += [
                (f"{where}.turns[{k}].trigger", turn.trigger)
                for k, turn in enumerate(test.turns or [])
            ]
            for k, (at, trigger) in enumerate(triggers):
                # Of a conversation, only the last turn is paraphrased (HB-16).
                paraphrased = test.variations and k == len(triggers) - 1
                for template in pathless_templates(trigger):
                    kind = template.strip("{}")
                    raise SpecError(f"{at}: '{template}' {no_path_message(kind)}")
                for placeholder in session_placeholders(trigger):
                    if not has_session:
                        raise SpecError(
                            f"{at}: '{placeholder}' needs agent.session, whose setup returns it"
                        )
                    if paraphrased:
                        raise SpecError(
                            f"{where}: a trigger with '{placeholder}' cannot have variations: "
                            "a paraphrase can drop it or change it"
                        )


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that rejects a key written twice in the same mapping.

    YAML keeps the last of two equal keys, so a second `expect:` silently replaced
    the first and its checks never ran. Keys brought in by a `<<` merge can still be
    overridden: that is what merging is for.
    """


_TIMESTAMP = "tag:yaml.org,2002:timestamp"
_MERGE = "tag:yaml.org,2002:merge"

# A date without quotes is the text that was typed: JSON has no dates, so nothing an agent
# sends or records could equal one. A copy, because the table is SafeLoader's own and the
# process may be the author's (`highbar.run()`).
_StrictLoader.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern in resolvers if tag != _TIMESTAMP]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def _mapping_without_duplicates(loader: _StrictLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    seen: set[Any] = set()
    for key_node, _ in node.value:
        if key_node.tag == _MERGE:
            continue
        if not isinstance(key_node, yaml.ScalarNode):
            # `{{message}}` without quotes is a mapping whose key is a mapping.
            raise SpecError(
                f"line {key_node.start_mark.line + 1}: a mapping or a list cannot be a key; "
                'a placeholder needs quotes, like "{{message}}"'
            )
        key: Any = loader.construct_object(key_node, deep=True)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]  # PyYAML's stubs
        if key in seen:
            line = key_node.start_mark.line + 1
            raise SpecError(f"line {line}: duplicate key '{key}' — YAML would keep only the last")
        seen.add(key)
    return loader.construct_mapping(node, deep=True)


_StrictLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping_without_duplicates
)


def read_document(stream: IO[str]) -> Any:
    """The YAML document as plain values, once its checks hold as they were typed."""
    loader = _StrictLoader(stream)
    try:
        node = loader.get_single_node()
        if node is None:
            return None
        _check_expects(loader, node)
        return cast("Any", loader).construct_document(node)
    finally:
        cast("Any", loader).dispose()


def _entries(node: yaml.Node | None) -> dict[str, yaml.Node]:
    """The values of a mapping by key, the ones a `<<` brings and it does not replace included.

    As the document is built: of two sources in a list the first wins, of two `<<` the last.
    """
    if not isinstance(node, yaml.MappingNode):
        return {}
    own: dict[str, yaml.Node] = {}
    merged: dict[str, yaml.Node] = {}
    for key, value in node.value:
        if key.tag == _MERGE:
            sources = value.value if isinstance(value, yaml.SequenceNode) else [value]
            for source in reversed(sources):
                merged.update(_entries(source))
        elif isinstance(key, yaml.ScalarNode):
            own[key.value] = value
    return {**merged, **own}


def _items(node: yaml.Node | None) -> list[yaml.Node]:
    return node.value if isinstance(node, yaml.SequenceNode) else []


def _check_expects(loader: _StrictLoader, root: yaml.Node) -> None:
    """Check the matchers of every test, in the nodes: what was typed is only there."""
    checked: set[int] = set()
    for suite in _items(_entries(root).get("suites")):
        for test in _items(_entries(suite).get("tests")):
            for holder in (test, *_items(_entries(test).get("turns"))):
                expect = _entries(holder).get("expect")
                if expect is None or id(expect) in checked:  # an anchor many tests share
                    continue
                checked.add(id(expect))
                _check_expect(loader, _entries(expect), checked)


def _check_expect(loader: _StrictLoader, expect: dict[str, yaml.Node], checked: set[int]) -> None:
    for text in (expect.get("response"), _entries(expect.get("llm")).get("model")):
        _check_line_breaks(_entries(text))
    for call in _items(expect.get("function_calls")):
        fields = _entries(call)
        for field in ("params", "result"):
            # The names at the top are the tool's own: it may take a `contains`.
            for argument in _entries(fields.get(field)).values():
                _check_matchers(loader, argument, checked)
        _check_matchers(loader, fields.get("returns"), checked)
        _check_matchers(loader, fields.get("error"), checked)


def _check_line_breaks(matchers: dict[str, yaml.Node]) -> None:
    """Refuse a negative on a block of text that ends in a line break.

    `not_contains: >` keeps the last one, and "delete the account\\n" is in no sentence.
    """
    for name in NEGATIVE_KEYS:
        _check_line_break(name, matchers.get(name))


def _check_line_break(name: str, node: yaml.Node | None) -> None:
    if not isinstance(node, yaml.ScalarNode) or node.style not in (">", "|"):
        return
    if not node.value.endswith("\n") or (name in REGEX_KEYS and _is_verbose(node.value)):
        return
    raise SpecError(
        f"line {node.start_mark.line + 1}: the text of '{name}' ends in a line break, "
        f"which '{node.style}' keeps, so it would hardly ever be found; write '{node.style}-'"
    )


def _is_verbose(pattern: str) -> bool:
    """`(?x)`: the regex ignores its line breaks. A pattern that does not compile is refused
    later, with the reason."""
    try:
        return bool(re.compile(pattern).flags & re.VERBOSE)
    except re.error:
        return True


def _check_matchers(loader: _StrictLoader, node: yaml.Node | None, checked: set[int]) -> None:
    """Refuse a text matcher whose value YAML turned into another one.

    `contains: 10.00` looked for "10.0", which is in "R$ 10.05", and `not_contains: 12:30`
    for "750". A list is a literal, as `validate_expected` reads it, and so is the value of
    `equals`. A schema has keywords and names, and no matcher.
    """
    if node is None or id(node) in checked:
        return
    checked.add(id(node))
    matchers = _entries(node)
    _check_line_breaks(matchers)
    for name, value in matchers.items():
        if name in ONE_VALUE_NEGATIVES:
            if isinstance(value, yaml.ScalarNode) and value.style is None and not value.value:
                raise SpecError(
                    f"line {value.start_mark.line + 1}: '{name}' has an empty value (null), "
                    "which is not text; write what must not be there (null, in a list that "
                    "must hold no null)"
                )
            _check_typed(loader, name, value)
        elif name in SUBSTRING_KEYS:
            if isinstance(value, yaml.ScalarNode):
                _check_typed(loader, name, value)
        elif name == "contains_all":
            for item in _items(value):
                if isinstance(item, yaml.ScalarNode):
                    _check_typed(loader, name, item)
        elif name not in ("equals", SCHEMA_KEY):
            _check_matchers(loader, value, checked)


def _check_typed(loader: _StrictLoader, matcher: str, node: yaml.Node) -> None:
    """Refuse a number or a boolean that does not read back as typed, at any depth."""
    if not isinstance(node, yaml.ScalarNode):
        entries = _entries(node)
        if matcher in ONE_VALUE_NEGATIVES and MATCHER_KEYS.issuperset(entries):
            # A field that is searched for a text decides whether the item is absent.
            for name in (*SUBSTRING_KEYS, *REGEX_KEYS):
                _check_line_break(name, entries.get(name))
        for value in (*entries.values(), *_items(node)):
            _check_typed(loader, matcher, value)
        return
    if node.tag == "tag:yaml.org,2002:str":
        return
    value: Any = cast("Any", loader).construct_object(node)
    if not isinstance(value, (bool, int, float)):
        return
    read = str(value).lower() if isinstance(value, bool) else str(value)
    if read == (node.value.lower() if isinstance(value, bool) else node.value):
        return
    message = (
        f"line {node.start_mark.line + 1}: YAML reads {node.value} as {read}, and '{matcher}' "
        f'would look for that; quote it ("{node.value}") for the text'
    )
    if cast("Any", loader).resolve(yaml.ScalarNode, read, (True, False)) == node.tag:
        # Not for 1e-05, how Python writes 0.00001: YAML reads it as a text.
        message += f", or write {read} for the {'boolean' if isinstance(value, bool) else 'number'}"
    elif matcher == "contains":
        message += f", or use any: {node.value} for the number in a list"
    raise SpecError(message)


def _key_not_text(key: Any, where: str) -> str:
    # A boolean and a null as YAML writes them: True and None are Python's.
    shown = "null" if key is None else str(key).lower() if isinstance(key, bool) else repr(key)
    return f"{where}: the key {shown} is not text (quote it)"


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _parse_spec(raw: Any) -> Spec:
    require_type(raw, dict, "spec", "must be a mapping with 'agent' and 'suites'")
    check_keys(raw, "spec", "spec")
    if "agent" not in raw:
        raise SpecError("spec: missing 'agent' (how to start and reach the agent)")

    agent = _parse_agent(raw["agent"])

    suites_raw = raw.get("suites")
    if not suites_raw:
        raise SpecError("spec: has no tests (add a suite under 'suites')")
    require_type(suites_raw, list, "suites", "must be a list of suites")
    suites = [_parse_suite(s, f"suites[{i}]") for i, s in enumerate(suites_raw)]
    _check_unique_keys(suites)
    suites = _with_inherited_args(suites, suites_raw, raw.get("defaults"))
    _check_args_used(raw["agent"], suites)
    _check_not_in_triggers(suites)
    _check_history_seeded(agent, suites)

    default_runs = 1
    default_min_pass: int | float | None = None
    default_budget: Budget | None = None
    if "defaults" in raw:
        defaults = raw["defaults"]
        require_type(defaults, dict, "defaults", "must be a mapping")
        check_keys(defaults, "defaults", "defaults")
        if "runs" in defaults:
            default_runs = _parse_runs(defaults["runs"], "defaults")
        if "min_pass" in defaults:
            default_min_pass = _parse_min_pass(defaults["min_pass"], "defaults")
        if "budget" in defaults:
            default_budget = _parse_budget(defaults["budget"], "defaults")

    if not agent.managed and agent.traces is None:
        for i, suite in enumerate(suites):
            for j, test in enumerate(suite.tests):
                if test.requires_observation or default_budget is not None:
                    raise SpecError(
                        "agent: attach mode (no 'start') needs 'traces', the file the agent "
                        f"writes: suites[{i}].tests[{j}] checks function_calls or a budget"
                    )

    _check_trigger_sessions(suites, has_session=agent.session is not None)

    # min_pass is checked against runs where the run's runs are known: --runs (or
    # highbar.run(runs=...)) takes the place of defaults.runs.
    return Spec(
        agent=agent,
        suites=suites,
        default_runs=default_runs,
        default_min_pass=default_min_pass,
        default_budget=default_budget,
    )


# A test's own values, which a trigger does not read: it goes to the agent as written.
# Each says where its value is read instead.
_NOT_IN_TRIGGERS = {
    "test.args": "use it in agent.request, agent.correlate or a session hook",
    "test.history": (
        "the session setup seeds it (ctx.history, or {{test.history}} in a command or HTTP "
        "setup), or agent.request hands it on in a single-turn test"
    ),
    "run": "use it in agent.request, a session hook or agent.run.teardown",
}


def _check_not_in_triggers(suites: list[Suite]) -> None:
    """``{{test.args.<path>}}``, ``{{test.history}}`` or ``{{run.<path>}}`` in a trigger stops
    the spec (HB-9, HB-24, HB-10).

    A trigger is sent as written, braces included, so the agent would get a message
    nobody meant to send, and the test could pass on it. Names highbar does not own
    stay text, as before.
    """
    for i, suite in enumerate(suites):
        for j, test in enumerate(suite.tests):
            where = f"suites[{i}].tests[{j}]"
            if test.turns is None:
                triggers = [(f"{where}.trigger", test.trigger or "")]
            else:
                triggers = [
                    (f"{where}.turns[{k}].trigger", turn.trigger)
                    for k, turn in enumerate(test.turns)
                ]
            for at, trigger in triggers:
                for match in placeholders.PLACEHOLDER.finditer(trigger):
                    name = match.group(1)
                    for own, instead in _NOT_IN_TRIGGERS.items():
                        if name == own or name.startswith(f"{own}."):
                            raise SpecError(
                                f"{at}: '{match.group(0)}' is not read in a trigger: {instead}"
                            )


def _with_inherited_args(suites: list[Suite], raw: list[Any], defaults: Any) -> list[Suite]:
    """Each test's args over its suite's, over the defaults' (HB-9).

    The most specific level wins key by key, as runs, min_pass and budget do, and a key
    is replaced whole: a test's args can be read from one place per key, without merge
    rules for nested objects.
    """
    mapping = as_dict(defaults)
    base = _parse_session_args(mapping, "defaults") if mapping is not None else {}
    combined: list[Suite] = []
    for i, (suite, suite_raw) in enumerate(zip(suites, raw, strict=True)):
        # _parse_suite already refused a suite that is not a mapping.
        own = {**base, **_parse_session_args(suite_raw, f"suites[{i}]")}
        tests = [replace(test, session_args={**own, **test.session_args}) for test in suite.tests]
        combined.append(replace(suite, tests=tests))
    return combined


def _check_args_used(agent: dict[str, Any], suites: list[Suite]) -> None:
    """Every ``{{test.args.<path>}}`` the agent uses has a value in every test (HB-9).

    Found when the spec loads, not when a test's request would go out without it. A
    ``null`` is refused too: the agent would get ``null`` for a value never given.
    """
    uses = [
        use
        for part in ("request", "correlate", "session")
        for use in args_used(agent.get(part), f"agent.{part}")
    ]
    for i, suite in enumerate(suites):
        for j, test in enumerate(suite.tests):
            for at, path in uses:
                try:
                    value = get_path(test.session_args, path)
                except PathError as e:
                    reason = str(e)
                else:
                    if value is not None:
                        continue
                    reason = "the value is null"
                raise SpecError(
                    f"suites[{i}].tests[{j}].session.args: {at} uses "
                    f"'{{{{test.args.{path}}}}}': {reason}"
                )


def _check_history_seeded(agent: AgentConfig, suites: list[Suite]) -> None:
    """A test with a ``history`` needs something that hands it to the agent (HB-24).

    Without it, the test would start from an empty conversation while its spec says it
    starts in the middle of one: a pass there would not mean what it says. A session
    setup seeds it: a command or an HTTP setup sees only its placeholders, so it must use
    ``{{test.history}}``; a Python setup gets ``ctx.history``, and what it does with it
    cannot be read here. An agent with no state of its own takes the conversation in
    each request instead, through ``{{test.history}}`` in ``agent.request`` (v2). That
    holds in a single-turn test only: from a conversation's second turn on, the request
    would carry the history without the turns the test itself ran.
    """
    setup = agent.session.setup if agent.session is not None else None
    if setup is None:
        problem = (
            "needs agent.session with a setup, which seeds it in the agent: without one the "
            "test starts from an empty conversation"
        )
    elif isinstance(setup, PythonHook) or uses_placeholder(_hook_parts(setup), "test.history"):
        return
    else:
        problem = (
            "agent.session.setup does not use '{{test.history}}': a command or HTTP setup "
            "sees only its placeholders, so the test would start from an empty conversation"
        )
    request = agent.request
    in_request = uses_placeholder([request.headers, request.body], "test.history")
    for i, suite in enumerate(suites):
        for j, test in enumerate(suite.tests):
            if not test.history or (in_request and len(test.turns or []) <= 1):
                continue
            if in_request:
                problem = (
                    "'{{test.history}}' in agent.request hands it on only in a single-turn "
                    "test: from the second turn on, the request would carry it without the "
                    "turns this test ran. Seed it in agent.session's setup instead"
                )
            raise SpecError(f"suites[{i}].tests[{j}].history: {problem}")


def _hook_parts(hook: CommandHook | HttpHook) -> list[Any]:
    """What a command or an HTTP hook sends: where its placeholders can be."""
    if isinstance(hook, CommandHook):
        return list(hook.argv)
    return [hook.url, hook.headers, hook.body]


def _parse_history(raw: dict[str, Any], where: str) -> list[dict[str, str]]:
    """A test's ``history`` (HB-24): the conversation before its first message."""
    if "history" not in raw:
        return []
    where = f"{where}.history"
    items = raw["history"]
    require_type(items, list, where, "must be a list of {role, content}")
    if not items:
        raise SpecError(f"{where}: is empty (leave it out for a conversation from the start)")
    messages: list[dict[str, str]] = []
    for k, item in enumerate(items):
        at = f"{where}[{k}]"
        require_type(item, dict, at, "must be a mapping with role and content")
        check_keys(item, "history_message", at)
        for key in ("role", "content"):
            if key not in item:
                raise SpecError(f"{at}: needs '{key}'")
        if item["role"] not in ("user", "assistant"):
            raise SpecError(f"{at}.role: must be user or assistant, got {item['role']!r}")
        require_type(item["content"], str, f"{at}.content", "must be text")
        if not item["content"]:
            raise SpecError(f"{at}.content: cannot be empty")
        messages.append({"role": item["role"], "content": item["content"]})
    return messages


def _parse_session_args(raw: dict[str, Any], where: str) -> dict[str, Any]:
    """A test's own ``session: {args: {...}}`` (HB-9), for its hooks and its request."""
    if "session" not in raw:
        return {}
    where = f"{where}.session"
    session = raw["session"]
    require_type(session, dict, where, "must be a mapping with 'args'")
    check_keys(session, "test_session", where)
    if "args" not in session:
        raise SpecError(f"{where}: needs 'args', the values its hooks and its request read")
    args = session["args"]
    require_type(args, dict, f"{where}.args", "must be a mapping")
    _json_value(args, f"{where}.args")
    return dict(args)


def _json_value(value: Any, where: str) -> None:
    """``value`` is what JSON can say, with text keys: what a request or a hook carries."""
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise SpecError(f"{where}: {value} is not JSON")
        return
    if (mapping := as_dict(value)) is not None:
        for key, item in mapping.items():
            if not isinstance(key, str):
                raise SpecError(_key_not_text(key, where))
            _json_value(item, f"{where}.{key}")
        return
    if (items := as_list(value)) is not None:
        for index, item in enumerate(items):
            _json_value(item, f"{where}[{index}]")
        return
    kind = "a date" if isinstance(value, date) else f"a {type(value).__name__}"
    raise SpecError(f"{where}: {kind} is not JSON (quote it to keep it as text)")


def _parse_runs(raw: Any, where: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise SpecError(f"{where}: runs must be a whole number of at least 1")
    return raw


def _parse_min_pass(raw: Any, where: str) -> int | float:
    whole = isinstance(raw, int) and not isinstance(raw, bool) and raw >= 1
    fraction = isinstance(raw, float) and 0 < raw <= 1
    if not (whole or fraction):
        raise SpecError(
            f"{where}: min_pass must be a whole number of at least 1 or a fraction "
            "of runs (0 < f <= 1)"
        )
    return raw


def _parse_repetition(raw: dict[str, Any], where: str) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if "runs" in raw:
        fields["runs"] = _parse_runs(raw["runs"], where)
    if "min_pass" in raw:
        fields["min_pass"] = _parse_min_pass(raw["min_pass"], where)
    if "expect_status" in raw:
        fields["expect_status"] = _parse_expect_status(raw["expect_status"], where)
    return fields


def _parse_expect_status(value: Any, where: str) -> Status:
    """``failed`` or ``error``: the state a negative control must end in (HB-21)."""
    if value == "passed":
        raise SpecError(f"{where}: expect_status: passed is what every test expects: leave it out")
    if value not in ("failed", "error"):
        raise SpecError(
            f"{where}: expect_status must be failed or error (the state this negative "
            f"control must end in), got {value!r}"
        )
    return Status(value)


def _parse_budget(raw: Any, where: str) -> Budget:
    where = f"{where}.budget"
    require_type(raw, dict, where, "must be a mapping with max_input_tokens or max_cost")
    check_keys(raw, "budget", where)
    if not user_keys(raw):
        raise SpecError(f"{where}: has no limit (use max_input_tokens or max_cost)")
    limits: dict[str, Any] = {}
    if "max_input_tokens" in raw:
        tokens = raw["max_input_tokens"]
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0:
            raise SpecError(
                f"{where}: max_input_tokens must be a whole number of at least 0, got {tokens!r}"
            )
        limits["max_input_tokens"] = tokens
    if "max_cost" in raw:
        cost = raw["max_cost"]
        number = isinstance(cost, (int, float)) and not isinstance(cost, bool)
        # YAML reads `.inf` and `.nan` as numbers, and neither is a limit.
        if not number or not 0 <= cost < math.inf:
            raise SpecError(f"{where}: max_cost must be a number of at least 0, got {cost!r}")
        limits["max_cost"] = cost
    return Budget(**limits)


def _parse_agent(raw: Any) -> AgentConfig:
    where = "agent"
    require_type(raw, dict, where, "must be a mapping")
    check_keys(raw, "agent", where)
    secrets: dict[str, str] = {}
    raw = _expand_env(raw, where, secrets)
    try:
        return replace(_parse_expanded_agent(raw), secrets=secrets)
    except SpecError as e:
        # An error that quotes a value (a URL) must not quote what came from ${NAME}.
        raise SpecError(redact(str(e), secrets)) from None


def _parse_expanded_agent(raw: dict[str, Any]) -> AgentConfig:
    where = "agent"
    if "endpoint" not in raw:
        raise SpecError(f"{where}: missing 'endpoint' (the URL highbar sends each trigger to)")
    endpoint = _required_text(raw, "endpoint")
    _check_url(endpoint, "endpoint")
    for key in ("endpoint", "health"):
        if isinstance(raw.get(key), str) and "{{" in raw[key]:
            raise SpecError(
                f"agent: {key} cannot hold {{{{...}}}}: placeholders are not resolved in the "
                "URL; send the value in agent.request.body or agent.request.headers"
            )
    start = _required_text(raw, "start") if "start" in raw else None
    managed = start is not None
    if raw.get("health") is not None:
        require_type(raw["health"], str, where, "health must be a string (a URL)")
        _check_url(raw["health"], "health")

    if not managed and "startup_timeout" in raw:
        raise SpecError(
            f"{where}: startup_timeout only applies with 'start' "
            "(in attach mode highbar does not start the agent)"
        )
    llm_proxy, llm_upstreams = _parse_llm_proxy(raw.get("llm_proxy", False))
    if llm_proxy and not managed:
        raise SpecError(
            f"{where}: llm_proxy needs 'start': highbar points the agent's model client at "
            "the proxy through the environment it starts the agent with, and an agent it "
            "attaches to is not its to set, and may serve other traffic"
        )
    traces = None
    trace_format = "highbar"
    trace_tools: tuple[str, ...] | None = None
    if "traces" in raw:
        if managed:
            raise SpecError(
                f"{where}: 'traces' is for attach mode; with 'start', highbar creates the "
                "trace file and passes it to the agent in HIGHBAR_TRACES_URL"
            )
        traces, trace_format, trace_tools = _parse_traces(raw)
    if trace_format == "otlp" and "correlate" in raw:
        raise SpecError(
            "agent.correlate: with traces.format: otlp, a span belongs to the test whose "
            "trace id it carries (highbar sends it in traceparent); remove agent.correlate"
        )
    for key, text in (("start", start), ("traces", traces)):
        # Run values are the first that exist before the agent starts (review of #61): the
        # agent would get the braces as written.
        if found := placeholders.owned(text or ""):
            raise SpecError(
                f"agent.{key}: '{found[0]}' is not resolved here, so it would be used as "
                "written; pass the value in agent.request, or have agent.run.setup write "
                "it where the agent reads it"
            )

    # What agent.run.setup returns is {{run.*}} (HB-10): known before any session.
    run_raw = as_dict(raw.get("run"))
    has_run = run_raw is not None and "setup" in run_raw
    session = _parse_session(raw["session"], has_run) if "session" in raw else None
    has_session = session is not None
    read_result = placeholders.reads(
        [raw.get(key) for key in ("request", "session", "correlate", "run")], "run"
    )

    return AgentConfig(
        endpoint=endpoint,
        start=start,
        health=raw.get("health"),
        startup_timeout=_milliseconds(raw, "startup_timeout", 15000, minimum=1),
        settle_time=_milliseconds(raw, "settle_time", 500, minimum=0),
        watch=_milliseconds(raw, "watch", 2000, minimum=0),
        timeout=_milliseconds(raw, "timeout", 60000, minimum=1),
        request=_parse_request(raw.get("request"), has_session, has_run),
        response=_parse_response_path(raw["response"]) if "response" in raw else None,
        reply=_parse_reply(raw),
        llm_proxy=llm_proxy,
        llm_proxy_upstreams=llm_upstreams,
        traces=traces,
        trace_format=trace_format,
        trace_tools=trace_tools,
        session=session,
        run=_parse_run(raw["run"], read_result) if "run" in raw else None,
        correlate=(
            _parse_correlate(raw["correlate"], has_session, has_run)
            if "correlate" in raw
            else {"test": "{{test.id}}"}
        ),
    )


_ENV_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env(value: Any, where: str, found: dict[str, str]) -> Any:
    """Replace ``${NAME}`` with the environment variable, once (no re-expansion).

    A missing variable is an error that names it: an empty token would send
    ``Authorization: Bearer `` and read as the agent refusing a correct request.
    Each value expanded where a secret goes (``_secret_place``) goes in ``found``, to be
    masked in every message.
    """
    if (mapping := as_dict(value)) is not None:
        return {key: _expand_env(item, f"{where}.{key}", found) for key, item in mapping.items()}
    if (items := as_list(value)) is not None:
        return [_expand_env(item, f"{where}[{index}]", found) for index, item in enumerate(items)]
    if not isinstance(value, str):
        return value

    def variable(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in os.environ:
            raise SpecError(f"{where}: environment variable {name} is not set")
        expanded = os.environ[name]
        if _secret_place(where, value, match.start()):
            found[expanded] = name
        return expanded

    return _ENV_VAR.sub(variable, value)


# Where tokens go: everything highbar sends to the agent or to a session or run hook,
# besides the URL. A command hook's line is how it passes its own token on.
_SECRET_BLOCKS = ("agent.request", "agent.session", "agent.run")
_URLS = ("agent.endpoint", "agent.health")


def _secret_place(where: str, text: str, at: int) -> bool:
    """Whether ``${NAME}`` at ``at`` in ``text``, the value at ``where``, is a secret (HB-6).

    A token goes in a header, a body, a session hook or a URL's query, and those values
    are masked. The traces path, the start command, ``correlate`` and a URL's host and
    path are shown: masked, they made the trace file's "does not exist" unreadable.
    A value masked in one place is masked everywhere it appears.
    """
    for block in _SECRET_BLOCKS:
        if where == block or where.startswith((f"{block}.", f"{block}[")):
            return True
    return where in _URLS and _secret_in_url(text, at)


def _secret_in_url(url: str, at: int) -> bool:
    """A variable in a URL's userinfo (a password), query (an API key) or fragment is a
    secret; the scheme, host, port and path are shown.

    The URL is read twice. As the spec wrote it: a variable before an ``@`` (the first of
    ``@ / ? #`` after it, in the spec's own text) is a password, and one after a ``?`` or
    ``#`` is a query or a fragment, whatever its value holds, so a ``/`` in a password
    does not make it a host. With its values in, as it is sent: a ``?``, ``#`` or ``//``
    that a value brings moves the parts as it would for the agent, and a variable whose
    value touches a secret part is a secret. A value with an ``@`` in it, and a URL that
    is not ``scheme://host`` with nothing odd in it (a space, a control character, a
    backslash), cannot be read the way every client would read it: all its variables are
    secrets.
    """
    if any("@" in os.environ.get(m.group(1), "") for m in _ENV_VAR.finditer(url)):
        return True
    if _secret_as_written(url, at):
        return True
    whole, spans = _url_with_values(url)
    regions = _secret_regions(whole)
    if regions is None:
        return True
    start, end = spans[at]
    return any(start < stop and begin < end for begin, stop in regions)


def _secret_as_written(url: str, at: int) -> bool:
    """Whether the spec's own text, its values left out, puts the variable at ``at``
    before an ``@`` or after a ``?`` or ``#``."""
    match = _ENV_VAR.match(url, at)
    after = _ENV_VAR.sub("", url[match.end() :]) if match else ""
    before = _ENV_VAR.sub("", url[:at])
    if "?" in before or "#" in before:
        return True
    delimiter = re.search(r"[@/?#]", after)
    return delimiter is not None and delimiter.group() == "@"


def _url_with_values(url: str) -> tuple[str, dict[int, tuple[int, int]]]:
    """``url`` with each ``${NAME}`` replaced, and where each one's value lands in it."""
    pieces: list[str] = []
    spans: dict[int, tuple[int, int]] = {}
    length = written = 0
    for match in _ENV_VAR.finditer(url):
        pieces.append(url[written : match.start()])
        length += match.start() - written
        value = os.environ.get(match.group(1), "")
        spans[match.start()] = (length, length + len(value))
        pieces.append(value)
        length += len(value)
        written = match.end()
    pieces.append(url[written:])
    return "".join(pieces), spans


def _secret_regions(url: str) -> list[tuple[int, int]] | None:
    """Where ``url`` holds its userinfo and its query and fragment, or ``None`` when it
    cannot be read with certainty."""
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c == "\\" for c in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:  # an IPv6 host without its closing bracket
        return None
    host_at = url.find("//") + 2
    if not parts.scheme or not parts.netloc:
        return None
    if url[host_at : host_at + len(parts.netloc)] != parts.netloc:
        return None
    path_at = host_at + len(parts.netloc)
    if url[path_at : path_at + len(parts.path)] != parts.path:
        return None
    regions = [(path_at + len(parts.path), len(url))]
    userinfo, at_sign, _ = parts.netloc.rpartition("@")
    if at_sign:
        regions.append((host_at, host_at + len(userinfo) + 1))
    return regions


def _parse_traces(raw: dict[str, Any]) -> tuple[str, str, tuple[str, ...] | None]:
    """``agent.traces``: a path, or ``{path, format, tools}`` (HB-48). The format is
    highbar's own contract unless it says ``otlp``; ``tools`` lists an OTLP agent's tools."""
    if isinstance(raw["traces"], str):
        return _required_text(raw, "traces"), "highbar", None
    where = "agent.traces"
    traces = as_dict(raw["traces"])
    if traces is None:
        raise SpecError(
            f"agent: traces must be a path, or a mapping with path and format, "
            f"got {type(raw['traces']).__name__}"
        )
    check_keys(traces, "traces", where)
    if "path" not in traces:
        raise SpecError(f"{where}: missing 'path' (the file the agent's traces are written to)")
    path = traces["path"]
    require_type(path, str, where, "path must be a string")
    if not path.strip():
        raise SpecError(f"{where}: path cannot be empty")
    raw_format = traces.get("format", "highbar")
    require_type(raw_format, str, f"{where}.format", "must be a string")
    trace_format = str(raw_format)
    if trace_format not in TRACE_FORMATS:
        close = difflib.get_close_matches(trace_format, TRACE_FORMATS, n=1, cutoff=0.5)
        hint = f" — did you mean '{close[0]}'?" if close else ""
        raise SpecError(
            f"{where}.format: unknown format '{trace_format}'{hint} "
            f"(formats: {', '.join(TRACE_FORMATS)})"
        )
    tools = _parse_trace_tools(traces["tools"]) if "tools" in traces else None
    if tools is not None and trace_format != "otlp":
        raise SpecError(
            f"{where}.tools: only with format: otlp; an agent that writes highbar's own "
            "contract declares its tools itself (hb.declare, or a `tools` record)"
        )
    return path, trace_format, tools


def _parse_trace_tools(raw: Any) -> tuple[str, ...]:
    """``agent.traces.tools`` (review of #98): an OTLP file declares no tools, so the spec
    says which the agent has. A guardrail on a name not listed cannot be verified."""
    where = "agent.traces.tools"
    names = as_list(raw)
    if names is None:
        raise SpecError(f"{where}: must be a list of tool names, got {type(raw).__name__}")
    tools: list[str] = []
    for name in names:
        if not isinstance(name, str) or not name.strip():
            got = f", got {type(name).__name__}" if not isinstance(name, str) else ""
            raise SpecError(f"{where}: each tool must be a non-empty string{got}")
        if name in tools:
            raise SpecError(f"{where}: '{name}' is listed twice")
        tools.append(name)
    return tuple(tools)


def _required_text(raw: dict[str, Any], key: str) -> str:
    value = raw[key]
    require_type(value, str, "agent", f"{key} must be a string")
    if not value.strip():
        raise SpecError(f"agent: {key} cannot be empty")
    return value


def _parse_request(raw: Any, has_session: bool, has_run: bool) -> RequestConfig:
    if raw is None:
        return RequestConfig()
    where = "agent.request"
    require_type(raw, dict, where, "must be a mapping")
    check_keys(raw, "request", where)

    method = raw.get("method", "POST")
    require_type(method, str, where, "method must be a string")
    if method.upper() not in ("POST", "PUT", "PATCH"):
        raise SpecError(f"{where}: method must be POST, PUT or PATCH, got {method!r}")

    headers = _parse_headers(raw.get("headers", {}), where)

    body = raw.get("body", RequestConfig().body)
    # A misspelled placeholder is reported as such, before "never uses {{message}}".
    for part, value in (("headers", headers), ("body", body)):
        check_placeholders(
            value,
            f"{where}.{part}",
            allowed=placeholders.ALL,
            has_session=has_session,
            has_run=has_run,
        )
    if not uses_placeholder(body, "message"):
        raise SpecError(
            f"{where}.body: never uses {{{{message}}}}, so the trigger would not be sent"
        )
    return RequestConfig(method=method.upper(), headers=dict(headers), body=body)


def _parse_headers(raw: Any, where: str) -> dict[str, str]:
    require_type(raw, dict, where, "headers must be a mapping")
    for name, value in raw.items():
        if not str(name).isascii():
            raise SpecError(
                f"{where}.headers: the header name {name!r} has characters outside ASCII, "
                "which a header cannot carry"
            )
        if not isinstance(value, str):
            raise SpecError(
                f"{where}.headers: {name} must be a string (quote it), got {type(value).__name__}"
            )
        if value != value.strip() or any(ord(c) < 32 or ord(c) == 127 for c in value):
            # Usually a token read from a file with its newline. The value is not shown.
            raise SpecError(
                f"{where}.headers.{name}: the value has a control character or leading or "
                "trailing whitespace (often a secret read with its newline); not shown"
            )
    return dict(raw)


_RESPONSE_PATH = re.compile(r"[^.\s]+(?:\.[^.\s]+)*")


def _parse_response_path(raw: Any) -> str:
    require_type(raw, str, "agent", "response must be a string (a path like data.reply)")
    if not _RESPONSE_PATH.fullmatch(raw):
        raise SpecError(
            f"agent: response must be a dotted path to the reply text, like data.reply "
            f"or choices.0.message.content, got {raw!r}"
        )
    return raw


def _parse_llm_proxy(raw: Any) -> tuple[bool, dict[str, str]]:
    """``agent.llm_proxy``: true or false, or the upstream of each provider (HB-30).

    A mapping turns it on, and its URLs take the place of the environment's base URLs: an
    agent that reads its own from a .env file has none in highbar's environment.
    """
    upstreams = as_dict(raw)
    if upstreams is None:
        if not isinstance(raw, bool):
            raise SpecError(
                "agent: llm_proxy must be true or false, or a mapping of provider to base "
                f"URL ({{openai: <url>, anthropic: <url>}}), got {raw!r}"
            )
        return raw, {}
    check_keys(upstreams, "llm_proxy", "agent.llm_proxy")
    found: dict[str, str] = {}
    for key in user_keys(upstreams):
        url = upstreams[key]
        require_type(url, str, "agent", f"llm_proxy.{key} must be a string (a base URL)")
        _check_url(url, f"llm_proxy.{key}")
        found[key] = url
    return True, found


def _parse_reply(raw: dict[str, Any]) -> str:
    reply = raw.get("reply", "body")
    if reply not in ("body", "turn"):
        raise SpecError(
            f"agent: reply must be 'body' or 'turn' (the turn record's response, for an "
            f"agent that answers later), got {reply!r}"
        )
    if reply == "turn" and "response" in raw:
        raise SpecError(
            "agent: agent.response is a path in the HTTP body, which agent.reply: turn "
            "does not read: the reply is the turn record's response. Remove one of them"
        )
    return reply


def _parse_session(raw: Any, has_run: bool) -> SessionConfig:
    where = "agent.session"
    require_type(raw, dict, where, "must be a mapping with setup and/or teardown")
    check_keys(raw, "session", where)
    if "setup" not in raw and "teardown" not in raw:
        raise SpecError(f"{where}: needs setup or teardown")
    return SessionConfig(
        setup=_parse_hook(raw["setup"], f"{where}.setup", placeholders.SETUP, has_run=has_run)
        if "setup" in raw
        else None,
        teardown=_parse_hook(
            raw["teardown"], f"{where}.teardown", placeholders.TEARDOWN, has_run=has_run
        )
        if "teardown" in raw
        else None,
    )


def _parse_run(raw: Any, read_result: bool) -> RunConfig:
    """Hooks once per spec, around the run (HB-10). They belong to no test, so no test's
    placeholder: a ``{{test.id}}`` there would have nothing to stand for. The teardown
    reads what the setup returned, ``{{run.*}}`` (v1)."""
    where = "agent.run"
    require_type(raw, dict, where, "must be a mapping with setup and/or teardown")
    check_keys(raw, "run", where)
    if "setup" not in raw and "teardown" not in raw:
        raise SpecError(f"{where}: needs setup or teardown")
    return RunConfig(
        setup=_parse_hook(raw["setup"], f"{where}.setup", frozenset()) if "setup" in raw else None,
        teardown=_parse_hook(
            raw["teardown"],
            f"{where}.teardown",
            placeholders.RUN_TEARDOWN,
            has_run="setup" in raw,
        )
        if "teardown" in raw
        else None,
        read_result=read_result,
    )


def _parse_hook(raw: Any, where: str, allowed: frozenset[str], *, has_run: bool = False) -> Hook:
    """A command (text, split like a shell would, run without one), ``{python: ...}`` or
    ``{http: {url, method, headers, body}}``."""
    if isinstance(raw, str):
        try:
            argv = shlex.split(raw)
        except ValueError as e:
            raise SpecError(f"{where}: not a valid command line: {e}") from None
        if not argv:
            raise SpecError(f"{where}: cannot be empty")
        check_placeholders(argv, where, allowed=allowed, has_session=True, has_run=has_run)
        return CommandHook(argv=argv)

    require_type(
        raw, dict, where, "must be a command, {python: 'module:function'} or {http: {url: ...}}"
    )
    check_keys(raw, "hook", where)
    if "python" in raw and "http" in raw:
        raise SpecError(f"{where}: a hook is either python or http, not both")
    if "http" in raw:
        return _parse_http_hook(raw["http"], f"{where}.http", allowed, has_run)
    target = raw.get("python")
    require_type(target, str, where, "python must be 'module:function'")
    module, colon, function = target.partition(":")
    if not colon or not module.strip() or not function.strip() or ":" in function:
        raise SpecError(f"{where}: python must be 'module:function', got {target!r}")
    return PythonHook(target=target)


_HOOK_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")


def _parse_http_hook(raw: Any, where: str, allowed: frozenset[str], has_run: bool) -> HttpHook:
    """A request highbar sends itself, so it can run away from the agent's image (HB-13)."""
    require_type(raw, dict, where, "http must be a mapping with a url")
    check_keys(raw, "http_hook", where)
    if "url" not in raw:
        raise SpecError(f"{where}: missing 'url' (where the hook sends its request)")
    url = raw["url"]
    require_type(url, str, where, "url must be a string")
    if not url.lower().startswith(("http://", "https://")):
        # The value is not shown: it may hold a ${VAR}.
        raise SpecError(f"{where}: url must start with http:// or https://")
    if "{{" in url.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]:
        # A value there would choose the host the hook's headers go to.
        raise SpecError(
            f"{where}: placeholders go in the URL's path and query, not in its scheme or host"
        )

    method = raw.get("method", "POST")
    require_type(method, str, where, "method must be a string")
    if method.upper() not in _HOOK_METHODS:
        raise SpecError(
            f"{where}: method must be one of {', '.join(_HOOK_METHODS)}, got {method!r}"
        )

    headers = _parse_headers(raw.get("headers", {}), where)
    body = raw.get("body")
    for part, value in (("url", url), ("headers", headers), ("body", body)):
        check_placeholders(
            value, f"{where}.{part}", allowed=allowed, has_session=True, has_run=has_run
        )
    return HttpHook(url=url, method=method.upper(), headers=headers, body=body)


def _parse_correlate(raw: Any, has_session: bool, has_run: bool) -> dict[str, Any]:
    where = "agent.correlate"
    correlate = as_dict(raw)
    if not correlate:
        raise SpecError(
            "agent: correlate must be a non-empty mapping of context key to value "
            '(e.g. {conversation_id: "{{session.conversation_id}}"})'
        )
    for key, value in correlate.items():
        if not isinstance(key, str):
            # Every key of a record is text, so this one would match none: the agent's
            # tagged records would count as untagged, and a late call would leave the
            # test that made it green.
            raise SpecError(_key_not_text(key, where))
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise SpecError(f"{where}.{key}: must be text, a number or a placeholder")
    check_placeholders(
        correlate, where, allowed=placeholders.ALL, has_session=has_session, has_run=has_run
    )
    return dict(correlate)


def _check_url(url: str, key: str) -> None:
    """An http(s) URL with a host. Without a scheme, `localhost:8000/chat` reads as port 80."""
    try:
        parts = urlsplit(url)
    except ValueError:
        # urlsplit refuses a bracket that is not a pair around an IP address, and a
        # character whose NFKC form is / ? # @ or : in the host part (HB-41). Its own
        # message quotes that part, a password included: it is never shown.
        if "[" in url or "]" in url:
            reason = (
                'a "[" or "]" goes only around an IPv6 host; in a user or a password, '
                "write it as %5B or %5D"
            )
        else:
            reason = (
                "a character in its host or password reads as / ? # @ or : once "
                "normalized (a fullwidth slash, for one); percent-encode it"
            )
        raise SpecError(f"agent: {key} is not a valid URL: {reason}: {url!r}") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SpecError(f"agent: {key} must be an http:// or https:// URL, got {url!r}")
    try:
        parts.port  # noqa: B018 — parsing the port is the check
    except ValueError:
        raise SpecError(f"agent: {key} has an invalid port: {url!r}") from None


def _milliseconds(raw: dict[str, Any], key: str, default: int, minimum: int) -> int:
    value = raw.get(key, default)
    require_type(value, int, "agent", f"{key} must be an integer (milliseconds)")
    if value < minimum:
        qualifier = "a positive" if minimum > 0 else "a non-negative"
        raise SpecError(f"agent: {key} must be {qualifier} integer (milliseconds), got {value}")
    return value


def _parse_suite(raw: Any, where: str) -> Suite:
    require_type(raw, dict, where, "a suite must be a mapping")
    check_keys(raw, "suite", where)
    name = _optional_name(raw, where) or "Unnamed Suite"

    tests_raw = raw.get("tests")
    if not tests_raw:
        raise SpecError(f"{where}: has no tests")
    require_type(tests_raw, list, where, "tests must be a list")
    tests = [_parse_test(t, f"{where}.tests[{j}]") for j, t in enumerate(tests_raw)]
    own = _parse_tags(raw, where)
    if own:
        # A test has its suite's tags and its own, each once, in that order (HB-17).
        tests = [replace(test, tags=tuple(dict.fromkeys([*own, *test.tags]))) for test in tests]
    return Suite(name=name, tests=tests)


def _parse_tags(raw: dict[str, Any], where: str) -> tuple[str, ...]:
    """A suite's or a test's ``tags``: names that ``--tag`` picks (HB-17)."""
    if "tags" not in raw:
        return ()
    names = as_list(raw["tags"])
    if not names:
        raise SpecError(f"{where}: tags must be a list of names, got {raw['tags']!r}")
    for k, name in enumerate(names):
        if not isinstance(name, str) or not name.strip():
            raise SpecError(f"{where}: tags[{k}] must be a name, got {name!r}")
        if name != name.strip():
            # --tag smoke would never pick it, and nothing would say why.
            raise SpecError(
                f"{where}: tags[{k}] must be a name without spaces around it, got {name!r}"
            )
    return tuple(dict.fromkeys(str(name) for name in names))


def _optional_name(raw: dict[str, Any], where: str) -> str | None:
    name = raw.get("name")
    if name is not None:
        require_type(name, str, where, "name must be a string")
    return name


def _optional_id(raw: dict[str, Any], where: str) -> str | None:
    if "id" not in raw:
        return None
    test_id = raw["id"]
    require_type(test_id, str, where, "id must be a string")
    if not test_id:
        raise SpecError(f"{where}: id must not be empty")
    return test_id


def _check_unique_keys(suites: list[Suite]) -> None:
    """Two tests with one key could not be told apart in a report (D15).

    A number for the second one would tie the key to its position, and moving a test
    would swap two results without a word.
    """
    seen: dict[str, str] = {}
    for i, suite in enumerate(suites):
        for j, test in enumerate(suite.tests):
            key, where = stable_key(suite.name, test), f"suites[{i}].tests[{j}]"
            if key in seen:
                raise SpecError(
                    f"{where}: the key '{key}' is already used by {seen[key]}; "
                    "give one of them an id or a different name"
                )
            seen[key] = where


def _parse_test(raw: Any, where: str) -> Test:
    require_type(raw, dict, where, "a test must be a mapping")
    check_keys(raw, "test", where)
    name = _optional_name(raw, where)

    if "turns" in raw:
        if "trigger" in raw:
            raise SpecError(f"{where}: a test has either 'trigger' or 'turns', not both")
        if "variations" in raw:
            # Which turn's trigger the paraphrases replace is the whole question: a
            # paraphrase of turn 1 leaves the later turns answering another conversation.
            raise SpecError(
                f"{where}: on a multi-turn test, 'variations' goes on its last turn "
                "(turns[-1].variations), the one paraphrased"
            )
        expect = _parse_conversation_expect(raw, where)
        turns = _parse_turns(raw["turns"], where, budgeted=expect is not None)
        return Test(
            turns=turns,
            variations=_last_turn_variations(raw["turns"], turns, where),
            expect=expect,
            name=name,
            id=_optional_id(raw, where),
            session_args=_parse_session_args(raw, where),
            history=_parse_history(raw, where),
            tags=_parse_tags(raw, where),
            **_parse_repetition(raw, where),
        )

    trigger = _trigger(raw, where)
    if "expect" not in raw:
        raise SpecError(
            f"{where}: asserts nothing — add an 'expect' "
            "(function_calls: [] checks that no tool is called)"
        )
    expect = _parse_expect(raw["expect"], f"{where}.expect")
    variations = _parse_variations(raw.get("variations"), where)
    return Test(
        trigger=trigger,
        expect=expect,
        variations=variations,
        name=name,
        id=_optional_id(raw, where),
        session_args=_parse_session_args(raw, where),
        history=_parse_history(raw, where),
        tags=_parse_tags(raw, where),
        **_parse_repetition(raw, where),
    )


def _trigger(raw: dict[str, Any], where: str) -> str:
    if "trigger" not in raw:
        raise SpecError(f"{where}: missing 'trigger' (the message sent to the agent)")
    trigger = raw["trigger"]
    require_type(trigger, str, where, "trigger must be a string")
    if not trigger.strip():
        raise SpecError(f"{where}: trigger cannot be empty")
    return trigger


def _parse_conversation_expect(raw: dict[str, Any], where: str) -> Expect | None:
    """A conversation's own ``expect``: a budget for all its turns, and nothing else."""
    if "expect" not in raw:
        return None
    mapping = as_dict(raw["expect"])
    if mapping is None or set(user_keys(mapping)) != {"budget"}:
        raise SpecError(
            f"{where}: with 'turns', each turn has its own 'expect'; the test's can only "
            "hold a 'budget', for the whole conversation"
        )
    return _parse_expect(mapping, f"{where}.expect")


def _parse_turns(raw: Any, where: str, *, budgeted: bool = False) -> list[Turn]:
    require_type(raw, list, where, "turns must be a list")
    if not raw:
        raise SpecError(f"{where}: turns cannot be empty")

    turns = [_parse_turn(t, f"{where}.turns[{k}]") for k, t in enumerate(raw)]
    if not budgeted and not any(_asserts_something(turn.expect) for turn in turns):
        raise SpecError(f"{where}: asserts nothing — no turn has an 'expect'")
    return turns


def _parse_turn(raw: Any, where: str) -> Turn:
    require_type(raw, dict, where, "a turn must be a mapping")
    check_keys(raw, "turn", where)
    trigger = _trigger(raw, where)
    # A turn without `expect` only sets the scene for the next ones (a greeting, a fact
    # the agent must remember). Writing `expect: {}` is different: it says "check
    # this" and then checks nothing, and is rejected in _parse_expect.
    expect = _parse_expect(raw["expect"], f"{where}.expect") if "expect" in raw else Expect()
    return Turn(trigger=trigger, expect=expect, name=_optional_name(raw, where))


def _last_turn_variations(raw: list[Any], turns: list[Turn], where: str) -> int:
    """How many paraphrases of a conversation's last turn its test asks for (HB-16).

    Only that turn's trigger changes; the turns before it are sent as written. v0
    paraphrases the last turn, the elliptic follow-up ("and the deadline?").
    """
    last = len(raw) - 1
    for k, turn in enumerate(raw[:-1]):
        if isinstance(turn, dict) and "variations" in turn:
            raise SpecError(
                f"{where}.turns[{k}]: 'variations' goes on the last turn only: the turns "
                "after a paraphrase would answer a conversation that did not happen"
            )
    count = _parse_variations(raw[last].get("variations"), f"{where}.turns[{last}]")
    if count and (template := placeholders.PLACEHOLDER.search(turns[last].trigger)):
        raise SpecError(
            f"{where}.turns[{last}]: a trigger with '{template.group(0)}' cannot have "
            "variations: a paraphrase can drop it or change it"
        )
    return count


def _asserts_something(expect: Expect) -> bool:
    return (
        expect.function_calls is not None
        or expect.response is not None
        or bool(expect.forbid)
        or expect.budget is not None
        or expect.check is not None
        or expect.max_duration_ms is not None
    )


def _parse_variations(raw: Any, where: str) -> int:
    if raw is None:
        return 0
    require_type(raw, int, where, "variations must be a non-negative integer")
    if raw < 0:
        raise SpecError(f"{where}: variations must be a non-negative integer, got {raw}")
    return raw


def _parse_expect(raw: Any, where: str) -> Expect:
    require_type(raw, dict, where, "expect must be a mapping")
    check_keys(raw, "expect", where)
    if not user_keys(raw):
        raise SpecError(
            f"{where}: asserts nothing — use function_calls, response, forbid, budget, check, "
            "max_duration_ms, or function_calls: [] to check that no tool is called"
        )

    function_calls = None
    if "function_calls" in raw:
        calls = raw["function_calls"]
        require_type(calls, list, where, "function_calls must be a list")
        function_calls = [
            _parse_function_call(fc, f"{where}.function_calls[{n}]") for n, fc in enumerate(calls)
        ]

    flags: dict[str, bool] = {}
    for key in ("ordered", "exclusive"):
        if key not in raw:
            continue
        require_type(raw[key], bool, where, f"{key} must be true or false")
        if function_calls is None:
            raise SpecError(f"{where}: {key} needs function_calls (the calls it applies to)")
        flags[key] = raw[key]

    forbid: tuple[str, ...] = ()
    if "forbid" in raw:
        names = as_list(raw["forbid"])
        if not names or not all(isinstance(name, str) and name for name in names):
            raise SpecError(f"{where}: forbid must be a non-empty list of tool names")
        forbid = tuple(names)

    response = None
    if "response" in raw:
        response = _parse_response(raw["response"], where)

    budget = _parse_budget(raw["budget"], where) if "budget" in raw else None
    check = _parse_check(raw["check"], f"{where}.check") if "check" in raw else None
    llm = _parse_llm(raw["llm"], f"{where}.llm") if "llm" in raw else None
    retrieval = (
        _parse_retrieval(raw["retrieval"], f"{where}.retrieval") if "retrieval" in raw else None
    )
    duration = (
        _parse_max_duration(raw["max_duration_ms"], where) if "max_duration_ms" in raw else None
    )

    return Expect(
        function_calls=function_calls,
        response=response,
        forbid=forbid,
        budget=budget,
        check=check,
        llm=llm,
        retrieval=retrieval,
        max_duration_ms=duration,
        **flags,
    )


def _parse_max_duration(raw: Any, where: str) -> float:
    """How long the agent may take to answer, in milliseconds (HB-18)."""
    wrong = f"{where}: max_duration_ms must be a number of milliseconds above 0"
    if not isinstance(raw, (int, float)) or isinstance(raw, bool):
        raise SpecError(f"{wrong}, got {raw!r}")
    try:
        limit = float(raw)
    except OverflowError:
        # An integer of 309 digits or more fits no float (review of fbbf029).
        raise SpecError(f"{wrong}, got an integer of more than 308 digits") from None
    # YAML reads `.inf` and `.nan` as numbers, and neither is a limit.
    if not 0 < limit < math.inf:
        raise SpecError(f"{wrong}, got {raw!r}")
    return limit


def _parse_llm(raw: Any, where: str) -> LlmExpect:
    """``expect.llm`` (HB-11): the test's calls to the model, from its `llm` records."""
    require_type(raw, dict, where, "llm must be a mapping")
    check_keys(raw, "llm", where)
    if not user_keys(raw):
        raise SpecError(f"{where}: llm checks nothing (use model, fallback, last_role, max_calls)")
    model: dict[str, Any] | None = None
    if "model" in raw:
        value = raw["model"]
        if isinstance(value, str) and value:
            model = {"equals": value}
        else:
            matcher = as_dict(value)
            if matcher is None:
                raise SpecError(f"{where}: model must be a name or a text matcher")
            model = {}
            # How long a model's name is says nothing about it.
            names = TEXT_MATCHER_KEYS.difference(CHARACTER_KEYS)
            for key, operand in matcher.items():
                if key not in names:
                    raise SpecError(
                        f"{where}.model: unknown matcher {key!r} (use {', '.join(sorted(names))})"
                    )
                if not isinstance(operand, str) or not operand:
                    raise SpecError(f"{where}.model: {key} must be a non-empty string")
                if key in REGEX_KEYS:
                    try:
                        re.compile(operand)
                    except re.error as e:
                        raise SpecError(f"{where}.model.{key}: invalid regex: {e}") from None
                model[key] = operand
            if not model:
                raise SpecError(f"{where}.model: no matcher")
    fallback = raw.get("fallback")
    if "fallback" in raw:
        require_type(fallback, bool, where, "fallback must be true or false")
    last_role = raw.get("last_role")
    if "last_role" in raw and (not isinstance(last_role, str) or not last_role):
        raise SpecError(f"{where}: last_role must be a role name, like system")
    max_calls = raw.get("max_calls")
    if "max_calls" in raw and (
        isinstance(max_calls, bool) or not isinstance(max_calls, int) or max_calls < 1
    ):
        raise SpecError(f"{where}: max_calls must be a whole number of at least 1")
    return LlmExpect(model=model, fallback=fallback, last_role=last_role, max_calls=max_calls)


RETRIEVAL_SOURCES = ("expanded", "retrieved", "sticky")


def _parse_retrieval(raw: Any, where: str) -> RetrievalExpect:
    """``expect.retrieval`` (HB-3): what entered the prompt, from `retrieval` records."""
    require_type(raw, dict, where, "retrieval must be a mapping")
    check_keys(raw, "retrieval", where)
    if not user_keys(raw):
        raise SpecError(
            f"{where}: retrieval checks nothing "
            "(use includes, excludes, max_items, max_tokens, chunks_in_order)"
        )
    includes: list[ItemRef] = []
    for n, entry in enumerate(_listed(raw, "includes", where)):
        at = f"{where}.includes[{n}]"
        if isinstance(entry, str) and entry:
            includes.append(ItemRef(entry))
            continue
        mapping = as_dict(entry)
        if mapping is None:
            raise SpecError(f"{at}: a document is an id or title, or {{id, title, source}}")
        check_keys(mapping, "retrieval_item", at)
        key = mapping.get("id", mapping.get("title"))
        if not isinstance(key, str) or not key:
            raise SpecError(f"{at}: needs 'id' or 'title'")
        source = mapping.get("source")
        if source is not None and source not in RETRIEVAL_SOURCES:
            raise SpecError(f"{at}: source must be one of {', '.join(RETRIEVAL_SOURCES)}")
        includes.append(ItemRef(key, source))
    excludes = _listed(raw, "excludes", where)
    if not all(isinstance(key, str) and key for key in excludes):
        raise SpecError(f"{where}: excludes must be a list of ids or titles")
    bounds: dict[str, int | None] = {}
    for key, least in (("max_items", 0), ("max_tokens", 1)):
        value = raw.get(key)
        if key in raw and (isinstance(value, bool) or not isinstance(value, int) or value < least):
            raise SpecError(f"{where}: {key} must be a whole number of at least {least}")
        bounds[key] = value
    in_order = raw.get("chunks_in_order", False)
    if "chunks_in_order" in raw and in_order is not True:
        raise SpecError(f"{where}: chunks_in_order can only be true (leave it out otherwise)")
    return RetrievalExpect(
        includes=tuple(includes),
        excludes=tuple(str(key) for key in excludes),
        max_items=bounds["max_items"],
        max_tokens=bounds["max_tokens"],
        chunks_in_order=bool(in_order),
    )


def _listed(raw: dict[str, Any], key: str, where: str) -> list[Any]:
    if key not in raw:
        return []
    items = as_list(raw[key])
    if not items:
        raise SpecError(f"{where}: {key} must be a list with at least one entry")
    return items


def _parse_check(raw: Any, where: str) -> str:
    """``{python: "module:function"}``: the author's own check of the turn (HB-12)."""
    require_type(raw, dict, where, "check must be {python: 'module:function'}")
    check_keys(raw, "check", where)
    target = raw.get("python")
    require_type(target, str, where, "python must be 'module:function'")
    module, colon, function = target.partition(":")
    if not colon or not module.strip() or not function.strip() or ":" in function:
        raise SpecError(f"{where}: python must be 'module:function', got {target!r}")
    return target


def _parse_response(raw: Any, where: str) -> ResponseExpect:
    if raw is None or ((mapping := as_dict(raw)) is not None and not user_keys(mapping)):
        raise SpecError(
            f"{where}: response has no matcher (use {', '.join(sorted(RESPONSE_KEYS))})"
        )
    require_type(raw, dict, where, "response must be a mapping")
    response_where = f"{where}.response"
    _refuse_bounds_on_text(raw, response_where, "the reply")
    check_keys(raw, "response", response_where)
    matcher: dict[str, Any] = {key: value for key, value in raw.items() if key in RESPONSE_KEYS}
    for key, value in matcher.items():
        if key in CHARACTER_KEYS:
            _check_limit(key, value, response_where, 'for an empty reply, write equals: ""')
            continue
        if key != SCHEMA_KEY:
            require_type(value, str, response_where, f"{key} must be a string")
            if not value and key != "equals":
                # "" is in every answer (and matches every answer): a check that cannot fail.
                raise SpecError(f"{response_where}: {key} cannot be empty")
        if _has_template(value):
            raise SpecError(
                f"{response_where}.{key}: templates are only resolved in triggers; "
                "here '{{...}}' would be compared as literal text"
            )
        if key == SCHEMA_KEY:
            _check_text_keys(value, f"{response_where}.{key}")
            try:
                matcher[key] = read_schema(value, f"{response_where}.{key}")
            except ValueError as e:
                raise SpecError(str(e)) from None
        if key in REGEX_KEYS:
            try:
                re.compile(value)
            except re.error as e:
                raise SpecError(f"{response_where}.{key}: invalid regex: {e}") from None

    return ResponseExpect(matcher=matcher)


def _parse_function_call(raw: Any, where: str) -> FunctionCallExpect:
    require_type(raw, dict, where, "a function_calls entry must be a mapping")
    check_keys(raw, "function_call", where)
    if "name" not in raw:
        raise SpecError(f"{where}: missing 'name' (the tool expected to be called)")

    read: dict[str, dict[str, Any]] = {}
    for field in ("params", "result"):
        value = raw.get(field)
        if value is not None:
            # Matched key by key against the call's arguments or return value.
            require_type(value, dict, where, f"{field} must be a mapping of expected values")
        if _has_template(value):
            raise SpecError(
                f"{where}.{field}: templates are only resolved in triggers; "
                "here '{{...}}' would be compared as literal text"
            )
        _check_text_keys(value, f"{where}.{field}")
        # A malformed matcher must fail at `highbar validate`, not in the middle of a run.
        # The keys at the top are argument names, as `subset_match` reads them: a tool
        # may well take an argument called `gt` or `len`, so only their values are
        # checked as expected values.
        if value is not None:
            read[field] = {}
        for name, expected in (as_dict(value) or {}).items():
            if name == SCHEMA_KEY:
                whole = "; for the whole return value, use returns" if field == "result" else ""
                raise SpecError(
                    f"{where}.{field}: '{SCHEMA_KEY}' checks one value, not the whole of {field}: "
                    f"write it under the name of the value{whole}"
                )
            read[field][name] = _read_expected(expected, f"{where}.{field}.{name}")

    return FunctionCallExpect(
        name=_parse_call_name(raw["name"], where),
        params=read.get("params"),
        result=read.get("result"),
        returns=_parse_returns(raw, where),
        error=_parse_call_error(raw.get("error", False), where),
    )


def _read_expected(expected: Any, where: str) -> Any:
    """An expected value once its matchers are checked, with the schemas in it read (I29)."""
    try:
        validate_expected(expected, where)
        return read_schemas(expected, where)
    except ValueError as e:
        raise SpecError(str(e)) from None


def _check_text_keys(value: Any, where: str) -> None:
    """Refuse a key that is not text, at any depth, `equals` included.

    A call is read from JSON, where every key is text, so it matched none: always red,
    and green with `expect_status: failed`.
    """
    for key, item in (as_dict(value) or {}).items():
        if not isinstance(key, str):
            raise SpecError(_key_not_text(key, where))
        _check_text_keys(item, f"{where}.{key}")
    for index, item in enumerate(as_list(value) or []):
        _check_text_keys(item, f"{where}[{index}]")


def _parse_returns(raw: dict[str, Any], where: str) -> Any:
    """The whole return value, as any expected value (HB-37). None: not checked."""
    if "returns" not in raw:
        return None
    value = raw["returns"]
    if value is None:
        raise SpecError(
            f"{where}.returns: returns: null checks nothing; "
            "to expect a null return, write {equals: null}"
        )
    if _has_template(value):
        raise SpecError(
            f"{where}.returns: templates are only resolved in triggers; "
            "here '{{...}}' would be compared as literal text"
        )
    _check_text_keys(value, f"{where}.returns")
    return _read_expected(value, f"{where}.returns")


def _parse_call_error(raw: Any, where: str) -> bool | dict[str, Any]:
    """``true``, ``false``, or a matcher the error text must satisfy."""
    if isinstance(raw, bool):
        return raw
    matcher = as_dict(raw)
    if matcher:
        _refuse_bounds_on_text(matcher, f"{where}.error", "an error")
    if not matcher or not set(matcher) <= TEXT_MATCHER_KEYS:
        raise SpecError(
            f"{where}.error: error must be true, false or a matcher such as "
            '{contains: "Timeout"}; a bare text would be ambiguous between equals and contains'
        )
    for key, operand in matcher.items():
        if key in CHARACTER_KEYS:
            way_out = "an empty error is no error; write error: false for a call that must not fail"
            _check_limit(key, operand, f"{where}.error", way_out)
            continue
        if isinstance(operand, bool):
            # A boolean is never text (HB-46): this check could never pass.
            raise SpecError(
                f"{where}.error.{key}: a boolean is not text, and an error is; "
                f'write the text it must hold, such as {{{key}: "Timeout"}}'
            )
        if operand is None or isinstance(operand, dict | list):
            # A null, a list or an object would be compared as its Python repr ("None",
            # "[1, 2]"): never what an error says (reviews of #79 and #81).
            # Named as the YAML author wrote it: null, or nothing after the colon.
            shown = "an empty value (null)" if operand is None else f"{operand!r}"
            raise SpecError(
                f"{where}.error.{key}: {shown} is not text, and an error is; "
                f'write the text it must hold, such as {{{key}: "Timeout"}}'
            )
        if key == "equals" and operand == "":
            raise SpecError(
                f"{where}.error.equals: an empty error is no error, so this never holds; "
                "write error: false for a call that must not fail"
            )
        if key == "equals" and not isinstance(operand, str):
            # equals compares as is, and an error is text: 1 never equals "1".
            raise SpecError(
                f"{where}.error.equals: {operand!r} is not text, and an error is; "
                'write it as text, such as {equals: "1"}'
            )
    try:
        validate_expected(matcher, f"{where}.error")
    except ValueError as e:
        raise SpecError(str(e)) from None
    return matcher


def _check_limit(key: str, limit: Any, where: str, way_out: str) -> None:
    """A limit on a reply or an error (I28): a whole number, 1 or more.

    Only an empty text has 0 characters, and there it is no reply to check and no error.
    """
    if is_length(limit) and limit > 0:
        return
    if limit is None or isinstance(limit, bool):
        # As the YAML author wrote it: null, or nothing after the colon.
        shown = "an empty value (null)" if limit is None else str(limit).lower()
    else:
        shown = repr(limit)
    message = f"{where}: '{key}' needs a whole number, 1 or more, got {shown}"
    raise SpecError(f"{message}; {way_out}" if is_length(limit) else message)


def _refuse_bounds_on_text(raw: dict[Any, Any], where: str, what: str) -> None:
    """Refuse the matchers that only values of params and result have.

    A bound on a number or a list length, where the value is always text, never holds.
    """
    for key in raw:
        if key in NUMBER_KEYS or key in LENGTH_KEYS:
            raise SpecError(
                f"{where}: '{key}' does not apply to {what}, which is text; chars_lte limits "
                "its characters, and bounds and lengths go in the values of params and result"
            )
        if key == SCHEMA_KEY:
            if what == "the reply":
                continue
            raise SpecError(
                f"{where}: '{key}' does not apply to {what}, which is text; it goes in response, "
                "for a reply that is JSON, and in the values of params, result and returns"
            )
        if key in MATCHER_KEYS and key not in TEXT_MATCHER_KEYS:
            raise SpecError(f"{where}: '{key}' works only in the values of params and result")


def _has_template(value: Any) -> bool:
    if isinstance(value, str):
        return "{{" in value
    if (mapping := as_dict(value)) is not None:
        return any(_has_template(v) for v in mapping.values())
    if (items := as_list(value)) is not None:
        return any(_has_template(v) for v in items)
    return False


def _parse_call_name(raw: Any, where: str) -> str | list[str]:
    """Accept a tool name, or a list of tools of which any one satisfies the expectation.

    Validated here rather than left to the assertion: a spec that says
    ``name: [a, 3]`` or ``name: ""`` should fail loudly at `highbar validate`, not
    silently never match at run time.
    """
    if isinstance(raw, str):
        if not raw.strip():
            raise SpecError(f"{where}: function_call 'name' cannot be empty")
        return raw

    if (names := as_list(raw)) is not None:
        if not names:
            raise SpecError(f"{where}: function_call 'name' cannot be an empty list")
        if not all(isinstance(name, str) and name.strip() for name in names):
            msg = f"function_call 'name' list must contain only non-empty strings, got {raw!r}"
            raise SpecError(f"{where}: {msg}")
        # Listing a tool twice adds nothing, and would repeat it in failure messages.
        return list(dict.fromkeys(names))

    raise SpecError(
        f"{where}: function_call 'name' must be a string or a list of strings, "
        f"got {type(raw).__name__}"
    )
