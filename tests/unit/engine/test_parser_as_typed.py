"""A value YAML rewrites before highbar reads it: `10.00` is 10.0, `12:30` is 750.

A text matcher looked for the rewritten value, so `contains: 10.00` was green on
"R$ 10.05" and `not_contains: 12:30` on "at 12:30". The parser refuses such a value
where a text is looked for, and a date, which JSON does not have, loads as its text.
"""

from __future__ import annotations

import re
import textwrap
from pathlib import Path
from typing import Any

import pytest
import yaml

from highbar.assertions._match import subset_match
from highbar.domain.models import FunctionCallExpect, Spec
from highbar.engine.parser import parse_spec
from highbar.engine.schema import SpecError

AGENT = 'agent: {start: "python a.py", endpoint: "http://127.0.0.1:1/chat"}\n'
# The line of the call in the specs below.
CALL_LINE = 7


def _spec(tmp_path: Path, call: str, agent: str = AGENT, before: str = "") -> Path:
    path = tmp_path / "test.highbar.yaml"
    path.write_text(
        f"{agent}{before}suites:\n  - name: s\n    tests:\n      - trigger: hi\n"
        f"        expect: {{function_calls: [\n          {call}\n        ]}}\n",
        encoding="utf-8",
    )
    return path


def _load(tmp_path: Path, call: str, **parts: str) -> Spec:
    return parse_spec(str(_spec(tmp_path, call, **parts)))


def _call(spec: Spec) -> FunctionCallExpect:
    calls = spec.suites[0].tests[0].expect.function_calls
    assert calls
    return calls[0]


@pytest.mark.parametrize("matcher", ["contains", "icontains", "not_contains", "not_icontains"])
@pytest.mark.parametrize(
    ("typed", "read"),
    [
        ("10.00", "10.0"),
        ("12:30", "750"),
        ("0123", "83"),
        ("1_000", "1000"),
        ("0x1F", "31"),
        ("+5511900000000", "5511900000000"),
        ("no", "false"),
        ("On", "true"),
    ],
)
def test_a_text_matcher_refuses_a_value_yaml_rewrites(
    tmp_path: Path, matcher: str, typed: str, read: str
) -> None:
    with pytest.raises(SpecError) as raised:
        _load(tmp_path, f"{{name: send, params: {{text: {{{matcher}: {typed}}}}}}}")

    message = str(raised.value)
    assert f"line {CALL_LINE}: YAML reads {typed} as {read}, and '{matcher}'" in message
    assert f'quote it ("{typed}")' in message
    assert f"or write {read}" in message


@pytest.mark.parametrize(
    "call",
    [
        "{name: send, params: {text: {contains_all: [a, 10.00]}}}",
        "{name: send, result: {text: {contains: 10.00}}}",
        "{name: send, returns: {contains: 10.00}}",
        "{name: send, returns: {text: {contains: 10.00}}}",
        "{name: send, error: {contains: 10.00}}",
        "{name: send, params: {order: {note: {contains: 10.00}}}}",
        "{name: send, params: {items: {any: {contains: 10.00}}}}",
        "{name: send, params: {items: {all: {note: {not_contains: 10.00}}}}}",
    ],
)
def test_it_is_refused_wherever_a_call_is_matched(tmp_path: Path, call: str) -> None:
    with pytest.raises(SpecError, match="YAML reads 10.00 as 10.0"):
        _load(tmp_path, call)


@pytest.mark.parametrize(
    "operand",
    [
        '"10.00"',
        "'12:30'",
        '"no"',
        "42",
        "-3",
        "10.5",
        "0",
        "true",
        "True",
        "null",
        "~",
        "",
        "09:30",
    ],
)
def test_a_value_that_reads_back_as_typed_loads(tmp_path: Path, operand: str) -> None:
    _load(tmp_path, f"{{name: send, params: {{x: {{contains: {operand}}}}}}}")


@pytest.mark.parametrize(
    "call",
    [
        # A number is a number outside the text matchers, however it was typed.
        "{name: send, params: {tokens: 1_000, price: 10.00, ok: yes}}",
        "{name: send, params: {tokens: {lte: 1_000}, price: {in: [10.00, 20.00]}}}",
        # Names at the top of params and result are the tool's own arguments.
        "{name: send, params: {contains: 10.00}, result: {not_contains: 1_000}}",
        # The operand of `equals` and the items of a plain list are literals.
        "{name: send, params: {x: {equals: {contains: 10.00}}}}",
        "{name: send, params: {x: [{contains: 10.00}]}}",
    ],
)
def test_what_is_not_a_text_matcher_loads(tmp_path: Path, call: str) -> None:
    _load(tmp_path, call)


def test_a_field_of_the_request_named_like_a_matcher_loads(tmp_path: Path) -> None:
    agent = (
        'agent:\n  start: "python a.py"\n  endpoint: "http://127.0.0.1:1/chat"\n  request:\n'
        '    body: {message: "{{message}}", contains: 10.00,'
        " function_calls: [{params: {x: {contains: 10.00}}}]}\n"
    )
    _load(tmp_path, "{name: send}", agent=agent)


@pytest.mark.parametrize(
    ("before", "call"),
    [
        ("x-text: &t {contains: 10.00}\n", "{name: send, params: {text: *t}}"),
        ("x-params: &p {text: {contains: 10.00}}\n", "{name: send, params: *p}"),
        ("x-params: &p {text: {contains: 10.00}}\n", "{name: send, params: {<<: *p, a: 1}}"),
        ("x-call: &c {params: {text: {contains: 10.00}}}\n", "{<<: *c, name: send}"),
        ("x-call: &c {params: {text: {contains: 10.00}}}\n", "{<<: [{result: {}}, *c], name: s}"),
        # The first source of a list wins, and the last of two `<<` keys.
        (
            "x-both: [&b {text: {contains: 10.00}}, &g {text: {contains: a}}]\n",
            "{name: send, params: {<<: [*b, *g]}}",
        ),
        (
            "x-both: [&b {text: {contains: 10.00}}, &g {text: {contains: a}}]\n",
            "{name: send, params: {<<: *g, <<: *b}}",
        ),
    ],
)
def test_a_value_brought_by_an_anchor_is_checked(tmp_path: Path, before: str, call: str) -> None:
    with pytest.raises(SpecError, match="line 2: YAML reads 10.00 as 10.0"):
        _load(tmp_path, call, before=before)


@pytest.mark.parametrize("params", ["{<<: [*g, *b]}", "{<<: *b, <<: *g}"])
def test_a_merged_value_another_one_replaces_is_not_checked(tmp_path: Path, params: str) -> None:
    before = "x-both: [&b {text: {contains: 10.00}}, &g {text: {contains: a}}]\n"

    spec = _load(tmp_path, f"{{name: send, params: {params}}}", before=before)

    assert _call(spec).params == {"text": {"contains": "a"}}


def test_a_turn_is_checked(tmp_path: Path) -> None:
    path = tmp_path / "test.highbar.yaml"
    call = "{name: send, params: {text: {contains: 10.00}}}"
    path.write_text(
        f"{AGENT}suites:\n  - name: s\n    tests:\n      - turns:\n"
        '          - {trigger: hi, expect: {response: {contains: "ok"}}}\n'
        f"          - {{trigger: bye, expect: {{function_calls: [{call}]}}}}\n"
    )

    with pytest.raises(SpecError, match="line 7: YAML reads 10.00 as 10.0"):
        parse_spec(str(path))


def test_an_argument_of_the_session_named_like_a_check_loads(tmp_path: Path) -> None:
    path = tmp_path / "test.highbar.yaml"
    args = (
        "{function_calls: [{params: {x: {contains: 10.00}}}], expect: {response: {contains: 1.0}}}"
    )
    path.write_text(
        'agent:\n  start: "python a.py"\n  endpoint: "http://127.0.0.1:1/chat"\n'
        '  session: {setup: "true"}\n'
        "suites:\n  - name: s\n    tests:\n      - trigger: hi\n"
        f"        session: {{args: {args}}}\n        expect: {{function_calls: []}}\n"
    )

    parse_spec(str(path))


def test_an_anchor_written_inside_the_suite_is_checked(tmp_path: Path) -> None:
    # It is met twice: as a note of the suite, where it matches nothing, and in the call.
    path = tmp_path / "test.highbar.yaml"
    path.write_text(
        f"{AGENT}suites:\n  - name: s\n    x-text: &t {{contains: 10.00}}\n    tests:\n"
        "      - trigger: hi\n"
        "        expect: {function_calls: [{name: send, params: {text: *t}}]}\n"
    )

    with pytest.raises(SpecError, match="line 4: YAML reads 10.00 as 10.0"):
        parse_spec(str(path))


def test_a_merged_value_the_call_replaces_is_not_checked(tmp_path: Path) -> None:
    before = "x-call: &c {params: {text: {contains: 10.00}}}\n"

    spec = _load(tmp_path, '{<<: *c, name: s, params: {text: {contains: "10.00"}}}', before=before)

    assert _call(spec).params == {"text": {"contains": "10.00"}}


@pytest.mark.parametrize("params", ["&a {x: *a}", "&a {x: {any: *a}}", "&a {<<: *a}", "&a [*a]"])
def test_an_anchor_that_holds_itself_is_a_spec_error(tmp_path: Path, params: str) -> None:
    with pytest.raises(SpecError):
        _load(tmp_path, f"{{name: send, params: {params}}}")


class TestADate:
    @pytest.mark.parametrize("typed", ["2026-12-25", "2026-12-25T10:00:00", "2026-12-25 10:00:00Z"])
    def test_it_is_the_text_that_was_typed(self, tmp_path: Path, typed: str) -> None:
        spec = _load(tmp_path, f"{{name: send, params: {{dates: [{typed}], at: {typed}}}}}")

        assert _call(spec).params == {"dates": [typed], "at": typed}

    @pytest.mark.parametrize("typed", ["2026-12-25", "2026-12-25T10:00:00"])
    def test_a_guardrail_on_it_sees_it(self, tmp_path: Path, typed: str) -> None:
        params = _call(
            _load(tmp_path, f"{{name: send, params: {{x: {{not_contains: {typed}}}}}}}")
        ).params

        assert subset_match(params, {"x": [typed]}) is False
        assert subset_match(params, {"x": f"on {typed}"}) is False
        assert subset_match(params, {"x": ["2026-01-01"]}) is True

    def test_one_that_does_not_exist_is_text_too(self, tmp_path: Path) -> None:
        # It ended in Python's traceback: month must be in 1..12.
        spec = _load(tmp_path, "{name: send, params: {at: 2026-13-45}}")

        assert _call(spec).params == {"at": "2026-13-45"}

    def test_the_yaml_of_the_process_still_reads_dates(self, tmp_path: Path) -> None:
        # highbar.run() is called from the author's own program.
        _load(tmp_path, "{name: send, params: {at: 2026-12-25}}")

        read: Any = yaml.safe_load("at: 2026-12-25")
        assert type(read["at"]).__name__ == "date"


def test_a_number_python_cannot_read_is_a_spec_error(tmp_path: Path) -> None:
    path = _spec(tmp_path, "{name: send, params: {x: 0b_}}")

    with pytest.raises(SpecError, match=rf"^{re.escape(str(path))}: invalid YAML: "):
        parse_spec(str(path))


class TestANegativeThatCannotTell:
    """What `not_contains` and `not_matches` were given, and could not find even if there."""

    @pytest.mark.parametrize("operand", ["{at: 12:30}", "{at: {was: 12:30}}", "{at: [12:30]}"])
    def test_a_rewritten_value_inside_an_object(self, tmp_path: Path, operand: str) -> None:
        with pytest.raises(SpecError, match="YAML reads 12:30 as 750"):
            _load(tmp_path, f"{{name: send, params: {{docs: {{not_contains: {operand}}}}}}}")

    def test_a_misspelled_matcher_inside_an_object(self, tmp_path: Path) -> None:
        with pytest.raises(SpecError, match="did you mean 'contains'"):
            _load(tmp_path, "{name: send, params: {docs: {not_contains: {Contains: refund}}}}")

    @pytest.mark.parametrize("matcher", ["not_contains", "not_icontains"])
    def test_nothing_after_the_colon(self, tmp_path: Path, matcher: str) -> None:
        with pytest.raises(SpecError, match=f"line {CALL_LINE}: '{matcher}' has an empty value"):
            _load(tmp_path, f"{{name: send, params: {{tags: {{{matcher}: }}}}}}")

    @pytest.mark.parametrize("operand", ["null", "~"])
    def test_a_null_that_was_written_loads(self, tmp_path: Path, operand: str) -> None:
        _load(tmp_path, f"{{name: send, params: {{tags: {{not_contains: {operand}}}}}}}")

    @pytest.mark.parametrize(
        "matcher", ["not_contains", "not_icontains", "not_matches", "not_imatches"]
    )
    @pytest.mark.parametrize("style", [">", "|", ">+"])
    @pytest.mark.parametrize("where", ["params", "error", "response"])
    def test_a_block_of_text_that_ends_in_a_line_break(
        self, tmp_path: Path, matcher: str, style: str, where: str
    ) -> None:
        # `>` keeps the last line break, and "delete the account\n" is in no sentence.
        with pytest.raises(SpecError, match=rf"line \d+: .*'{matcher}' ends in a line break"):
            parse_spec(str(self._block(tmp_path, matcher, style, where)))

    def test_a_block_in_the_model_of_a_call(self, tmp_path: Path) -> None:
        path = tmp_path / "test.highbar.yaml"
        path.write_text(
            f"{AGENT}suites:\n  - name: s\n    tests:\n      - trigger: hi\n        expect:\n"
            "          llm:\n            model:\n              not_contains: >\n"
            "                mini\n"
        )
        with pytest.raises(SpecError, match="line 9: .*'not_contains' ends in a line break"):
            parse_spec(str(path))

    @pytest.mark.parametrize(
        "field",
        [
            "note: |\n                      paid\n",
            "note:\n                      matches: |\n                        (?x) paid\n",
        ],
    )
    @pytest.mark.parametrize("whole", [False, True])
    def test_a_block_inside_an_object_loads(self, tmp_path: Path, field: str, whole: bool) -> None:
        """A field is compared, not looked for: the line break may be what is meant."""
        path = tmp_path / "test.highbar.yaml"
        operand = f"                    {field}"
        if whole:
            operand = "                    equals:\n" + textwrap.indent(operand, "  ")
        path.write_text(
            f"{AGENT}suites:\n  - name: s\n    tests:\n      - trigger: hi\n        expect:\n"
            "          function_calls:\n            - name: send\n              params:\n"
            f"                docs:\n                  not_contains:\n{operand}"
        )
        parse_spec(str(path))

    @pytest.mark.parametrize("matcher", ["contains", "icontains", "matches", "not_contains"])
    def test_a_block_that_a_field_is_searched_for_is_refused(
        self, tmp_path: Path, matcher: str
    ) -> None:
        """ "refund\\n" is in no note, so no item would ever be the one that must not be there."""
        path = tmp_path / "test.highbar.yaml"
        path.write_text(
            f"{AGENT}suites:\n  - name: s\n    tests:\n      - trigger: hi\n        expect:\n"
            "          function_calls:\n            - name: send\n              params:\n"
            "                docs:\n                  not_contains:\n                    note:\n"
            f"                      {matcher}: |\n                        refund\n"
        )
        with pytest.raises(SpecError, match=f"line 13: .*'{matcher}' ends in a line break"):
            parse_spec(str(path))

    def test_a_verbose_regex_may_end_in_one(self, tmp_path: Path) -> None:
        # `(?x)` ignores it, so the pattern finds what it says.
        path = tmp_path / "test.highbar.yaml"
        path.write_text(
            f"{AGENT}suites:\n  - name: s\n    tests:\n      - trigger: hi\n        expect:\n"
            "          response:\n            not_matches: |\n              (?x)\n"
            "              refund   # money\n              | delete\n"
        )
        parse_spec(str(path))

    @pytest.mark.parametrize("operand", ["{equals: {match: x, field: y}}", "{equals: [1, 2]}"])
    def test_equals_is_the_way_out_the_messages_give(self, tmp_path: Path, operand: str) -> None:
        _load(tmp_path, f"{{name: send, params: {{f: {{not_contains: {operand}}}}}}}")

    @pytest.mark.parametrize("where", ["params", "error", "response"])
    def test_a_block_without_the_line_break_loads(self, tmp_path: Path, where: str) -> None:
        parse_spec(str(self._block(tmp_path, "not_contains", ">-", where)))
        parse_spec(str(self._block(tmp_path, "contains", ">", where)))

    @staticmethod
    def _block(tmp_path: Path, matcher: str, style: str, where: str) -> Path:
        lines = [f"{matcher}: {style}", "  delete the account"]
        if where != "response":
            head = ["params:", "  text:"] if where == "params" else ["error:"]
            pad = "    " if where == "params" else "  "
            lines = [*head, *(pad + line for line in lines)]
            lines = ["function_calls:", "  - name: send", *("    " + line for line in lines)]
        else:
            lines = ["response:", *("  " + line for line in lines)]
        path = tmp_path / "test.highbar.yaml"
        body = "".join(f"          {line}\n" for line in lines)
        path.write_text(
            f"{AGENT}suites:\n  - name: s\n    tests:\n      - trigger: hi\n        expect:\n{body}"
        )
        return path


@pytest.mark.parametrize("typed", ["0.00001", "100000000000000000.0", ".inf"])
def test_a_number_with_no_plain_writing_is_not_suggested(tmp_path: Path, typed: str) -> None:
    # YAML reads `1e-05` as a text, so "write 1e-05 for the number" was no way out.
    with pytest.raises(SpecError) as raised:
        _load(tmp_path, f"{{name: send, params: {{x: {{contains: {typed}}}}}}}")

    assert f'quote it ("{typed}") for the text' in str(raised.value)
    assert "or write" not in str(raised.value)
    # The quotes never match a number, so a list of numbers was left with no way to be checked.
    assert str(raised.value).endswith(f", or use any: {typed} for the number in a list")
    _load(tmp_path, f"{{name: send, params: {{x: {{any: {typed}}}}}}}")


@pytest.mark.parametrize(
    "field", ["correlate: {test: {{test.id}}}", "request: {body: {{message}}}"]
)
def test_a_placeholder_without_quotes_is_a_spec_error(tmp_path: Path, field: str) -> None:
    # It is a mapping whose key is a mapping, which ended in Python's traceback.
    agent = f'agent:\n  start: "python a.py"\n  endpoint: "http://127.0.0.1:1/chat"\n  {field}\n'

    with pytest.raises(SpecError, match=r"line 4: .*placeholder.*quotes"):
        _load(tmp_path, "{name: send}", agent=agent)


def test_too_many_levels_are_not_called_an_anchor_alone(tmp_path: Path) -> None:
    with pytest.raises(SpecError, match="too many levels"):
        _load(tmp_path, "{name: send}", before="x-deep: " + "[" * 900 + "]" * 900 + "\n")
