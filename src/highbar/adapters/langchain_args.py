"""The arguments of a LangChain tool call, from its OpenInference span (LG).

`openinference-instrumentation-langchain` does not always write the arguments' names. One
text argument is the bare text, one named ``input`` or ``output`` is its bare value, and
anything else is a JSON object with the names. So `1042` names nothing, and an object may be
the arguments, or the value of the only one.

The names come from the tool's schema, which the span of a model that was offered the tool
carries. Of the calls the instrumentation would have written as that value, the ones the
tool would run with are its readings, and only a single one is read, if its types are the
declared ones. LangChain makes ``"5"`` a 5 for a number, and the span holds the ``"5"``: such
a call is a reading that leaves the others in doubt, and is never read itself. The values are
always those of the tool's span: code between the model and the tool can change both.

What a model asked for puts a reading in doubt, and never makes one. The schema alone does
not prove what ran: LangChain checks nothing of a call to a tool whose schema is a raw JSON
Schema, as an MCP tool's, and drops a name that another tool does not declare. So a request
for other arguments that would leave the same span leaves the call unknown, and so does a
request that cannot be read. A value without names is read only when a model asked for it
under the schema's name, and an object that could also be the text of one argument is the
named arguments only when a model asked for exactly them.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

from highbar._narrow import as_dict, as_list

SCOPE = "openinference.instrumentation.langchain"

# The names whose value the instrumentation writes bare, whatever its type.
_BARE_NAMES = ("input", "output")
_REDACTED = "__REDACTED__"
# The texts Pydantic makes a boolean, in any case.
_BOOLEAN_TEXTS = frozenset(
    ("true", "false", "t", "f", "yes", "no", "y", "n", "on", "off", "1", "0")
)
_SDK = "record the tool with highbar's SDK"
# A chain of references longer than this leads nowhere.
_DEEPEST = 20


@dataclass(frozen=True)
class Request:
    """A tool call a model asked for. ``args`` is None when the span does not say them: they
    are no JSON object, or, with no ``call_id`` either, the model's whole reply is hidden."""

    call_id: str | None
    name: str
    args: dict[str, Any] | None


@dataclass
class _Offered:
    """What the models of one trace were offered, and what they asked for."""

    schemas: dict[str, list[dict[str, Any]]] = field(
        default_factory=dict[str, list[dict[str, Any]]]
    )
    requests: list[Request] = field(default_factory=list[Request])


class Models:
    """What the models' spans say of the tools, kept for the run: a tool's span may be on
    another line, in a later read or in another file than its model's."""

    def __init__(self) -> None:
        self._traces: dict[str, _Offered] = {}

    def add(
        self, trace_id: str, schemas: list[tuple[str, dict[str, Any]]], requests: list[Request]
    ) -> None:
        offered = self._traces.setdefault(trace_id, _Offered())
        for name, schema in schemas:
            # Every turn offers the same tools again.
            known = offered.schemas.setdefault(name, [])
            if schema not in known:
                known.append(schema)
        offered.requests.extend(requests)

    def schemas(self, trace_id: str, tool: str) -> list[dict[str, Any]]:
        offered = self._traces.get(trace_id)
        return offered.schemas.get(tool, []) if offered is not None else []

    def requests(self, trace_id: str, tool: str, call_id: str | None) -> list[Request]:
        """The requests the call may answer: the ones with its id, or without one, all. With
        an id that no request has, the ones that are hidden."""
        offered = self._traces.get(trace_id)
        requests = [r for r in offered.requests if r.name == tool] if offered is not None else []
        if call_id is None:
            return requests
        hidden = [r for r in requests if r.call_id is None and r.args is None]
        return [r for r in requests if r.call_id == call_id] or hidden


def tool_schema(written: Any) -> tuple[str, dict[str, Any]] | None:
    """The name and the parameters of one ``llm.tools.N.tool.json_schema``.

    `langchain-openai` and `langchain-google-genai` write ``{function: {name, parameters}}``,
    and `langchain-anthropic` ``{name, input_schema}``. A tool that the provider runs itself
    has neither.
    """
    tool = as_dict(written) or {}
    tool = as_dict(tool.get("function")) or tool
    name = tool.get("name")
    schema = as_dict(tool.get("parameters", tool.get("input_schema")))
    return (name, schema) if isinstance(name, str) and schema is not None else None


def read_arguments(
    raw: Any, *, is_json: bool, failed: bool, schemas: list[dict[str, Any]], asked: list[Request]
) -> tuple[dict[str, Any] | None, str | None]:
    """The arguments of a call whose span holds ``raw``, or None and why they are not known.

    ``is_json``: the span says the value is JSON.
    """
    if raw == _REDACTED:
        return None, f"its span holds a redacted value: turn hide_inputs off, or {_SDK}"
    value = _parsed(raw)
    if is_json and value is raw:
        return None, f"the value its span holds was cut short: raise the limit, or {_SDK}"
    if not schemas:
        return None, (
            "no model's span of the trace declares the tool, so nothing names what its span "
            f"holds: trace the model that is offered it, or {_SDK}"
        )
    calls = [(call, schema) for schema in schemas for call in _readings(raw, value, schema)]
    # The ones whose types are the declared ones, and the ones the tool would convert.
    fitting = _distinct([call for call, schema in calls if _fits(call, schema)])
    converted = [call for call, _ in calls if not _is_other_form(call, fitting)]
    readings = _distinct([*fitting, *converted])
    if not fitting:
        return None, f"what its span holds does not fit the arguments the tool declares: {_SDK}"

    # What a model asked for that would have left this same span.
    alike = [r.args for r in asked if r.args is not None and _writes(r.args, raw, value)]
    if len(readings) == 1:
        (args,) = readings
    else:
        named = [r for r in fitting if _same(r, value)]
        settled = alike and all(_same(a, value) for a in alike)
        if not named or not settled or any(r.args is None for r in asked):
            options = _options(readings, value)
            return None, f"more than one call would leave what its span holds ({options}): {_SDK}"
        (args,) = named
    for other in alike:
        if not _same(other, args):
            return None, (
                f"a model asked for other arguments ({_names(other)}) than the tool's schema "
                f"says ({_names(args)}), and both would leave what its span holds: {_SDK}"
            )
    if any(r.args is None for r in asked):
        return None, (
            "what a model asked for cannot be read in its span, so nothing says that the tool "
            f"got the arguments it declares: turn hide_outputs off, or {_SDK}"
        )
    if failed and not alike:
        return None, (
            "the call failed, maybe for its arguments, and no model asked for the ones the "
            f"tool declares: {_SDK}"
        )
    if not alike and not _same(args, value):
        return None, (
            f"its span names no argument, and no model asked for this value: {_SDK} where your "
            "code calls it or changes the call"
        )
    return args, None


def _readings(raw: Any, value: Any, schema: dict[str, Any]) -> list[dict[str, Any]]:
    """The calls a tool with ``schema`` would run with, and that the instrumentation would
    write as ``raw``."""
    names = as_dict(schema.get("properties")) or {}
    calls: list[dict[str, Any]] = [{name: raw} for name in names if isinstance(raw, str)]
    calls += [{name: value} for name in _BARE_NAMES if name in names]
    if (found := as_dict(value)) is not None:
        calls.append(found)
    return [
        call
        for call in calls
        if _writes(call, raw, value)
        and _required(schema) <= call.keys() <= names.keys()
        and _fits(call, schema, converted=True)
    ]


def _fits(call: dict[str, Any], schema: dict[str, Any], *, converted: bool = False) -> bool:
    """Whether the type of each value is the declared one, or can be ``converted`` to it."""
    names = as_dict(schema.get("properties")) or {}
    return all(_allows(names[name], given, schema, converted) for name, given in call.items())


def _is_other_form(call: dict[str, Any], fitting: list[dict[str, Any]]) -> bool:
    """Whether ``call`` is one of ``fitting`` in another form: an ``input`` that is a number
    has the same span, and runs the same, given 5 or "5"."""
    names = [*call]
    return len(names) == 1 and names[0] in _BARE_NAMES and any([*f] == names for f in fitting)


def _writes(args: dict[str, Any], raw: Any, value: Any) -> bool:
    """Whether the instrumentation would write ``raw`` for a call with ``args``."""
    if len(args) == 1:
        ((name, only),) = args.items()
        if isinstance(only, str):
            return only == raw
        if name in _BARE_NAMES:
            return _same(only, value)
    return bool(args) and _same(args, value)


def _required(schema: dict[str, Any]) -> set[str]:
    """The arguments a call must have. OpenAI's strict mode lists them all, and only the
    default that stays in the schema says which ones the tool can do without."""
    names = as_dict(schema.get("properties")) or {}
    return {
        name
        for name in as_list(schema.get("required")) or []
        if isinstance(name, str) and "default" not in (as_dict(names.get(name)) or {})
    }


def _allows(schema: Any, value: Any, root: dict[str, Any], converted: bool, depth: int = 0) -> bool:
    """Whether the type of ``value`` is one ``schema`` allows, or can be ``converted`` to one.
    What cannot be read allows any: one more reading leaves a call unknown, and one less could
    name it wrong."""
    rules = as_dict(schema)
    if rules is None or depth > _DEEPEST:
        return True

    def allows(part: Any) -> bool:
        return _allows(part, value, root, converted, depth + 1)

    if isinstance(reference := rules.get("$ref"), str):
        found: Any = root if reference.startswith("#/") else None
        for part in reference.split("/")[1:]:
            found = (as_dict(found) or {}).get(part)
        return allows(found)
    for key in ("anyOf", "oneOf"):
        if options := as_list(rules.get(key)):
            return any(allows(option) for option in options)
    if not all(allows(part) for part in as_list(rules.get("allOf")) or []):
        return False
    declared = rules.get("type")
    types = [declared] if isinstance(declared, str) else as_list(declared)
    return not types or any(
        _is_a(value, str(name).lower()) or (converted and _becomes(value, str(name).lower()))
        for name in types
    )


def _is_a(value: Any, name: str) -> bool:
    if name in ("integer", "number"):
        whole = not isinstance(value, float) or value.is_integer()
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        return number and (name == "number" or whole)
    kinds: dict[str, type[Any] | tuple[type[Any], ...]] = {
        "string": str,
        "boolean": bool,
        "object": dict,
        "array": list,
        "null": type(None),
    }
    return name not in kinds or isinstance(value, kinds[name])


def _becomes(value: Any, name: str) -> bool:
    """Whether Pydantic would make ``value`` one of the type ``name``, or could: a string can
    be a date, which takes a number."""
    if name == "string":
        return isinstance(value, (int, float))
    if name == "boolean":
        return value.lower() in _BOOLEAN_TEXTS if isinstance(value, str) else value in (0, 1)
    if name not in ("integer", "number"):
        return False
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return False
        # An integer too long for a float is infinite as one, and has digits.
        long = math.isinf(number) and any(c.isdigit() for c in value)
        return name == "number" or number.is_integer() or long
    return isinstance(value, bool)


def _names(args: dict[str, Any]) -> str:
    return ", ".join(f"'{name}'" for name in args)


def _distinct(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for n, c in enumerate(calls) if not any(_same(c, other) for other in calls[:n])]


def _options(readings: list[dict[str, Any]], value: Any) -> str:
    single = sorted({f"'{name}'" for r in readings if not _same(r, value) for name in r})
    named = ["the named arguments"] if any(_same(r, value) for r in readings) else []
    return " or ".join([*single, *named])


def _same(one: Any, other: Any) -> bool:
    """Equal as JSON: in Python, True is 1."""
    return json.dumps(one, sort_keys=True) == json.dumps(other, sort_keys=True)


def _parsed(raw: Any) -> Any:
    try:
        return json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return raw
