"""OpenTelemetry spans read as trace records (HB-48): OTLP JSON lines.

Each line is one ``ExportTraceServiceRequest`` in OTLP/JSON, as the OpenTelemetry
Collector's ``file`` exporter writes it: ``resourceSpans[].scopeSpans[].spans[]``.

The mapping is versioned here, with the conventions it was written against:

- OpenTelemetry's GenAI semantic conventions, as published in Development status (they
  may still change): a span with ``gen_ai.operation.name = execute_tool`` is a tool
  call (``gen_ai.tool.name``, ``gen_ai.tool.call.arguments``,
  ``gen_ai.tool.call.result``); ``invoke_agent`` is a turn (``gen_ai.output.messages``,
  ``gen_ai.usage.input_tokens`` and ``output_tokens``, ``gen_ai.response.model`` or
  ``gen_ai.request.model``, ``gen_ai.provider.name`` or ``gen_ai.system``).
- OpenInference span kinds: ``openinference.span.kind = TOOL`` is a tool call
  (``tool.name``, ``input.value``, ``output.value``); ``AGENT`` is a turn
  (``output.value``, ``llm.token_count.prompt`` and ``completion``, ``llm.model_name``,
  ``llm.provider``). An ``LLM`` span is read for one thing: the tool calls the model asked
  for (``llm.output_messages.N.message.tool_calls.M``), which name a tool's arguments.

A failed call is a span with status ERROR or an ``error.type``. Spans of other kinds
(``chat``, ``RETRIEVER``...) are not read in v1.

A record's context is ``{"test": <trace id>}``: highbar sends each test execution's id
as the trace id of its ``traceparent``, so the default ``agent.correlate`` matches a
span to its test. The runner reads a span of a trace it did not send as untagged.

Arguments and results are opt-in in the GenAI conventions. A tool span without its
arguments is read with ``has_args`` False, so a ``params`` check on it is unverified,
never a pass on an empty ``{}``.

OpenInference's LangChain instrumentation does not always write the arguments' names (LG).
One text argument is the bare text, one named ``input`` or ``output`` is its bare value, and
anything else is an object with the names. So a bare value names nothing, and an object may
be the arguments, or the value of the only one. What the model asked for tells them apart:
the names come from its span, by the call's id (``lc_tool_call_id`` in ``metadata``, which
LangGraph's ToolNode writes), and the values stay those of the tool's span, which is what
ran. Without the id, an object is read only when a model of the trace asked for that very
object. What neither proves is ``has_args`` False, with the reason in ``args_unseen``.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass, fields
from typing import Any

from highbar._narrow import as_dict, as_list
from highbar.domain.models import Trace, TurnRecord, Usage, Window

OTLP_MAPPING_VERSION = 1
OTLP_CONVENTIONS = (
    "OpenTelemetry GenAI semantic conventions (Development status), OpenInference span kinds"
)

# OTLP/JSON's STATUS_CODE_ERROR, as a number or by its name.
_STATUS_ERROR = (2, "2", "STATUS_CODE_ERROR")
_TRACE_ID = re.compile(r"^[0-9a-fA-F]{32}$")
_NO_TRACE = "0" * 32

# The scope of the instrumentation that writes one argument as its bare value.
_LANGCHAIN = "openinference.instrumentation.langchain"
_REQUESTED = re.compile(
    r"llm\.output_messages\.(\d+)\.message\.tool_calls\.(\d+)"
    r"\.tool_call\.(id|function\.name|function\.arguments)"
)

# Why the arguments of a call are not known: what its span holds, and why no model tells.
_BARE = "its span holds a bare value with no argument name"
_AMBIGUOUS = "its span holds a JSON object that may be the value of a single argument"
_SDK = "record the tool with highbar's SDK"
_TOOL_NODE = f"let LangGraph's ToolNode run the tool a model asked for, or {_SDK}"


class OtlpLineError(ValueError):
    """A line of OTLP that cannot be read: the collector names its line."""


@dataclass(frozen=True)
class _Request:
    """A tool call a model asked for. ``args`` is None when they are not a JSON object."""

    trace_id: str
    call_id: str | None
    name: str | None
    args: dict[str, Any] | None


class ToolRequests:
    """The tool calls the models asked for, kept for the run: a tool's span may be on another
    line, in a later read or in another file than its model's."""

    def __init__(self) -> None:
        self._by_trace: dict[str, list[_Request]] = {}

    def add(self, request: _Request) -> None:
        asked = self._by_trace.setdefault(request.trace_id, [])
        # The same span read twice, or a call two instrumentations saw, is one request.
        if request not in asked:
            asked.append(request)

    def of(self, trace_id: str) -> list[_Request]:
        return self._by_trace.get(trace_id, [])


@dataclass(frozen=True)
class _UnnamedCall(Trace):
    """An OpenInference call whose span does not say by itself what its arguments are."""

    raw: Any = None  # input.value, as written
    call_id: str | None = None
    langchain: bool = False


def add_otlp(window: Window, request: dict[str, Any], requests: ToolRequests) -> None:
    """Add the tool calls and turns of one ExportTraceServiceRequest to ``window``, and what
    its models asked for to ``requests``. The window is whole only after ``name_arguments``.

    Raises ``OtlpLineError`` for the whole line, before adding anything: a span that
    cannot be read could be a tool call, and half a line would hide it.
    """
    tools: list[Trace] = []
    turns: list[TurnRecord] = []
    asked: list[_Request] = []
    for raw_span, scope in _spans(request):
        span = as_dict(raw_span)
        if span is None:
            raise OtlpLineError("a span must be a JSON object")
        attrs = _attributes(span.get("attributes"))
        kind = _kind(attrs)
        if kind == "tool":
            tools.append(_tool(span, attrs, scope))
        elif kind == "turn":
            turns.append(_turn(span, attrs))
        elif kind == "model":
            asked.extend(_asked(span, attrs))
    window.tools.extend(tools)
    window.turns.extend(turns)
    for one in asked:
        requests.add(one)


def name_arguments(window: Window, requests: ToolRequests) -> None:
    """Give each call of ``window`` whose span did not name its arguments the names the model
    asked for, or the reason they are not known. Once every line of the read is in."""
    window.tools[:] = [
        _named(call, requests) if isinstance(call, _UnnamedCall) else call for call in window.tools
    ]


def _named(call: _UnnamedCall, requests: ToolRequests) -> Trace:
    asked = requests.of(call.context["test"])
    args, unseen = (
        _by_id(call, [r for r in asked if r.call_id == call.call_id])
        if call.call_id is not None
        else _by_value(call, [r for r in asked if r.name == call.fn])
    )
    if args is None and not call.langchain:
        # Another instrumentation's object is the arguments, as it wrote them.
        args = as_dict(_json_value(call.raw))
    values = _fields(call)
    if args is not None:
        values.update(args=args, has_args=True)
    else:
        holds = _AMBIGUOUS if as_dict(_json_value(call.raw)) is not None else _BARE
        values.update(args_unseen=f"{holds}, and {unseen}")
    return Trace(**values)


def _fields(call: Trace) -> dict[str, Any]:
    return {f.name: getattr(call, f.name) for f in fields(Trace)}


def _by_id(call: _UnnamedCall, asked: list[_Request]) -> tuple[dict[str, Any] | None, str]:
    """The arguments of the one request with the call's id, or why there are none."""
    if not asked:
        return (
            None,
            f"no model's span of the trace has its id: trace the model, or {_SDK}",
        )
    if len(asked) > 1:
        return None, f"models asked for different calls under its id: {_SDK}"
    (request,) = asked
    if request.name != call.fn:
        return None, f"the model asked for another tool under its id: {_SDK}"
    if request.args is None:
        return None, f"the arguments the model asked for are not a JSON object: {_SDK}"
    args = _ran_with(request.args, call.raw)
    return args, f"the model asked for other arguments than the tool ran with: {_SDK}"


def _by_value(call: _UnnamedCall, asked: list[_Request]) -> tuple[dict[str, Any] | None, str]:
    """The object of a span without the call's id, if a model asked for that very object and
    nothing a model asked of this tool could be the same span under other names."""
    found = as_dict(_json_value(call.raw))
    if found is None:
        fix = _TOOL_NODE if call.langchain else _SDK
        return None, f"the span has no id of the call: {fix}"
    # A request the instrumentation would have written as this span, under its own names.
    same = [r.args for r in asked if r.args is None or _ran_with(r.args, call.raw) is not None]
    proved = bool(same) and all(args == found for args in same)
    unseen = f"no model's span of the trace asked for it by name: {_TOOL_NODE}"
    return found if proved else None, unseen


def _ran_with(asked: dict[str, Any], raw: Any) -> dict[str, Any] | None:
    """``raw`` under the names of ``asked``, or None when the instrumentation would not have
    written it for them: code changed the call on its way, and kept its id."""
    value = _json_value(raw)
    if len(asked) == 1:
        ((name, only),) = asked.items()
        if isinstance(only, str):
            return asked if raw == only else None
        if name in ("input", "output"):
            return {name: value} if value == only else None
    found = as_dict(value)
    return found if found == asked else None


def _asked(span: dict[str, Any], attrs: dict[str, Any]) -> list[_Request]:
    """The tool calls in a model's reply. Not the ones in its input, which are history."""
    calls: dict[tuple[str, str], dict[str, Any]] = {}
    for key, value in attrs.items():
        if (match := _REQUESTED.fullmatch(key)) is not None:
            message, number, part = match.groups()
            calls.setdefault((message, number), {})[part] = value
    try:
        trace_id = _trace_id(span)
    except OtlpLineError:
        # No call can be its answer, and it is no tool call that the line would hide.
        return []
    return [
        _Request(
            trace_id=trace_id,
            call_id=_label(call.get("id")),
            name=_label(call.get("function.name")),
            args=as_dict(_json_value(call.get("function.arguments"))),
        )
        for call in calls.values()
    ]


def tool_names(request: dict[str, Any]) -> set[str]:
    """The tools with a span in one ExportTraceServiceRequest.

    For spans no test reads (HB-54): one that cannot be read names no tool, and hides none
    of the others.
    """
    names: set[str] = set()
    try:
        spans = _spans(request)
    except OtlpLineError:
        return names
    for raw_span, _ in spans:
        span = as_dict(raw_span)
        if span is None:
            continue
        try:
            attrs = _attributes(span.get("attributes"))
        except OtlpLineError:
            continue
        if _kind(attrs) == "tool" and (name := _tool_name(span, attrs)) is not None:
            names.add(name)
    return names


def _spans(request: dict[str, Any]) -> list[tuple[Any, Any]]:
    """Every span of the request, with the name of its scope. A line of logs or metrics
    has none, and is ignored."""
    if "resourceSpans" not in request:
        return []
    resources = as_list(request["resourceSpans"])
    if resources is None:
        raise OtlpLineError("resourceSpans must be a list")
    spans: list[tuple[Any, Any]] = []
    for raw_resource in resources:
        resource = as_dict(raw_resource)
        scopes = as_list(resource.get("scopeSpans", [])) if resource is not None else None
        if scopes is None:
            raise OtlpLineError("each of resourceSpans must be an object with a scopeSpans list")
        for raw_scope in scopes:
            scope = as_dict(raw_scope)
            found = as_list(scope.get("spans", [])) if scope is not None else None
            if scope is None or found is None:
                raise OtlpLineError("each of scopeSpans must be an object with a spans list")
            name = (as_dict(scope.get("scope")) or {}).get("name")
            spans.extend((span, name) for span in found)
    return spans


def _kind(attrs: dict[str, Any]) -> str | None:
    operation = attrs.get("gen_ai.operation.name")
    if operation == "execute_tool":
        return "tool"
    if operation == "invoke_agent":
        return "turn"
    span_kind = attrs.get("openinference.span.kind")
    if isinstance(span_kind, str):
        span_kind = span_kind.upper()
    if span_kind == "TOOL":
        return "tool"
    if span_kind == "AGENT":
        return "turn"
    if span_kind == "LLM":
        return "model"
    return None


def _tool_name(span: dict[str, Any], attrs: dict[str, Any]) -> str | None:
    genai = attrs.get("gen_ai.operation.name") == "execute_tool"
    name = attrs.get("gen_ai.tool.name") if genai else attrs.get("tool.name")
    if not isinstance(name, str) or not name:
        # The GenAI convention names the span `execute_tool {gen_ai.tool.name}`.
        span_name = span.get("name")
        prefix = "execute_tool "
        if genai and isinstance(span_name, str) and span_name.startswith(prefix):
            name = span_name[len(prefix) :].strip()
        elif not genai and isinstance(span_name, str):
            name = span_name.strip()
    return name if isinstance(name, str) and name else None


def _tool(span: dict[str, Any], attrs: dict[str, Any], scope: Any) -> Trace:
    genai = attrs.get("gen_ai.operation.name") == "execute_tool"
    name = _tool_name(span, attrs)
    if name is None:
        which = (
            "execute_tool span without gen_ai.tool.name" if genai else "TOOL span without tool.name"
        )
        raise OtlpLineError(which)
    result_key = "gen_ai.tool.call.result" if genai else "output.value"
    has_args = genai and attrs.get("gen_ai.tool.call.arguments") is not None
    args: dict[str, Any] = {}
    if has_args:
        parsed = _json_value(attrs["gen_ai.tool.call.arguments"])
        found = as_dict(parsed)
        if found is None:
            raise OtlpLineError(
                f"gen_ai.tool.call.arguments of '{name}' must be a JSON object, "
                f"got {type(parsed).__name__}"
            )
        args = found
    has_result = attrs.get(result_key) is not None
    start, end = _seconds(span, "startTimeUnixNano"), _seconds(span, "endTimeUnixNano")
    call = Trace(
        fn=name,
        args=args,
        result=_json_value(attrs[result_key]) if has_result else None,
        has_result=has_result,
        has_args=has_args,
        # Unknown stays unknown: a made-up 0.0 would let `ordered` pass (F2).
        started_at=start,
        ended_at=end,
        error=_error(span, attrs),
        context={"test": _trace_id(span)},
    )
    if genai or attrs.get("input.value") is None:
        return call
    metadata = as_dict(_json_value(attrs.get("metadata"))) or {}
    return _UnnamedCall(
        **_fields(call),
        raw=attrs["input.value"],
        call_id=_label(metadata.get("lc_tool_call_id")),
        langchain=scope == _LANGCHAIN,
    )


def _turn(span: dict[str, Any], attrs: dict[str, Any]) -> TurnRecord:
    genai = attrs.get("gen_ai.operation.name") == "invoke_agent"
    if genai:
        usage = Usage(
            model=_label(attrs.get("gen_ai.response.model"))
            or _label(attrs.get("gen_ai.request.model")),
            provider=_label(attrs.get("gen_ai.provider.name"))
            or _label(attrs.get("gen_ai.system")),
            input_tokens=_count(attrs.get("gen_ai.usage.input_tokens")),
            output_tokens=_count(attrs.get("gen_ai.usage.output_tokens")),
        )
        response = _output_text(attrs.get("gen_ai.output.messages"))
    else:
        usage = Usage(
            model=_label(attrs.get("llm.model_name")),
            provider=_label(attrs.get("llm.provider")),
            input_tokens=_count(attrs.get("llm.token_count.prompt")),
            output_tokens=_count(attrs.get("llm.token_count.completion")),
        )
        output = attrs.get("output.value")
        response = output if isinstance(output, str) else None
    start, end = _seconds(span, "startTimeUnixNano"), _seconds(span, "endTimeUnixNano")
    return TurnRecord(
        ts=end if end is not None else (start or 0.0),
        context={"test": _trace_id(span)},
        response=response,
        usage=None if usage == Usage(model=usage.model, provider=usage.provider) else usage,
    )


def _output_text(raw: Any) -> str | None:
    """The text of the last assistant message of ``gen_ai.output.messages``, if any."""
    messages = as_list(_json_value(raw)) if raw is not None else None
    if not messages:
        return None
    for message in reversed(messages):
        fields = as_dict(message)
        if fields is None or fields.get("role", "assistant") != "assistant":
            continue
        parts = as_list(fields.get("parts")) or []
        texts = [
            str(part["content"])
            for part in (as_dict(p) for p in parts)
            if part is not None and part.get("type") == "text" and part.get("content") is not None
        ]
        if texts:
            return "".join(texts)
    return None


def _error(span: dict[str, Any], attrs: dict[str, Any]) -> str | None:
    status = as_dict(span.get("status")) or {}
    failed = status.get("code") in _STATUS_ERROR
    error_type = _label(attrs.get("error.type"))
    if not failed and error_type is None:
        return None
    message = _label(status.get("message"))
    return message or error_type or "ERROR"


def _trace_id(span: dict[str, Any]) -> str:
    """The span's trace id as 32 lower-case hex digits.

    OTLP/JSON writes it in hex; a protobuf JSON mapping writes bytes as base64, which
    is read too. Without one the span belongs to no test, and could hide a call.
    """
    raw = span.get("traceId")
    if isinstance(raw, str) and _TRACE_ID.match(raw):
        trace_id = raw.lower()
    elif isinstance(raw, str):
        try:
            decoded = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            decoded = b""
        trace_id = decoded.hex() if len(decoded) == 16 else ""
    else:
        trace_id = ""
    if not trace_id or trace_id == _NO_TRACE:
        raise OtlpLineError(f"span without a valid traceId: '{span.get('name', '')}'")
    return trace_id


def _attributes(raw: Any) -> dict[str, Any]:
    """OTLP's ``[{key, value: AnyValue}]`` as a plain mapping."""
    items = as_list(raw)
    if raw is not None and items is None:
        raise OtlpLineError("attributes must be a list")
    attrs: dict[str, Any] = {}
    for item in items or []:
        pair = as_dict(item)
        if pair is None or not isinstance(pair.get("key"), str):
            raise OtlpLineError("each attribute must be an object with a 'key'")
        attrs[pair["key"]] = _any_value(pair.get("value"))
    return attrs


def _any_value(raw: Any) -> Any:
    value = as_dict(raw)
    if value is None:
        return None
    if "stringValue" in value:
        return value["stringValue"]
    if "boolValue" in value:
        return value["boolValue"]
    if "intValue" in value:
        number = value["intValue"]
        # OTLP/JSON writes 64-bit integers as strings.
        try:
            return int(number)
        except (TypeError, ValueError):
            return None
    if "doubleValue" in value:
        return value["doubleValue"]
    if "arrayValue" in value:
        array = as_dict(value["arrayValue"]) or {}
        return [_any_value(item) for item in as_list(array.get("values")) or []]
    if "kvlistValue" in value:
        kvlist = as_dict(value["kvlistValue"]) or {}
        return _attributes(kvlist.get("values"))
    if "bytesValue" in value:
        return value["bytesValue"]
    return None


def _json_value(raw: Any) -> Any:
    """An attribute that holds JSON as text, parsed; text that is not JSON stays text."""
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _seconds(span: dict[str, Any], key: str) -> float | None:
    raw = span.get(key)
    if isinstance(raw, bool):
        return None
    try:
        return int(raw) / 1e9 if isinstance(raw, (str, int)) else None
    except ValueError:
        return None


def _label(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _count(value: Any) -> int | None:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value
