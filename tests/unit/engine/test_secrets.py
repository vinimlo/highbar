"""Values that came from ${VAR} never reach the output (PR 5 review, I2).

A token in a header, an API key in the endpoint's query: CI output is public enough.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from highbar.adapters.http_client import AgentResponseError
from highbar.assertions.response import ResponseAssertion, truncate
from highbar.domain.models import AgentConfig, Expect, ResponseExpect, Spec, Suite, Window
from highbar.domain.models import Test as Case
from highbar.engine.parser import parse_spec
from highbar.engine.runner import TestRunner as Runner
from highbar.engine.schema import SpecError
from highbar.engine.secrets import redact, redact_value

TOKEN = "s3cr3t-token-value"


class TestRedact:
    def test_every_form_of_the_value_becomes_its_variable(self) -> None:
        secrets = {TOKEN: "AGENT_TOKEN"}

        assert redact(f"Bearer {TOKEN}", secrets) == "Bearer ${AGENT_TOKEN}"
        assert redact("key=ab%2Fcd%3Def", {"ab/cd=ef": "KEY"}) == "key=${KEY}"
        assert redact(repr(f"Bearer {TOKEN}\n"), {f"{TOKEN}\n": "T"}) == "'Bearer ${T}'"

    def test_short_values_are_left_alone(self) -> None:
        """A ${PORT} of 8000 masked would turn every 8000 in a message into ${PORT}."""
        assert redact("port 8000", {"8000": "PORT"}) == "port 8000"


def _escaped(text: str, *, upper: bool = False) -> str:
    """Every character of ``text`` as JSON's ``\\uXXXX``."""
    units = text.encode("utf-16-be")
    form = "\\u%04X" if upper else "\\u%04x"
    return "".join(form % int.from_bytes(units[i : i + 2]) for i in range(0, len(units), 2))


def _as_go(text: str) -> str:
    """Go and .NET write these as escapes, and keep the letters."""
    for char in "&<>'+":
        text = text.replace(char, f"\\u{ord(char):04X}")
    return text


class TestInsideJson:
    """D5: an agent that answers in JSON writes the value the way JSON does."""

    VALUES = (
        'pa"ss-wörd-0123',
        r"ab\cd-1234",
        r"ab\\cd-\"12",
        "it's-secret-1",
        "señal-令牌-99",
        "key-\U0001f511-0123",
        "sk-abc_DEF/123+=",
        "a&b<c>d'e/f",
        "line-1\nline\t2",
        r"\start-and-end\\",
        r"C:\new\u005c\table",
        '"quoted"',
        'nbsp\u00a0-012"',
    )
    ENCODERS = {  # noqa: RUF012
        "python": json.dumps,
        "unicode": lambda v: json.dumps(v, ensure_ascii=False),
        "php": lambda v: json.dumps(v).replace("/", r"\/"),
        "go": lambda v: _as_go(json.dumps(v, ensure_ascii=False)),
        "every character": lambda v: f'"{_escaped(v)}"',
        "upper case": lambda v: f'"{_escaped(v, upper=True)}"',
        "json in json": lambda v: json.dumps(json.dumps(v)),
    }

    @pytest.mark.parametrize("encoder", ENCODERS)
    @pytest.mark.parametrize("value", VALUES, ids=ascii)
    def test_d5_the_value_is_masked_as_each_encoder_writes_it(
        self, value: str, encoder: str
    ) -> None:
        reply = f'{{"id": {self.ENCODERS[encoder](value)}, "n": 1}}'
        plain = f'{{"id": {self.ENCODERS[encoder]("X" * 9)}, "n": 1}}'.replace(
            _escaped("X" * 9), "X" * 9
        ).replace(_escaped("X" * 9, upper=True), "X" * 9)
        secrets = {value: "TOKEN"}

        for text, expected in ((reply, plain), (repr(reply), repr(plain))):
            masked, expected = redact(text, secrets), expected.replace("X" * 9, "${TOKEN}")
            if value.endswith("\\") and encoder == "json in json":
                # The backslashes of the closing quote go with the ones the value ends in.
                masked, expected = masked.replace("\\", ""), expected.replace("\\", "")
            assert masked == expected

    @pytest.mark.parametrize("encoder", ["python", "unicode", "php", "go", "every character"])
    @pytest.mark.parametrize("value", ['pa"ss-wörd-0123', "key-\U0001f511-0/23", r"ab\cd-1234"])
    def test_d5_a_value_cut_anywhere_inside_json_is_masked(self, value: str, encoder: str) -> None:
        written = self.ENCODERS[encoder](value)[1:-1]
        third = len(self.ENCODERS[encoder](value[:3])[1:-1])

        for shown in range(third, len(written)):
            text = truncate(f'{{"id": "{written}"}}', 8 + shown)

            assert redact(text, {value: "TOKEN"}) == '{"id": "${TOKEN}…', shown
            assert redact(repr(text), {value: "TOKEN"}) == repr('{"id": "${TOKEN}…'), shown

    def test_d5_the_longest_form_a_cut_text_ends_with_is_the_one_masked(self) -> None:
        """`abc` is the start of the value again, after the part that was escaped."""
        assert redact('see abc\\"abc…', {'abc"abcdef': "KEY"}) == "see ${KEY}…"
        assert redact("see abc%2Fabc…", {"abc/abcdef": "KEY"}) == "see ${KEY}…"

    def test_d5_a_value_inside_a_longer_one_does_not_uncover_the_rest(self) -> None:
        secrets = {"abcdef": "SHORT", 'abcdef"xyz': "LONG"}

        assert redact(json.dumps('abcdef"xyz'), secrets) == '"${LONG}"'

    @pytest.mark.parametrize(
        "text",
        [
            r"C:\new\table",
            r"\"quoted\" and \u00e9 and a cut one…",
            '{"id": "pa\\"ss-wood"}',
            "pa…",
            r"pa\…",
            r"pass\u00f6…",
            "\\" * 5000 + "a…",
        ],
    )
    def test_d5_a_text_without_the_value_is_left_as_it_is(self, text: str) -> None:
        secrets = {'pa"ss-wörd-0123': "TOKEN", "\\" * 8 + "x": "SLASHES", r"\"quotes": "Q"}

        assert redact(text, secrets) == text

    @pytest.mark.timeout(10)
    def test_d5_a_long_run_of_backslashes_takes_no_time(self) -> None:
        text = "\\" * 200_000 + "a…"

        assert redact(text, {"\\" * 8 + "x": "SLASHES", 'pa"ss-wörd': "TOKEN"}) == text

    def test_d5_short_values_are_left_alone_in_json_too(self) -> None:
        assert redact(r'{"a": "p\"q"}', {'p"q': "PORT"}) == r'{"a": "p\"q"}'


class TestCutValues:
    """A message stops at its limit, and that limit can fall inside a value (review I5)."""

    SECRETS: dict[str, str] = {TOKEN: "AGENT_TOKEN"}  # noqa: RUF012

    @pytest.mark.parametrize("shown", range(3, len(TOKEN)))
    def test_i5_a_value_cut_anywhere_is_masked(self, shown: int) -> None:
        text = truncate("x" * 290 + TOKEN, 290 + shown)

        assert redact(text, self.SECRETS) == "x" * 290 + "${AGENT_TOKEN}…"

    def test_i5_the_quoted_form_of_a_value_is_masked_too(self) -> None:
        text = truncate("key=ab%2Fcd%3Def", 12)

        assert redact(text, {"ab/cd=ef": "KEY"}) == "key=${KEY}…"

    def test_i5_a_cut_in_a_repr_is_masked(self) -> None:
        text = repr(truncate("x" * 290 + TOKEN, 300))

        assert redact(text, self.SECRETS) == repr("x" * 290 + "${AGENT_TOKEN}…")

    def test_i5_a_value_that_repeats_its_start_is_masked_whole(self) -> None:
        assert redact("the abcabcab…", {"abcabcabc": "KEY"}) == "the ${KEY}…"

    def test_a_cut_at_two_characters_of_the_value_shows_no_mask(self) -> None:
        """Most messages cut at a letter some value starts with, and hold no value."""
        assert redact("the s3…", self.SECRETS) == "the s3…"

    def test_an_ellipsis_elsewhere_is_left_alone(self) -> None:
        assert redact("one moment… done", self.SECRETS) == "one moment… done"


def _spec(tmp_path: Path, agent: str) -> str:
    path = tmp_path / "spec.highbar.yaml"
    path.write_text(
        "agent:\n"
        + textwrap.indent(textwrap.dedent(agent), "  ")
        + "suites:\n  - name: S\n    tests:\n"
        + "      - {trigger: hi, expect: {response: {contains: ok}}}\n",
        encoding="utf-8",
    )
    return str(path)


class TestParser:
    def test_expanded_values_are_kept_to_be_masked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("AGENT_TOKEN", TOKEN)
        path = _spec(
            tmp_path,
            """\
            endpoint: "http://localhost:8000/chat"
            request: {headers: {Authorization: "Bearer ${AGENT_TOKEN}"}}
            """,
        )

        assert parse_spec(path).agent.secrets == {TOKEN: "AGENT_TOKEN"}

    def test_header_value_with_a_trailing_newline_is_a_spec_error_that_hides_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("AGENT_TOKEN", TOKEN + "\n")
        path = _spec(
            tmp_path,
            """\
            endpoint: "http://localhost:8000/chat"
            request: {headers: {Authorization: "Bearer ${AGENT_TOKEN}"}}
            """,
        )

        with pytest.raises(SpecError) as info:
            parse_spec(path)

        assert "agent.request.headers.Authorization" in str(info.value)
        assert "whitespace" in str(info.value)
        assert "s3cr3t" not in str(info.value)

    def test_a_spec_error_never_shows_an_expanded_value(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("AGENT_URL", f"localhost:8000/chat?key={TOKEN}")
        path = _spec(tmp_path, 'endpoint: "${AGENT_URL}"\n')

        with pytest.raises(SpecError) as info:
            parse_spec(path)

        assert "s3cr3t" not in str(info.value)
        assert "${AGENT_URL}" in str(info.value)

    @pytest.mark.parametrize("key", ["endpoint", "health"])
    def test_i5_placeholders_in_the_urls_are_rejected(self, tmp_path: Path, key: str) -> None:
        url = "http://localhost:8000/conversations/{{session.cid}}/messages"
        agent = f'endpoint: "{url}"\n' if key == "endpoint" else (
            f'endpoint: "http://localhost:8000/chat"\nhealth: "{url}"\n'
        )  # fmt: skip

        with pytest.raises(SpecError, match=rf"agent: {key} .*placeholders are not resolved"):
            parse_spec(_spec(tmp_path, agent + 'session: {setup: "echo {}"}\n'))


class TestMaskByPlace:
    """HB-6: a value is masked by where it goes. A token goes in a header, a body or a
    URL's query; a path, a host or a command line does not, and masking them made the
    trace file's "does not exist" unreadable."""

    def test_hb6_values_in_headers_bodies_queries_and_session_hooks_stay_masked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        names = ("H_TOKEN", "B_TOKEN", "Q_TOKEN", "U_TOKEN", "S_TOKEN", "C_TOKEN")
        for name in names:
            monkeypatch.setenv(name, f"{name.lower()}-s3cr3t")
        path = _spec(
            tmp_path,
            """\
            endpoint: "http://localhost:8000/chat?key=${Q_TOKEN}"
            request:
              headers: {Authorization: "Bearer ${H_TOKEN}"}
              body: {message: "{{message}}", key: "${B_TOKEN}"}
            session:
              setup:
                http:
                  url: "http://localhost:9000/sessions?key=${U_TOKEN}"
                  headers: {X-Key: "${S_TOKEN}"}
              teardown: "cleanup --token ${C_TOKEN}"
            """,
        )

        assert parse_spec(path).agent.secrets == {f"{name.lower()}-s3cr3t": name for name in names}

    def test_hb6_the_traces_path_and_correlate_are_shown(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("TRACES_DIR", "/var/lib/agent-traces")
        monkeypatch.setenv("TENANT", "tenant-alpha")
        path = _spec(
            tmp_path,
            """\
            endpoint: "http://localhost:8000/chat"
            traces: "${TRACES_DIR}/traces.jsonl"
            correlate: {test: "{{test.id}}", tenant: "${TENANT}"}
            """,
        )

        agent = parse_spec(path).agent
        assert agent.traces == "/var/lib/agent-traces/traces.jsonl"
        assert agent.secrets == {}

    def test_hb6_the_start_command_is_shown(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("AGENT_CMD", "python3 agent.py")
        path = _spec(
            tmp_path,
            """\
            start: "${AGENT_CMD} --port 8000"
            endpoint: "http://localhost:8000/chat"
            """,
        )

        assert parse_spec(path).agent.secrets == {}

    def test_hb6_a_url_shows_its_host_and_path_but_not_its_password_query_or_fragment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name, value in (
            ("AGENT_HOST", "agent.internal"),
            ("API_PREFIX", "v1-chat"),
            ("API_PASSWORD", "p4ssw0rd-value"),
            ("API_KEY", "k3y-value"),
            ("HEALTH_TOKEN", "h3alth-token"),
        ):
            monkeypatch.setenv(name, value)
        path = _spec(
            tmp_path,
            """\
            endpoint: "http://bot:${API_PASSWORD}@${AGENT_HOST}:8000/${API_PREFIX}?key=${API_KEY}"
            health: "http://${AGENT_HOST}:8000/health#${HEALTH_TOKEN}"
            """,
        )

        assert parse_spec(path).agent.secrets == {
            "p4ssw0rd-value": "API_PASSWORD",
            "k3y-value": "API_KEY",
            "h3alth-token": "HEALTH_TOKEN",
        }

    @pytest.mark.parametrize(
        ("value", "masked"),
        [
            (f"http://localhost:8000/chat?key={TOKEN}", True),
            (f"http://bot:{TOKEN}@localhost:8000/chat", True),
            ("http://localhost:8000/chat", False),
        ],
    )
    def test_hb6_a_whole_url_from_one_variable_is_masked_when_it_carries_a_secret_part(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str, masked: bool
    ) -> None:
        monkeypatch.setenv("AGENT_URL", value)
        path = _spec(tmp_path, 'endpoint: "${AGENT_URL}"\n')

        assert parse_spec(path).agent.secrets == ({value: "AGENT_URL"} if masked else {})

    @pytest.mark.parametrize(
        ("key", "url", "env"),
        [
            ("endpoint", "${AGENT_URL}&key=${API_KEY}", {"AGENT_URL": "http://localhost:8000/chat?v=1"}),
            ("endpoint", "${AGENT_URL}${API_KEY}", {"AGENT_URL": "http://localhost:8000/chat?key="}),
            ("endpoint", "${AGENT_URL}${API_KEY}", {"AGENT_URL": "http://localhost:8000/chat#k="}),
            ("endpoint", "http://bot:${API_KEY}${AT_HOST}", {"AT_HOST": "@localhost:8000/chat"}),
            ("health", "${HEALTH_BASE}&key=${API_KEY}", {"HEALTH_BASE": "http://localhost:8000/up?v=1"}),
        ],
        ids=["U1-query-from-a-value", "U2-key-after-a-query", "U3-key-after-a-fragment",
             "U4-password-before-an-at-from-a-value", "U17-health"],
    )  # fmt: skip
    def test_hb6_a_mark_from_one_value_masks_every_variable_of_the_url(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        key: str,
        url: str,
        env: dict[str, str],
    ) -> None:
        """The review of cfa902d: a URL whose ``?``, ``#`` or ``@`` comes from a value
        cannot be read by position, so none of its variables is shown."""
        monkeypatch.setenv("API_KEY", "k3y-s3cr3t-value")
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        agent = (
            f'endpoint: "{url}"\n'
            if key == "endpoint"
            else f'endpoint: "http://localhost:8000/chat"\nhealth: "{url}"\n'
        )

        secrets = parse_spec(_spec(tmp_path, agent)).agent.secrets

        assert secrets == {"k3y-s3cr3t-value": "API_KEY", **{v: n for n, v in env.items()}}

    @pytest.mark.parametrize(
        "url",
        [
            "http:/bot:${API_PASSWORD}@localhost:8000/chat",
            "//bot:${API_PASSWORD}@localhost:8000/chat",
        ],
        ids=["U5-one-slash-short", "U6-no-scheme"],
    )
    def test_hb6_the_error_refusing_a_url_without_scheme_never_shows_its_password(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str
    ) -> None:
        monkeypatch.setenv("API_PASSWORD", "p4ss-s3cr3t")

        with pytest.raises(SpecError) as info:
            parse_spec(_spec(tmp_path, f'endpoint: "{url}"\n'))

        assert "p4ss-s3cr3t" not in str(info.value)
        assert "${API_PASSWORD}" in str(info.value)

    @pytest.mark.parametrize(
        ("url", "env", "masked"),
        [
            (
                "${SCHEME}//bot:${API_PASSWORD}@localhost:8000/chat",
                {"SCHEME": "http:"},
                ["API_PASSWORD"],
            ),
            (
                "http://${AGENT_HOST}/u/me@team?key=${API_KEY}",
                {"AGENT_HOST": "agent.internal"},
                ["API_KEY"],
            ),
            ("http://bot:${API_PASSWORD}\\\\@localhost:8000/chat", {}, ["API_PASSWORD"]),
        ],
        ids=["the-scheme-from-a-value", "an-at-in-the-path", "a-backslash"],
    )  # fmt: skip
    def test_hb6_a_url_is_read_with_its_values_in_as_it_is_sent(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        url: str,
        env: dict[str, str],
        masked: list[str],
    ) -> None:
        """The security review of 69da690: the parts were read from the URL as written,
        so ``${SCHEME}//bot:${API_PASSWORD}@...`` with ``SCHEME=http:`` showed the
        password. A URL with an odd character in it is not read at all: all masked."""
        values = {"API_PASSWORD": "p4ss-s3cr3t", "API_KEY": "k3y-s3cr3t-value", **env}
        for name, value in values.items():
            monkeypatch.setenv(name, value)

        secrets = parse_spec(_spec(tmp_path, f'endpoint: "{url}"\n')).agent.secrets

        assert sorted(secrets.values()) == sorted(masked)

    @pytest.mark.parametrize(
        ("url", "env", "masked"),
        [
            (
                "http://${API_TOKEN}@localhost:8000/chat",
                {"API_TOKEN": "t0ken/s3cr3t"},
                ["API_TOKEN"],
            ),
            (
                "${AGENT_URL}",
                {"AGENT_URL": "http://t0ken/s3cr3t@localhost:8000/chat"},
                ["AGENT_URL"],
            ),
        ],
        ids=["a-slash-in-a-token-the-spec-puts-before-the-at", "an-at-inside-a-whole-url"],
    )  # fmt: skip
    def test_hb6_a_value_where_the_spec_puts_a_password_stays_masked(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        url: str,
        env: dict[str, str],
        masked: list[str],
    ) -> None:
        """The security review of d3db372: read only with its values in, a ``/`` in a
        password ends the host before its ``@``, and the password read as a host and a
        path. Where the spec puts a password counts too, and an ``@`` from a value masks
        every variable of the URL."""
        for name, value in env.items():
            monkeypatch.setenv(name, value)

        secrets = parse_spec(_spec(tmp_path, f'endpoint: "{url}"\n')).agent.secrets

        assert sorted(secrets.values()) == sorted(masked)

    def test_hb6_the_error_refusing_a_port_never_shows_a_password_with_a_slash(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With its values in, ``bot:p4ss/s3cr3t@`` reads as host ``bot`` and port
        ``p4ss``, and the error refusing that port quoted the URL."""
        monkeypatch.setenv("API_PASSWORD", "p4ss/s3cr3t")
        url = "http://bot:${API_PASSWORD}@localhost:8000/chat"

        with pytest.raises(SpecError) as info:
            parse_spec(_spec(tmp_path, f'endpoint: "{url}"\n'))

        assert "p4ss/s3cr3t" not in str(info.value)
        assert "${API_PASSWORD}" in str(info.value)

    @pytest.mark.parametrize(
        "password", ["p4ss[s3cr3t", "p4ss]s3cr3t", "p4ss\uff0fs3cr3t", "p4ss\u2100s3cr3t"]
    )
    def test_hb41_the_error_refusing_a_url_urlsplit_cannot_read_never_shows_the_password(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, password: str
    ) -> None:
        """A bracket in a password made urlsplit raise ValueError: a traceback, exit 1.
        So did a character whose NFKC form is a ``/`` (a fullwidth one, or U+2100), and
        that error quotes the whole netloc, the password in it. It is a spec error now,
        which quotes the URL masked and never the ValueError's own text."""
        monkeypatch.setenv("API_PASSWORD", password)
        url = "http://bot:${API_PASSWORD}@localhost:8000/chat"

        with pytest.raises(SpecError) as info:
            parse_spec(_spec(tmp_path, f'endpoint: "{url}"\n'))

        assert password not in str(info.value)
        assert "${API_PASSWORD}" in str(info.value)

    def test_hb6_a_value_also_used_in_a_header_is_masked_in_the_traces_path_too(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("AGENT_TOKEN", TOKEN)
        path = _spec(
            tmp_path,
            """\
            endpoint: "http://localhost:8000/chat"
            traces: "/tmp/${AGENT_TOKEN}/traces.jsonl"
            request: {headers: {Authorization: "Bearer ${AGENT_TOKEN}"}}
            """,
        )

        assert parse_spec(path).agent.secrets == {TOKEN: "AGENT_TOKEN"}


class TestOutput:
    def test_test_errors_and_warnings_are_masked(self) -> None:
        client = MagicMock()
        client.send.side_effect = AgentResponseError(f"HTTP 401: echo Bearer {TOKEN}")
        reporter = MagicMock()
        collector = MagicMock()
        collector.collect.return_value = Window()

        Runner(
            adapter=MagicMock(),
            client=client,
            collector=collector,
            assertions=[ResponseAssertion()],
            reporter=reporter,
            settle_time=0,
            secrets={TOKEN: "AGENT_TOKEN"},
        ).run(
            Spec(
                agent=AgentConfig(endpoint="http://127.0.0.1:1/chat"),
                suites=[
                    Suite(
                        name="S",
                        tests=[
                            Case(
                                trigger="hi",
                                expect=Expect(response=ResponseExpect(matcher={"contains": "x"})),
                            )
                        ],
                    )
                ],
            )
        )

        ((_, result),) = [c.args for c in reporter.on_test_result.call_args_list]
        assert result.errors == ["HTTP 401: echo Bearer ${AGENT_TOKEN}"]

    def test_attach_mode_start_failure_never_shows_the_key(self, tmp_path: Path) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        (tmp_path / "spec.highbar.yaml").write_text(
            f"""\
agent:
  endpoint: "http://127.0.0.1:{port}/chat"
  health: "http://127.0.0.1:{port}/health?key=${{HB_TEST_KEY}}"
suites:
  - name: S
    tests:
      - {{trigger: hi, expect: {{response: {{contains: ok}}}}}}
""",
            encoding="utf-8",
        )

        result = subprocess.run(
            [sys.executable, "-m", "highbar.cli.main", "run", "spec.highbar.yaml"],
            cwd=tmp_path,
            env={**os.environ, "HB_TEST_KEY": TOKEN, "COLUMNS": "200"},
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 2, result.stdout + result.stderr
        assert "s3cr3t" not in result.stdout + result.stderr
        assert "key=${HB_TEST_KEY}" in result.stdout


@pytest.mark.timeout(40)
def test_d5_a_secret_an_agent_says_back_in_json_is_masked_everywhere(tmp_path: Path) -> None:
    secret = 'inv"ented-sécret/0123'
    (tmp_path / "agent.py").write_text(
        """\
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def answer(self, body):
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self): self.answer(b"ok")
    def do_POST(self):
        size = int(self.headers["Content-Length"])
        token = json.loads(self.rfile.read(size))["token"]
        said = json.dumps({"id": token})
        context = {"test": self.headers["X-Highbar-Test"]}
        with open(os.environ["HIGHBAR_TRACES_URL"], "a") as traces:
            call = {"fn": "save", "args": {"body": said}, "context": context}
            traces.write(json.dumps({"v": 1, "type": "tool", **call}) + "\\n")
            traces.write(json.dumps({"v": 1, "type": "turn", "context": context}) + "\\n")
        self.answer(json.dumps({"response": said}).encode())

with open(os.environ["HIGHBAR_TRACES_URL"], "a") as traces:
    hello = {"v": 1, "type": "hello", "sdk": "test/1", "pid": os.getpid()}
    traces.write(json.dumps(hello) + "\\n")
HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
""",
        encoding="utf-8",
    )
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    (tmp_path / "spec.highbar.yaml").write_text(
        f"""\
agent:
  start: "{sys.executable} agent.py {port}"
  endpoint: "http://127.0.0.1:{port}/chat"
  health: "http://127.0.0.1:{port}/health"
  settle_time: 50
  request:
    body: {{message: "{{{{message}}}}", token: "${{HB_TEST_KEY}}"}}
suites:
  - name: S
    tests:
      - trigger: hi
        expect:
          response: {{contains: "order"}}
          function_calls: [{{name: save, params: {{body: "none"}}}}]
""",
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, "-m", "highbar.cli.main", "run", "spec.highbar.yaml",
         "--report", "json=report.json"],
        cwd=tmp_path,
        env={**os.environ, "HB_TEST_KEY": secret, "COLUMNS": "200"},
        capture_output=True,
        text=True,
        timeout=30,
    )  # fmt: skip

    assert result.returncode == 1, result.stdout + result.stderr
    report = (tmp_path / "report.json").read_text(encoding="utf-8")
    for output in (result.stdout + result.stderr, report):
        assert "ented" not in output
        assert "${HB_TEST_KEY}" in output


class TestRedactValue:
    SECRETS: dict[str, str] = {TOKEN: "AGENT_TOKEN", "987654": "PIN"}  # noqa: RUF012

    def test_strings_keys_and_nesting(self) -> None:
        value = {TOKEN: [f"Bearer {TOKEN}", {"inner": (TOKEN,)}]}

        assert redact_value(value, self.SECRETS) == {
            "${AGENT_TOKEN}": ["Bearer ${AGENT_TOKEN}", {"inner": ("${AGENT_TOKEN}",)}]
        }

    def test_a_number_that_holds_a_secret_is_masked(self) -> None:
        assert redact_value({"pin": 987654}, self.SECRETS) == {"pin": "${PIN}"}

    def test_other_values_stay_as_they_are(self) -> None:
        value = {"a": 1, "b": 2.5, "c": True, "d": None}

        assert redact_value(value, self.SECRETS) == value
        assert redact_value(True, {"True": "FLAG"}) is True

    def test_without_secrets_the_value_is_the_same_object(self) -> None:
        value = {"a": ["b"]}

        assert redact_value(value, {}) is value
