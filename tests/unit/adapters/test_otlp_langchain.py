"""The arguments of a LangGraph tool, read through OpenInference (LG).

The LangChain instrumentation writes a single text argument with no name, and a single
argument named `input` or `output` as its bare value. The name is in the span of the model
that asked for the call, under the same call id.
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
    langchain_tool,
    line,
    model_span,
    openinference_tool,
    tool_span,
)

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
OTHER = "0af7651916cd43dd8448eb211c80319c"

ORDER = {"order_id": "1042"}


def _lines(*spans: dict[str, Any]) -> str:
    """Each span on a line of its own, as a span exported when it ends."""
    return "".join(line(one, scope=LANGCHAIN) for one in spans)


def _only(path: Path, text: str) -> Trace:
    path.write_text(text, encoding="utf-8")
    (tool,) = FileTraceCollector(path, trace_format="otlp").collect(since=0).tools
    return tool


def _unseen(tool: Trace, *why: str) -> None:
    assert not tool.has_args
    assert tool.args == {}
    assert tool.args_unseen is not None
    for words in why:
        assert words in tool.args_unseen


# 1. A loose value is arguments not seen.


@pytest.mark.parametrize("value", ["1042", "where is it", "[1, 2]", "null", '"quoted"', ""])
def test_lg1_a_bare_value_is_a_call_whose_arguments_were_not_seen(
    tmp_path: Path, value: str
) -> None:
    tool = _only(tmp_path / "o.jsonl", _lines(langchain_tool(TRACE, "get_order", value)))

    assert tool.fn == "get_order"
    _unseen(tool, "a bare value with no argument name")


def test_lg1_a_bare_value_of_another_instrumentation_is_not_seen_either(tmp_path: Path) -> None:
    bare = openinference_tool(TRACE, "search", {})
    for attribute in bare["attributes"]:
        if attribute["key"] == "input.value":
            attribute["value"] = {"stringValue": "1042"}

    tool = _only(tmp_path / "o.jsonl", line(bare))

    _unseen(tool, "a bare value with no argument name", "highbar's SDK")
    assert "ToolNode" not in str(tool.args_unseen)


# 2. The arguments come from the model's span, by the call's id.


def test_lg2_the_arguments_are_the_ones_the_model_asked_for(tmp_path: Path) -> None:
    tool = _only(
        tmp_path / "o.jsonl",
        _lines(
            model_span(
                TRACE, ("call_0", "get_order", {"order_id": "7"}), ("call_1", "get_order", ORDER)
            ),
            langchain_tool(TRACE, "get_order", "1042"),
        ),
    )

    assert tool.has_args
    assert tool.args == ORDER
    assert tool.args_unseen is None
    assert type(tool) is Trace


def test_lg2_the_models_span_may_come_after_the_tools_in_the_file(tmp_path: Path) -> None:
    tool = _only(
        tmp_path / "o.jsonl",
        _lines(
            langchain_tool(TRACE, "get_order", "1042"),
            model_span(TRACE, ("call_1", "get_order", ORDER)),
        ),
    )

    assert tool.args == ORDER


def test_lg2_the_models_span_may_be_in_an_earlier_read(tmp_path: Path) -> None:
    path = tmp_path / "o.jsonl"
    path.write_text(_lines(model_span(TRACE, ("call_1", "get_order", ORDER))), encoding="utf-8")
    collector = FileTraceCollector(path, trace_format="otlp")
    first = collector.collect(since=0)
    with open(path, "a", encoding="utf-8") as f:
        f.write(_lines(langchain_tool(TRACE, "get_order", "1042")))

    (tool,) = collector.collect(since=first.end).tools

    assert first.tools == []
    assert tool.args == ORDER


@pytest.mark.parametrize(("model", "tool"), [("a", "b"), ("b", "a")])
def test_lg2_the_models_span_may_be_in_another_file_of_a_glob(
    tmp_path: Path, model: str, tool: str
) -> None:
    asked = _lines(model_span(TRACE, ("call_1", "get_order", ORDER)))
    (tmp_path / f"{model}.jsonl").write_text(asked, encoding="utf-8")
    ran = _lines(langchain_tool(TRACE, "get_order", "1042"))
    (tmp_path / f"{tool}.jsonl").write_text(ran, encoding="utf-8")
    collector = trace_collector(tmp_path / "*.jsonl", trace_format="otlp")

    (call,) = collector.collect(since=0).tools

    assert call.args == ORDER


def test_lg2_reading_the_same_model_twice_is_one_request(tmp_path: Path) -> None:
    path = tmp_path / "o.jsonl"
    path.write_text(
        _lines(
            model_span(TRACE, ("call_1", "get_order", ORDER)),
            model_span(TRACE, ("call_1", "get_order", ORDER)),
            langchain_tool(TRACE, "get_order", "1042"),
        ),
        encoding="utf-8",
    )
    collector = FileTraceCollector(path, trace_format="otlp")

    collector.collect(since=0)
    (tool,) = collector.collect(since=0).tools

    assert tool.args == ORDER


def test_lg2_a_line_that_cannot_be_read_does_not_hide_the_arguments_of_the_others(
    tmp_path: Path,
) -> None:
    path = tmp_path / "o.jsonl"
    path.write_text(
        _lines(
            model_span(TRACE, ("call_1", "get_order", ORDER)),
            langchain_tool(TRACE, "get_order", "1042"),
        )
        + "not JSON\n",
        encoding="utf-8",
    )

    for reader in (path, tmp_path / "*.jsonl"):
        with pytest.raises(TraceFormatError) as caught:
            trace_collector(reader, trace_format="otlp").collect(since=0)
        assert caught.value.window is not None
        assert [tool.args for tool in caught.value.window.tools] == [ORDER]


@pytest.mark.parametrize("trace_id", [None, "not hex", "0" * 32])
def test_lg2_a_models_span_without_a_trace_does_not_refuse_its_line(
    tmp_path: Path, trace_id: str | None
) -> None:
    lost = model_span(TRACE, ("call_1", "get_order", ORDER))
    lost["traceId"] = trace_id

    tool = _only(
        tmp_path / "o.jsonl",
        line(lost, langchain_tool(TRACE, "get_order", "1042"), scope=LANGCHAIN),
    )

    _unseen(tool, "no model's span")


# 3. Never a guess.


def test_lg3_a_tool_span_without_the_calls_id_has_no_arguments(tmp_path: Path) -> None:
    tool = _only(
        tmp_path / "o.jsonl",
        _lines(
            model_span(TRACE, ("call_1", "get_order", ORDER)),
            langchain_tool(TRACE, "get_order", "1042", call_id=None),
        ),
    )

    _unseen(tool, "bare value", "no id of the call")


@pytest.mark.parametrize(
    "asked", [(OTHER, "call_1"), (TRACE, "call_2")], ids=["another trace", "another id"]
)
def test_lg3_no_model_asked_for_a_call_with_the_id(tmp_path: Path, asked: tuple[str, str]) -> None:
    trace, call_id = asked
    tool = _only(
        tmp_path / "o.jsonl",
        _lines(
            model_span(trace, (call_id, "get_order", ORDER)),
            langchain_tool(TRACE, "get_order", "1042"),
        ),
    )

    _unseen(tool, "bare value", "no model's span")


def test_lg3_the_model_asked_for_another_tool_under_the_id(tmp_path: Path) -> None:
    tool = _only(
        tmp_path / "o.jsonl",
        _lines(
            model_span(TRACE, ("call_1", "find_order", ORDER)),
            langchain_tool(TRACE, "get_order", "1042"),
        ),
    )

    _unseen(tool, "bare value", "another tool")


@pytest.mark.parametrize("arguments", ["1042", "[1]", "{not JSON"])
def test_lg3_the_model_asked_with_arguments_that_are_not_an_object(
    tmp_path: Path, arguments: str
) -> None:
    tool = _only(
        tmp_path / "o.jsonl",
        _lines(
            model_span(TRACE, ("call_1", "get_order", arguments)),
            langchain_tool(TRACE, "get_order", "1042"),
        ),
    )

    _unseen(tool, "bare value", "not a JSON object")


@pytest.mark.parametrize("second", [{"id": "1042"}, "1042"], ids=["another name", "unreadable"])
def test_lg3_two_requests_with_the_id_and_different_arguments(
    tmp_path: Path, second: dict[str, Any] | str
) -> None:
    tool = _only(
        tmp_path / "o.jsonl",
        _lines(
            model_span(TRACE, ("call_1", "get_order", ORDER)),
            model_span(TRACE, ("call_1", "get_order", second)),
            langchain_tool(TRACE, "get_order", "1042"),
        ),
    )

    _unseen(tool, "bare value", "different calls")


@pytest.mark.parametrize(
    ("asked", "ran"),
    [
        ({"order_id": "1042"}, "9999"),
        ({"input": 5}, "6"),
        ({"order_id": "1042", "reason": "late"}, '{"order_id": "9999", "reason": "late"}'),
        ({"ids": [1]}, '{"ids": [2]}'),
        ({"order_id": 1042}, "1042"),
    ],
)
def test_lg3_the_tool_ran_with_something_else_than_the_model_asked_for(
    tmp_path: Path, asked: dict[str, Any], ran: str
) -> None:
    """Code can change a call on its way (ToolNode's `request.override`) and keep its id."""
    tool = _only(
        tmp_path / "o.jsonl",
        _lines(
            model_span(TRACE, ("call_1", "get_order", asked)),
            langchain_tool(TRACE, "get_order", ran),
        ),
    )

    _unseen(tool, "asked for other arguments")


def test_lg3_a_tool_span_without_input_does_not_take_what_the_model_asked_for(
    tmp_path: Path,
) -> None:
    """Nothing in it confirms the call ran with them. It is content capture off, as before."""
    tool = _only(
        tmp_path / "o.jsonl",
        _lines(
            model_span(TRACE, ("call_1", "get_order", ORDER)),
            langchain_tool(TRACE, "get_order", None),
        ),
    )

    assert not tool.has_args
    assert tool.args_unseen is None


# 4. The model's arguments win over an object that is the value of one argument.


@pytest.mark.parametrize("args", [{"payload": json.dumps(ORDER)}, {"input": ORDER}])
def test_lg4_an_object_that_is_one_arguments_value_is_not_the_arguments(
    tmp_path: Path, args: dict[str, Any]
) -> None:
    tool = _only(
        tmp_path / "o.jsonl",
        _lines(
            model_span(TRACE, ("call_1", "get_order", args)),
            langchain_tool(TRACE, "get_order", json.dumps(ORDER)),
        ),
    )

    assert tool.has_args
    assert tool.args == args


@pytest.mark.parametrize("args", [{"order_id": "1042", "reason": "late"}, {"ids": [1, 2]}])
def test_lg4_named_arguments_the_model_asked_for_are_read(
    tmp_path: Path, args: dict[str, Any]
) -> None:
    tool = _only(
        tmp_path / "o.jsonl",
        _lines(
            model_span(TRACE, ("call_1", "cancel_order", args)),
            langchain_tool(TRACE, "cancel_order", json.dumps(args)),
        ),
    )

    assert tool.has_args
    assert tool.args == args


def test_lg4_the_comparison_is_of_values_not_of_text(tmp_path: Path) -> None:
    tool = _only(
        tmp_path / "o.jsonl",
        _lines(
            model_span(TRACE, ("call_1", "cancel_order", '{"reason":"\\u00e9","order_id":"1042"}')),
            langchain_tool(TRACE, "cancel_order", '{"order_id": "1042",  "reason": "é"}'),
        ),
    )

    assert tool.args == {"order_id": "1042", "reason": "é"}


LATE = {"order_id": "1042", "reason": "late"}


@pytest.mark.parametrize("args", [ORDER, LATE, {"ids": [1]}])
@pytest.mark.parametrize("call_id", [None, "call_1"])
def test_lg4_an_object_no_model_asked_for_may_be_one_arguments_value(
    tmp_path: Path, args: dict[str, Any], call_id: str | None
) -> None:
    """`cancel(payload: str)` and `cancel(order_id, reason)` write the same span."""
    tool = _only(
        tmp_path / "o.jsonl",
        _lines(langchain_tool(TRACE, "cancel_order", json.dumps(args), call_id=call_id)),
    )

    _unseen(tool, "may be the value of a single argument", "no model's span")


# 4, without the id: a node that runs `tool.invoke(call["args"])`, as LangGraph's quickstart.


def _without_id(path: Path, *asked: tuple[str, str, dict[str, Any] | str], value: str) -> Trace:
    return _only(
        path / "o.jsonl",
        _lines(
            model_span(TRACE, *asked), langchain_tool(TRACE, "cancel_order", value, call_id=None)
        ),
    )


def test_lg4_an_object_equal_to_what_a_model_asked_for_is_the_named_arguments(
    tmp_path: Path,
) -> None:
    other = {"order_id": "7", "reason": "wrong size"}
    tool = _without_id(
        tmp_path,
        ("call_0", "cancel_order", other),
        ("call_1", "cancel_order", LATE),
        ("call_2", "cancel_order", LATE),
        value=json.dumps(LATE),
    )

    assert tool.has_args
    assert tool.args == LATE


@pytest.mark.parametrize(
    "asked",
    [
        [("call_1", "cancel_order", {"payload": json.dumps(LATE)})],
        [("call_1", "cancel_order", {"input": LATE})],
        [("call_1", "cancel_order", {"order_id": "7", "reason": "late"})],
        [("call_1", "refund", LATE)],
        [
            ("call_1", "cancel_order", LATE),
            ("call_2", "cancel_order", {"payload": json.dumps(LATE)}),
        ],
        [("call_1", "cancel_order", LATE), ("call_2", "cancel_order", {"input": LATE})],
        [("call_1", "cancel_order", LATE), ("call_2", "cancel_order", "{not JSON")],
    ],
    ids=[
        "one text",
        "one input",
        "other values",
        "another tool",
        "also one text",
        "also one input",
        "also unreadable",
    ],
)
def test_lg4_without_the_id_an_object_that_is_not_proved_is_not_seen(
    tmp_path: Path, asked: list[tuple[str, str, dict[str, Any] | str]]
) -> None:
    _unseen(_without_id(tmp_path, *asked, value=json.dumps(LATE)), "no model's span")


@pytest.mark.parametrize("args", [ORDER, {"input": ORDER}])
def test_lg4_a_request_the_instrumentation_writes_bare_does_not_prove_an_object(
    tmp_path: Path, args: dict[str, Any]
) -> None:
    """One text argument is written bare, so an object equal to the request is something else:
    a node that ran `cancel(payload=json.dumps(call["args"]))`."""
    asked = ("call_1", "cancel_order", args)

    _unseen(_without_id(tmp_path, asked, value=json.dumps(args)), "no model's span")


def test_lg4_without_the_id_what_another_trace_asked_for_proves_nothing(tmp_path: Path) -> None:
    tool = _only(
        tmp_path / "o.jsonl",
        _lines(
            model_span(OTHER, ("call_1", "cancel_order", LATE)),
            langchain_tool(TRACE, "cancel_order", json.dumps(LATE), call_id=None),
        ),
    )

    _unseen(tool, "no model's span")


def test_lg4_what_a_model_was_told_is_not_what_it_asked_for(tmp_path: Path) -> None:
    """A later model's span repeats the call in its input: the history, not a request."""
    told = model_span(TRACE, ("call_1", "cancel_order", LATE))
    for attribute in told["attributes"]:
        attribute["key"] = attribute["key"].replace("output_messages", "input_messages")
    for call_id in ("call_1", None):
        spans = (told, langchain_tool(TRACE, "cancel_order", json.dumps(LATE), call_id=call_id))
        _unseen(_only(tmp_path / "o.jsonl", _lines(*spans)))


def test_lg4_an_object_of_another_instrumentation_is_read_as_it_is(tmp_path: Path) -> None:
    tool = _only(tmp_path / "o.jsonl", line(openinference_tool(TRACE, "get_order", ORDER)))

    assert tool.has_args
    assert tool.args == ORDER


# 5. GenAI spans do not change.


def test_lg5_a_genai_span_never_takes_a_models_arguments(tmp_path: Path) -> None:
    tool = _only(
        tmp_path / "o.jsonl",
        _lines(model_span(TRACE, ("call_1", "get_order", ORDER)), tool_span(TRACE, "get_order")),
    )

    assert not tool.has_args
    assert tool.args_unseen is None
