"""I29: what a JSON Schema has to be before a value is checked against it, and the check.

jsonschema's own `check_schema` accepts every schema refused here but the malformed ones,
and a wrong value fits most of them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from highbar.assertions._match import value_match
from highbar.assertions.schema import misfit, parse_json, read_schema

DRAFT = "https://json-schema.org/draft/2020-12/schema"
ORDER: dict[str, Any] = {
    "type": "object",
    "required": ["id", "items"],
    "properties": {
        "id": {"type": "integer"},
        "items": {"type": "array", "items": {"$ref": "#/$defs/item"}},
    },
    "$defs": {
        "item": {"type": "object", "required": ["id"], "properties": {"id": {"type": "integer"}}}
    },
}


def _refusal(operand: Any) -> str:
    with pytest.raises(ValueError) as refused:
        read_schema(operand, "response.matches_schema")
    message = str(refused.value)
    assert message.startswith("response.matches_schema")
    assert "\n" not in message
    return message


def _nested(trap: dict[str, Any]) -> list[Any]:
    """The same trap one level down, in each keyword that holds a schema."""
    inside: list[tuple[str, dict[str, Any]]] = [
        ("properties", {"type": "object", "properties": {"a": trap}}),
        ("patternProperties", {"type": "object", "patternProperties": {"^a": trap}}),
        ("additionalProperties", {"type": "object", "additionalProperties": trap}),
        ("items", {"type": "array", "items": trap}),
        ("prefixItems", {"type": "array", "prefixItems": [{"type": "string"}, trap]}),
        ("contains", {"type": "array", "contains": trap}),
        ("$defs", {"type": "object", "$defs": {"a": trap}}),
        ("anyOf", {"anyOf": [{"type": "string"}, trap]}),
        ("oneOf", {"oneOf": [{"type": "string"}, trap]}),
        ("allOf", {"allOf": [{"type": "object"}, trap]}),
        ("not", {"not": trap}),
        ("then", {"if": {"type": "object"}, "then": trap}),
        ("allOf in a property", {"type": "object", "properties": {"a": {"allOf": [trap]}}}),
    ]
    return [pytest.param(schema, id=name) for name, schema in inside]


class TestRefusedAtLoad:
    def test_i29_a_misspelled_keyword(self) -> None:
        message = _refusal({"type": "object", "requred": ["id"]})

        assert "'requred' is not a JSON Schema 2020-12 keyword" in message
        assert "did you mean 'required'?" in message

    @pytest.mark.parametrize("schema", _nested({"type": "object", "requred": ["id"]}))
    def test_i29_a_misspelled_keyword_one_level_down(self, schema: dict[str, Any]) -> None:
        assert "did you mean 'required'?" in _refusal(schema)

    def test_i29_the_message_says_where_in_the_schema(self) -> None:
        schema = {"type": "array", "items": {"type": "object", "requred": ["id"]}}

        assert _refusal(schema).startswith("response.matches_schema.items: 'requred'")

    @pytest.mark.parametrize(
        ("old", "new"),
        [
            ("definitions", "$defs"),
            ("dependencies", "dependentRequired"),
            ("additionalItems", "prefixItems"),
            ("nullable", 'type: [string, "null"]'),
        ],
    )
    def test_i29_a_keyword_of_another_draft_names_the_one_to_use(self, old: str, new: str) -> None:
        message = _refusal({"type": "object", old: {}})

        assert f"'{old}' is not a JSON Schema 2020-12 keyword" in message
        assert new in message

    def test_i29_names_and_literal_values_are_free(self) -> None:
        schema = {
            "type": "object",
            "properties": {"requred": {"type": "string"}, "kind": {"const": {"requred": 1}}},
            "patternProperties": {"^typo": {"enum": [{"requred": 1}]}},
            "$defs": {"requred": {"type": "string"}},
            "default": {"requred": 1},
            "examples": [{"requred": 1}],
            "x-owner": "sales",
        }

        assert read_schema(schema, "w") == schema

    @pytest.mark.parametrize(
        "schema",
        [
            {},
            True,
            {"title": "Order", "description": "An order"},
            {"$schema": DRAFT, "$defs": {"a": {"type": "string"}}},
            {"allOf": [{}, {"title": "x"}]},
            {"anyOf": [{"type": "string"}, {}]},
            {"$ref": "#/$defs/any", "$defs": {"any": {}}},
            {"contentMediaType": "application/json"},
        ],
        ids=str,
    )
    def test_i29_a_schema_that_checks_nothing(self, schema: Any) -> None:
        assert "checks nothing" in _refusal(schema)

    @pytest.mark.parametrize("without", ["", "integer"], ids=["all", "number covers integer"])
    def test_i29_every_type_there_is_checks_nothing(self, without: str) -> None:
        every = ["array", "boolean", "integer", "null", "number", "object", "string"]
        types = [name for name in every if name != without]

        assert "checks nothing" in _refusal({"type": types})
        # One type less, or a keyword next to them, is a check.
        assert read_schema({"type": types[1:]}, "w") == {"type": types[1:]}
        assert read_schema({"type": types, "required": ["id"]}, "w")["type"] == types

    def test_i29_a_choice_of_one_schema_that_checks_nothing(self) -> None:
        assert "checks nothing" in _refusal({"oneOf": [{}]})
        # With another next to it, what fits both is refused.
        assert misfit(read_schema({"oneOf": [{}, {"type": "string"}]}, "w"), "a") is not None

    @pytest.mark.parametrize(
        ("keyword", "value", "type_"),
        [
            ("required", ["id"], "object"),
            ("properties", {"id": {"type": "string"}}, "object"),
            ("additionalProperties", False, "object"),
            ("items", {"type": "string"}, "array"),
            ("minItems", 1, "array"),
            ("uniqueItems", True, "array"),
            ("patternProperties", {"^a": {"type": "string"}}, "object"),
            ("dependentRequired", {"a": ["b"]}, "object"),
            ("minimum", 18, "number"),
            ("exclusiveMaximum", 18, "number"),
            ("multipleOf", 2, "number"),
            ("maxLength", 3, "string"),
            ("pattern", "^a", "string"),
            ("format", "date", "string"),
        ],
    )
    def test_i29_a_keyword_that_holds_on_any_other_type(
        self, keyword: str, value: Any, type_: str
    ) -> None:
        message = _refusal({"title": "x", keyword: value})

        assert f"'{keyword}' " in message
        assert f"type: {type_}" in message

    @pytest.mark.parametrize("schema", _nested({"required": ["id"]}))
    def test_i29_the_missing_type_one_level_down(self, schema: dict[str, Any]) -> None:
        assert "add type: object" in _refusal(schema)

    @pytest.mark.parametrize(
        ("schema", "needs"),
        [
            ({"type": "string", "required": ["id"]}, "object"),
            ({"type": "string", "minimum": 1}, "number"),
            ({"type": ["string", "null"], "items": {"type": "string"}}, "array"),
            # The type of a branch is no type of what is outside the branch.
            ({"allOf": [{"type": "object"}], "required": ["id"]}, "object"),
            # And a branch that says another type is held to its own.
            (
                {
                    "type": ["object", "string"],
                    "then": {"type": "string", "required": ["id"]},
                    "if": {"type": "string"},
                },
                "object",
            ),
            # What a $ref leads to is read from other places too.
            (
                {"type": "object", "$ref": "#/$defs/a", "$defs": {"a": {"required": ["id"]}}},
                "object",
            ),
        ],
        ids=["string", "number", "list", "outside a branch", "inside a branch", "ref"],
    )
    def test_i29_a_type_that_is_not_the_one_the_keyword_reads(
        self, schema: dict[str, Any], needs: str
    ) -> None:
        assert f"add type: {needs}" in _refusal(schema)

    def test_i29_a_number_that_arrives_as_a_text_is_caught(self) -> None:
        age: dict[str, Any] = {"minimum": 18}
        person = {"type": "object", "required": ["age"], "properties": {"age": age}}
        assert _refusal(person).startswith("response.matches_schema.properties.age: 'minimum'")

        age["type"] = "integer"
        read = read_schema(person, "w")

        assert misfit(read, {"age": 20}) is None
        assert misfit(read, {"age": "12"}) is not None
        assert misfit(read, {"age": 12}) is not None

    @pytest.mark.parametrize("keyword", ["allOf", "anyOf", "oneOf", "not", "dependentSchemas"])
    def test_i29_a_keyword_that_reads_the_same_value_has_the_type_above_it(
        self, keyword: str
    ) -> None:
        inner: Any = {"required": ["id"]}
        if keyword == "dependentSchemas":
            inner = {"paid": {"allOf": [inner]}}
        elif keyword != "not":
            inner = [inner]
        schema = {"type": "object", keyword: inner}

        assert read_schema(schema, "w") == schema

    def test_i29_if_and_then_do_not_repeat_the_type(self) -> None:
        schema = {
            "type": "object",
            "required": ["status"],
            "if": {"properties": {"status": {"const": "shipped"}}},
            "then": {"required": ["tracking"]},
            "else": {"required": ["reason"]},
        }
        read = read_schema(schema, "w")

        assert misfit(read, {"status": "shipped", "tracking": "A1"}) is None
        assert misfit(read, {"status": "shipped"}) is not None
        assert misfit(read, {"status": "late", "reason": "rain"}) is None

    @pytest.mark.parametrize("type_", ["object", ["object", "null"]], ids=str)
    def test_i29_a_list_of_types_counts(self, type_: Any) -> None:
        schema = {"type": type_, "required": ["id"]}

        assert read_schema(schema, "w") == schema

    def test_i29_integer_is_a_number(self) -> None:
        schema = {"type": "integer", "minimum": 1}

        assert read_schema(schema, "w") == schema

    @pytest.mark.parametrize("name", ["date-tyme", "phone"])
    def test_i29_a_format_nothing_checks(self, name: str) -> None:
        message = _refusal({"type": "string", "format": name})

        assert f"format '{name}'" in message
        assert "date" in message and "uuid" in message

    @pytest.mark.parametrize(
        "ref", ["https://example.com/a.json", "other.json", "other.json#/$defs/a", DRAFT, ""]
    )
    def test_i29_a_ref_out_of_the_schema(self, ref: str) -> None:
        message = _refusal({"$ref": ref})

        assert f"$ref '{ref}' " in message
        assert "nothing is fetched" in message

    @pytest.mark.parametrize("ref", ["#/$defs/nope", "#nope", "#/$defs/order/nope"])
    def test_i29_a_ref_to_a_name_that_does_not_exist(self, ref: str) -> None:
        schema = {"type": "array", "items": {"$ref": ref}, "$defs": {"order": {"type": "string"}}}

        assert f"$ref '{ref}' points to nothing in the schema" in _refusal(schema)

    @pytest.mark.parametrize("ref", ["#/allOf/x", "#/minLength/x", "#/allOf/7", "#/%zz"])
    def test_i29_a_ref_that_leads_nowhere_says_where_it_is(self, ref: str) -> None:
        schema = {"type": "string", "minLength": 1, "allOf": [{"$ref": ref}]}

        assert _refusal(schema).startswith(f"response.matches_schema.allOf[0]: $ref '{ref}'")

    def test_i29_an_id_that_is_no_address_says_where_it_is(self) -> None:
        assert "$id 'http://[bad' " in _refusal({"$id": "http://[bad", "type": "object"})

    @pytest.mark.parametrize(
        ("key", "value", "needs"),
        [
            ("then", {"required": ["id"]}, "if"),
            ("else", {"required": ["id"]}, "if"),
            ("if", {"required": ["id"]}, "then or else"),
            ("minContains", 2, "contains"),
            ("maxContains", 2, "contains"),
        ],
    )
    def test_i29_a_keyword_that_does_nothing_without_another(
        self, key: str, value: Any, needs: str
    ) -> None:
        # The draft skips it, as it skips a keyword it does not know.
        message = _refusal({"type": ["object", "array"], key: value})

        assert f"'{key}' does nothing without {needs}" in message

    def test_i29_a_ref_to_a_place_that_is_not_a_schema_is_checked_as_one(self) -> None:
        # Its target is read as a schema wherever it is, and this one checks nothing.
        schema = {"$ref": "#/x-parts/order", "x-parts": {"order": {"requred": ["id"]}}}

        assert "did you mean 'required'?" in _refusal(schema)
        assert "is not a schema" in _refusal(
            {"$ref": "#/required", "required": ["a"], "type": "object"}
        )

    @pytest.mark.parametrize(
        ("part", "said"),
        [
            ({"type": "objct"}, "did you mean 'object'?"),
            ({"type": "string", "pattern": "("}, "$ref.pattern: '(' is not a 'regex'"),
            ({"type": "object", "properties": 5}, "$ref.properties: 5 is not of type 'object'"),
        ],
        ids=["type", "regex", "shape"],
    )
    def test_i29_a_malformed_part_outside_defs_is_refused_too(self, part: Any, said: str) -> None:
        assert said in _refusal({"$ref": "#/x-part", "x-part": part})

    def test_i29_the_type_beside_a_ref_is_not_the_one_of_what_it_names(self) -> None:
        schema = {"type": "object", "$ref": "#/x-part", "x-part": {"required": ["id"]}}

        assert "add type: object" in _refusal(schema)

    def test_i29_a_ref_that_only_leads_back_to_itself(self) -> None:
        assert "leads back to itself" in _refusal({"$ref": "#"})

    @pytest.mark.parametrize("ref", ["#/$defs/item", "#item"], ids=["pointer", "anchor"])
    def test_i29_a_ref_inside_the_schema_works(self, ref: str) -> None:
        item = {"$anchor": "item", "type": "object", "required": ["id"]}
        schema = read_schema({"type": "array", "items": {"$ref": ref}, "$defs": {"item": item}}, "")

        assert misfit(schema, [{"id": 1}]) is None
        assert misfit(schema, [{}]) is not None

    def test_i29_a_schema_that_holds_itself_works(self) -> None:
        tree = {
            "type": "object",
            "required": ["name"],
            "properties": {"children": {"type": "array", "items": {"$ref": "#"}}},
        }
        schema = read_schema(tree, "")

        assert misfit(schema, {"name": "a", "children": [{"name": "b"}]}) is None
        assert misfit(schema, {"name": "a", "children": [{}]}) is not None

    @pytest.mark.parametrize(
        "draft", ["http://json-schema.org/draft-07/schema#", "https://example.com/mine"]
    )
    def test_i29_another_draft(self, draft: str) -> None:
        message = _refusal({"$schema": draft, "type": "object"})

        assert draft in message
        assert DRAFT in message

    def test_i29_another_draft_inside_the_schema(self) -> None:
        part = {
            "$id": "https://example.com/part",
            "$schema": "http://json-schema.org/draft-07/schema#",
        }
        schema = {"type": "array", "items": {**part, "type": "string"}}

        assert _refusal(schema).startswith("response.matches_schema.items: $schema is")

    def test_i29_the_draft_it_reads_may_be_named(self) -> None:
        assert read_schema({"$schema": DRAFT, "type": "object"}, "w")["type"] == "object"

    @pytest.mark.parametrize(
        ("schema", "said"),
        [
            ({"type": "objct"}, "did you mean 'object'?"),
            ({"type": None}, '"null"'),
            ({"type": ["string", None]}, '"null"'),
            ({"type": "object", "required": "id"}, "required: 'id' is not of type 'array'"),
            ({"type": "string", "pattern": "("}, "pattern: '(' is not a 'regex'"),
            ({"type": "number", "maximum": float("inf")}, "is not JSON"),
        ],
        ids=str,
    )
    def test_i29_a_malformed_schema(self, schema: Any, said: str) -> None:
        assert said in _refusal(schema)

    @pytest.mark.parametrize("operand", [None, 1, [], False, "", "object", "order.yaml"], ids=str)
    def test_i29_an_operand_that_is_no_schema_and_no_file(self, operand: Any) -> None:
        assert "needs a JSON Schema, or the path of a .json file" in _refusal(operand)


class TestFile:
    def test_i29_the_path_gives_the_schema_in_the_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "order.json").write_text(json.dumps(ORDER), encoding="utf-8")
        monkeypatch.chdir(tmp_path)

        assert read_schema("order.json", "w") == ORDER
        assert read_schema(str(tmp_path / "order.json"), "w") == ORDER

    def test_i29_a_missing_file_says_where_it_was_looked_for(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)

        message = _refusal("schemas/order.json")

        assert str(Path.cwd() / "schemas" / "order.json") in message
        assert "a relative path starts where highbar runs" in message
        assert "relative path" not in _refusal(str(tmp_path / "gone.json"))

    @pytest.mark.parametrize(
        ("text", "said"),
        [
            ("type: object", "is not JSON"),
            ('{"type": "number", "maximum": NaN}', "is not JSON"),
            ('{"type": "object", "required": ["a"], "required": []}', "duplicate key 'required'"),
            ("[]", "needs a JSON Schema"),
            ("{}", "checks nothing"),
            ('{"type": "object", "requred": ["a"]}', "did you mean 'required'?"),
            ("[" * 100_000, "too deep"),
        ],
        ids=["yaml", "nan", "duplicate", "list", "empty", "typo", "deep"],
    )
    def test_i29_the_file_is_held_to_the_same_rules(
        self, tmp_path: Path, text: str, said: str
    ) -> None:
        path = tmp_path / "order.json"
        path.write_text(text, encoding="utf-8")

        message = _refusal(str(path))

        assert said in message
        assert "order.json" in message

    def test_i29_a_file_that_is_not_text(self, tmp_path: Path) -> None:
        path = tmp_path / "order.json"
        path.write_bytes(b"\xff\xfe\x00")

        assert "not UTF-8" in _refusal(str(path))
        (tmp_path / "folder.json").mkdir()
        assert "cannot read" in _refusal(str(tmp_path / "folder.json"))


class TestMisfit:
    def test_i29_the_right_value_fits(self) -> None:
        assert misfit(ORDER, {"id": 1, "items": [{"id": 2}]}) is None

    def test_i29_the_first_error_has_its_path_and_how_many_more(self) -> None:
        value = {"id": 1, "items": [{"id": "x"}, {}]}

        assert misfit(ORDER, value) == " at items[0].id: 'x' is not of type 'integer' (and 1 more)"
        assert misfit(ORDER, []) == ": [] is not of type 'object'"

    def test_i29_a_name_that_is_not_plain_is_quoted_in_the_path(self) -> None:
        schema = {
            "type": "object",
            "additionalProperties": {"type": "object", "additionalProperties": False},
        }

        found = misfit(schema, {"a b\n": 1})

        assert found is not None and found.startswith(" at ['a b\\n']: 1 is not")

    @pytest.mark.parametrize(
        ("format_", "good", "bad"),
        [
            ("date", "2026-12-26", "nao e data"),
            ("uuid", "0" * 8 + "-0000-0000-0000-" + "0" * 12, "1"),
        ],
    )
    def test_i29_a_known_format_is_checked(self, format_: str, good: str, bad: str) -> None:
        schema = {"type": "string", "format": format_}

        assert misfit(schema, good) is None
        assert misfit(schema, bad) is not None

    def test_i29_a_long_value_does_not_hide_the_reason(self) -> None:
        found = misfit({"type": "string", "maxLength": 5}, "a" * 5000)

        assert found is not None and "is too long" in found
        assert len(found) < 400 and "a…" in found

    def test_i29_a_boolean_is_not_a_number(self) -> None:
        assert misfit({"type": "integer"}, True) is not None
        assert misfit({"const": 1}, True) is not None

    @pytest.mark.parametrize("value", [float("inf"), 10**400], ids=["1e999", "huge"])
    def test_i29_a_number_the_library_cannot_divide_does_not_fit(self, value: Any) -> None:
        found = misfit({"type": "number", "multipleOf": 0.1}, value)

        assert found is not None and "could not be checked" in found

    def test_i29_a_value_too_deep_to_check_does_not_fit(self) -> None:
        schema = {
            "$ref": "#/$defs/n",
            "$defs": {"n": {"type": "array", "items": {"$ref": "#/$defs/n"}}},
        }
        value: list[Any] = []
        for _ in range(5000):
            value = [value]

        found = misfit(schema, value)

        assert found is not None and "could not be checked" in found


class TestParseJson:
    @pytest.mark.parametrize("text", ['{"a": 1}', " [1]\n", '"x"', "1", "null"])
    def test_i29_the_whole_text_is_json(self, text: str) -> None:
        assert parse_json(text) == json.loads(text)

    @pytest.mark.parametrize(
        "text",
        [
            "",
            "  ",
            "hello",
            '```json\n{"a": 1}\n```',
            'Sure: {"a": 1}',
            "{'a': 1}",
            "NaN",
            '{"a": Infinity}',
            "-Infinity",
            "[" * 100_000,
            "9" * 5000,
        ],
        ids=[
            "empty",
            "spaces",
            "text",
            "fence",
            "prose",
            "python",
            "nan",
            "inf",
            "-inf",
            "deep",
            "digits",
        ],
    )
    def test_i29_anything_else_is_not(self, text: str) -> None:
        with pytest.raises(ValueError):
            parse_json(text)


class TestAsAMatcher:
    def test_i29_a_value_is_checked_as_it_is(self) -> None:
        expected = {"matches_schema": ORDER}

        assert value_match(expected, {"id": 1, "items": []})
        assert not value_match(expected, {"id": "1", "items": []})
        # An object that arrived as a text is the defect the schema is there to catch.
        assert not value_match(expected, '{"id": 1, "items": []}')
        assert not value_match(expected, None)

    def test_i29_next_to_other_matchers_and_inside_a_list(self) -> None:
        whole = {"matches_schema": {"type": "integer"}, "gte": 3}

        assert value_match(whole, 3) and not value_match(whole, 2) and not value_match(whole, 3.5)
        assert value_match({"all": {"matches_schema": {"type": "integer"}}}, [1, 2])
        assert not value_match({"all": {"matches_schema": {"type": "integer"}}}, [1, "2"])

    def test_i29_a_negative_is_not_green_on_a_field_of_another_type(self) -> None:
        # As with `not_contains: {id: {gte: 1}}`: "42" is no evidence that no item has 42.
        absent = {"not_contains": {"id": {"matches_schema": {"type": "integer"}}}}

        assert value_match(absent, [{"id": "abc"}])
        assert not value_match(absent, [{"id": 42}])
        assert not value_match(absent, [{"id": "42"}])
