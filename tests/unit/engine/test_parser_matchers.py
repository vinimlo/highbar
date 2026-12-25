"""Parser validation of matcher dicts in function_call params/result."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from highbar.engine.parser import parse_spec
from highbar.engine.schema import SpecError


def _spec_with_params(tmp_path: Path, params: str) -> str:
    spec = tmp_path / "test.highbar.yaml"
    spec.write_text(
        textwrap.dedent(
            f"""
            agent:
              start: "true"
              endpoint: "http://localhost:8000/chat"
            suites:
              - name: Products
                tests:
                  - trigger: "do you have coke?"
                    expect:
                      function_calls:
                        - name: search_products
                          params: {params}
            """
        )
    )
    return str(spec)


class TestMatcherValidation:
    def test_well_formed_matchers_parse(self, tmp_path: Path) -> None:
        path = _spec_with_params(
            tmp_path, '{product: {icontains: "coca"}, id: {matches: "^[0-9]+$"}}'
        )

        call = parse_spec(path).suites[0].tests[0].expect.function_calls[0]

        assert call.params == {"product": {"icontains": "coca"}, "id": {"matches": "^[0-9]+$"}}

    @pytest.mark.parametrize(
        "params",
        [
            '{query: {match: {title: "coca"}}}',
            '{query: {bool: {must: {match: {title: "coca"}}}}}',
            '{query: {bool: {must: [{match: {title: "coca"}}]}}}',
            '{camera: {lens: "50mm"}}',
            "{camera: {lens: }}",
        ],
    )
    def test_i57_a_word_the_plural_fold_reaches_parses(self, tmp_path: Path, params: str) -> None:
        """`{query: {match: ...}}`, Elasticsearch's most common query, failed to load."""
        call = parse_spec(_spec_with_params(tmp_path, params)).suites[0].tests[0]
        assert call.expect.function_calls[0].params is not None

    @pytest.mark.parametrize(
        ("params", "error"),
        [
            ('{id: {matches: "[0-9"}}', "invalid regex"),
            ('{product: {matchs: "coca"}}', "did you mean 'matches'"),  # I57
            ('{product: {match: "^coca"}}', "did you mean 'matches'"),  # I57
            ("{id: {match: 1042}}", "did you mean 'matches'"),  # I57: a number to YAML
            ("{dia: {match: 2026-12-21}}", "did you mean 'matches'"),  # I57: a date to YAML
            ("{id: {match: }}", "did you mean 'matches'"),  # I57: null to YAML
            ("{ids: {lens: 3}}", "did you mean 'len'"),  # I57
            ('{id: {equal: "1042"}}', "did you mean 'equals'"),  # I57
            ('{product: {not_match: "coca"}}', "did you mean 'not_matches'"),  # I57
            ('{product: {contain: "coca"}}', "did you mean 'contains'"),
            ('{product: {not_contian: "zero"}}', "did you mean 'not_contains'"),  # I27
            ('{product: {not_equals: "zero"}}', "unknown matcher 'not_equals'"),  # I56
            ('{product: {contains: "coca", size: "L"}}', "mixes matcher keys"),
        ],
    )
    def test_malformed_matcher_fails_at_parse_time(
        self, tmp_path: Path, params: str, error: str
    ) -> None:
        """Otherwise it raises re.error mid-run, or silently compares as a literal."""
        with pytest.raises(ValueError, match=error):
            parse_spec(_spec_with_params(tmp_path, params))


class TestBoundsAndLengths:
    """HB-7: lt, lte, gt, gte, len and len_lte in values of params and result."""

    def test_bounds_and_lengths_parse_in_params(self, tmp_path: Path) -> None:
        path = _spec_with_params(tmp_path, "{limit: {gte: 1, lte: 3}, ids: {len_lte: 3}}")

        call = parse_spec(path).suites[0].tests[0].expect.function_calls[0]

        assert call.params == {"limit": {"gte": 1, "lte": 3}, "ids": {"len_lte": 3}}

    @pytest.mark.parametrize(
        ("params", "error"),
        [
            ('{limit: {lte: "3"}}', r"params\.limit: 'lte' needs a number, got str"),
            ("{limit: {gt: true}}", r"'gt' needs a number, got bool"),
            ("{limit: {lte: .inf}}", r"'lte' needs a finite number"),
            ("{ids: {len: -1}}", r"params\.ids: 'len' needs a whole number"),
            ("{ids: {len_lte: 1.5}}", r"'len_lte' needs a whole number"),
        ],
    )
    def test_hb7_a_bad_bound_fails_at_parse_time(
        self, tmp_path: Path, params: str, error: str
    ) -> None:
        with pytest.raises(ValueError, match=error):
            parse_spec(_spec_with_params(tmp_path, params))


def _spec_with_expect(tmp_path: Path, expect: str) -> str:
    spec = tmp_path / "test.highbar.yaml"
    spec.write_text(
        textwrap.dedent(
            f"""
            agent:
              start: "true"
              endpoint: "http://localhost:8000/chat"
            suites:
              - name: S
                tests:
                  - trigger: "hi"
                    expect: {expect}
            """
        )
    )
    return str(spec)


class TestTextOnlyPlaces:
    """HB-7: a reply and an error are text, so a bound there could never hold."""

    @pytest.mark.parametrize("key", ["lt", "lte", "gt", "gte", "len", "len_lte"])
    def test_hb7_response_refuses_a_bound(self, tmp_path: Path, key: str) -> None:
        path = _spec_with_expect(tmp_path, f"{{response: {{{key}: 3}}}}")

        with pytest.raises(
            ValueError, match=rf"response: '{key}' does not apply to the reply, which is text"
        ):
            parse_spec(path)

    @pytest.mark.parametrize("key", ["lt", "len_lte"])
    def test_hb7_error_refuses_a_bound(self, tmp_path: Path, key: str) -> None:
        path = _spec_with_expect(
            tmp_path, f"{{function_calls: [{{name: get_order, error: {{{key}: 3}}}}]}}"
        )

        with pytest.raises(
            ValueError, match=rf"error: '{key}' does not apply to an error, which is text"
        ):
            parse_spec(path)


class TestArgumentNamesAreNotMatchers:
    """Review of #26: the keys of params and result are argument names, at every load.

    `subset_match` reads the top of params and result as names, so the parser has to as
    well: a tool with an argument named `gt` or `len` must still be testable.
    """

    @pytest.mark.parametrize(
        "params",
        [
            '{gt: 10, currency: "USD"}',
            '{lt: "2026-01-01"}',
            '{len: "short"}',
            '{lens: "50mm"}',
            '{contains: "x", size: "L"}',
            '{in: "title", query: "x"}',
            '{in: "inbox"}',
            '{all: true, any: "x"}',
        ],
    )
    def test_hb7_an_argument_named_like_a_matcher_loads(self, tmp_path: Path, params: str) -> None:
        parse_spec(_spec_with_params(tmp_path, params))

    def test_hb7_a_matcher_below_an_argument_named_gt_is_still_checked(
        self, tmp_path: Path
    ) -> None:
        path = _spec_with_params(tmp_path, '{gt: {lte: "ten"}}')

        with pytest.raises(ValueError, match=r"params\.gt: 'lte' needs a number, got str"):
            parse_spec(path)

    def test_hb7_a_bound_beyond_float_range_is_a_spec_error(self, tmp_path: Path) -> None:
        """`math.isfinite` turns its argument into a float, and a 400-digit int overflows."""
        huge = "9" * 400
        path = _spec_with_params(tmp_path, f"{{n: {{lte: {huge}}}}}")

        call = parse_spec(path).suites[0].tests[0].expect.function_calls[0]

        assert call.params == {"n": {"lte": int(huge)}}


class TestListMatchersAreForParamsAndResult:
    @pytest.mark.parametrize(
        ("key", "operand"),
        [("in", '["a"]'), ("contains_all", '["a"]'), ("any", '"a"'), ("all", '"a"')],
    )
    def test_hb7_response_refuses_a_list_matcher(
        self, tmp_path: Path, key: str, operand: str
    ) -> None:
        path = _spec_with_expect(tmp_path, f"{{response: {{{key}: {operand}}}}}")

        with pytest.raises(
            ValueError, match=rf"response: '{key}' works only in the values of params and result"
        ):
            parse_spec(path)

    def test_hb7_error_refuses_a_list_matcher(self, tmp_path: Path) -> None:
        path = _spec_with_expect(
            tmp_path, '{function_calls: [{name: get_order, error: {in: ["Timeout"]}}]}'
        )

        with pytest.raises(ValueError, match=r"error: 'in' works only in the values of params"):
            parse_spec(path)


class TestEmptyOperandsAtLoad:
    @pytest.mark.parametrize(
        ("params", "error"),
        [
            ('{q: {contains: ""}}', r"params\.q: 'contains' cannot be empty"),
            ('{q: {matches: ""}}', r"params\.q: 'matches' cannot be empty"),
        ],
    )
    def test_hb36_an_operand_that_cannot_fail_is_refused(
        self, tmp_path: Path, params: str, error: str
    ) -> None:
        with pytest.raises(ValueError, match=error):
            parse_spec(_spec_with_params(tmp_path, params))

    def test_hb36_an_error_matcher_with_an_empty_text_is_refused(self, tmp_path: Path) -> None:
        path = _spec_with_expect(
            tmp_path, '{function_calls: [{name: get_order, error: {contains: ""}}]}'
        )

        with pytest.raises(ValueError, match=r"error: 'contains' cannot be empty"):
            parse_spec(path)

    def test_hb36_an_empty_object_as_an_argument_loads(self, tmp_path: Path) -> None:
        """Review of #31: `{opts: {}}` checks that opts is there and is an object."""
        parse_spec(_spec_with_params(tmp_path, "{opts: {}, filters: {range: {}}}"))

    def test_hb36_params_with_no_keys_still_load(self, tmp_path: Path) -> None:
        """The top of params is argument names: none at all is a call with any arguments."""
        parse_spec(_spec_with_params(tmp_path, "{}"))


def _spec_with_error(tmp_path: Path, error: str) -> str:
    spec = tmp_path / "test.highbar.yaml"
    spec.write_text(
        textwrap.dedent(
            f"""
            agent:
              start: "true"
              endpoint: "http://localhost:8000/chat"
            suites:
              - name: Products
                tests:
                  - trigger: "do you have coke?"
                    expect:
                      function_calls:
                        - name: search_products
                          error: {error}
            """
        )
    )
    return str(spec)


@pytest.mark.parametrize(
    "error", ["{contains: true}", "{not_contains: false}", "{icontains: true}"]
)
def test_review_73_a_boolean_operand_on_an_error_does_not_load(tmp_path: Path, error: str) -> None:
    # An error is text, which a boolean never is (HB-46): the check could never pass.
    with pytest.raises(SpecError, match="a boolean is not text"):
        parse_spec(_spec_with_error(tmp_path, error))


def test_review_73_a_text_operand_on_an_error_still_loads(tmp_path: Path) -> None:
    call = parse_spec(_spec_with_error(tmp_path, '{contains: "Timeout"}')).suites[0].tests[0]
    assert call.expect.function_calls[0].error == {"contains": "Timeout"}  # type: ignore[index]


@pytest.mark.parametrize("error", ["{equals: 1}", "{equals: [a]}", "{equals: {a: 1}}"])
def test_review_78_an_error_equals_that_is_not_text_does_not_load(
    tmp_path: Path, error: str
) -> None:
    # An error is text: equals anything else could never hold.
    with pytest.raises(SpecError, match="is not text"):
        parse_spec(_spec_with_error(tmp_path, error))


def test_review_78_contains_a_number_on_an_error_still_loads(tmp_path: Path) -> None:
    # contains reads its operand as text, so 404 is "404": it can hold.
    test = parse_spec(_spec_with_error(tmp_path, "{contains: 404}")).suites[0].tests[0]
    assert test.expect.function_calls[0].error == {"contains": 404}  # type: ignore[index]


@pytest.mark.parametrize(
    ("error", "message"),
    [
        ("{not_contains: {a: 1}}", "is not text"),
        ("{contains: [1, 2]}", "is not text"),
        ("{icontains: {a: 1}}", "is not text"),
        ('{equals: ""}', "an empty error is no error"),
    ],
)
def test_review_79_an_error_operand_that_can_never_hold_does_not_load(
    tmp_path: Path, error: str, message: str
) -> None:
    # A list or object reads as its Python repr, and an empty error reads as none.
    with pytest.raises(SpecError, match=message):
        parse_spec(_spec_with_error(tmp_path, error))


@pytest.mark.parametrize("error", ['{contains: "Timeout"}', "{contains: 404}", '{matches: "^4"}'])
def test_review_79_text_and_numbers_still_load(tmp_path: Path, error: str) -> None:
    parse_spec(_spec_with_error(tmp_path, error))


@pytest.mark.parametrize("error", ["{not_contains: }", "{contains: null}", "{icontains: ~}"])
def test_review_81_a_null_operand_on_an_error_does_not_load(tmp_path: Path, error: str) -> None:
    # A null operand reads as "None": not_contains null holds on any error without it.
    with pytest.raises(SpecError, match="is not text"):
        parse_spec(_spec_with_error(tmp_path, error))


def test_review_82_a_null_operand_is_named_as_the_yaml_author_wrote_it(tmp_path: Path) -> None:
    # Review of #82: the author wrote null or nothing, so "None" names Python, not YAML.
    with pytest.raises(SpecError) as raised:
        parse_spec(_spec_with_error(tmp_path, "{not_contains: }"))
    assert "an empty value (null)" in str(raised.value)
    assert "None" not in str(raised.value)


NONE_OF = r"looks for one value as written"


@pytest.mark.parametrize("name", ["not_contains", "not_icontains"])
@pytest.mark.parametrize("operand", ["[refund, delete]", "[]", '{contains: "refund"}'])
def test_a_negative_that_holds_on_almost_anything_does_not_load(
    tmp_path: Path, name: str, operand: str
) -> None:
    # `not_contains: [a, b]` reads as "none of these", and compared the whole list with
    # each item: green on ["a"].
    with pytest.raises(SpecError, match=NONE_OF):
        parse_spec(_spec_with_params(tmp_path, f"{{tags: {{{name}: {operand}}}}}"))


def test_a_negative_with_a_list_inside_all_does_not_load(tmp_path: Path) -> None:
    with pytest.raises(SpecError, match=NONE_OF):
        parse_spec(_spec_with_params(tmp_path, "{tags: {all: {not_contains: [a, b]}}}"))


@pytest.mark.parametrize(
    "params",
    [
        "{tags: {not_contains: private}}",
        "{ids: {not_contains: 42}}",
        "{ids: {not_contains: null}}",  # no null in the list
        "{docs: {not_contains: {id: 1}}}",
        "{rows: {contains: [1, 2]}}",
    ],
)
def test_an_operand_that_can_be_an_item_still_loads(tmp_path: Path, params: str) -> None:
    parse_spec(_spec_with_params(tmp_path, params))


@pytest.mark.parametrize("field", ["params", "result", "returns"])
@pytest.mark.parametrize(
    ("value", "key"),
    [
        ("{1: x}", "1"),
        ("{on: x}", "True"),
        ("{filter: {null: x}}", "None"),
        ("{items: [{1: x}]}", "1"),
        ("{filter: {equals: {1: x}}}", "1"),
    ],
)
def test_an_expected_key_that_is_not_text_does_not_load(
    tmp_path: Path, field: str, value: str, key: str
) -> None:
    # JSON has only text keys, so it matched no call, and a test with
    # `expect_status: failed` was green for that alone.
    spec = tmp_path / "test.highbar.yaml"
    spec.write_text(
        textwrap.dedent(
            f"""
            agent: {{start: "python a.py", endpoint: "http://127.0.0.1:1/chat"}}
            suites:
              - name: s
                tests:
                  - trigger: hi
                    expect: {{function_calls: [{{name: search, {field}: {value}}}]}}
            """
        )
    )
    with pytest.raises(SpecError, match=rf"{field}.*: the key {key} is not text \(quote it\)"):
        parse_spec(str(spec))


def test_an_expected_key_in_quotes_loads(tmp_path: Path) -> None:
    parse_spec(_spec_with_params(tmp_path, '{"1": x, "on": {"2": y}}'))
