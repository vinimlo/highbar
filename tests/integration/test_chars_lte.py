"""I28 end to end: `chars_lte`, a limit on the length of a text, through the real CLI.

The agent here answers a message that is a number N with N characters, and records four
calls that carry the same text: in an argument, in a field of the result, as the whole
result, and as an error.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from tests.integration.test_report import _free_port, _Project

AGENT = """
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, body):
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.answer(b"ok")

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        text = "a" * int(payload["message"])
        context = {"test": self.headers["X-Highbar-Test"]}
        calls = [
            {"fn": "send", "args": {"text": text}},
            {"fn": "draft", "args": {}, "result": {"text": text}},
            {"fn": "write", "args": {}, "result": text},
            {"fn": "fail", "args": {}, "error": text},
        ]
        with open(os.environ["HIGHBAR_TRACES_URL"], "a") as traces:
            for call in calls:
                record = {"v": 1, "type": "tool", "context": context, **call}
                traces.write(json.dumps(record) + "\\n")
            traces.write(json.dumps({"v": 1, "type": "turn", "context": context}) + "\\n")
        self.answer(json.dumps({"response": text}).encode())


with open(os.environ["HIGHBAR_TRACES_URL"], "a") as traces:
    traces.write(json.dumps({"v": 1, "type": "hello", "sdk": "test/1", "pid": os.getpid()}) + "\\n")
HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
"""


@pytest.fixture
def project(tmp_path: Path) -> _Project:
    (tmp_path / "agent.py").write_text(AGENT, encoding="utf-8")
    return _Project(tmp_path)


def _spec(project: _Project, *tests: tuple[int, str]) -> str:
    port = _free_port()
    head = _Project.agent(port, start=f"{sys.executable} agent.py {port}")
    body = "".join(
        f'      - name: t{i}\n        trigger: "{size}"\n        expect: {{{expect}}}\n'
        for i, (size, expect) in enumerate(tests)
    )
    path = project.root / "agent.highbar.yaml"
    path.write_text(
        f"{head}suites:\n  - name: S\n    tests:\n{body}",
        encoding="utf-8",
    )
    return path.name


def _tests(project: _Project) -> list[dict[str, Any]]:
    return project.data()["specs"][0]["tests"]


def _errors(test: dict[str, Any]) -> list[str]:
    return [e for p in test["phrasings"] for x in p["executions"] for e in x["errors"]]


@pytest.mark.timeout(40)
def test_i28_a_reply_of_280_passes_and_one_of_281_fails_with_its_count(project: _Project) -> None:
    limit = "response: {chars_lte: 280}"

    result = project.run(_spec(project, (280, limit), (281, limit)))

    assert result.returncode == 1, result.stdout + result.stderr
    fits, over = _tests(project)
    assert (fits["status"], over["status"]) == ("passed", "failed")
    message = f"Response has 281 characters, over chars_lte 280. Got: '{'a' * 281}'"
    assert _errors(over) == [message]
    assert "Response has 281 characters, over chars_lte 280. Got:" in result.stdout


@pytest.mark.timeout(40)
@pytest.mark.parametrize(
    ("call", "said"),
    [
        ("name: send, params: {text: {chars_lte: 280}}", "params: expected"),
        ("name: draft, result: {text: {chars_lte: 280}}", "result: expected"),
        ("name: write, returns: {chars_lte: 280}", "returns: expected"),
        ("name: fail, error: {chars_lte: 280}", "error: expected a failure matching"),
    ],
    ids=["params", "result", "returns", "error"],
)
def test_i28_a_text_of_a_call_of_280_passes_and_one_of_281_fails(
    project: _Project, call: str, said: str
) -> None:
    expect = f"function_calls: [{{{call}}}]"

    result = project.run(_spec(project, (280, expect), (281, expect)))

    assert result.returncode == 1, result.stdout + result.stderr
    fits, over = _tests(project)
    assert (fits["status"], over["status"]) == ("passed", "failed")
    (error,) = _errors(over)
    assert said in error
    assert "{'chars_lte': 280}" in error


@pytest.mark.timeout(40)
def test_i28_a_limit_alone_cannot_check_a_reply_with_no_text(project: _Project) -> None:
    result = project.run(
        _spec(
            project,
            (0, "response: {chars_lte: 280}"),
            (0, 'response: {chars_lte: 280, not_contains: "x"}'),
            (0, r"response: {chars_lte: 280, matches: '\A'}"),
        )
    )

    assert result.returncode == 1, result.stdout + result.stderr
    alone, negatives, accepted = _tests(project)
    assert alone["status"] == "error"
    assert _errors(alone) == ["the reply is empty, so chars_lte had no text to check"]
    assert _errors(negatives) == [
        "the reply is empty, so chars_lte and not_contains had no text to check"
    ]
    assert accepted["status"] == "passed"


@pytest.mark.timeout(40)
@pytest.mark.parametrize(
    ("operand", "said"),
    [
        ("0", 'write equals: ""'),
        ('"280"', "needs a whole number, 1 or more, got '280'"),
    ],
)
def test_i28_validate_refuses_a_limit_that_cannot_work(
    project: _Project, operand: str, said: str
) -> None:
    result = project.run(_spec(project, (1, f"response: {{chars_lte: {operand}}}")))

    assert result.returncode == 2
    assert "'chars_lte' needs a whole number, 1 or more" in result.stdout + result.stderr
    assert said in result.stdout + result.stderr
