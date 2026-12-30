"""The arguments of a LangGraph tool, read through OpenInference (LG).

The LangChain instrumentation writes a single text argument with no name, and a single
argument named `input` or `output` as its bare value. The names are in the tool's schema,
which the span of a model that was offered the tool carries.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from highbar.adapters.file_collector import (
    FileTraceCollector,
    TraceFormatError,
    trace_collector,
)
from highbar.domain.models import Trace
from tests.otlp_spans import (
    LANGCHAIN,
    declares,
    langchain_tool,
    line,
    model_span,
    openinference_tool,
    tool_span,
)

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
OTHER = "0af7651916cd43dd8448eb211c80319c"

ORDER = {"order_id": "1042"}
LATE = {"order_id": "1042", "reason": "late"}
OPTIONAL_TEXT = {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None}

ONE = declares("order_id", order_id="string")
# reason has a default: `cancel(order_id: str, reason: str = "none")`.
CANCEL = declares("order_id", order_id="string", reason={"type": "string", "default": "none"})
BOTH = declares("order_id", "reason", order_id="string", reason="string")
CUSTOMER = declares(email=OPTIONAL_TEXT, order_id=OPTIONAL_TEXT)
ACTION = declares("input", input="object")
PAYLOAD = declares("payload", payload="string")

Asked = tuple[str, str, dict[str, Any] | str]
ASKED: Asked = ("call_1", "act", ORDER)


def _lines(*spans: dict[str, Any]) -> str:
    """Each span on a line of its own, as a span exported when it ends."""
    return "".join(line(one, scope=LANGCHAIN) for one in spans)


def _only(path: Path, text: str) -> Trace:
    path.write_text(text, encoding="utf-8")
    (tool,) = FileTraceCollector(path, trace_format="otlp").collect(since=0).tools
    return tool


def _read(
    tmp_path: Path,
    schema: dict[str, Any] | None,
    value: str | None,
    *asked: dict[str, Any] | str,
    call_id: str | None = "call_1",
    **span: Any,
) -> Trace:
    """What is read of a call to `act`: its schema, its span's value, and what the model that
    was offered it asked for under the call's id."""
    requests: list[Asked] = [("call_1", "act", args) for args in asked]
    models = [model_span(TRACE, one, tools={"act": schema} if schema else None) for one in requests]
    if not models:
        models = [model_span(TRACE, tools={"act": schema} if schema else None)]
    tool = langchain_tool(TRACE, "act", value, call_id=call_id, **span)
    return _only(tmp_path / "o.jsonl", _lines(*models, tool))


def _unseen(tool: Trace, *why: str) -> None:
    assert not tool.has_args
    assert tool.args == {}
    assert tool.args_unseen is not None
    for words in why:
        assert words in tool.args_unseen


# 1. A value with no name is a call whose arguments were not seen.


@pytest.mark.parametrize("value", ["1042", "where is it", "[1, 2]", "null", '"quoted"', ""])
def test_lg1_a_bare_value_with_no_schema_is_a_call_whose_arguments_were_not_seen(
    tmp_path: Path, value: str
) -> None:
    tool = _only(tmp_path / "o.jsonl", _lines(langchain_tool(TRACE, "act", value)))

    assert tool.fn == "act"
    _unseen(tool, "no model's span of the trace declares the tool", "highbar's SDK")


def test_lg1_a_bare_value_of_another_instrumentation_is_not_seen_either(tmp_path: Path) -> None:
    bare = langchain_tool(TRACE, "act", "1042")

    # Its scope is not LangChain's: nothing says that it leaves the name out the same way.
    text = line(model_span(TRACE, ASKED, tools={"act": ONE}), bare)

    _unseen(_only(tmp_path / "o.jsonl", text), "a bare value with no argument name")


# 2. The name comes from the tool's schema.


@pytest.mark.parametrize("call_id", ["call_1", None])
@pytest.mark.parametrize("value", ["1042", "", "null", "olá\n fim", '{"a": 1}', "[1]"])
@pytest.mark.parametrize(
    "schema",
    [
        ONE,
        declares(order_id=OPTIONAL_TEXT),
        CANCEL,
        declares("order_id", order_id="string", n="integer"),
    ],
    ids=["one declared", "one optional", "one required", "one required of two types"],
)
def test_lg2_a_text_is_the_one_argument_that_can_hold_it(
    tmp_path: Path, schema: dict[str, Any], value: str, call_id: str | None
) -> None:
    tool = _read(tmp_path, schema, value, {"order_id": value}, call_id=call_id)

    assert tool.has_args
    assert tool.args == {"order_id": value}
    assert tool.args_unseen is None
    assert type(tool) is Trace


PARAMETERS = {"properties": {"order_id": {"type": "string"}}, "required": ["order_id"]}


@pytest.mark.parametrize(
    "written",
    [
        {"type": "function", "function": {"name": "act", "parameters": PARAMETERS}},
        {"name": "act", "input_schema": PARAMETERS, "description": "Act."},
        {"type": "function", "name": "act", "parameters": PARAMETERS},
    ],
    ids=["langchain-openai and langchain-google-genai", "langchain-anthropic", "flat"],
)
def test_lg2_each_provider_writes_the_schema_in_its_own_shape(
    tmp_path: Path, written: dict[str, Any]
) -> None:
    # A tool the provider runs itself has no schema, and hides none of the others.
    tools = [{"type": "web_search_20250305", "name": "web_search"}, written, {"google_search": {}}]
    text = _lines(model_span(TRACE, ASKED, tools=tools), langchain_tool(TRACE, "act", "1042"))

    assert _only(tmp_path / "o.jsonl", text).args == ORDER


def test_lg2_the_models_span_may_come_after_the_tools_in_the_file(tmp_path: Path) -> None:
    text = _lines(
        langchain_tool(TRACE, "act", "1042"), model_span(TRACE, ASKED, tools={"act": ONE})
    )

    assert _only(tmp_path / "o.jsonl", text).args == ORDER


def test_lg2_the_models_span_may_be_in_an_earlier_read(tmp_path: Path) -> None:
    path = tmp_path / "o.jsonl"
    path.write_text(_lines(model_span(TRACE, ASKED, tools={"act": ONE})), encoding="utf-8")
    collector = FileTraceCollector(path, trace_format="otlp")
    first = collector.collect(since=0)
    with open(path, "a", encoding="utf-8") as f:
        f.write(_lines(langchain_tool(TRACE, "act", "1042")))

    (tool,) = collector.collect(since=first.end).tools

    assert first.tools == []
    assert tool.args == ORDER


@pytest.mark.parametrize(("model", "tool"), [("a", "b"), ("b", "a")])
def test_lg2_the_models_span_may_be_in_another_file_of_a_glob(
    tmp_path: Path, model: str, tool: str
) -> None:
    offered = _lines(model_span(TRACE, ASKED, tools={"act": ONE}))
    (tmp_path / f"{model}.jsonl").write_text(offered, encoding="utf-8")
    ran = _lines(langchain_tool(TRACE, "act", "1042"))
    (tmp_path / f"{tool}.jsonl").write_text(ran, encoding="utf-8")
    collector = trace_collector(tmp_path / "*.jsonl", trace_format="otlp")

    (call,) = collector.collect(since=0).tools

    assert call.args == ORDER


def test_lg2_a_line_that_cannot_be_read_does_not_hide_the_arguments_of_the_others(
    tmp_path: Path,
) -> None:
    path = tmp_path / "o.jsonl"
    spans = _lines(
        model_span(TRACE, ASKED, tools={"act": ONE}), langchain_tool(TRACE, "act", "1042")
    )
    path.write_text(spans + "not JSON\n", encoding="utf-8")

    for reader in (path, tmp_path / "*.jsonl"):
        with pytest.raises(TraceFormatError) as caught:
            trace_collector(reader, trace_format="otlp").collect(since=0)
        assert caught.value.window is not None
        assert [tool.args for tool in caught.value.window.tools] == [ORDER]


@pytest.mark.parametrize("trace_id", [None, "not hex", "0" * 32])
def test_lg2_a_models_span_without_a_trace_does_not_refuse_its_line(
    tmp_path: Path, trace_id: str | None
) -> None:
    lost = model_span(TRACE, ASKED, tools={"act": ONE})
    lost["traceId"] = trace_id

    tool = _only(
        tmp_path / "o.jsonl", line(lost, langchain_tool(TRACE, "act", "1042"), scope=LANGCHAIN)
    )

    _unseen(tool, "declares the tool")


# 3. Never a guess.


@pytest.mark.parametrize(
    ("schema", "names"),
    [
        (CUSTOMER, "'email' or 'order_id'"),
        (declares(input={}, output="string"), "'input' or 'output'"),
        (declares("input", input={"type": ["string", "integer"]}), "'input'"),
    ],
    ids=["two optional texts", "a text or an input", "one name and two types"],
)
def test_lg3_a_text_that_more_than_one_call_could_write_is_not_seen(
    tmp_path: Path, schema: dict[str, Any], names: str
) -> None:
    # Also when the model asked for one of them: code may have changed the name on its way.
    for asked in ({"email": "5"}, {"order_id": "5"}, {"input": "5"}):
        tool = _read(tmp_path, schema, "5", asked)
        _unseen(tool, "more than one call", names)


@pytest.mark.parametrize(
    "schema",
    [BOTH, declares("n", n="integer"), declares("d", d="object"), declares()],
    ids=["two required", "a number", "an object", "no arguments"],
)
def test_lg3_a_text_no_argument_can_hold_is_not_seen(
    tmp_path: Path, schema: dict[str, Any]
) -> None:
    _unseen(_read(tmp_path, schema, "1042"), "does not fit the arguments the tool declares")


@pytest.mark.parametrize(
    ("rules", "value"),
    [
        ({"anyOf": [{"type": "integer"}, {"type": "null"}]}, "a"),
        ({"allOf": [{"type": "integer"}, {}]}, "a"),
        ({"type": ["integer", "null"]}, "a"),
        ({"type": "integer"}, True),
        ({"type": "integer"}, 1.5),
        ({"type": "boolean"}, 1),
    ],
)
def test_lg3_an_object_with_a_type_the_tool_does_not_take_is_not_seen(
    tmp_path: Path, rules: dict[str, Any], value: Any
) -> None:
    schema = declares("n", "to", n=rules, to="string")

    _unseen(_read(tmp_path, schema, json.dumps({"n": value, "to": "x"})), "does not fit")


def test_lg3_a_request_for_names_the_tool_does_not_have_settles_nothing(tmp_path: Path) -> None:
    asked = {"x": 1, "y": 2}

    _unseen(_read(tmp_path, CUSTOMER, json.dumps(asked), asked), "'email' or 'order_id'")


@pytest.mark.parametrize(
    "spans",
    [
        [model_span(OTHER, tools={"act": ONE})],
        [model_span(TRACE, tools={"find": ONE})],
        [model_span(TRACE, tools=[{"function": {"name": "act", "parameters": "{}"}}])],
        [model_span(TRACE, ("call_1", "act", ORDER))],
    ],
    ids=["another trace", "another tool", "a schema that is no object", "a request with no schema"],
)
def test_lg3_a_tool_no_model_of_the_trace_declares_is_not_seen(
    tmp_path: Path, spans: list[dict[str, Any]]
) -> None:
    for value in ("1042", json.dumps(LATE)):
        text = _lines(*spans, langchain_tool(TRACE, "act", value))
        _unseen(_only(tmp_path / "o.jsonl", text), "declares the tool")


def test_lg3_two_models_that_declare_the_tool_in_two_ways(tmp_path: Path) -> None:
    renamed = declares("id", id="string")
    tool = langchain_tool(TRACE, "act", "1042")

    differ = _lines(
        model_span(TRACE, ASKED, tools={"act": ONE}),
        model_span(TRACE, tools={"act": renamed}),
        tool,
    )
    agree = _lines(
        model_span(TRACE, ASKED, tools={"act": ONE}), model_span(TRACE, tools={"act": CANCEL}), tool
    )

    _unseen(_only(tmp_path / "o.jsonl", differ), "'id' or 'order_id'")
    assert _only(tmp_path / "o.jsonl", agree).args == ORDER


@pytest.mark.parametrize(
    ("schema", "asked", "value"),
    [
        # Each one ran: LangChain drops a name the tool does not declare.
        (declares(order_id=OPTIONAL_TEXT), {"order": "1042"}, "1042"),
        (ONE, {"order_id": "1042", "x": "y"}, '{"order_id": "1042", "x": "y"}'),
    ],
    ids=["a name it does not declare", "one name too many"],
)
def test_lg3_a_call_that_does_not_fit_the_schema_and_still_ran_is_not_seen(
    tmp_path: Path, schema: dict[str, Any], asked: dict[str, Any], value: str
) -> None:
    for call_id in ("call_1", None):
        tool = _read(tmp_path, schema, value, asked, call_id=call_id)
        _unseen(tool, "asked for other arguments")


def test_lg3_a_failed_call_may_have_failed_for_its_names(tmp_path: Path) -> None:
    """`act(id="1042")` is refused, and its span holds the same text as the right call's."""
    failed = {"code": 2, "message": "1 validation error for act"}

    refused = _read(tmp_path, ONE, "1042", {"id": "1042"}, status=failed)
    by_code = _read(tmp_path, ONE, "1042", status=failed, call_id=None)
    down = _read(tmp_path, ONE, "1042", ORDER, status=failed)
    retried = _read(tmp_path, ONE, "1042", {"id": "1042"}, ORDER, status=failed, call_id=None)

    _unseen(refused, "asked for other arguments")
    _unseen(by_code, "the call failed")
    assert down.args == ORDER
    _unseen(retried, "asked for other arguments")


def test_lg3_a_redacted_value_is_not_the_arguments(tmp_path: Path) -> None:
    _unseen(_read(tmp_path, ONE, "__REDACTED__"), "redacted", "hide_inputs")


def test_lg3_an_object_cut_short_is_not_a_text(tmp_path: Path) -> None:
    """OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT cuts a value, and leaves the type that says JSON."""
    cut = json.dumps(LATE)[:20]

    _unseen(_read(tmp_path, ONE, cut, mime_type="application/json"), "cut short")
    assert _read(tmp_path, ONE, cut, {"order_id": cut}).args == {"order_id": cut}


def test_lg3_a_tool_span_without_input_is_content_capture_off_as_before(tmp_path: Path) -> None:
    tool = _read(tmp_path, ONE, None, ORDER)

    assert not tool.has_args
    assert tool.args_unseen is None


# 4. An object is the arguments only when it cannot be the value of one of them.


@pytest.mark.parametrize(
    ("schema", "value", "args"),
    [
        (PAYLOAD, ORDER, {"payload": json.dumps(ORDER)}),
        (ACTION, ORDER, {"input": ORDER}),
        (declares("output", output="array"), [1], {"output": [1]}),
        (declares("output", output="integer"), 5, {"output": 5}),
        (BOTH, LATE, LATE),
        (declares("ids", ids="array"), {"ids": [1]}, {"ids": [1]}),
        (declares("a", "b", a="boolean", b="integer"), {"a": True, "b": 1}, {"a": True, "b": 1}),
    ],
    ids=["a text", "input", "output, a list", "output, a number", "names", "one list", "types"],
)
@pytest.mark.parametrize("call_id", ["call_1", None])
def test_lg4_a_value_with_one_reading_is_read_by_the_schema(
    tmp_path: Path, schema: dict[str, Any], value: Any, args: dict[str, Any], call_id: str | None
) -> None:
    tool = _read(tmp_path, schema, json.dumps(value), args, call_id=call_id)

    assert tool.has_args
    assert json.dumps(tool.args) == json.dumps(args)


def test_lg4_an_object_with_the_arguments_own_name_is_still_its_text(tmp_path: Path) -> None:
    """The instrumentation writes `act(order_id="1042")` bare, and never as this object."""
    value = json.dumps(ORDER)

    assert _read(tmp_path, ONE, value, {"order_id": value}).args == {"order_id": value}


@pytest.mark.parametrize("call_id", ["call_1", None])
def test_lg4_a_request_tells_named_arguments_from_a_text_that_holds_an_object(
    tmp_path: Path, call_id: str | None
) -> None:
    """`cancel(order_id, reason="none")`: the object, or an order_id that is that text."""
    value = json.dumps(LATE)
    shuffled = '{"reason":"late", "order_id":"\\u0031042"}'

    assert _read(tmp_path, CANCEL, value, LATE, call_id=call_id).args == LATE
    assert _read(tmp_path, CANCEL, value, shuffled, call_id=call_id).args == LATE
    for asked in (
        [],
        [{"order_id": "7", "reason": "late"}],
        [{"order_id": value}],
        [LATE, {"order_id": value}],
        [LATE, "{cut"],
    ):
        _unseen(_read(tmp_path, CANCEL, value, *asked, call_id=call_id), "more than one call")


def test_lg4_a_request_is_compared_as_json_not_as_python(tmp_path: Path) -> None:
    schema = declares("note", note="string", n={"default": 0}, flag={"default": False})
    ran = {"note": "x", "n": 1, "flag": True}

    asked = {"note": "x", "n": True, "flag": 1}  # equal in Python, where True == 1

    _unseen(_read(tmp_path, schema, json.dumps(ran), asked), "more than one call")
    assert _read(tmp_path, schema, json.dumps(ran), ran).args == ran


def test_lg4_only_the_request_with_the_calls_id_counts(tmp_path: Path) -> None:
    value = json.dumps(LATE)
    asked = model_span(TRACE, ("call_2", "act", LATE), tools={"act": CANCEL})

    _unseen(_only(tmp_path / "o.jsonl", _lines(asked, langchain_tool(TRACE, "act", value))))


@pytest.mark.parametrize("asked", [(OTHER, "act"), (TRACE, "find")], ids=["trace", "tool"])
def test_lg4_a_request_of_another_trace_or_tool_settles_nothing(
    tmp_path: Path, asked: tuple[str, str]
) -> None:
    trace, name = asked
    text = _lines(
        model_span(TRACE, tools={"act": CANCEL}),
        model_span(trace, ("call_1", name, LATE)),
        langchain_tool(TRACE, "act", json.dumps(LATE), call_id=None),
    )

    _unseen(_only(tmp_path / "o.jsonl", text), "more than one call")


def test_lg4_what_a_model_was_told_is_not_what_it_asked_for(tmp_path: Path) -> None:
    """A later model's span repeats the call in its input: the history, not a request."""
    told = model_span(TRACE, ("call_1", "act", LATE), tools={"act": CANCEL})
    for attribute in told["attributes"]:
        attribute["key"] = attribute["key"].replace("output_messages", "input_messages")
    told["attributes"] += model_span(TRACE)["attributes"]  # and its reply asks for nothing

    _unseen(
        _only(tmp_path / "o.jsonl", _lines(told, langchain_tool(TRACE, "act", json.dumps(LATE))))
    )


def test_lg4_a_strict_schema_requires_what_the_tool_does_not(tmp_path: Path) -> None:
    """OpenAI's strict mode lists every argument as required, and keeps the defaults."""
    strict = {**CANCEL, "required": ["order_id", "reason"], "additionalProperties": False}

    assert _read(tmp_path, strict, "1042", ORDER).args == ORDER
    _unseen(_read(tmp_path, strict, json.dumps(LATE)), "more than one call")
    assert _read(tmp_path, strict, json.dumps(LATE), LATE).args == LATE


def test_lg4_a_type_behind_a_reference_is_followed(tmp_path: Path) -> None:
    schema = {
        **declares(
            "order_id",
            "to",
            order_id={"$ref": "#/$defs/Id"},
            to={"allOf": [{"$ref": "#/$defs/Id"}]},
        ),
        "$defs": {"Id": {"type": "integer"}, "Loop": {"$ref": "#/$defs/Loop"}},
    }
    args = {"order_id": 1, "to": 2}

    assert _read(tmp_path, schema, json.dumps(args)).args == args
    _unseen(_read(tmp_path, schema, json.dumps({"order_id": "a", "to": 2})), "does not fit")
    # One that leads nowhere says nothing of the type: it could hold anything.
    for nowhere in ("#/$defs/Loop", "#/$defs/None", "https://example.com/id.json"):
        loose = {
            **schema,
            "properties": {"a": {"$ref": nowhere}, "b": OPTIONAL_TEXT},
            "required": [],
        }
        _unseen(_read(tmp_path, loose, "x"), "'a' or 'b'")


@pytest.mark.parametrize("call_id", ["call_1", None])
def test_lg4_an_object_of_another_instrumentation_is_read_as_it_is(
    tmp_path: Path, call_id: str | None
) -> None:
    model = model_span(TRACE, ("call_1", "act", {"input": ORDER}), tools={"act": ACTION})
    ran = langchain_tool(TRACE, "act", json.dumps(ORDER), call_id=call_id)

    assert _only(tmp_path / "o.jsonl", line(model, ran)).args == ORDER
    plain = line(openinference_tool(TRACE, "act", ORDER))
    assert _only(tmp_path / "o.jsonl", plain).args == ORDER


# 5. GenAI spans do not change.


def test_lg5_a_genai_span_never_takes_a_schemas_names(tmp_path: Path) -> None:
    model = model_span(TRACE, ("call_1", "act", ORDER), tools={"act": ONE})
    tool = _only(tmp_path / "o.jsonl", _lines(model, tool_span(TRACE, "act")))

    assert not tool.has_args
    assert tool.args_unseen is None


# 6. Code between the model and the tool changed the call, and kept its id (review of #142).


@pytest.mark.parametrize("call_id", ["call_1", None])
@pytest.mark.parametrize(
    ("schema", "value", "asked"),
    [
        (CUSTOMER, "1042", {"email": "1042"}),
        (ONE, "1042", {"email": "1042"}),
        (BOTH, json.dumps(LATE), {"input": LATE}),
        (BOTH, json.dumps(LATE), {"payload": json.dumps(LATE)}),
        (ACTION, json.dumps(LATE), LATE),
    ],
    ids=["renamed", "renamed to the only one", "out of input", "out of a text", "into input"],
)
def test_lg6_arguments_code_moved_with_the_same_value_are_not_seen(
    tmp_path: Path, schema: dict[str, Any], value: str, asked: dict[str, Any], call_id: str | None
) -> None:
    """The span is the one the model's own call would leave, had it run (see 8)."""
    _unseen(_read(tmp_path, schema, value, asked, call_id=call_id))


def test_lg6_a_value_changed_on_the_way_is_never_the_one_the_model_asked_for(
    tmp_path: Path,
) -> None:
    """The names in the span are what the tool got, and a bare value has no name to trust."""
    changed = {**LATE, "order_id": "9999"}

    assert _read(tmp_path, BOTH, json.dumps(changed), LATE).args == changed
    _unseen(_read(tmp_path, ONE, "9999", ORDER), "no model asked for this value")


# 7. LangChain converts what it is given to the declared type, and the span holds what it was
# given (second review of #142). A call it would convert may be the one that ran.


@pytest.mark.parametrize(
    ("declared", "text"),
    [
        ("integer", "5"),
        ("integer", " 5 "),
        ("integer", "5.0"),
        ("integer", "1_000"),
        ("integer", "9" * 400),
        ("number", "9.90"),
        ("number", "1e3"),
        ("number", "nan"),
        ("boolean", "true"),
        ("boolean", "Yes"),
        ("boolean", "off"),
        ("boolean", "1"),
        ({"anyOf": [{"type": "integer"}, {"type": "null"}]}, "5"),
    ],
)
def test_lg7_a_text_the_tool_would_take_as_a_number_may_be_that_argument(
    tmp_path: Path, declared: Any, text: str
) -> None:
    """`stock(count: int = 1, label: str | None = None)` ran with count=5: not label="5"."""
    typed: dict[str, Any] = {"type": declared} if isinstance(declared, str) else declared
    schema = declares(count={**typed, "default": 1}, label=OPTIONAL_TEXT)

    for asked in ({"count": 7}, {"count": text}, {"label": text}):
        _unseen(_read(tmp_path, schema, text, asked), "'count' or 'label'")


@pytest.mark.parametrize(
    ("declared", "text"),
    [
        ("integer", "5.5"),
        ("integer", "five"),
        ("integer", "true"),
        ("integer", "inf"),
        ("number", "9,90"),
        ("boolean", "2"),
        ("boolean", "maybe"),
        ("array", "[1]"),
        ("array", "5"),
        ("object", "{}"),
        ("null", "null"),
    ],
)
def test_lg7_a_text_the_tool_would_refuse_for_the_other_argument_has_one_name(
    tmp_path: Path, declared: str, text: str
) -> None:
    schema = declares(count={"type": declared, "default": None}, label=OPTIONAL_TEXT)

    assert _read(tmp_path, schema, text, {"label": text}).args == {"label": text}


def test_lg7_a_required_text_leaves_the_number_out(tmp_path: Path) -> None:
    schema = declares("label", label="string", count={"type": "integer", "default": 1})

    assert _read(tmp_path, schema, "5", {"label": "5"}).args == {"label": "5"}


@pytest.mark.parametrize(
    ("declared", "given"),
    [
        ({"type": "integer"}, "5"),
        ({"type": "integer"}, True),
        ({"type": "number"}, False),
        ({"type": "boolean"}, 1),
        ({"type": "boolean"}, 0.0),
    ],
)
def test_lg7_an_object_the_tool_would_convert_may_be_the_named_arguments(
    tmp_path: Path, declared: dict[str, Any], given: Any
) -> None:
    """Not only the text of `note`, and never the values the tool did not run with."""
    schema = declares(note=OPTIONAL_TEXT, count={**declared, "default": None})
    ran = {"note": "x", "count": given}

    for asked in ({"note": "x", "count": None}, ran, {"note": json.dumps(ran)}):
        _unseen(_read(tmp_path, schema, json.dumps(ran), asked), "more than one call")


def test_lg7_a_number_may_be_a_date(tmp_path: Path) -> None:
    schema = declares(
        "note", note="string", when={"type": "string", "format": "date-time", "default": None}
    )
    ran = {"note": "x", "when": 1700000000}

    _unseen(_read(tmp_path, schema, json.dumps(ran), ran), "more than one call")


def test_lg7_a_value_the_tool_would_convert_is_never_the_reading(tmp_path: Path) -> None:
    for schema, value in (
        (declares("count", count="integer"), "5"),
        (declares("a", "b", a="integer", b="string"), '{"a": "5", "b": "x"}'),
    ):
        _unseen(_read(tmp_path, schema, value), "does not fit")


@pytest.mark.parametrize(
    ("declared", "value"), [("integer", 5), ("number", 9.9), ("boolean", True), ("integer", 5.0)]
)
def test_lg7_a_bare_number_is_the_same_call_as_its_text(
    tmp_path: Path, declared: str, value: Any
) -> None:
    """`quantity(input: int)` runs with 5 for 5 and for "5", and both spans hold `5`."""
    asked = {"input": value}
    tool = _read(tmp_path, declares("input", input=declared), json.dumps(value), asked)

    assert json.dumps(tool.args) == json.dumps({"input": value})


def test_lg7_only_the_same_argument_in_another_form_is_the_same_call(tmp_path: Path) -> None:
    """`output` may have got the `true`, as a 1; and `when` a number, or the whole text."""
    either = declares(input=OPTIONAL_TEXT, output={"type": "integer", "default": 0})
    date = declares("when", when={"type": "string", "format": "date-time"})

    _unseen(_read(tmp_path, either, "true"), "'input' or 'output'")
    _unseen(_read(tmp_path, date, '{"when": 1700000000}'), "more than one call")


# 8. LangChain checks nothing of a call to a tool whose schema is a raw JSON Schema, as an MCP
# tool's, and nothing in the span tells it from the others (third review of #142). So what a
# model asked for can put a reading in doubt, though it never makes one.

FIND = declares("order_id", order_id="string", email="string")


@pytest.mark.parametrize("call_id", ["call_1", None])
@pytest.mark.parametrize(
    ("schema", "value", "asked"),
    [
        (FIND, "1042", {"email": "1042"}),
        (FIND, "1042", {"order": "1042"}),
        (PAYLOAD, json.dumps(LATE), LATE),
        (PAYLOAD, '{"payload": [1]}', {"payload": [1]}),
        (ACTION, json.dumps(LATE), LATE),
        (BOTH, json.dumps(LATE), {"payload": json.dumps(LATE)}),
    ],
    ids=["another field", "no field", "names", "a type", "not in input", "in a text"],
)
def test_lg8_a_model_that_asked_for_other_arguments_puts_the_reading_in_doubt(
    tmp_path: Path, schema: dict[str, Any], value: str, asked: dict[str, Any], call_id: str | None
) -> None:
    """`find(email="1042")` ran as it is: not `order_id="1042"`, which the model never sent."""
    _unseen(_read(tmp_path, schema, value, asked, call_id=call_id), "asked for other arguments")


def test_lg8_the_doubt_names_both_sides(tmp_path: Path) -> None:
    _unseen(_read(tmp_path, FIND, "1042", {"email": "1042"}), "('email')", "('order_id')")


def test_lg8_a_request_that_leaves_another_value_puts_nothing_in_doubt(tmp_path: Path) -> None:
    assert _read(tmp_path, FIND, "1042", ORDER).args == ORDER
    assert _read(tmp_path, FIND, "1042", {"email": "7"}, ORDER, call_id=None).args == ORDER
    assert _read(tmp_path, FIND, "1042", {}, ORDER, call_id=None).args == ORDER


@pytest.mark.parametrize("call_id", ["call_1", None])
def test_lg8_a_request_that_cannot_be_read_puts_the_call_in_doubt(
    tmp_path: Path, call_id: str | None
) -> None:
    _unseen(_read(tmp_path, FIND, "1042", '{"email": "10', call_id=call_id), "cannot be read")


def _without_reply(model: dict[str, Any]) -> dict[str, Any]:
    kept = [a for a in model["attributes"] if "output_messages" not in a["key"]]
    return {**model, "attributes": kept}


@pytest.mark.parametrize("call_id", ["call_1", None])
def test_lg8_a_model_whose_reply_is_hidden_puts_the_call_in_doubt(
    tmp_path: Path, call_id: str | None
) -> None:
    """With `hide_outputs` the spans do not say what the model asked for."""
    hidden = _without_reply(model_span(TRACE, ("call_1", "act", ORDER), tools={"act": FIND}))
    shown = model_span(TRACE, ("call_1", "act", ORDER), tools={"act": FIND})
    ran = langchain_tool(TRACE, "act", "1042", call_id=call_id)

    _unseen(_only(tmp_path / "o.jsonl", _lines(hidden, ran)), "cannot be read", "hide_outputs")
    both = _only(tmp_path / "o.jsonl", _lines(hidden, shown, ran))
    assert both.has_args == (call_id is not None)


def test_lg8_a_model_that_failed_asked_for_nothing(tmp_path: Path) -> None:
    failed = model_span(TRACE, tools={"act": FIND}, status={"code": 2, "message": "rate limit"})
    text = _lines(
        _without_reply(failed),
        model_span(TRACE, ("call_1", "act", ORDER), tools={"act": FIND}),
        langchain_tool(TRACE, "act", "1042", call_id=None),
    )

    assert _only(tmp_path / "o.jsonl", text).args == ORDER


def test_lg8_a_model_that_was_offered_other_tools_hides_nothing(tmp_path: Path) -> None:
    text = _lines(
        _without_reply(model_span(TRACE, tools={"find": FIND})),
        model_span(TRACE, ("call_1", "act", ORDER), tools={"act": FIND}),
        langchain_tool(TRACE, "act", "1042", call_id=None),
    )

    assert _only(tmp_path / "o.jsonl", text).args == ORDER


@pytest.mark.parametrize("call_id", ["call_1", None])
def test_lg8_a_call_no_model_asked_for_is_read_only_by_the_names_in_its_span(
    tmp_path: Path, call_id: str | None
) -> None:
    """Code sent it, and could have sent `email`, which a raw JSON Schema tool runs with."""
    text = json.dumps(LATE)

    assert _read(tmp_path, BOTH, text, call_id=call_id).args == LATE
    for schema, value in ((FIND, "1042"), (PAYLOAD, text), (ACTION, text)):
        _unseen(_read(tmp_path, schema, value, call_id=call_id), "no model asked for this value")
