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
from tests.otlp_spans import LANGCHAIN, langchain_tool, line, model_span

ORDER = {"order_id": "1042"}


class _Agent:
    """Writes the spans of one LangGraph turn: the model's and the tool's, or only the tool's
    when code called it."""

    def __init__(self, path: Path, args: dict[str, Any], value: str, *, model: bool) -> None:
        self._path, self._args, self._value, self._model = path, args, value, model

    def send(self, message: str, *, values: Any) -> str:
        call_id = "call_1" if self._model else None
        spans = [langchain_tool(values.test_id, "get_order", self._value, call_id=call_id)]
        if self._model:
            spans.insert(0, model_span(values.test_id, ("call_1", "get_order", self._args)))
        with open(self._path, "a", encoding="utf-8") as f:
            f.write("".join(line(one, scope=LANGCHAIN) for one in spans))
        return "ok"


def _run(
    tmp_path: Path,
    expect: Expect,
    *,
    args: dict[str, Any] = ORDER,
    value: str = "1042",
    model: bool = True,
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
        client=_Agent(path, args, value, model=model),  # pyright: ignore[reportArgumentType]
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
    test = _run(tmp_path, _params(order_id="1042"), model=False)

    assert test.status is Status.ERROR
    (error,) = test.errors
    assert "the arguments of 'get_order' are not known, so `params` was not checked" in error
    assert "a bare value with no argument name" in error
    assert "ToolNode" in error and "highbar's SDK" in error
    # Content capture is on: the advice for GenAI spans would send them the wrong way.
    assert "OTEL_INSTRUMENTATION" not in error


def test_lg1_a_test_that_only_names_the_tool_does_not_need_its_arguments(tmp_path: Path) -> None:
    named = Expect(function_calls=[FunctionCallExpect(name="get_order")])

    assert _run(tmp_path, named, model=False).status is Status.PASSED


def test_lg1_forbid_sees_a_call_whose_arguments_were_not_seen(tmp_path: Path) -> None:
    assert _run(tmp_path, Expect(forbid=["get_order"]), model=False).status is Status.FAILED
    assert _run(tmp_path, Expect(forbid=["refund"]), model=False).status is Status.PASSED


@pytest.mark.parametrize("args", [{"payload": json.dumps(ORDER)}, {"input": ORDER}])
def test_lg4_params_on_the_inner_names_fail_and_on_the_argument_pass(
    tmp_path: Path, args: dict[str, Any]
) -> None:
    value = json.dumps(ORDER)

    inner = _run(tmp_path, _params(order_id="1042"), args=args, value=value)
    real = _run(tmp_path, _params(**args), args=args, value=value)

    assert (inner.status, real.status) == (Status.FAILED, Status.PASSED)


def test_lg4_an_object_with_no_models_span_is_an_error_that_says_why(tmp_path: Path) -> None:
    test = _run(tmp_path, _params(order_id="1042"), value=json.dumps(ORDER), model=False)

    assert test.status is Status.ERROR
    (error,) = test.errors
    assert "may be the value of a single argument" in error
    assert "ToolNode" in error
