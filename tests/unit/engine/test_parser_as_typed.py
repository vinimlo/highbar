"""A value YAML rewrites before highbar reads it: `10.00` is 10.0, `12:30` is 750.

A text matcher looked for the rewritten value, so `contains: 10.00` was green on
"R$ 10.05" and `not_contains: 12:30` on "at 12:30". The parser refuses such a value
where a text is looked for, and a date, which JSON does not have, loads as its text.
"""

from __future__ import annotations

import re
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
    ['"10.00"', "'12:30'", '"no"', "42", "-3", "10.5", "0", "true", "null", "~", "", "09:30"],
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
    ],
)
def test_a_value_brought_by_an_anchor_is_checked(tmp_path: Path, before: str, call: str) -> None:
    with pytest.raises(SpecError, match="line 2: YAML reads 10.00 as 10.0"):
        _load(tmp_path, call, before=before)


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
