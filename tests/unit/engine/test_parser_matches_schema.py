"""I29: where a spec takes `matches_schema`, and what the test keeps of it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from highbar.domain.models import Expect
from highbar.engine.parser import parse_spec
from highbar.engine.schema import SpecError
from tests.unit.engine.test_parser_matchers import _spec_with_expect

SCHEMA = {"type": "object", "required": ["id"]}
INLINE = "{type: object, required: [id]}"


def _expect(tmp_path: Path, expect: str) -> Expect:
    found = parse_spec(_spec_with_expect(tmp_path, expect)).suites[0].tests[0].expect
    assert found is not None
    return found


def _refusal(tmp_path: Path, expect: str) -> str:
    with pytest.raises(SpecError) as refused:
        parse_spec(_spec_with_expect(tmp_path, expect))
    message = str(refused.value)
    assert "\n" not in message
    return message


def _call(fields: str) -> str:
    return f"{{function_calls: [{{name: search, {fields}}}]}}"


@pytest.fixture
def order_json(tmp_path: Path) -> Path:
    path = tmp_path / "order.json"
    path.write_text(json.dumps(SCHEMA), encoding="utf-8")
    return path


@pytest.mark.parametrize("from_file", [False, True], ids=["inline", "file"])
def test_i29_every_place_keeps_the_schema_it_read(
    tmp_path: Path, order_json: Path, from_file: bool
) -> None:
    schema = str(order_json) if from_file else INLINE
    matcher = f"{{matches_schema: {schema}}}"
    expect = _expect(
        tmp_path,
        f"{{response: {matcher}, function_calls: ["
        f"{{name: a, params: {{filter: {matcher}, page: 1}}, "
        f"result: {{rows: {{all: {matcher}}}, one: {{two: {matcher}}}}}}}, "
        f"{{name: b, returns: {matcher}}}, "
        f"{{name: c, returns: {{not_contains: {{order: {matcher}}}}}}}]}}",
    )

    read = {"matches_schema": SCHEMA}
    assert expect.response is not None and expect.response.matcher == read
    a, b, c = expect.function_calls or []
    assert a.params == {"filter": read, "page": 1}
    assert a.result == {"rows": {"all": read}, "one": {"two": read}}
    assert b.returns == read
    assert c.returns == {"not_contains": {"order": read}}


def test_i29_the_operand_of_equals_stays_as_written(tmp_path: Path) -> None:
    expect = _expect(tmp_path, _call("params: {filter: {equals: {matches_schema: gone.json}}}"))

    (call,) = expect.function_calls or []
    assert call.params == {"filter": {"equals": {"matches_schema": "gone.json"}}}


@pytest.mark.parametrize(
    "expect",
    [
        "{response: {matches_schema: {type: object, requred: [id]}}}",
        _call("params: {filter: {matches_schema: {type: object, requred: [id]}}}"),
        _call("result: {rows: {any: {matches_schema: {type: object, requred: [id]}}}}"),
        _call("returns: {matches_schema: {type: object, requred: [id]}}"),
    ],
    ids=["response", "params", "result", "returns"],
)
def test_i29_a_bad_schema_is_refused_in_every_place(tmp_path: Path, expect: str) -> None:
    message = _refusal(tmp_path, expect)

    assert "matches_schema: 'requred' is not a JSON Schema 2020-12 keyword" in message


def test_i29_an_error_is_text_and_has_no_schema(tmp_path: Path) -> None:
    message = _refusal(tmp_path, _call(f"error: {{matches_schema: {INLINE}}}"))

    assert "error: 'matches_schema' does not apply to an error, which is text" in message
    # The matcher works in `response` too.
    assert "only in the values of params and result" not in message


def test_i29_the_name_of_a_model_has_no_schema(tmp_path: Path) -> None:
    message = _refusal(tmp_path, f"{{llm: {{model: {{matches_schema: {INLINE}}}}}}}")

    assert "llm.model: unknown matcher 'matches_schema'" in message


@pytest.mark.parametrize("field", ["params", "result"])
def test_i29_not_the_whole_of_params_or_result(tmp_path: Path, field: str) -> None:
    message = _refusal(tmp_path, _call(f"{field}: {{matches_schema: {INLINE}}}"))

    assert f"{field}: 'matches_schema' checks one value, not the whole of {field}" in message
    assert ("returns" in message) is (field == "result")


@pytest.mark.parametrize("key", ["match_schema", "matches_schemas", "matchs_schema"])
@pytest.mark.parametrize(
    "place", ["{{response: {}}}", "params", "nested"], ids=["response", "params", "nested"]
)
def test_i29_the_likely_slips_name_it(tmp_path: Path, place: str, key: str) -> None:
    matcher = f"{{{key}: {INLINE}}}"
    if place == "params":
        expect = _call(f"params: {{filter: {matcher}}}")
    elif place == "nested":
        expect = _call(f"params: {{filter: {{where: {matcher}}}}}")
    else:
        expect = place.format(matcher)

    message = _refusal(tmp_path, expect)

    assert f"'{key}' — did you mean 'matches_schema'?" in message


@pytest.mark.parametrize("key", ["not_matches_schema", "not_match_schema"])
def test_i29_there_is_no_negative_and_none_is_suggested(tmp_path: Path, key: str) -> None:
    matcher = f"{{{key}: {INLINE}}}"

    for expect in (f"{{response: {matcher}}}", _call(f"params: {{filter: {matcher}}}")):
        message = _refusal(tmp_path, expect)
        assert f"'{key}'" in message
        assert "did you mean" not in message
        assert "matches_schema, " in message.split(key, 1)[1]  # in the list of what there is


@pytest.mark.parametrize("key", ["schema", "json_schema", "response_format"])
def test_i29_argument_names_that_look_like_it_stay_literal(tmp_path: Path, key: str) -> None:
    expect = _expect(tmp_path, _call(f"params: {{options: {{{key}: {INLINE}}}}}"))

    (call,) = expect.function_calls or []
    assert call.params == {"options": {key: SCHEMA}}


@pytest.mark.parametrize("place", ["response", "params"])
@pytest.mark.parametrize(
    ("schema", "said"),
    [
        ("{type: object, properties: {1: {type: string}}}", "the key 1 is not text (quote it)"),
        ('{const: "{{message}}"}', "templates are only resolved in triggers"),
        ('"{{message}}.json"', "templates are only resolved in triggers"),
    ],
    ids=["key", "template", "template path"],
)
def test_i29_what_no_expected_value_takes(
    tmp_path: Path, place: str, schema: str, said: str
) -> None:
    matcher = f"{{matches_schema: {schema}}}"
    expect = (
        f"{{response: {matcher}}}" if place == "response" else _call(f"params: {{f: {matcher}}}")
    )

    assert said in _refusal(tmp_path, expect)


def test_i29_a_property_may_have_the_name_of_a_matcher(tmp_path: Path) -> None:
    # The matchers of a spec are checked as typed, and a schema has none.
    schema = "{type: object, properties: {not_contains: {type: number, maximum: 10.00}}}"

    expect = _expect(tmp_path, _call(f"params: {{filter: {{matches_schema: {schema}}}}}"))

    (call,) = expect.function_calls or []
    assert call.params is not None
    assert call.params["filter"]["matches_schema"]["properties"]["not_contains"]["maximum"] == 10


def _hash(spec: str) -> str:
    return parse_spec(spec).suites[0].tests[0].definition_sha256


@pytest.mark.parametrize("place", ["response", "params"])
def test_i29_another_schema_in_the_file_is_another_definition(
    tmp_path: Path, order_json: Path, place: str
) -> None:
    matcher = f"{{matches_schema: {order_json}}}"
    expect = (
        f"{{response: {matcher}}}" if place == "response" else _call(f"params: {{f: {matcher}}}")
    )
    spec = _spec_with_expect(tmp_path, expect)
    before = _hash(spec)

    assert _hash(spec) == before
    changed: dict[str, Any] = {**SCHEMA, "required": ["id", "total"]}
    order_json.write_text(json.dumps(changed), encoding="utf-8")

    assert _hash(spec) != before
