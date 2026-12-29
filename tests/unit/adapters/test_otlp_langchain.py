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
    text = line(model_span(TRACE, tools={"act": ONE}), bare)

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
    tool = _read(tmp_path, schema, value, call_id=call_id)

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
    text = _lines(model_span(TRACE, tools=tools), langchain_tool(TRACE, "act", "1042"))

    assert _only(tmp_path / "o.jsonl", text).args == ORDER


def test_lg2_the_models_span_may_come_after_the_tools_in_the_file(tmp_path: Path) -> None:
    text = _lines(langchain_tool(TRACE, "act", "1042"), model_span(TRACE, tools={"act": ONE}))

    assert _only(tmp_path / "o.jsonl", text).args == ORDER


def test_lg2_the_models_span_may_be_in_an_earlier_read(tmp_path: Path) -> None:
    path = tmp_path / "o.jsonl"
    path.write_text(_lines(model_span(TRACE, tools={"act": ONE})), encoding="utf-8")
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
    offered = _lines(model_span(TRACE, tools={"act": ONE}))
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
    spans = _lines(model_span(TRACE, tools={"act": ONE}), langchain_tool(TRACE, "act", "1042"))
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
    lost = model_span(TRACE, tools={"act": ONE})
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
        model_span(TRACE, tools={"act": ONE}), model_span(TRACE, tools={"act": renamed}), tool
    )
    agree = _lines(
        model_span(TRACE, tools={"act": ONE}), model_span(TRACE, tools={"act": CANCEL}), tool
    )

    _unseen(_only(tmp_path / "o.jsonl", differ), "'id' or 'order_id'")
    assert _only(tmp_path / "o.jsonl", agree).args == ORDER


@pytest.mark.parametrize(
    ("schema", "asked", "value"),
    [
        # Each one ran: LangChain drops a name the tool does not declare, and makes "5" a 5.
        (declares(order_id=OPTIONAL_TEXT), {"order": "1042"}, "1042"),
        (declares(count="integer", note="string"), {"count": "5"}, "5"),
        (ONE, {"order_id": "1042", "x": "y"}, '{"order_id": "1042", "x": "y"}'),
    ],
    ids=["a name it does not declare", "a text for a number", "one name too many"],
)
def test_lg3_a_call_that_does_not_fit_the_schema_and_still_ran_is_not_seen(
    tmp_path: Path, schema: dict[str, Any], asked: dict[str, Any], value: str
) -> None:
    for call_id in ("call_1", None):
        tool = _read(tmp_path, schema, value, asked, call_id=call_id)
        _unseen(tool, "a model asked for arguments that do not fit")


def test_lg3_a_failed_call_may_have_failed_for_its_names(tmp_path: Path) -> None:
    """`act(id="1042")` is refused, and its span holds the same text as the right call's."""
    failed = {"code": 2, "message": "1 validation error for act"}

    refused = _read(tmp_path, ONE, "1042", {"id": "1042"}, status=failed)
    by_code = _read(tmp_path, ONE, "1042", status=failed, call_id=None)
    down = _read(tmp_path, ONE, "1042", ORDER, status=failed)
    retried = _read(tmp_path, ONE, "1042", {"id": "1042"}, ORDER, status=failed, call_id=None)

    _unseen(refused, "asked for arguments that do not fit")
    _unseen(by_code, "the call failed")
    assert down.args == ORDER
    _unseen(retried, "asked for arguments that do not fit")


def test_lg3_a_redacted_value_is_not_the_arguments(tmp_path: Path) -> None:
    _unseen(_read(tmp_path, ONE, "__REDACTED__"), "redacted", "hide_inputs")


def test_lg3_an_object_cut_short_is_not_a_text(tmp_path: Path) -> None:
    """OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT cuts a value, and leaves the type that says JSON."""
    cut = json.dumps(LATE)[:20]

    _unseen(_read(tmp_path, ONE, cut, mime_type="application/json"), "cut short")
    assert _read(tmp_path, ONE, cut).args == {"order_id": cut}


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
    tool = _read(tmp_path, schema, json.dumps(value), call_id=call_id)

    assert tool.has_args
    assert json.dumps(tool.args) == json.dumps(args)


def test_lg4_an_object_with_the_arguments_own_name_is_still_its_text(tmp_path: Path) -> None:
    """The instrumentation writes `act(order_id="1042")` bare, and never as this object."""
    value = json.dumps(ORDER)

    assert _read(tmp_path, ONE, value).args == {"order_id": value}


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

    _unseen(
        _only(tmp_path / "o.jsonl", _lines(told, langchain_tool(TRACE, "act", json.dumps(LATE))))
    )


def test_lg4_a_strict_schema_requires_what_the_tool_does_not(tmp_path: Path) -> None:
    """OpenAI's strict mode lists every argument as required, and keeps the defaults."""
    strict = {**CANCEL, "required": ["order_id", "reason"], "additionalProperties": False}

    assert _read(tmp_path, strict, "1042").args == ORDER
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


def test_lg6_an_argument_renamed_on_the_way_is_not_the_name_the_model_used(tmp_path: Path) -> None:
    _unseen(_read(tmp_path, CUSTOMER, "1042", {"email": "1042"}), "'email' or 'order_id'")
    # Where the tool can only take it by one name, that is the one that ran.
    assert _read(tmp_path, ONE, "1042", {"email": "1042"}).args == ORDER


@pytest.mark.parametrize("asked", [{"input": LATE}, {"payload": json.dumps(LATE)}])
def test_lg6_arguments_taken_out_of_one_are_read_by_the_names_the_tool_got(
    tmp_path: Path, asked: dict[str, Any]
) -> None:
    assert _read(tmp_path, BOTH, json.dumps(LATE), asked).args == LATE


def test_lg6_arguments_put_into_one_are_read_by_the_name_the_tool_got(tmp_path: Path) -> None:
    assert _read(tmp_path, ACTION, json.dumps(LATE), LATE, call_id=None).args == {"input": LATE}


def test_lg6_a_value_changed_on_the_way_is_the_one_the_tool_got(tmp_path: Path) -> None:
    assert _read(tmp_path, ONE, "9999", ORDER).args == {"order_id": "9999"}
