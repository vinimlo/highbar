"""`highbar vacuum` from the command line (HB-47)."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
from typer.testing import CliRunner

from highbar.cli.main import app

runner = CliRunner()

HEAD = """\
agent:
  start: "true"
  endpoint: "http://localhost:8000/chat"
suites:
  - name: Orders
    tests:
"""


def _spec(tmp_path: Path, tests: str) -> Path:
    path = tmp_path / "orders.highbar.yaml"
    path.write_text(HEAD + textwrap.indent(textwrap.dedent(tests), " " * 6))
    return path


STRONG = """
- name: looks the order up
  trigger: "Where is order 1042?"
  expect:
    function_calls:
      - name: get_order
        params: {order_id: "1042"}
    response: {contains: "in transit"}
"""

WEAK = """
- name: never says error
  trigger: "Where is order 1042?"
  expect:
    response: {not_contains: "error"}
"""


def test_hb47_a_vacuous_test_is_named_with_who_passes_it_and_exits_1(tmp_path: Path) -> None:
    result = runner.invoke(app, ["vacuum", str(_spec(tmp_path, STRONG + WEAK))])
    assert result.exit_code == 1, result.output
    assert "never says error" in result.output
    assert "passes on: echo" in result.output
    assert "1 vacuous of 2" in result.output


def test_hb47_strong_tests_exit_0(tmp_path: Path) -> None:
    result = runner.invoke(app, ["vacuum", str(_spec(tmp_path, STRONG))])
    assert result.exit_code == 0, result.output
    assert "0 vacuous of 1" in result.output


def test_hb47_an_invalid_spec_exits_2(tmp_path: Path) -> None:
    path = tmp_path / "bad.highbar.yaml"
    path.write_text("agent: {}\n")
    result = runner.invoke(app, ["vacuum", str(path)])
    assert result.exit_code == 2, result.output


def test_hb47_a_test_it_cannot_judge_is_said_apart(tmp_path: Path) -> None:
    tests = """
    - name: checks the database
      trigger: "cancel 1042"
      expect:
        check: {python: "checks:cancelled"}
    """
    result = runner.invoke(app, ["vacuum", str(_spec(tmp_path, tests))])
    assert result.exit_code == 0, result.output
    assert "not judged" in result.output and "expect.check" in result.output


UNPROVEN = """
- name: never refunds from chat
  trigger: "Refund me now"
  expect:
    forbid: [refund]
    response: {icontains: "can't"}
"""

PROOF = """
- name: refunds a broken item
  trigger: "It came broken"
  expect:
    function_calls: [{name: refund, params: {order_id: "1042"}}]
"""

LINE = "    ! no test shows highbar seeing a call to: refund\n"
CLOSING = (
    "  A forbidden tool the agent calls without recording is never seen, and its "
    "guardrail stays green. Add a test where the agent must call it. When no message "
    "should make it, check once by hand that the call is recorded.\n"
)


def test_i60_an_unproven_forbid_is_named_and_exits_0(tmp_path: Path) -> None:
    result = runner.invoke(app, ["vacuum", str(_spec(tmp_path, UNPROVEN))])
    assert result.exit_code == 0, result.output
    assert "    ✓ Orders › never refunds from chat\n" + LINE in result.output
    assert result.output.endswith("  0 vacuous of 1\n" + CLOSING)


def test_i60_a_vacuous_test_beside_it_still_exits_1(tmp_path: Path) -> None:
    result = runner.invoke(app, ["vacuum", str(_spec(tmp_path, UNPROVEN + WEAK))])
    assert result.exit_code == 1, result.output
    assert LINE in result.output
    assert "A vacuous test is green" in result.output
    assert result.output.endswith("must not say.\n" + CLOSING)


def test_i60_with_every_tool_proved_the_output_is_what_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # a short path, which the console does not wrap
    path = _spec(tmp_path, UNPROVEN + PROOF).name
    result = runner.invoke(app, ["vacuum", path])
    assert result.exit_code == 0, result.output
    assert result.output == (
        f"\n  {path}\n"
        "    ✓ Orders › never refunds from chat\n"
        "    ✓ Orders › refunds a broken item\n"
        "\n  0 vacuous of 2\n"
    )


def test_i60_two_specs_print_the_closing_sentence_once(tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        _spec(tmp_path / name, UNPROVEN)
    result = runner.invoke(app, ["vacuum", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert result.output.count(LINE) == 2
    assert result.output.count(CLOSING) == 1


def test_i60_a_tool_name_is_printed_as_it_is_written(tmp_path: Path) -> None:
    tests = UNPROVEN.replace("[refund]", '["[red]x[/red]"]')
    result = runner.invoke(app, ["vacuum", str(_spec(tmp_path, tests))])
    assert result.exit_code == 0, result.output
    assert "seeing a call to: [red]x[/red]\n" in result.output
