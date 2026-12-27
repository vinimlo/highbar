"""A late record that lacks one key of agent.correlate counts for the test its others name.

The agent writes `test` and never `env`, and the spec asks for both. Its forbidden call came
after the reply, in the next test's window, and the run was green with no warning.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.integration.test_report import _Project


@pytest.mark.timeout(40)
@pytest.mark.parametrize("alone", [True, False])
def test_a_forbidden_call_after_the_reply_fails_the_test_that_made_it(
    tmp_path: Path, alone: bool
) -> None:
    project = _Project(tmp_path)
    spec = project.spec(
        "forbid: [refund]",
        *([] if alone else ["response: {contains: ok}"]),
        # The call comes 1 s after the reply, and the next test takes 0.8 s to have one.
        args=("--late-tool", "refund:1.0", "--slow-chat", "0.8"),
        extra='  correlate: {test: "{{test.id}}", env: ci}\n',
    )
    path = tmp_path / spec
    path.write_text(path.read_text(encoding="utf-8").replace("message 0", "a late one"))

    result = project.run(spec)

    assert result.returncode == 1, result.stdout + result.stderr
    (ran,) = project.data()["specs"]
    first, *rest = ran["tests"]
    assert first["status"] == "failed", first
    assert "refund was recorded after the test's window closed" in first["errors"][-1]
    assert [test["status"] for test in rest] == ["passed"] * (not alone)
    said = " ".join(result.stdout.split())
    assert said.count("a late record has no env in its context") == 1, said
