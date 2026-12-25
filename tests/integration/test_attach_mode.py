"""Attach mode end to end: the agent is already running, highbar only talks to it (D5).

Each test starts tests/fixtures/server.py itself, with HIGHBAR_TRACES_URL pointing at
a file in the test's directory, and runs the real CLI against it.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from highbar.adapters.ports import accepts_connections

SERVER = Path(__file__).resolve().parents[1] / "fixtures" / "server.py"

# Prints a session whose conversation_id is derived from the test id, as a real
# session hook would return the id of the conversation it opened.
SESSION_HOOK = """\
import json, sys
print("opening a conversation...")
print(json.dumps({"conversation_id": int(sys.argv[1][:8], 16)}))
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Attached:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.port = _free_port()
        self.traces = root / "var" / "traces.jsonl"
        self.traces.parent.mkdir()
        (root / "session_hook.py").write_text(SESSION_HOOK, encoding="utf-8")
        self.server: subprocess.Popen[bytes] | None = None

    def start(self, *args: str) -> None:
        env = {**os.environ, "HIGHBAR_TRACES_URL": str(self.traces)}
        self.server = subprocess.Popen(
            [sys.executable, str(SERVER), "--port", str(self.port), *args], env=env
        )
        deadline = time.monotonic() + 10
        while not accepts_connections("127.0.0.1", self.port):
            assert time.monotonic() < deadline, "the stand-in agent did not come up"
            time.sleep(0.05)

    def stop(self) -> None:
        if self.server is not None:
            self.server.kill()
            self.server.wait()

    def spec(self, extra: str = "", expect: str = "function_calls: []") -> str:
        (self.root / "agent.highbar.yaml").write_text(
            f"""\
agent:
  endpoint: "http://127.0.0.1:{self.port}/chat"
  traces: "var/traces.jsonl"
  settle_time: 50
{extra}
suites:
  - name: S
    tests:
      - trigger: "hi"
        expect:
          {expect}
      - trigger: "hello again"
        expect:
          response: {{contains: "ok"}}
""",
            encoding="utf-8",
        )
        return "agent.highbar.yaml"

    def run(self, spec: str, *options: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "highbar.cli.main", "run", spec, *options],
            cwd=self.root,
            env={**os.environ, "COLUMNS": "200"},
            capture_output=True,
            text=True,
            timeout=30,
        )


@pytest.fixture
def attached(tmp_path: Path) -> Iterator[_Attached]:
    agent = _Attached(tmp_path)
    try:
        yield agent
    finally:
        agent.stop()


SESSION = f"""\
  session:
    setup: "{sys.executable} session_hook.py {{{{test.id}}}}"
  request:
    body: {{message: "{{{{message}}}}", conversation_id: "{{{{session.conversation_id}}}}"}}
"""


@pytest.mark.timeout(40)
def test_attach_mode_runs_against_a_running_agent(attached: _Attached) -> None:
    attached.start()

    result = attached.run(attached.spec())

    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 passed" in result.stdout
    # highbar did not start it, so it does not stop it, nor remove its file.
    assert accepts_connections("127.0.0.1", attached.port)
    assert attached.traces.exists()
    assert "Agent log" not in result.stdout


@pytest.mark.timeout(40)
def test_attach_mode_with_nothing_listening_exits_2(attached: _Attached) -> None:
    result = attached.run(attached.spec())

    assert result.returncode == 2, result.stdout + result.stderr
    assert f"nothing answers at 127.0.0.1:{attached.port}" in result.stdout
    assert "Traceback" not in result.stdout + result.stderr


@pytest.mark.timeout(40)
@pytest.mark.parametrize(
    ("running", "path", "why"),
    [
        (False, None, "nothing answers at"),
        (False, "/health", "health check"),
        (True, "/not-the-health-check", "health check"),
    ],
)
def test_an_attached_agent_that_is_down_is_not_said_to_have_failed_to_start(
    attached: _Attached, running: bool, path: str | None, why: str
) -> None:
    """highbar never starts this agent, so it cannot say that it could not."""
    if running:
        attached.start()
    health = f'  health: "http://127.0.0.1:{attached.port}{path}"\n' if path else ""

    result = attached.run(attached.spec(health), "--report", "json=report.json")

    assert result.returncode == 2, result.stdout + result.stderr
    said = f"agent.highbar.yaml: the agent is not ready: {why}"
    assert said in result.stdout
    assert "could not start" not in result.stdout
    stopped = json.loads((attached.root / "report.json").read_text(encoding="utf-8"))["stopped"]
    assert said in stopped["message"]
    # Readers of the report know this reason: only the sentence changes.
    assert stopped["reason"] == "agent_start_failed"


@pytest.mark.timeout(40)
def test_attach_mode_correlates_by_session(attached: _Attached) -> None:
    attached.start()
    spec = attached.spec(
        SESSION + '  correlate: {conversation_id: "{{session.conversation_id}}"}\n'
    )

    result = attached.run(spec)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 passed" in result.stdout


@pytest.mark.timeout(40)
def test_attach_mode_correlate_on_a_key_the_agent_never_writes_is_not_observed(
    attached: _Attached,
) -> None:
    attached.start()
    spec = attached.spec(SESSION + '  correlate: {account_id: "{{session.conversation_id}}"}\n')

    result = attached.run(spec)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "not observed" in result.stdout


@pytest.mark.timeout(40)
def test_attach_mode_without_instrumentation_is_not_observed(attached: _Attached) -> None:
    attached.start("--no-traces")
    # The file is there (left by an earlier agent), but this one writes nothing to it.
    attached.traces.write_text("", encoding="utf-8")

    result = attached.run(attached.spec())

    assert result.returncode == 1, result.stdout + result.stderr
    assert "not observed: nothing was written to" in result.stdout


@pytest.mark.timeout(40)
def test_fr3_a_wrong_traces_path_exits_2_before_any_message(attached: _Attached) -> None:
    """The rehearsal's run sent every message (three real transfers) to find out."""
    attached.start()
    spec = attached.spec()
    path = attached.root / spec
    path.write_text(
        path.read_text(encoding="utf-8").replace("var/traces.jsonl", "var/trace.jsonl"),
        encoding="utf-8",
    )

    result = attached.run(spec)

    assert result.returncode == 2, result.stdout + result.stderr
    assert f"{attached.root / 'var' / 'trace.jsonl'} does not exist" in result.stdout
    # The agent wrote its hello when it started, and no turn: no message reached it.
    records = attached.traces.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["type"] for line in records] == ["hello"]


@pytest.mark.timeout(40)
def test_hb6_a_missing_trace_file_named_by_a_variable_shows_its_path(
    attached: _Attached, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One variable for the traces path in the compose file, the spec and the Makefile:
    masked, it hid the very path the error is about."""
    attached.start()
    monkeypatch.setenv("HB_TRACES_DIR", "var-elsewhere")
    spec = attached.spec()
    path = attached.root / spec
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            '"var/traces.jsonl"', '"./${HB_TRACES_DIR}/traces.jsonl"'
        ),
        encoding="utf-8",
    )

    result = attached.run(spec)

    assert result.returncode == 2, result.stdout + result.stderr
    assert f"{attached.root / 'var-elsewhere' / 'traces.jsonl'} does not exist" in result.stdout


@pytest.mark.timeout(40)
def test_hb15_a_directory_as_the_trace_file_exits_2_with_its_name(attached: _Attached) -> None:
    """What Docker leaves when a bind mount names a file that is not there yet."""
    attached.start()
    spec = attached.spec()
    path = attached.root / spec
    path.write_text(
        path.read_text(encoding="utf-8").replace("var/traces.jsonl", "var/mounted.jsonl"),
        encoding="utf-8",
    )
    (attached.root / "var" / "mounted.jsonl").mkdir()

    result = attached.run(spec)

    assert result.returncode == 2, result.stdout + result.stderr
    assert f"{attached.root / 'var' / 'mounted.jsonl'} is a directory, not a file" in result.stdout
    assert "Traceback" not in result.stdout + result.stderr
    records = attached.traces.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["type"] for line in records] == ["hello"]


def _traces_at(attached: _Attached, spec: str, traces: str) -> None:
    path = attached.root / spec
    path.write_text(
        path.read_text(encoding="utf-8").replace("var/traces.jsonl", traces), encoding="utf-8"
    )


@pytest.mark.timeout(40)
def test_hb15_one_file_per_process_is_read_through_a_glob(attached: _Attached) -> None:
    """The server writes its own file, and a worker that has handled nothing yet, its own."""
    folder = attached.root / "var" / "traces"
    folder.mkdir()
    attached.traces = folder / "server.jsonl"
    (folder / "worker.jsonl").write_text(
        json.dumps({"v": 1, "type": "hello", "ts": 1.0, "pid": 2}) + "\n", encoding="utf-8"
    )
    attached.start()
    spec = attached.spec()
    _traces_at(attached, spec, "var/traces/*.jsonl")

    result = attached.run(spec)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 passed" in result.stdout


@pytest.mark.timeout(40)
def test_hb15_a_process_that_ended_does_not_vouch_for_a_tool(attached: _Attached) -> None:
    """An old build declared refund and exited; the running code may call it unrecorded."""
    folder = attached.root / "var" / "traces"
    folder.mkdir()
    attached.traces = folder / "server.jsonl"
    hello = {"v": 1, "type": "hello", "ts": 1.0}
    (folder / "worker-2.jsonl").write_text(
        json.dumps({**hello, "pid": 2, "tools": ["get_order"]}) + "\n", encoding="utf-8"
    )
    (folder / "worker-3.jsonl").write_text(
        json.dumps({**hello, "pid": 3, "tools": ["get_order", "refund"]})
        + "\n"
        + json.dumps({"v": 1, "type": "bye", "ts": 2.0, "pid": 3})
        + "\n",
        encoding="utf-8",
    )
    attached.start()
    spec = attached.spec(expect="forbid: [refund]")
    _traces_at(attached, spec, "var/traces/*.jsonl")

    result = attached.run(spec)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "cannot see calls to 'refund'" in result.stdout


@pytest.mark.timeout(40)
def test_hb15_a_glob_that_matches_no_file_exits_2_before_any_message(
    attached: _Attached,
) -> None:
    attached.start()
    spec = attached.spec()
    _traces_at(attached, spec, "var/traces/*.jsonl")

    result = attached.run(spec)

    assert result.returncode == 2, result.stdout + result.stderr
    pattern = attached.root / "var" / "traces" / "*.jsonl"
    assert f"no file matches agent.traces {pattern}" in result.stdout
    records = attached.traces.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["type"] for line in records] == ["hello"]


@pytest.mark.timeout(40)
def test_session_hook_that_cannot_load_exits_2_before_any_agent(attached: _Attached) -> None:
    marker = attached.root / "STARTED"
    (attached.root / "agent.highbar.yaml").write_text(
        f"""\
agent:
  start: "{sys.executable} -c \\"open('STARTED', 'w')\\""
  endpoint: "http://127.0.0.1:{attached.port}/chat"
  session:
    setup: {{python: "no_such_module_for_highbar:open"}}
suites:
  - name: S
    tests:
      - trigger: "hi"
        expect: {{response: {{contains: "ok"}}}}
""",
        encoding="utf-8",
    )

    result = attached.run("agent.highbar.yaml")

    assert result.returncode == 2, result.stdout + result.stderr
    assert "cannot import 'no_such_module_for_highbar'" in result.stdout
    assert not marker.exists()
