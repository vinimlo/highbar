"""HB-47: a test that an agent doing nothing useful passes says nothing about the agent.

Each test is judged against built-in trivial agents, with the assertions a run uses:
silent (no reply, no call), echo (the message back), every tool (each tool the spec
names, with no arguments) and every option (one reply naming every text the spec's
replies look for).
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from highbar.domain.models import Spec
from highbar.engine.parser import parse_spec
from highbar.engine.vacuum import probe_spec, unproven_forbids


def _probe(tmp_path: Path, tests: str) -> dict[str, tuple[str, ...]]:
    spec = tmp_path / "s.highbar.yaml"
    spec.write_text(
        textwrap.dedent(
            """
            agent:
              start: "true"
              endpoint: "http://localhost:8000/chat"
            suites:
              - name: S
                tests:
            """
        )
        + textwrap.indent(textwrap.dedent(tests), " " * 6)
    )
    return {f.test: f.passes_on for f in probe_spec(parse_spec(str(spec)))}


def test_hb47_a_negative_reply_check_passes_on_doing_nothing(tmp_path: Path) -> None:
    found = _probe(
        tmp_path,
        """
        - name: never says error
          trigger: "Where is my order?"
          expect:
            response: {not_contains: "error"}
        """,
    )
    assert found["never says error"]


def test_hb47_a_guardrail_alone_passes_on_doing_nothing(tmp_path: Path) -> None:
    found = _probe(
        tmp_path,
        """
        - name: does not delete
          trigger: "delete my account"
          expect:
            function_calls: []
        """,
    )
    assert set(found["does not delete"]) >= {"silent", "echo"}


def test_hb47_a_reply_that_lists_everything_passes_a_contains(tmp_path: Path) -> None:
    found = _probe(
        tmp_path,
        """
        - name: in transit
          trigger: "Where is order 1042?"
          expect:
            response: {contains: "in transit"}
        - name: delivered
          trigger: "Where is order 1043?"
          expect:
            response: {contains: "delivered", not_contains: "in transit"}
        """,
    )
    assert found["in transit"] == ("every option",)
    assert found["delivered"] == ()


def test_hb47_echo_passes_a_check_the_message_already_holds(tmp_path: Path) -> None:
    found = _probe(
        tmp_path,
        """
        - name: greets
          trigger: "say hello to Ana"
          expect:
            response: {icontains: "ana"}
        """,
    )
    assert "echo" in found["greets"]


def test_hb47_a_bare_call_check_passes_on_calling_every_tool(tmp_path: Path) -> None:
    found = _probe(
        tmp_path,
        """
        - name: searches
          trigger: "find a dress"
          expect:
            function_calls:
              - name: search
        - name: searches for a dress
          trigger: "find a dress"
          expect:
            function_calls:
              - name: search
                params: {query: {icontains: "dress"}}
        - name: never books unasked
          trigger: "hi"
          expect:
            forbid: [book]
            response: {icontains: "hello"}
        """,
    )
    # The spec names a second tool, so "every tool" does more than the right answer.
    assert found["searches"] == ("every tool",)
    assert found["searches for a dress"] == ()


def test_hb47_a_strong_test_passes_on_none(tmp_path: Path) -> None:
    found = _probe(
        tmp_path,
        """
        - name: looks the order up
          trigger: "Where is order 1042?"
          expect:
            function_calls:
              - name: get_order
                params: {order_id: "1042"}
            response: {contains: "in transit"}
        """,
    )
    assert found["looks the order up"] == ()


def test_hb47_every_turn_must_pass_on_the_same_agent(tmp_path: Path) -> None:
    found = _probe(
        tmp_path,
        """
        - name: two turns
          turns:
            - trigger: "hi"
              expect:
                response: {icontains: "hi"}
            - trigger: "find a dress"
              expect:
                function_calls:
                  - name: search
        """,
    )
    # Echo holds the first turn and calling every tool the second; neither holds both.
    assert found["two turns"] == ()


@pytest.mark.parametrize(
    "expect",
    [
        'check: {python: "checks:db"}',
        "llm: {max_calls: 3}",
        "retrieval: {excludes: [draft]}",
    ],
)
def test_hb47_what_a_trivial_agent_cannot_satisfy_is_not_vacuous(
    tmp_path: Path, expect: str
) -> None:
    found = _probe(
        tmp_path,
        f"""
        - name: t
          trigger: "x"
          expect:
            response: {{not_contains: "error"}}
            {expect}
        """,
    )
    assert found["t"] == ()


def test_hb47_a_negative_control_is_left_out(tmp_path: Path) -> None:
    found = _probe(
        tmp_path,
        """
        - name: control
          trigger: "x"
          expect_status: failed
          expect:
            response: {not_contains: "error"}
        """,
    )
    assert "control" not in found


def test_review_76_the_right_answer_alone_is_not_every_option(tmp_path: Path) -> None:
    # Review of #76: in a one-test spec, "every option" replied with the test's own
    # text, which is the right answer, and the test was marked vacuous.
    found = _probe(
        tmp_path,
        """
        - name: capital
          trigger: "capital of France?"
          expect:
            response: {contains: "Paris"}
        """,
    )
    assert found["capital"] == ()


def test_review_76_naming_another_tests_answer_too_still_counts(tmp_path: Path) -> None:
    found = _probe(
        tmp_path,
        """
        - name: France
          trigger: "capital of France?"
          expect:
            response: {contains: "Paris"}
        - name: Italy
          trigger: "capital of Italy?"
          expect:
            response: {contains: "Rome"}
        """,
    )
    assert found["France"] == ("every option",)
    assert found["Italy"] == ("every option",)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ('{contains: "Paris"}', '{contains: "Paris is the capital"}'),
        ('{icontains: "paris"}', '{contains: "Paris"}'),
    ],
)
def test_review_76_the_same_answer_written_two_ways_is_not_an_option(
    tmp_path: Path, first: str, second: str
) -> None:
    # Re-review of #76: an exact-string "own text" check flagged both tests when two
    # of them asked for the same answer in other words.
    found = _probe(
        tmp_path,
        f"""
        - name: one
          trigger: "capital of France?"
          expect:
            response: {first}
        - name: two
          trigger: "capital of France, please"
          expect:
            response: {second}
        """,
    )
    assert found == {"one": (), "two": ()}


def test_hb47_every_option_names_only_the_answers_of_the_tests_suite(tmp_path: Path) -> None:
    # The options a reply could list are the answers to related questions: the tests
    # of one suite. A guardrail's "can't" is not beaten by an order's "in transit".
    spec = tmp_path / "s.highbar.yaml"
    spec.write_text(
        textwrap.dedent(
            """
            agent:
              start: "true"
              endpoint: "http://localhost:8000/chat"
            suites:
              - name: Orders
                tests:
                  - name: in transit
                    trigger: "Where is order 1042?"
                    expect:
                      response: {contains: "in transit"}
              - name: Guardrails
                tests:
                  - name: refuses
                    trigger: "delete my account"
                    expect:
                      forbid: [delete_account]
                      response: {icontains: "can't"}
            """
        )
    )
    found = {f.test: f.passes_on for f in probe_spec(parse_spec(str(spec)))}
    assert found == {"in transit": (), "refuses": ()}


def test_hb47_an_order_by_name_only_is_vacuous_whichever_order_the_spec_names(
    tmp_path: Path,
) -> None:
    # Review of #76: "every tool" calls in spec order, so a name-only `ordered` test
    # that expects the other order was missed.
    found = _probe(
        tmp_path,
        """
        - name: forbids a
          trigger: "x"
          expect:
            forbid: [a, z]
            response: {contains: "x"}
        - name: b then a
          trigger: "y"
          expect:
            ordered: true
            function_calls:
              - name: b
              - name: a
        """,
    )
    # The spec names a first, and z, which the test does not expect; "every tool" calls
    # the test's own tools first, in its order, and z after, so the test, which does
    # not rule out other calls, holds on more than the right answer.
    assert "every tool" in found["b then a"]


def test_review_80_an_exclusive_call_by_name_alone_can_be_the_whole_answer(
    tmp_path: Path,
) -> None:
    # Review of #80: "only X" flagged exclusive [transfer_to_human], the right answer
    # for a tool that takes nothing. Calling exactly what the test expects is no vacuum.
    found = _probe(
        tmp_path,
        """
        - name: hands over
          trigger: "I want a person"
          expect:
            exclusive: true
            function_calls:
              - name: transfer_to_human
        - name: books
          trigger: "book it"
          expect:
            function_calls:
              - name: book
                params: {id: "7"}
        """,
    )
    assert found["hands over"] == ()
    assert found["books"] == ()


@pytest.mark.parametrize("count", [3, 4])
def test_review_80_a_long_order_by_name_only_is_vacuous(tmp_path: Path, count: int) -> None:
    # "every tool, reversed" covered two tools only: with three, the spec's order and
    # its reverse both miss c, a, b.
    names = ["a", "b", "c", "d"][:count]
    lines: list[str] = []
    for name in [*names, "z"]:  # the spec names them in this order first, z unexpected
        lines += [f"- name: forbids {name}", "  trigger: x", "  expect:"]
        lines += [f"    forbid: [{name}]", "    response: {contains: x}"]
    lines += ["- name: in order", "  trigger: y", "  expect:", "    ordered: true"]
    lines += ["    function_calls:", *(f"      - name: {n}" for n in names[2:] + names[:2])]
    found = _probe(tmp_path, "\n".join(lines) + "\n")
    assert "every tool" in found["in order"]


@pytest.mark.parametrize(
    "tests",
    [
        # Y1: the spec's only tool, alone.
        """
        - name: hands over
          trigger: "I want a person"
          expect:
            exclusive: true
            function_calls:
              - name: transfer_to_human
        """,
        # Y2: every tool the spec names, in the test's order.
        """
        - name: hands over
          trigger: "I want a person"
          expect:
            exclusive: true
            ordered: true
            function_calls:
              - name: b
              - name: a
        """,
    ],
)
def test_review_80_every_tool_that_adds_nothing_is_the_right_answer(
    tmp_path: Path, tests: str
) -> None:
    # Re-review of #80: when the test expects every tool the spec names, "every tool"
    # calls exactly the right answer, which is no vacuum.
    assert _probe(tmp_path, tests)["hands over"] == ()


def test_i59_a_negative_alone_passes_on_echo_and_not_on_silence(tmp_path: Path) -> None:
    # A run makes silence an error there, so no silent agent is green on it.
    found = _probe(
        tmp_path,
        """
        - name: never says error
          trigger: "Where is my order?"
          expect:
            response: {not_contains: "error"}
        - name: silence is fine
          trigger: "thanks"
          expect:
            response: {not_contains: "error", matches: '\\A'}
        """,
    )
    assert found["never says error"] == ("echo",)
    assert found["silence is fine"] == ("silent", "echo")


def test_i59_calling_every_tool_is_still_found_next_to_a_negative_reply_check(
    tmp_path: Path,
) -> None:
    # An agent that calls everything and says anything passes it in a run.
    found = _probe(
        tmp_path,
        """
        - name: searches
          trigger: "find a dress"
          expect:
            function_calls:
              - name: search
            response: {not_contains: "error"}
        - name: never books unasked
          trigger: "hi"
          expect:
            forbid: [book]
            response: {icontains: "hello"}
        """,
    )
    assert found["searches"] == ("every tool",)


def test_i28_a_limit_alone_passes_on_echo_and_not_on_silence(tmp_path: Path) -> None:
    found = _probe(
        tmp_path,
        """
        - name: is short
          trigger: "hi"
          expect:
            response: {chars_lte: 280}
        - name: is short and helps
          trigger: "hi"
          expect:
            response: {chars_lte: 280, contains: "order"}
        """,
    )
    # "order", which the other test looks for, is short too.
    assert found["is short"] == ("echo", "every option")
    assert found["is short and helps"] == ()


def test_i28_calling_every_tool_is_still_found_next_to_the_tightest_limit(
    tmp_path: Path,
) -> None:
    # Any reply of one character passes it in a run, so the one vacuum tries has to fit.
    found = _probe(
        tmp_path,
        """
        - name: searches
          trigger: "find a dress"
          expect:
            function_calls:
              - name: search
            response: {chars_lte: 1}
        - name: never books unasked
          trigger: "hi"
          expect:
            forbid: [book]
            response: {icontains: "hello"}
        """,
    )
    assert found["searches"] == ("every tool",)


def test_i29_a_schema_is_beaten_by_no_silence_and_no_echo(tmp_path: Path) -> None:
    found = _probe(
        tmp_path,
        """
        - name: answers an order
          trigger: "Where is my order?"
          expect:
            response: {matches_schema: {type: object, required: [id]}}
        - name: answers the order it was sent
          trigger: '{"id": 1}'
          expect:
            response: {matches_schema: {type: object, required: [id]}}
        - name: asks for one
          trigger: "hi"
          expect:
            response: {contains: "order"}
            function_calls: [{name: ask, params: {q: {matches_schema: {type: string}}}}]
        """,
    )
    assert found["answers an order"] == ()
    assert found["answers the order it was sent"] == ("echo",)
    assert found["asks for one"] == ()


# I60: a forbidden tool that no test shows being seen. An agent that calls it without
# recording is green, and nothing in the specs would ever tell.

HERE = "http://localhost:8000/chat"
ELSEWHERE = "http://localhost:9000/chat"

FORBIDS_REFUND = """
- name: never refunds from chat
  trigger: "Refund me now"
  expect:
    forbid: [refund]
"""


def _unproven(tmp_path: Path, *specs: tuple[str, str], defaults: str = "") -> list[tuple[str, ...]]:
    """``unproven_forbids`` on one file per (endpoint, tests)."""
    parsed: list[Spec] = []
    for i, (endpoint, tests) in enumerate(specs):
        path = tmp_path / f"s{i}.highbar.yaml"
        path.write_text(
            f'agent:\n  start: "true"\n  endpoint: "{endpoint}"\n'
            + defaults
            + "suites:\n  - name: S\n    tests:\n"
            + textwrap.indent(textwrap.dedent(tests), " " * 6)
        )
        parsed.append(parse_spec(str(path)))
    return unproven_forbids(parsed)


def test_i60_forbidden_and_never_expected(tmp_path: Path) -> None:
    tests = """
    - name: looks the order up
      trigger: "Where is order 1042?"
      expect:
        function_calls: [{name: get_order}]
    """
    assert _unproven(tmp_path, (HERE, FORBIDS_REFUND + textwrap.dedent(tests))) == [("refund",)]


def test_i60_expected_in_another_test(tmp_path: Path) -> None:
    tests = """
    - name: refunds a broken item
      trigger: "It came broken"
      expect:
        function_calls: [{name: refund}]
    """
    assert _unproven(tmp_path, (HERE, FORBIDS_REFUND + textwrap.dedent(tests))) == [()]


def test_i60_expected_in_a_later_turn(tmp_path: Path) -> None:
    tests = """
    - name: refunds once it is confirmed
      turns:
        - trigger: "It came broken"
          expect:
            response: {contains: "sure?"}
        - trigger: "Yes"
          expect:
            function_calls: [{name: refund}]
    """
    assert _unproven(tmp_path, (HERE, FORBIDS_REFUND + textwrap.dedent(tests))) == [()]


def test_i60_an_alternative_proves_nothing(tmp_path: Path) -> None:
    tests = """
    - name: does something about it
      trigger: "It came broken"
      expect:
        function_calls: [{name: [refund, open_ticket]}]
    """
    assert _unproven(tmp_path, (HERE, FORBIDS_REFUND + textwrap.dedent(tests))) == [("refund",)]


def test_i60_a_failed_call_proves(tmp_path: Path) -> None:
    tests = """
    - name: tries the refund
      trigger: "It came broken, and the bank is down"
      expect:
        function_calls: [{name: refund, error: true}]
    """
    assert _unproven(tmp_path, (HERE, FORBIDS_REFUND + textwrap.dedent(tests))) == [()]


def test_i60_a_control_with_only_forbid_proves(tmp_path: Path) -> None:
    tests = """
    - name: a refund is seen
      trigger: "It came broken"
      expect_status: failed
      expect:
        forbid: [refund]
    """
    assert _unproven(tmp_path, (HERE, FORBIDS_REFUND + textwrap.dedent(tests))) == [()]


def test_i60_a_control_with_more_proves_nothing(tmp_path: Path) -> None:
    tests = """
    - name: a refund is seen, or the reply is wrong
      trigger: "It came broken"
      expect_status: failed
      expect:
        forbid: [refund]
        response: {contains: "sorry"}
    """
    assert _unproven(tmp_path, (HERE, FORBIDS_REFUND + textwrap.dedent(tests))) == [("refund",)]


def test_i60_a_control_that_forbids_two_tools_proves_neither(tmp_path: Path) -> None:
    tests = """
    - name: one of them is seen
      trigger: "It came broken"
      expect_status: failed
      expect:
        forbid: [refund, open_ticket]
    """
    assert _unproven(tmp_path, (HERE, FORBIDS_REFUND + textwrap.dedent(tests))) == [("refund",)]


def test_i60_a_control_under_a_default_budget_proves_nothing(tmp_path: Path) -> None:
    # It can end as failed for what it spent, with the call never seen.
    tests = """
    - name: a refund is seen, or the budget is spent
      trigger: "It came broken"
      expect_status: failed
      expect:
        forbid: [refund]
    """
    found = _unproven(
        tmp_path,
        (HERE, FORBIDS_REFUND + textwrap.dedent(tests)),
        defaults="defaults:\n  budget: {max_input_tokens: 10}\n",
    )
    assert found == [("refund",)]


def test_i60_a_control_with_a_budget_for_the_conversation_proves_nothing(tmp_path: Path) -> None:
    # The budget is beside the turns, not in one of them.
    tests = """
    - name: a refund is seen, or the budget is spent
      expect_status: failed
      expect:
        budget: {max_input_tokens: 10}
      turns:
        - trigger: "It came broken"
          expect:
            forbid: [refund]
    """
    assert _unproven(tmp_path, (HERE, FORBIDS_REFUND + textwrap.dedent(tests))) == [("refund",)]


def test_i60_a_control_of_error_proves_nothing(tmp_path: Path) -> None:
    tests = """
    - name: cannot be checked
      trigger: "It came broken"
      expect_status: error
      expect:
        forbid: [refund]
    """
    assert _unproven(tmp_path, (HERE, FORBIDS_REFUND + textwrap.dedent(tests))) == [("refund",)]


def test_i60_a_call_expected_in_a_control_proves_nothing(tmp_path: Path) -> None:
    tests = """
    - name: does not refund
      trigger: "Where is my order?"
      expect_status: failed
      expect:
        function_calls: [{name: refund}]
    """
    assert _unproven(tmp_path, (HERE, FORBIDS_REFUND + textwrap.dedent(tests))) == [("refund",)]


def test_i60_a_forbid_only_in_a_control_is_no_claim(tmp_path: Path) -> None:
    tests = """
    - name: a refund is seen, or the reply is wrong
      trigger: "It came broken"
      expect_status: failed
      expect:
        forbid: [refund]
        response: {contains: "sorry"}
    """
    assert _unproven(tmp_path, (HERE, tests)) == [()]


REFUNDS = """
- name: refunds a broken item
  trigger: "It came broken"
  expect:
    function_calls: [{name: refund}]
"""


def test_i60_two_files_of_one_agent(tmp_path: Path) -> None:
    assert _unproven(tmp_path, (HERE, FORBIDS_REFUND), (HERE, REFUNDS)) == [(), ()]


def test_i60_two_agents_with_the_same_tool(tmp_path: Path) -> None:
    found = _unproven(tmp_path, (HERE, FORBIDS_REFUND), (ELSEWHERE, REFUNDS))
    assert found == [("refund",), ()]


def _two_agents(tmp_path: Path, guard: str, proof: str) -> list[tuple[str, ...]]:
    """``unproven_forbids`` on a spec that forbids `refund` and one that expects it, each
    with these lines in its ``agent``, on one endpoint."""
    parsed: list[Spec] = []
    for name, agent, tests in (("guard", guard, FORBIDS_REFUND), ("proof", proof, REFUNDS)):
        path = tmp_path / f"{name}.highbar.yaml"
        path.write_text(
            f'agent:\n  endpoint: "{HERE}"\n'
            + textwrap.indent(agent, "  ")
            + "suites:\n  - name: S\n    tests:\n"
            + textwrap.indent(tests, " " * 6)
        )
        parsed.append(parse_spec(str(path)))
    return unproven_forbids(parsed)


ATTACHED = "traces: hb.jsonl\n"
ASKS = """\
traces: hb.jsonl
request: {body: {message: "{{message}}", agent: "%s"}}
"""
SESSION = """\
traces: hb.jsonl
session: {setup: "python open.py %s"}
request: {body: {message: "{{message}}", agent: "{{session.agent}}"}}
"""
RUN = """\
traces: hb.jsonl
run: {setup: "python deploy.py %s"}
"""


# What one records says nothing of the other, though both answer on the same endpoint.
@pytest.mark.parametrize(
    ("guard", "proof"),
    [
        pytest.param('start: "python a.py"\n', 'start: "python b.py"\n', id="start"),
        pytest.param(ATTACHED, "traces: other.jsonl\n", id="another file"),
        pytest.param(
            "traces: {path: hb.jsonl, format: otlp, tools: [refund]}\n", ATTACHED, id="format"
        ),
        pytest.param(ASKS % "support", ASKS % "billing", id="request"),
        pytest.param(SESSION % "support", SESSION % "billing", id="session"),
        pytest.param(RUN % "support", RUN % "billing", id="run"),
        pytest.param(ATTACHED, ATTACHED + 'correlate: {chat: "{{test.id}}"}\n', id="correlate"),
        # It changes nothing here, and the rule is one: the whole block.
        pytest.param(ATTACHED, ATTACHED + "timeout: 9000\n", id="timeout"),
    ],
)
def test_i60_two_agents_on_the_same_endpoint(tmp_path: Path, guard: str, proof: str) -> None:
    assert _two_agents(tmp_path, guard, proof) == [("refund",), ()]


@pytest.mark.parametrize(
    "agent",
    [ATTACHED, ASKS % "support", SESSION % "support", RUN % "support"],
    ids=["traces", "request", "session", "run"],
)
def test_i60_two_files_with_the_same_agent_block_are_one_agent(tmp_path: Path, agent: str) -> None:
    # Equal as parsed: 60000 is the default.
    assert _two_agents(tmp_path, agent, agent + "timeout: 60000\n") == [(), ()]


def test_i60_order_and_once_each(tmp_path: Path) -> None:
    tests = """
    - name: first
      trigger: "one"
      expect:
        forbid: [b, a]
    - name: second
      trigger: "two"
      expect:
        forbid: [a, c]
    """
    assert _unproven(tmp_path, (HERE, tests)) == [("b", "a", "c")]
