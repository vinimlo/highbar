"""What a test says about a LangGraph tool read through OpenInference (LG)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from highbar.adapters.file_collector import FileTraceCollector
from highbar.assertions.function_calls import FunctionCallsAssertion
from highbar.domain.models import (
    AgentConfig,
    Expect,
    FunctionCallExpect,
    Spec,
    Status,
    Suite,
    TestResult,
)
from highbar.domain.models import (
    Test as Case,
)
from highbar.engine.runner import TestRunner as Runner
from tests.otlp_spans import LANGCHAIN, declares, langchain_tool, line, model_span

ORDER = {"order_id": "1042"}


ONE = declares("order_id", order_id="string")


class _Agent:
    """Writes the spans of one LangGraph turn: the tool's, after the one of the model that was
    offered it with ``schema`` and ``asked`` for it, unless the schema is None."""

    def __init__(
        self,
        path: Path,
        value: str,
        schema: dict[str, Any] | None,
        asked: dict[str, Any],
        kind: str,
    ) -> None:
        self._path, self._value, self._schema = path, value, schema
        self._asked, self._kind = asked, kind

    def send(self, message: str, *, values: Any) -> str:
        spans = [langchain_tool(values.test_id, "get_order", self._value)]
        spans[0]["attributes"][0]["value"]["stringValue"] = self._kind
        if self._schema is not None:
            asked = ("call_1", "get_order", self._asked)
            offered = {"get_order": self._schema}
            spans.insert(0, model_span(values.test_id, asked, tools=offered))
        with open(self._path, "a", encoding="utf-8") as f:
            f.write("".join(line(one, scope=LANGCHAIN) for one in spans))
        return "ok"


def _run(
    tmp_path: Path,
    expect: Expect,
    *,
    schema: dict[str, Any] | None = ONE,
    value: str = "1042",
    asked: dict[str, Any] = ORDER,
    kind: str = "TOOL",
) -> TestResult:
    path = tmp_path / "otel.jsonl"
    path.touch()
    agent = AgentConfig(
        endpoint="http://127.0.0.1:1/chat",
        traces=str(path),
        trace_format="otlp",
        trace_tools=("get_order", "refund"),
    )
    runner = Runner(
        adapter=MagicMock(),
        client=_Agent(path, value, schema, asked, kind),  # pyright: ignore[reportArgumentType]
        collector=FileTraceCollector(path, trace_format="otlp"),
        assertions=[FunctionCallsAssertion()],
        reporter=MagicMock(),
        settle_time=0,
        managed=False,
        trace_format="otlp",
    )
    case = Case(trigger="where is it", expect=expect)
    (test,) = runner.run(Spec(agent=agent, suites=[Suite("S", [case])])).tests
    return test


def _params(**params: Any) -> Expect:
    return Expect(function_calls=[FunctionCallExpect(name="get_order", params=params)])


def test_lg2_the_right_params_pass_and_the_wrong_ones_fail(tmp_path: Path) -> None:
    assert _run(tmp_path, _params(order_id="1042")).status is Status.PASSED
    assert _run(tmp_path, _params(order_id="7")).status is Status.FAILED
    assert _run(tmp_path, _params(id="1042")).status is Status.FAILED


def test_lg1_params_on_a_bare_value_are_an_error_that_says_why(tmp_path: Path) -> None:
    test = _run(tmp_path, _params(order_id="1042"), schema=None)

    assert test.status is Status.ERROR
    (error,) = test.errors
    assert "the arguments of 'get_order' are not known, so `params` was not checked" in error
    assert "no model's span of the trace declares the tool" in error
    assert "highbar's SDK" in error
    # Content capture is on: the advice for GenAI spans would send them the wrong way.
    assert "OTEL_INSTRUMENTATION" not in error


def test_lg1_a_test_that_only_names_the_tool_does_not_need_its_arguments(tmp_path: Path) -> None:
    named = Expect(function_calls=[FunctionCallExpect(name="get_order")])

    assert _run(tmp_path, named, schema=None).status is Status.PASSED


def test_lg1_forbid_sees_a_call_whose_arguments_were_not_seen(tmp_path: Path) -> None:
    assert _run(tmp_path, Expect(forbid=["get_order"]), schema=None).status is Status.FAILED
    assert _run(tmp_path, Expect(forbid=["refund"]), schema=None).status is Status.PASSED


@pytest.mark.parametrize(
    ("schema", "args"),
    [
        (declares("payload", payload="string"), {"payload": json.dumps(ORDER)}),
        (declares("input", input="object"), {"input": ORDER}),
    ],
)
def test_lg4_params_on_the_inner_names_fail_and_on_the_argument_pass(
    tmp_path: Path, schema: dict[str, Any], args: dict[str, Any]
) -> None:
    value = json.dumps(ORDER)

    inner = _run(tmp_path, _params(order_id="1042"), schema=schema, value=value, asked=args)
    real = _run(tmp_path, _params(**args), schema=schema, value=value, asked=args)

    assert (inner.status, real.status) == (Status.FAILED, Status.PASSED)


def test_lg4_an_object_with_two_readings_is_an_error_that_names_them(tmp_path: Path) -> None:
    schema = declares("order_id", order_id="string", reason={"type": "string", "default": ""})
    value = json.dumps({**ORDER, "reason": "late"})

    test = _run(tmp_path, _params(order_id="1042"), schema=schema, value=value)

    assert test.status is Status.ERROR
    (error,) = test.errors
    assert "('order_id' or the named arguments)" in error


def test_lg7_a_guardrail_sees_a_tool_whose_span_says_agent(tmp_path: Path) -> None:
    """The instrumentation writes that kind for a tool with "agent" in its name."""
    forbidden = _run(tmp_path, Expect(forbid=["get_order"]), kind="AGENT")
    none = _run(tmp_path, Expect(function_calls=[]), kind="AGENT")
    expected = _run(tmp_path, _params(order_id="1042"), kind="AGENT")

    assert (forbidden.status, none.status) == (Status.FAILED, Status.FAILED)
    assert expected.status is Status.PASSED, expected.errors
