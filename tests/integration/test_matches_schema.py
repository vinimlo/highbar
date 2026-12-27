"""I29 end to end: `matches_schema`, a value checked against a JSON Schema, by the real CLI.

The agent here says back the message it gets. When the message is JSON, it also records two
calls that carry the value it holds: in an argument, and as the whole result. The message
`TOKEN` is answered with the token of the request, inside JSON, and `REWRITE` replaces the
file `order.json` with a schema everything fits. One message is answered with an object in
the body, and not with a text.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.integration.test_report import _free_port, _Project

AGENT = """
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer


OBJECT = '{"as": "an object"}'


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
        text = payload["message"].removeprefix("EMPTY")
        if text == "TOKEN":
            text = json.dumps({"id": self.headers["X-Token"]})
        if text == "REWRITE":
            with open("order.json", "w") as schema:
                schema.write('{"type": ["object", "string", "array"]}')
            text = "{}"
        context = {"test": self.headers["X-Highbar-Test"]}
        records = [{"type": "turn"}]
        try:
            value = json.loads(text)
        except ValueError:
            pass
        else:
            records.insert(0, {"type": "tool", "fn": "search", "args": {"filter": value}})
            records.insert(0, {"type": "tool", "fn": "find", "args": {}, "result": value})
        with open(os.environ["HIGHBAR_TRACES_URL"], "a") as traces:
            for record in records:
                traces.write(json.dumps({"v": 1, "context": context, **record}) + "\\n")
        reply = json.loads(text) if payload["message"] == OBJECT else text
        self.answer(json.dumps({"response": reply}).encode())


with open(os.environ["HIGHBAR_TRACES_URL"], "a") as traces:
    traces.write(json.dumps({"v": 1, "type": "hello", "sdk": "test/1", "pid": os.getpid()}) + "\\n")
HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
"""

ORDER = """{type: object, required: [id, items], properties: {id: {type: integer}, \
items: {type: array, items: {type: object, properties: {id: {type: integer}}}}}}"""
GOOD = '{"id": 1042, "items": [{"id": 1}]}'


@pytest.fixture
def project(tmp_path: Path) -> _Project:
    (tmp_path / "agent.py").write_text(AGENT, encoding="utf-8")
    return _Project(tmp_path)


def _spec(project: _Project, *tests: tuple[str, str], extra: str = "") -> str:
    port = _free_port()
    head = _Project.agent(port, start=f"{sys.executable} agent.py {port}", extra=extra)
    body = "".join(
        f"      - name: t{i}\n        trigger: {json.dumps(message)}\n"
        f"        expect: {{{expect}}}\n"
        for i, (message, expect) in enumerate(tests)
    )
    path = project.root / "agent.highbar.yaml"
    path.write_text(f"{head}suites:\n  - name: S\n    tests:\n{body}", encoding="utf-8")
    return path.name


def _tests(project: _Project) -> list[dict[str, Any]]:
    return project.data()["specs"][0]["tests"]


def _errors(test: dict[str, Any]) -> list[str]:
    return [e for p in test["phrasings"] for x in p["executions"] for e in x["errors"]]


def _cli(
    project: _Project, *args: str, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "highbar.cli.main", *args],
        cwd=cwd or project.root,
        env=project.env,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.timeout(40)
def test_i29_a_reply_that_fits_passes_and_every_other_fails(project: _Project) -> None:
    replies = {
        GOOD: None,
        '{"id": 1042}': "Response does not fit the schema: 'items' is a required property.",
        '{"id": 1042, "items": [{"id": "x"}]}': (
            "Response does not fit the schema at items[0].id: 'x' is not of type 'integer'."
        ),
        "Your order is on its way": "Response is not JSON.",
        f"```json\n{GOOD}\n```": "Response is not JSON.",
        '{"id": NaN, "items": []}': "Response is not JSON.",
        "EMPTY": "Response is not JSON.",
    }

    result = project.run(
        _spec(project, *((reply, f"response: {{matches_schema: {ORDER}}}") for reply in replies))
    )

    assert result.returncode == 1, result.stdout + result.stderr
    for test, (reply, said) in zip(_tests(project), replies.items(), strict=True):
        if said is None:
            assert test["status"] == "passed"
            continue
        assert test["status"] == "failed", reply
        (error,) = _errors(test)
        assert error == f"{said} Got: {reply.removeprefix('EMPTY')!r}"
    assert "at items[0].id: 'x' is not of type 'integer'" in " ".join(result.stdout.split())


@pytest.mark.timeout(40)
def test_i29_a_body_that_holds_the_object_itself_needs_its_path(project: _Project) -> None:
    expect = "response: {matches_schema: {type: object, required: [%s]}}"
    message = '{"as": "an object"}'
    tests = ((message, expect % "as"), (message, expect % "id"))

    result = project.run(_spec(project, *tests, extra="  response: response\n"))

    assert result.returncode == 1, result.stdout + result.stderr
    assert [test["status"] for test in _tests(project)] == ["passed", "failed"]


@pytest.mark.timeout(40)
def test_i29_an_empty_reply_is_failed_next_to_a_negative_too(project: _Project) -> None:
    expect = 'response: {matches_schema: {type: object}, not_contains: "refund"}'

    result = project.run(_spec(project, ("EMPTY", expect)))

    assert result.returncode == 1, result.stdout + result.stderr
    (test,) = _tests(project)
    assert test["status"] == "failed"
    assert _errors(test) == ["Response is not JSON. Got: ''"]


@pytest.mark.timeout(40)
@pytest.mark.parametrize(
    ("call", "said"),
    [
        ("name: search, params: {filter: {matches_schema: %s}}", "params: expected"),
        ("name: find, returns: {matches_schema: %s}", "returns: expected"),
    ],
    ids=["params", "returns"],
)
def test_i29_a_value_of_a_call(project: _Project, call: str, said: str) -> None:
    expect = f"function_calls: [{{{call % ORDER}}}]"

    result = project.run(_spec(project, (GOOD, expect), ('{"id": "1042", "items": []}', expect)))

    assert result.returncode == 1, result.stdout + result.stderr
    fits, not_ = _tests(project)
    assert (fits["status"], not_["status"]) == ("passed", "failed")
    (error,) = _errors(not_)
    assert said in error


TRAPS = {
    "a typo": ("{type: object, requred: [id]}", "did you mean 'required'?"),
    "nothing": ("{}", "checks nothing"),
    "no type": ("{properties: {id: {type: integer}}, required: [id]}", "add type: object"),
    "a format": ("{type: string, format: phone}", "format 'phone'"),
    "a ref": ('{$ref: "https://example.com/order.json"}', "nothing is fetched"),
}


@pytest.mark.timeout(40)
@pytest.mark.parametrize("trap", TRAPS)
def test_i29_validate_refuses_the_schemas_a_wrong_reply_fits(project: _Project, trap: str) -> None:
    schema, said = TRAPS[trap]
    spec = _spec(project, ("hi", f"response: {{matches_schema: {schema}}}"))

    result = _cli(project, "validate", spec)

    assert result.returncode == 2, result.stdout + result.stderr
    text = " ".join((result.stdout + result.stderr).split())
    assert "response.matches_schema" in text and said in text


@pytest.mark.timeout(40)
def test_i29_a_path_starts_where_highbar_runs(project: _Project) -> None:
    (project.root / "order.json").write_text('{"type": "object", "required": ["id"]}')
    spec = _spec(project, ("hi", "response: {matches_schema: order.json}"))
    elsewhere = project.root / "elsewhere"
    elsewhere.mkdir()

    assert _cli(project, "validate", spec).returncode == 0
    result = _cli(project, "validate", str(project.root / spec), cwd=elsewhere)

    assert result.returncode == 2
    text = "".join((result.stdout + result.stderr).split())
    assert "elsewhere/order.json" in text
    assert "arelativepathstartswherehighbarruns" in text


@pytest.mark.timeout(40)
def test_i29_a_file_that_changes_during_the_run_changes_no_check(project: _Project) -> None:
    (project.root / "order.json").write_text('{"type": "object", "required": ["id"]}')
    expect = "response: {matches_schema: order.json}"

    result = project.run(_spec(project, ("REWRITE", expect), ('{"other": 1}', expect)))

    assert "string" in (project.root / "order.json").read_text()  # the agent rewrote it
    assert result.returncode == 1, result.stdout + result.stderr
    assert [test["status"] for test in _tests(project)] == ["failed", "failed"]


@pytest.mark.timeout(40)
def test_i29_a_secret_in_the_value_is_masked(project: _Project) -> None:
    secret = "s3cr3t-value-0123"
    project.variables["HB29_TOKEN"] = secret
    headers = '  request:\n    headers:\n      X-Token: "${HB29_TOKEN}"\n'
    schema = "{type: object, properties: {id: {type: integer}}}"

    result = project.run(
        _spec(project, ("TOKEN", f"response: {{matches_schema: {schema}}}"), extra=headers)
    )

    assert result.returncode == 1, result.stdout + result.stderr
    (error,) = _errors(_tests(project)[0])
    assert "at id: '${HB29_TOKEN}' is not of type 'integer'" in error
    assert secret not in result.stdout + result.stderr
    assert secret not in project.report.read_text(encoding="utf-8")


@pytest.mark.timeout(60)
def test_i29_rounds_with_different_schemas_are_not_compared(project: _Project) -> None:
    schema = project.root / "order.json"
    schema.write_text('{"type": "object", "required": ["id"]}')
    same = (GOOD, 'response: {contains: "1042"}')
    spec = _spec(project, (GOOD, "response: {matches_schema: order.json}"), same)
    reports = [project.root / "before.json", project.root / "after.json"]
    for report, required in zip(reports, ("id", "items"), strict=True):
        schema.write_text(json.dumps({"type": "object", "required": [required]}))
        assert project.run(spec).returncode == 0
        project.report.rename(report)

    result = _cli(project, "compare", "--base", str(reports[0]), "--head", str(reports[1]))

    assert "definition changed between reports: not compared" in " ".join(result.stdout.split())


@pytest.mark.timeout(40)
@pytest.mark.parametrize("uses", [False, True])
def test_i29_the_library_is_loaded_only_by_a_spec_that_uses_it(
    project: _Project, uses: bool
) -> None:
    # One that cannot be loaded comes first in the path of highbar, and of no one else.
    broken = project.root / "broken"
    broken.mkdir()
    (broken / "jsonschema.py").write_text('raise ImportError("jsonschema was loaded")')
    project.variables["PYTHONPATH"] = str(broken)
    matcher = "matches_schema: {type: object}" if uses else 'contains: "id"'

    result = project.run(_spec(project, (GOOD, f"response: {{{matcher}}}")))

    assert (result.returncode != 0) is uses, result.stdout + result.stderr
    assert ("jsonschema was loaded" in result.stdout + result.stderr) is uses
