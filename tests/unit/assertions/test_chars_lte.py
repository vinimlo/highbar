"""I28: `chars_lte`, at most this many characters in a text."""

from __future__ import annotations

import re
from typing import Any

import pytest

from highbar.assertions._match import subset_match, validate_expected, value_match
from highbar.assertions.response import ResponseAssertion
from highbar.domain.models import Expect, ResponseExpect

LONG = "x" * 5000
SHORT_THEN_LONG = "ok\n" + LONG
TWO_SHORT = "ok\nbye"

# The ways a limit gets written as a regex, and what each says of the three texts above.
REGEXES = {
    r".{0,280}": (True, True, True),
    r"^.{0,280}": (True, True, True),
    r"(?m)^.{0,280}$": (False, True, True),
    r"^.{0,280}$": (False, False, False),
    r"\A.{0,280}\Z": (False, False, False),
    r"(?s)\A.{0,280}\Z": (False, False, True),
}


def _check(response: str, matcher: dict[str, Any]) -> tuple[bool, str, str | None]:
    (result,) = ResponseAssertion().evaluate(
        [], response, Expect(response=ResponseExpect(matcher=matcher))
    )
    return result.passed, result.message, result.condition


@pytest.mark.parametrize(("pattern", "holds"), REGEXES.items())
def test_i28_the_limit_is_right_where_the_regexes_are_not(
    pattern: str, holds: tuple[bool, bool, bool]
) -> None:
    texts = (LONG, SHORT_THEN_LONG, TWO_SHORT)

    assert tuple(value_match({"matches": pattern}, text) for text in texts) == holds
    assert [value_match({"chars_lte": 280}, text) for text in texts] == [False, False, True]


@pytest.mark.parametrize("text", ["ab\ncd", "abcd\n", "\nabcd", " abcd", "abcd "])
def test_i28_line_breaks_and_spaces_count(text: str) -> None:
    assert value_match({"chars_lte": 5}, text)
    assert not value_match({"chars_lte": 4}, text)


def test_i28_a_character_is_a_code_point() -> None:
    assert value_match({"chars_lte": 1}, "\u00e9")
    assert not value_match({"chars_lte": 1}, "e\u0301")  # the same letter, in two parts


def test_i28_an_empty_argument_is_within_any_limit() -> None:
    assert subset_match({"text": {"chars_lte": 0}}, {"text": ""})
    assert not subset_match({"text": {"chars_lte": 0}}, {"text": "a"})


@pytest.mark.parametrize("value", [["a"], [], 5, 1.5, True, {"a": 1}, {}, None])
def test_i28_what_is_not_a_text_fails(value: Any) -> None:
    assert not subset_match({"text": {"chars_lte": 280}}, {"text": value})


def test_i28_len_lte_still_measures_lists_only() -> None:
    assert not subset_match({"documents": {"len_lte": 3}}, {"documents": "ab"})


def test_i28_a_number_that_may_be_the_text_is_not_proof_of_absence() -> None:
    # As with every matcher inside an item of not_contains: 42 may be the "42" asked for.
    assert not value_match({"not_contains": {"code": {"chars_lte": 3}}}, [{"code": 42}])
    assert value_match({"not_contains": {"code": {"chars_lte": 3}}}, [{"code": "long"}])
    assert value_match({"not_contains": {"code": {"chars_lte": 3}}}, [{"code": 4242}])


def test_i28_the_message_has_the_count_and_the_condition_does_not() -> None:
    passed, message, condition = _check("a" * 300, {"chars_lte": 280})

    assert not passed
    assert message == f"Response has 300 characters, over chars_lte 280. Got: '{'a' * 300}'"
    # Runs are grouped by the condition, and an LLM's reply has another length in each.
    assert condition == _check("a" * 301, {"chars_lte": 280})[2]
    assert condition is not None and "280" in condition


@pytest.mark.parametrize("operand", [True, "280", "", 2.5, -1, None, [280], {"a": 1}])
def test_i28_the_operand_is_a_whole_number(operand: Any) -> None:
    with pytest.raises(ValueError) as refused:
        validate_expected({"chars_lte": operand}, "params.text")

    assert str(refused.value) == (
        f"params.text: 'chars_lte' needs a whole number, 0 or more, got {operand!r}"
    )


@pytest.mark.parametrize("key", ["chars_gte", "chars_gt", "Chars-GTE", "not_chars_gte"])
def test_i28_a_minimum_is_refused_and_never_told_to_be_a_maximum(key: str) -> None:
    with pytest.raises(ValueError, match="highbar has no matcher by that name") as refused:
        validate_expected({key: 5}, "params.text")

    assert "did you mean" not in str(refused.value)
    assert re.search(r"the matchers are .*\bchars_lte\b", str(refused.value))


@pytest.mark.parametrize("key", ["not_chars_lte", "chars_lte_all", "chars_lte_any"])
def test_i28_a_name_built_from_it_is_refused_with_the_list(key: str) -> None:
    with pytest.raises(ValueError, match="highbar has no matcher by that name"):
        validate_expected({key: 5}, "params.text")


@pytest.mark.parametrize("key", ["char_lte", "chars_lt", "chars-lte", "chars_let"])
def test_i28_a_typo_is_refused_with_the_name(key: str) -> None:
    with pytest.raises(ValueError, match=r"did you mean 'chars_lte'\?"):
        validate_expected({key: 5}, "params.text")


@pytest.mark.parametrize(
    "key", ["chars", "max_chars", "num_chars", "char_limit", "chars_min", "chars_in"]
)
def test_i28_ordinary_names_are_still_names(key: str) -> None:
    validate_expected({key: 280}, "params.options")
    assert value_match({key: 280}, {key: 280})
