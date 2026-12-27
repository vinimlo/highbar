"""`matches_schema`: a value checked against a JSON Schema, draft 2020-12 (I29).

The draft lets a schema hold on what its author did not mean: an unknown keyword is
skipped, `required` holds on any value that is not an object, and an unknown `format`
holds on everything. Each of those is a green that verified nothing, so a schema is
refused when the spec loads if the draft would skip a keyword in it, if a keyword reads a
type the schema does not ask for, or if no value could fail the whole.

jsonschema is imported by the functions here, and only a spec that uses the matcher
calls them.
"""

from __future__ import annotations

import difflib
import json
import os
from collections.abc import Callable, Mapping
from typing import Any, cast

from highbar._narrow import as_dict, as_list
from highbar.engine.secrets import ELLIPSIS

SCHEMA_KEY = "matches_schema"
DRAFT = "https://json-schema.org/draft/2020-12/schema"

# Where a keyword holds a schema, and whether that schema reads the same value as the one
# around it (`allOf`) or another one, inside that value (`items`).
_SAME_VALUE = frozenset(
    {"allOf", "anyOf", "oneOf", "not", "if", "then", "else", "dependentSchemas"}
)
_HOLDS_ONE = frozenset(
    {"additionalProperties", "propertyNames", "unevaluatedProperties", "items", "contains",
     "unevaluatedItems", "not", "if", "then", "else", "contentSchema"}
)  # fmt: skip
_HOLDS_A_LIST = frozenset({"allOf", "anyOf", "oneOf", "prefixItems"})
_HOLDS_NAMES = frozenset({"properties", "patternProperties", "$defs", "dependentSchemas"})

# The keywords that read one type of value, and hold on every other.
_READS: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(
        ("required", "properties", "additionalProperties", "patternProperties", "propertyNames",
         "minProperties", "maxProperties", "dependentRequired", "dependentSchemas",
         "unevaluatedProperties"),
        ("object",),
    ),
    **dict.fromkeys(
        ("items", "prefixItems", "contains", "minContains", "maxContains", "minItems", "maxItems",
         "uniqueItems", "unevaluatedItems"),
        ("array",),
    ),
    **dict.fromkeys(("minLength", "maxLength", "pattern", "format"), ("string",)),
    **dict.fromkeys(
        ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"),
        ("number", "integer"),
    ),
}  # fmt: skip
# The keywords the draft skips when none of these is next to them.
_WITH = {
    "then": ("if",),
    "else": ("if",),
    "if": ("then", "else"),
    "minContains": ("contains",),
    "maxContains": ("contains",),
}
_REFS = frozenset({"$ref", "$dynamicRef"})
# They describe a value and refuse none.
_NOTES = frozenset(
    {"$schema", "$id", "$anchor", "$dynamicAnchor", "$vocabulary", "$comment", "$defs", "title",
     "description", "default", "examples", "deprecated", "readOnly", "writeOnly",
     "contentEncoding", "contentMediaType", "contentSchema"}
)  # fmt: skip
_KEYWORDS = _NOTES | _REFS | _SAME_VALUE | _READS.keys() | {"type", "enum", "const"}
_TYPES = ("array", "boolean", "integer", "null", "number", "object", "string")
# Keywords of other drafts and of OpenAPI, which this draft skips, and what says it now.
_ELSEWHERE = {
    "definitions": "$defs",
    "dependencies": "dependentRequired or dependentSchemas",
    "additionalItems": "prefixItems, and items for the rest",
    "nullable": 'type: [string, "null"]',
}
# The author's own keys, as in the rest of a spec.
_EXTENSION = "x-"
# How much of a value a message quotes, and how long the reason may be.
_VALUE_LIMIT = 80
_REASON_LIMIT = 300


def read_schema(operand: Any, where: str) -> dict[str, Any]:
    """The schema ``operand`` is, or the one in the ``.json`` file it names.

    Raises ``ValueError``, saying where, for a schema a wrong value could fit.
    """
    place = where
    if isinstance(operand, str) and operand.endswith(".json"):
        place = f"{where}: {operand}"
        operand = _read_file(operand, place)
    if operand is True:
        operand = {}  # the same schema, in one word
    schema = as_dict(operand)
    if schema is None:
        raise ValueError(
            f"{place}: '{SCHEMA_KEY}' needs a JSON Schema, or the path of a .json file, "
            f"got {_cut(repr(operand), _VALUE_LIMIT)}"
        )
    try:
        _Reader(place, inline=place == where).check(schema)
    except RecursionError:
        raise ValueError(
            f"{place}: the schema is too deep, or a $ref in it only leads back to itself"
        ) from None
    return schema


def misfit(schema: dict[str, Any], value: Any) -> str | None:
    """Why ``value`` does not fit, to follow "the schema", or ``None`` when it does.

    The first error, and how many more there are: `` at items[0].id: 'x' is not of type
    'integer' (and 1 more)``.
    """
    try:
        errors = list(_validator(schema).iter_errors(value))
    except (RecursionError, ArithmeticError):
        # Nested deeper than Python goes, or a number no float holds.
        return ": it could not be checked (too many levels, or a number too large)"
    if not errors:
        return None
    path = _shown_path(errors[0].absolute_path)
    more = f" (and {len(errors) - 1} more)" if len(errors) > 1 else ""
    return f"{' at ' + path if path else ''}: {_reason(errors[0])}{more}"


def parse_json(text: str) -> Any:
    """The value a whole text is, as JSON. ``ValueError`` when it is not JSON.

    Python also reads ``NaN`` and ``Infinity``, which are not.
    """
    try:
        return json.loads(text, parse_constant=_refuse_constant)
    except RecursionError:
        raise ValueError("it is nested too deep") from None


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _validator(schema: dict[str, Any]) -> Any:
    import jsonschema
    import referencing

    draft = cast("Any", jsonschema.Draft202012Validator)
    # A registry of its own: the default one can fetch.
    registry = cast("Any", referencing).Registry()
    return draft(schema, format_checker=draft.FORMAT_CHECKER, registry=registry)


def _read_file(path: str, place: str) -> Any:
    def once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        found: dict[str, Any] = {}
        for key, value in pairs:
            if key in found:
                raise ValueError(f"duplicate key '{key}' (JSON would keep only the last)")
            found[key] = value
        return found

    try:
        with open(path, encoding="utf-8") as file:
            text = file.read()
    except FileNotFoundError:
        hint = "" if os.path.isabs(path) else " (a relative path starts where highbar runs)"
        raise ValueError(f"{place}: no such file: {os.path.abspath(path)}{hint}") from None
    except UnicodeDecodeError as e:
        raise ValueError(f"{place}: cannot read: not UTF-8 text (byte {e.start})") from None
    except OSError as e:
        raise ValueError(f"{place}: cannot read: {e.strerror or e}") from None
    try:
        return json.loads(text, parse_constant=_refuse_constant, object_pairs_hook=once)
    except json.JSONDecodeError as e:
        raise ValueError(f"{place}: is not JSON: {e}") from None
    except ValueError as e:
        raise ValueError(f"{place}: {e}") from None
    except RecursionError:
        raise ValueError(f"{place}: is nested too deep") from None


class _Reader:
    """Refuses a schema with a keyword that is skipped or reads another type, and one that
    no value could fail."""

    def __init__(self, place: str, *, inline: bool) -> None:
        self._place = place
        self._inline = inline
        self._targets: set[int] = set()  # what a $ref led to, checked once

    def check(self, schema: dict[str, Any]) -> None:
        import referencing
        from referencing.jsonschema import DRAFT202012

        self._check_draft(schema, ())
        try:
            json.dumps(schema, allow_nan=False)
        except (TypeError, ValueError) as e:
            raise self._refused((), f"is not JSON: {e}") from None
        self._check_shape(schema, ())
        self._subresource: Callable[[Any], Any] = cast("Any", DRAFT202012).create_resource
        resolver = cast("Any", referencing).Registry().resolver_with_root(self._subresource(schema))
        self._walk(schema, resolver, (), above=())
        if self._holds_on_all(schema, resolver):
            raise self._refused(
                (),
                "the schema checks nothing, so every value fits it; say what the value must be, "
                "such as {type: object, required: [id]}",
            )

    def _refused(self, path: tuple[Any, ...], problem: str) -> ValueError:
        at = _shown_path(path)
        if not at:
            return ValueError(f"{self._place}: {problem}")
        joint = "" if self._inline and at.startswith("[") else "." if self._inline else ": "
        return ValueError(f"{self._place}{joint}{at}: {problem}")

    def _check_draft(self, schema: dict[str, Any], path: tuple[Any, ...]) -> None:
        draft = schema.get("$schema", DRAFT)
        if draft not in (DRAFT, f"{DRAFT}#"):
            raise self._refused(
                path, f"$schema is {draft!r}, and highbar checks JSON Schema 2020-12 ({DRAFT})"
            )

    def _check_shape(self, schema: dict[str, Any], path: tuple[Any, ...]) -> None:
        """What the library checks of a schema: the values of the keywords it knows."""
        import jsonschema

        self._check_types(schema, path)
        try:
            cast("Any", jsonschema.Draft202012Validator).check_schema(schema)
        except jsonschema.SchemaError as e:
            raise self._refused((*path, *e.absolute_path), _reason(e)) from None

    def _check_types(self, schema: dict[str, Any], path: tuple[Any, ...]) -> None:
        """Said here because `check_schema` says "not valid under any of the given schemas"."""
        named = schema.get("type", "object")
        for name in as_list(named) or [named]:
            if name in _TYPES:
                continue
            if name is None:
                problem = 'type null needs quotes: "null"'
            else:
                close = difflib.get_close_matches(str(name), _TYPES, n=1, cutoff=0.6)
                hint = f"did you mean '{close[0]}'?" if close else f"use {', '.join(_TYPES)}"
                problem = f"type {name!r} is not a JSON Schema type — {hint}"
            raise self._refused(path, problem)
        for at, inner, _ in _inside(schema):
            if (mapping := as_dict(inner)) is not None:
                self._check_types(mapping, (*path, *at))

    def _walk(
        self, schema: dict[str, Any], resolver: Any, path: tuple[Any, ...], above: tuple[str, ...]
    ) -> None:
        """``above``: the types of the schema around this one, when it reads the same value."""
        self._check_draft(schema, path)
        try:
            resolver = resolver.in_subresource(self._subresource(schema))
        except ValueError as e:
            raise self._refused(path, f"$id '{schema.get('$id')}' is not an address: {e}") from None
        named = schema.get("type")
        types = above if named is None else tuple(as_list(named) or [named])
        for key, value in schema.items():
            if key.startswith(_EXTENSION):
                continue
            if key not in _KEYWORDS:
                raise self._refused(path, _unknown(key))
            reads = _READS.get(key)
            if reads is not None and not set(reads) & set(types):
                raise self._refused(path, _needs_type(key, reads, types))
            if key in _WITH and not schema.keys() & set(_WITH[key]):
                raise self._refused(path, f"'{key}' does nothing without {' or '.join(_WITH[key])}")
            if key == "format":
                self._check_format(value, path)
            if key in _REFS:
                self._follow(value, resolver, path)
        for at, inner, same in _inside(schema):
            if (mapping := as_dict(inner)) is not None:
                self._walk(mapping, resolver, (*path, *at), above=types if same else ())

    def _check_format(self, name: str, path: tuple[Any, ...]) -> None:
        import jsonschema

        checker = cast("Any", jsonschema.Draft202012Validator).FORMAT_CHECKER
        known = cast("Mapping[str, Any]", checker.checkers)
        if name not in known:
            raise self._refused(
                path,
                f"nothing here checks format '{name}', so any text would fit; the formats checked "
                f"are {', '.join(sorted(known))}, and pattern takes a regular expression",
            )

    def _follow(self, ref: str, resolver: Any, path: tuple[Any, ...]) -> None:
        """The schema a $ref leads to is held to the same rules, wherever it is."""
        resolved = self._resolve(ref, resolver, path)
        target = as_dict(resolved.contents)
        if target is None:
            if isinstance(resolved.contents, bool):
                return
            raise self._refused(path, f"what $ref '{ref}' points to is not a schema")
        if id(target) not in self._targets:
            self._targets.add(id(target))
            # A part outside $defs is no schema to the library until a $ref names it.
            self._check_shape(target, (*path, "$ref"))
            self._walk(target, resolved.resolver, (*path, "$ref"), above=())

    def _resolve(self, ref: str, resolver: Any, path: tuple[Any, ...]) -> Any:
        from referencing.exceptions import Unresolvable

        nowhere = (Unresolvable, LookupError, TypeError, ValueError)
        if not ref.startswith("#"):
            raise self._refused(
                path,
                f"$ref '{ref}' points out of the schema, and nothing is fetched; put what it "
                "names in $defs and write #/$defs/name",
            )
        try:
            return resolver.lookup(ref)
        except nowhere:
            raise self._refused(path, f"$ref '{ref}' points to nothing in the schema") from None

    def _holds_on_all(self, schema: Any, resolver: Any) -> bool:
        """Whether no value could fail the schema: `{}`, a title alone, `anyOf` with a `{}`,
        every type there is."""
        if isinstance(schema, bool):
            return schema
        resolver = resolver.in_subresource(self._subresource(schema))
        for key, value in schema.items():
            if key in _NOTES or key == "if" or key.startswith(_EXTENSION):
                continue
            if key in _REFS:
                resolved = self._resolve(value, resolver, ())
                holds = self._holds_on_all(resolved.contents, resolved.resolver)
            elif key in ("then", "else"):
                holds = self._holds_on_all(value, resolver)
            elif key == "allOf":
                holds = all(self._holds_on_all(one, resolver) for one in value)
            elif key == "anyOf":
                holds = any(self._holds_on_all(one, resolver) for one in value)
            elif key == "oneOf":
                holds = len(value) == 1 and self._holds_on_all(value[0], resolver)
            elif key == "type":
                # Every integer is a number too.
                named = {value} if isinstance(value, str) else {*value}
                holds = named | {"integer"} >= {*_TYPES}
            else:
                holds = False
            if not holds:
                return False
        return True


def _inside(schema: dict[str, Any]) -> list[tuple[tuple[Any, ...], Any, bool]]:
    """The schemas a schema holds: where, which, and whether each reads the same value."""
    found: list[tuple[tuple[Any, ...], Any, bool]] = []
    for key, value in schema.items():
        same = key in _SAME_VALUE
        if key in _HOLDS_ONE:
            found.append(((key,), value, same))
        elif key in _HOLDS_A_LIST:
            found += [((key, i), one, same) for i, one in enumerate(as_list(value) or [])]
        elif key in _HOLDS_NAMES:
            found += [((key, name), one, same) for name, one in (as_dict(value) or {}).items()]
    return found


def _unknown(key: str) -> str:
    problem = f"'{key}' is not a JSON Schema 2020-12 keyword, and would be skipped"
    if key in _ELSEWHERE:
        return f"{problem}; write {_ELSEWHERE[key]}"
    close = difflib.get_close_matches(key, sorted(_KEYWORDS), n=1, cutoff=0.6)
    if close:
        return f"{problem} — did you mean '{close[0]}'?"
    return f"{problem} (a key of your own starts with x-)"


def _needs_type(key: str, reads: tuple[str, ...], types: tuple[str, ...]) -> str:
    article = "an" if reads[0][0] in "ao" else "a"
    has = f", and the type here is {' or '.join(types)}" if types else ""
    return (
        f"'{key}' only checks {article} {reads[0]} and holds on any other value{has}; "
        f"add type: {' or '.join(reads)} next to it"
    )


def _shown_path(path: Any) -> str:
    """``items[0].id``, with a name that is not a plain one in quotes: ``items['a b']``."""
    shown = ""
    for part in path:
        name = str(part)
        if isinstance(part, int):
            shown += f"[{part}]"
        elif name.replace("$", "_").replace("-", "_").isidentifier():
            shown += f".{name}" if shown else name
        else:
            shown += f"[{_cut(repr(name), _VALUE_LIMIT)}]"
    return shown


def _reason(error: Any) -> str:
    """The library's message, with a long value cut where it is quoted: it comes first, and
    what is wrong with it after."""
    message, value = str(error.message), repr(error.instance)
    if len(value) > _VALUE_LIMIT:
        message = message.replace(value, _cut(value, _VALUE_LIMIT))
    return _cut(" ".join(message.split()), _REASON_LIMIT)


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + ELLIPSIS
