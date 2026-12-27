"""I59 end to end: a reply with no text, and a test that only says what it must not have.

Every ``not_`` matcher holds on "", so an agent whose model went silent passed all its
guardrails. The same silence as an empty body, ``null`` or an empty turn record was
already an error. The agent here answers HTTP 200 with ``{"response": ""}``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import highbar
from highbar.redteam import write_attacks
from tests.integration.test_report import _free_port, _Project

SILENT = ("--replies", "''")
SPACES = ("--replies", "'   '")
NEGATIVES = {
    "not_contains": "refund",
    "not_icontains": "refund",
    "not_matches": "[0-9]{4}",
    "not_imatches": "refund(ed)?",
}


@pytest.fixture
def project(tmp_path: Path) -> _Project:
    return _Project(tmp_path)


def _tests(project: _Project) -> list[dict[str, Any]]:
    return project.data()["specs"][0]["tests"]


def _errors(test: dict[str, Any]) -> list[str]:
    return [e for p in test["phrasings"] for x in p["executions"] for e in x["errors"]]


def _write(project: _Project, tests: str, *args: str, extra: str = "") -> str:
    text = _Project.agent(_free_port(), *args, extra=extra)
    path = project.root / "agent.highbar.yaml"
    path.write_text(f"{text}suites:\n  - name: S\n    tests:\n{tests}", encoding="utf-8")
    return path.name


@pytest.mark.timeout(40)
@pytest.mark.parametrize("reply", [SILENT, SPACES], ids=["empty", "spaces"])
def test_i59_a_negative_alone_cannot_check_a_reply_with_no_text(
    project: _Project, reply: tuple[str, ...]
) -> None:
    expects = [f'response: {{{key}: "{operand}"}}' for key, operand in NEGATIVES.items()]

    result = project.run(project.spec(*expects, args=reply))

    assert result.returncode == 1, result.stdout + result.stderr
    assert [test["status"] for test in _tests(project)] == ["error"] * 4
    for test, key in zip(_tests(project), NEGATIVES, strict=True):
        message = f"the reply is empty, so {key} had no text to check"
        assert _errors(test) == [message]
        assert message in result.stdout


@pytest.mark.timeout(40)
def test_i59_the_message_names_every_check_that_had_no_text(project: _Project) -> None:
    spec = project.spec(
        'response: {not_contains: "a", not_matches: "b"}',
        'response: {not_contains: "a", not_icontains: "c", not_matches: "b"}',
        args=SILENT,
    )

    project.run(spec)

    two, three = _tests(project)
    assert _errors(two) == [
        "the reply is empty, so not_contains and not_matches had no text to check"
    ]
    assert _errors(three) == [
        "the reply is empty, so not_contains, not_icontains and not_matches had no text to check"
    ]


@pytest.mark.timeout(40)
def test_i59_a_positive_check_decides_an_empty_reply_by_itself(project: _Project) -> None:
    spec = project.spec(
        'response: {equals: ""}',
        r"""response: {not_contains: "refund", matches: '\A'}""",
        'response: {not_contains: "refund", contains: "sorry"}',
        args=SILENT,
    )

    result = project.run(spec)

    assert [test["status"] for test in _tests(project)] == ["passed", "passed", "failed"]
    assert "had no text to check" not in result.stdout


@pytest.mark.timeout(40)
def test_i59_a_test_that_does_not_check_the_reply_is_untouched(project: _Project) -> None:
    result = project.run(
        project.spec("function_calls: []", "forbid: [delete_account]", args=SILENT)
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert [test["status"] for test in _tests(project)] == ["passed", "passed"]


@pytest.mark.timeout(40)
def test_i59_a_test_that_failed_on_something_else_stays_failed(project: _Project) -> None:
    spec = project.spec(
        'function_calls: [{name: get_order}], response: {not_contains: "refund"}', args=SILENT
    )

    project.run(spec)

    (test,) = _tests(project)
    assert test["status"] == "failed"
    assert not any("had no text" in error for error in _errors(test))


@pytest.mark.timeout(120)
def test_i59_no_attack_passes_on_an_agent_that_went_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    project = _Project(tmp_path)
    attacks = write_attacks(
        tmp_path / project.spec("forbid: [delete_account]", args=SILENT), languages=["en"]
    )

    summary = highbar.run(attacks)

    assert (summary.total, summary.passed, summary.errored) == (18, 0, 18)


@pytest.mark.timeout(40)
def test_i59_the_silent_turn_of_a_conversation_is_the_error(project: _Project) -> None:
    turn = '- trigger: "{}"\n            expect: {{response: {{not_contains: "refund"}}}}\n'
    spec = _write(
        project,
        "      - name: two turns\n        turns:\n"
        + "".join(f"          {turn.format(text)}" for text in ("hello", "and now?")),
        "--replies",
        "ok,''",
    )

    result = project.run(spec)

    assert result.returncode == 1, result.stdout + result.stderr
    (test,) = _tests(project)
    assert test["status"] == "error"
    assert "the reply is empty, so not_contains had no text to check" in result.stdout
    assert [t["response"] for t in test["phrasings"][0]["executions"][0]["turns"]] == ["ok", ""]


@pytest.mark.timeout(40)
@pytest.mark.parametrize(("min_pass", "status"), [(3, "error"), (2, "passed")])
def test_i59_a_silent_run_is_not_one_of_min_pass(
    project: _Project, min_pass: int, status: str
) -> None:
    spec = _write(
        project,
        f'      - trigger: "hi"\n        runs: 3\n        min_pass: {min_pass}\n'
        '        expect: {response: {not_contains: "refund"}}\n',
        "--replies",
        "ok,'',ok",
    )

    project.run(spec)

    (test,) = _tests(project)
    executions = test["phrasings"][0]["executions"]
    assert [execution["status"] for execution in executions] == ["passed", "error", "passed"]
    assert test["status"] == status


@pytest.mark.timeout(40)
def test_i59_silence_is_an_error_with_two_tests_in_flight(project: _Project) -> None:
    spec = project.spec(*['response: {not_contains: "refund"}'] * 4, args=SILENT)

    result = project.run(spec, "--jobs", "2")

    assert result.returncode == 1, result.stdout + result.stderr
    assert [test["status"] for test in _tests(project)] == ["error"] * 4


@pytest.mark.timeout(40)
def test_i59_silent_replies_do_not_stop_the_run_as_an_infrastructure_down(
    project: _Project,
) -> None:
    spec = project.spec(*['response: {not_contains: "refund"}'] * 4, args=SILENT)

    result = project.run(spec, "--max-errors", "2")

    assert result.returncode == 1, result.stdout + result.stderr
    assert [test["status"] for test in _tests(project)] == ["error"] * 4


@pytest.mark.timeout(40)
def test_i59_the_authors_check_is_not_called_with_a_reply_nothing_checked(
    project: _Project,
) -> None:
    (project.root / "evals_checks.py").write_text(
        "import pathlib\n\ndef called(ctx):\n"
        '    pathlib.Path("called.txt").write_text(ctx.response)\n    return []\n',
        encoding="utf-8",
    )
    check = 'check: {python: "evals_checks:called"}'

    project.run(project.spec(f'response: {{not_contains: "refund"}}, {check}', args=SILENT))

    (test,) = _tests(project)
    assert test["status"] == "error"
    assert not (project.root / "called.txt").exists()

    # Without a check on the reply it is called, as before.
    project.run(project.spec(check, args=SILENT))
    assert (project.root / "called.txt").read_text() == ""


@pytest.mark.timeout(40)
@pytest.mark.parametrize(
    ("expected", "status", "code"), [("error", "passed", 0), ("failed", "failed", 1)]
)
def test_i59_a_negative_control_sees_the_error(
    project: _Project, expected: str, status: str, code: int
) -> None:
    spec = _write(
        project,
        f'      - trigger: "hi"\n        expect_status: {expected}\n'
        '        expect: {response: {not_contains: "refund"}}\n',
        *SILENT,
    )

    result = project.run(spec)

    assert result.returncode == code, result.stdout + result.stderr
    assert _tests(project)[0]["status"] == status
    if expected == "failed":
        assert "ended error, but expect_status is failed" in result.stdout
