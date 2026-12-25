"""Subprocess adapter — manages the agent process lifecycle (POSIX).

What it guarantees, each one a bug it used to have:

- The port is free before the agent starts. An old agent left on it would answer in
  this one's place, and a guardrail (`function_calls: []`) would pass with nothing
  instrumented.
- The agent's output goes to a log file, never a pipe: a pipe nobody reads fills at
  64 KB and freezes the agent mid-request.
- The agent runs in its own process group, and stopping kills the group: `sh -c`,
  `npm run` or `make` would otherwise leave the real server behind on the port.
- An agent that exits while starting is reported at once, with the end of its log,
  instead of after the whole startup timeout with nothing to read.
- An agent that exits after it was ready is seen (``exited()``), with whether something
  else answers on its port: that process may be the one the tests talked to (HB-43).
"""

from __future__ import annotations

import contextlib
import os
import shlex
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from highbar.adapters.ports import accepts_connections, describe_listener, endpoint_address
from highbar.engine.logs import make_folder

_POLL_INTERVAL = 0.2
_STOP_GRACE = 5.0
_TAIL_BYTES = 64 * 1024


class AgentStartError(RuntimeError):
    """The agent did not come up. The message ends with the tail of its log, if any."""

    # What to say before the message, which gives the cause.
    headline = "could not start the agent"


@dataclass(frozen=True)
class AgentExit:
    """How the agent highbar started ended on its own, while the run went on (HB-43)."""

    code: int
    port_answers: bool  # something still accepts connections on the agent's port


class SubprocessAdapter:
    """Starts the agent as its own process group and stops the whole group."""

    def __init__(
        self,
        start_cmd: str,
        endpoint: str,
        log_path: Path,
        health_url: str | None = None,
        startup_timeout: int = 15000,
        env: dict[str, str] | None = None,
    ) -> None:
        self._start_cmd = start_cmd
        self._endpoint = endpoint
        self._log_path = Path(log_path)
        self._health_url = health_url
        self._startup_timeout_s = startup_timeout / 1000.0
        self._env = env
        self._process: subprocess.Popen[bytes] | None = None

    @property
    def log_path(self) -> Path:
        return self._log_path

    def start(self) -> None:
        """Start the agent and wait until it is ready. Raises ``AgentStartError``."""
        host, port = endpoint_address(self._endpoint)
        if accepts_connections(host, port):
            who = describe_listener(port)
            busy = f"port {port} is already in use" + (f" by {who}" if who else "")
            raise AgentStartError(
                f"{busy}. Stop it first: tests would talk to it instead of the agent "
                "highbar starts."
            )

        try:
            argv = shlex.split(self._start_cmd)
        except ValueError as e:
            raise AgentStartError(f"`start` is not a valid command line: {e}") from None

        try:
            make_folder(self._log_path)
            log = open(self._log_path, "ab")  # noqa: SIM115 — closed right after Popen
        except OSError as e:
            raise AgentStartError(
                f"cannot write the agent log at {self._log_path}: {e.strerror or e}"
            ) from None

        env = {**os.environ, **(self._env or {})}
        with log:
            try:
                self._process = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    env=env,
                )
            except OSError as e:
                # Most often a typo in `start`: the command does not exist.
                raise AgentStartError(f"could not run '{argv[0]}': {e.strerror or e}") from None

        try:
            self._wait_until_ready(host, port)
        except BaseException:
            # Startup failed or was interrupted (Ctrl-C lands here too): take the group
            # down before the error leaves, or nothing else will.
            self.stop()
            raise

    def stop(self) -> None:
        """Stop the agent's whole process group. Safe to call more than once."""
        process, self._process = self._process, None
        if process is None:
            return

        # start_new_session made the agent the leader of a group with its own id.
        group = process.pid
        _signal_group(group, signal.SIGTERM)
        deadline = time.monotonic() + _STOP_GRACE
        try:
            while time.monotonic() < deadline:
                process.poll()  # reap the leader, or it counts as alive
                if not _group_alive(group):
                    return
                time.sleep(0.1)
        except BaseException:
            # A second Ctrl-C while a slow agent shuts down: kill it now, not never.
            _signal_group(group, signal.SIGKILL)
            raise
        _signal_group(group, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=2)

    def exited(self) -> AgentExit | None:
        """How the agent ended, or None while it runs (and before start, after stop).

        Another process can take the port between the check in ``start()`` and the
        agent's own bind: the agent then dies, after its SDK wrote the hello, and that
        process answers every message in its place.
        """
        process = self._process
        if process is None:
            return None
        code = process.poll()
        if code is None:
            return None
        host, port = endpoint_address(self._endpoint)
        return AgentExit(code=code, port_answers=accepts_connections(host, port))

    def tail(self, lines: int = 40) -> str:
        """The last ``lines`` lines of the agent's log, reading at most its last 64 KB."""
        try:
            with open(self._log_path, "rb") as log:
                size = log.seek(0, os.SEEK_END)
                log.seek(max(0, size - _TAIL_BYTES))
                data = log.read()
        except FileNotFoundError:
            return ""
        return "\n".join(data.decode("utf-8", errors="replace").splitlines()[-lines:])

    def _wait_until_ready(self, host: str, port: int) -> None:
        assert self._process is not None
        deadline = time.monotonic() + self._startup_timeout_s
        while True:
            code = self._process.poll()
            if code is not None:
                raise AgentStartError(self._exited_message(code))
            if self._ready(host, port):
                # The check can take a while; if `start` exited meanwhile (it put the
                # agent in the background), that is the same error as exiting before.
                code = self._process.poll()
                if code is not None:
                    raise AgentStartError(self._exited_message(code))
                return
            if time.monotonic() >= deadline:
                waited_for = (
                    f"{self._health_url} to answer 200"
                    if self._health_url
                    else f"{host}:{port} to accept connections"
                )
                raise AgentStartError(
                    f"agent not ready after {self._startup_timeout_s}s "
                    f"(waited for {waited_for}){self._log_section()}"
                )
            time.sleep(_POLL_INTERVAL)

    def _ready(self, host: str, port: int) -> bool:
        if self._health_url is None:
            return accepts_connections(host, port)
        try:
            return httpx.get(self._health_url, timeout=2.0).status_code == 200
        except httpx.HTTPError:
            return False

    def _exited_message(self, code: int) -> str:
        message = f"agent exited with code {code} before it was ready"
        if code == 0:
            message += (
                ". It exited cleanly, so `start` probably launches the agent in the "
                "background (docker compose up -d, a script that forks): remove `start` "
                "and point the spec at the running agent (attach mode)"
            )
        return message + self._log_section()

    def _log_section(self) -> str:
        tail = self.tail()
        if not tail:
            return f"\n(no output in {self._log_path})"
        return f"\n--- last lines of {self._log_path} ---\n{tail}"


def _signal_group(group: int, sig: signal.Signals) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(group, sig)


def _group_alive(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
