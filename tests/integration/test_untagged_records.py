"""A model call or a retrieval from a thread that lost the test, through the real CLI and SDK.

The agent makes its second call in a thread of its own, without `contextvars.copy_context()`.
The run was green with a call too many, and said nothing.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.integration.test_report import _free_port

AGENT = """\
import sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from highbar import Highbar

hb = Highbar()
RECORD = {"llm": lambda n: hb.llm(model="m"), "retrieval": lambda n: hb.retrieval(tokens=n)}
write, where = RECORD[sys.argv[2]], sys.argv[3]


class Agent(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        with hb.turn(test=self.headers.get("X-Highbar-Test")) as turn:
            write(5)
            if where == "thread":
                lost = threading.Thread(target=write, args=(500,))
                lost.start()
                lost.join()
            else:
                write(500)
            turn.response = "ok"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"response": "ok"}')

    def log_message(self, *args):
        pass


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Agent).serve_forever()
"""


@pytest.mark.timeout(40)
@pytest.mark.parametrize(
    ("kind", "expect", "what"),
    [
        ("llm", "llm: {max_calls: 1}", "a model call"),
        ("retrieval", "retrieval: {max_tokens: 100}", "a retrieval"),
    ],
)
@pytest.mark.parametrize("where", ["thread", "request"])
def test_a_record_from_a_thread_that_lost_the_test_is_no_green(
    tmp_path: Path, kind: str, expect: str, what: str, where: str
) -> None:
    (tmp_path / "agent.py").write_text(AGENT, encoding="utf-8")
    port = _free_port()
    (tmp_path / "a.highbar.yaml").write_text(
        f'agent:\n  start: "{sys.executable} agent.py {port} {kind} {where}"\n'
        f'  endpoint: "http://127.0.0.1:{port}/chat"\n'
        f'  health: "http://127.0.0.1:{port}/health"\n  settle_time: 50\n'
        f"suites:\n  - name: S\n    tests:\n      - trigger: hi\n        expect: {{{expect}}}\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, "-m", "highbar.cli.main", "run", "a.highbar.yaml"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )

    said = " ".join(result.stdout.split())
    assert result.returncode == 1, result.stdout + result.stderr
    if where == "request":
        assert "1 failed" in said and "carry no test context" not in said, said
        return
    assert "0 passed | 1 error" in said, said
    assert f"cannot tell which test made {what}: no test in its context" in said
    assert said.count(f"some `{kind}` records carry no test context") == 1, said
