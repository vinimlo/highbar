"""A LangGraph tool with "agent" in its name (LG): the LangChain instrumentation writes the
span kind AGENT for any run named so, and `tool.name` for a tool's run only.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from highbar.adapters.file_collector import FileTraceCollector
from tests.otlp_spans import LANGCHAIN, declares, langchain_tool, line, model_span

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"


def _lines(*spans: dict[str, Any]) -> str:
    return "".join(line(one, scope=LANGCHAIN) for one in spans)


def _agent_named(value: str = "billing") -> dict[str, Any]:
    ran = langchain_tool(TRACE, "transfer_to_agent", value)
    for attribute in ran["attributes"]:
        if attribute["key"] == "openinference.span.kind":
            attribute["value"] = {"stringValue": "AGENT"}
    return ran


def test_lg7_a_tool_with_agent_in_its_name_is_a_call_and_not_a_turn(tmp_path: Path) -> None:
    path = tmp_path / "o.jsonl"
    offered = model_span(
        TRACE,
        ("call_1", "transfer_to_agent", {"team": "billing"}),
        tools={"transfer_to_agent": declares("team", team="string")},
    )
    path.write_text(_lines(offered, _agent_named()), encoding="utf-8")
    collector = FileTraceCollector(path, trace_format="otlp")

    window = collector.collect(since=0)

    assert [(tool.fn, tool.args) for tool in window.tools] == [
        ("transfer_to_agent", {"team": "billing"})
    ]
    assert window.turns == []
    assert collector.recorded(["transfer_to_agent"]) == {"transfer_to_agent"}


def test_lg7_an_agent_is_still_a_turn(tmp_path: Path) -> None:
    """A graph called `support_agent` has no `tool.name`, and only LangChain names a tool so."""
    graph = _agent_named()
    graph["attributes"] = [a for a in graph["attributes"] if a["key"] != "tool.name"]
    path = tmp_path / "o.jsonl"

    for text in (_lines(graph), line(_agent_named())):
        path.write_text(text, encoding="utf-8")
        collector = FileTraceCollector(path, trace_format="otlp")
        window = collector.collect(since=0)
        assert (len(window.tools), len(window.turns)) == (0, 1)
        assert collector.recorded(["transfer_to_agent"]) == frozenset()


def test_lg7_a_model_with_agent_in_its_name_still_names_its_tools_arguments(
    tmp_path: Path,
) -> None:
    """`model.with_config(run_name="support-agent-model")`: its span is a turn, as before, and
    says what the tools take and what it asked for."""
    cancel = declares("order_id", order_id="string", reason={"type": "string", "default": "-"})
    both = {"order_id": "1042", "reason": "late"}
    model = model_span(TRACE, ("call_1", "cancel", both), tools={"cancel": cancel})
    for attribute in model["attributes"]:
        if attribute["key"] == "openinference.span.kind":
            attribute["value"] = {"stringValue": "AGENT"}
    path = tmp_path / "o.jsonl"
    ran = langchain_tool(TRACE, "cancel", json.dumps(both))

    path.write_text(_lines(model, ran), encoding="utf-8")
    window = FileTraceCollector(path, trace_format="otlp").collect(since=0)
    assert [tool.args for tool in window.tools] == [both]
    assert len(window.turns) == 1

    # Another instrumentation's agent span is a turn, and nothing else.
    path.write_text(line(model) + _lines(ran), encoding="utf-8")
    window = FileTraceCollector(path, trace_format="otlp").collect(since=0)
    assert [tool.has_args for tool in window.tools] == [False]
    assert len(window.turns) == 1
