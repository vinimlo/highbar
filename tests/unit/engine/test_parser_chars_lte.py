"""I28: where a spec takes `chars_lte`, and what it says of an operand that is no limit."""

from __future__ import annotations

from pathlib import Path

import pytest

from highbar.engine.parser import parse_spec
from highbar.engine.schema import SpecError
from tests.unit.engine.test_parser_matchers import _spec_with_expect


def _refusal(tmp_path: Path, expect: str) -> str:
    with pytest.raises(SpecError) as refused:
        parse_spec(_spec_with_expect(tmp_path, expect))
    message = str(refused.value)
    assert "\n" not in message
    return message


RESPONSE = "{{response: {{chars_lte: {}}}}}"
ERROR = "{{function_calls: [{{name: send, error: {{chars_lte: {}}}}}]}}"
NOT_LIMITS = ["true", '"280"', '""', "2.5", "-1", "", "null", "[280]", "{a: 1}", '"{{message}}"']


def test_i28_every_place_takes_it(tmp_path: Path) -> None:
    calls = "{name: send, params: {text: {chars_lte: 0}}, result: {id: {chars_lte: 0}}}"
    more = "{name: write, returns: {chars_lte: 0}}, {name: fail, error: {chars_lte: 1}}"
    spec = parse_spec(
        _spec_with_expect(
            tmp_path, f"{{response: {{chars_lte: 1}}, function_calls: [{calls}, {more}]}}"
        )
    )

    expect = spec.suites[0].tests[0].expect
    assert expect.response is not None and expect.response.matcher == {"chars_lte": 1}
    send, write, fail = expect.function_calls or []
    assert send.params == {"text": {"chars_lte": 0}}
    assert send.result == {"id": {"chars_lte": 0}}
    assert write.returns == {"chars_lte": 0}
    assert fail.error == {"chars_lte": 1}


@pytest.mark.parametrize("operand", NOT_LIMITS)
@pytest.mark.parametrize("place", [RESPONSE, ERROR], ids=["response", "error"])
def test_i28_the_operand_is_a_whole_number(tmp_path: Path, place: str, operand: str) -> None:
    message = _refusal(tmp_path, place.format(operand))

    assert "'chars_lte' needs a whole number, 1 or more, got " in message
    # Never told to write a text, as for the matchers whose operand is one.
    assert "Timeout" not in message
    assert "string" not in message


def test_i28_a_limit_of_zero_says_how_to_expect_an_empty_reply(tmp_path: Path) -> None:
    message = _refusal(tmp_path, RESPONSE.format(0))

    assert "'chars_lte' needs a whole number, 1 or more, got 0" in message
    assert 'write equals: ""' in message


def test_i28_a_limit_of_zero_on_an_error_says_an_empty_one_is_none(tmp_path: Path) -> None:
    message = _refusal(tmp_path, ERROR.format(0))

    assert "'chars_lte' needs a whole number, 1 or more, got 0" in message
    assert "an empty error is no error" in message
    assert "write error: false" in message


def test_i28_the_name_of_a_model_has_no_limit(tmp_path: Path) -> None:
    message = _refusal(tmp_path, "{llm: {model: {chars_lte: 5}}}")

    assert "unknown matcher 'chars_lte'" in message
    assert "chars_lte" not in message.partition("(use ")[2]


@pytest.mark.parametrize("key", ["len", "len_lte"])
@pytest.mark.parametrize(
    ("place", "what"),
    [
        ("{{response: {{{}: 280}}}}", "the reply"),
        ("{{function_calls: [{{name: send, error: {{{}: 280}}}}]}}", "an error"),
    ],
    ids=["response", "error"],
)
def test_i28_a_length_on_a_text_is_refused_and_names_the_limit(
    tmp_path: Path, place: str, what: str, key: str
) -> None:
    message = _refusal(tmp_path, place.format(key))

    assert f"'{key}' does not apply to {what}, which is text" in message
    assert "chars_lte" in message


@pytest.mark.parametrize("key", ["chars_gte", "chars_gt", "chars_min", "not_chars_lte"])
def test_i28_the_reply_does_not_offer_the_opposite(tmp_path: Path, key: str) -> None:
    message = _refusal(tmp_path, f"{{response: {{{key}: 5}}}}")

    assert "did you mean" not in message
    assert "allowed: chars_lte, contains, " in message


def test_i28_the_reply_offers_it_for_a_typo(tmp_path: Path) -> None:
    assert "did you mean 'chars_lte'?" in _refusal(tmp_path, "{response: {char_lte: 5}}")
