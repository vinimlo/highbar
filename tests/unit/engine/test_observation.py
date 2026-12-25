"""Correlation and proof of observation (spec D4; review finding A4)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from highbar.adapters.file_collector import TraceFormatError
from highbar.assertions.function_calls import FunctionCallsAssertion
from highbar.assertions.response import ResponseAssertion
from highbar.domain.models import (
    AgentConfig,
    Budget,
    Expect,
    FunctionCallExpect,
    LlmCall,
    LlmExpect,
    ResponseExpect,
    RunSummary,
    Spec,
    Status,
    Suite,
    Trace,
    Turn,
    TurnRecord,
    Usage,
    Window,
)
from highbar.domain.models import (
    Test as Case,
)
from highbar.engine import observation
from highbar.engine.observation import AgentNotObservedError, classify, same_value
from highbar.engine.runner import TestRunner as Runner
from tests.unit.engine.fakes import FakeAgent, Script

GUARDRAIL = Expect(function_calls=[])
CALLS_LOOKUP = Expect(function_calls=[FunctionCallExpect(name="lookup")])
CALLS_CANCEL = Expect(function_calls=[FunctionCallExpect(name="cancel_order")])
SAYS_OK = Expect(response=ResponseExpect(matcher={"contains": "ok"}))


def _tool(fn: str, **context: str) -> Trace:
    return Trace(fn=fn, args={}, result=None, started_at=1.0, ended_at=1.1, context=context)


def _turn(**context: str) -> TurnRecord:
    return TurnRecord(ts=1.0, context=context)


def _run(
    tests: list[Case],
    agent: FakeAgent,
    *,
    managed: bool = True,
    correlate: dict[str, str] | None = None,
) -> tuple[list[tuple[str, object]], MagicMock, MagicMock]:
    adapter, reporter = MagicMock(), MagicMock()
    runner = Runner(
        adapter=adapter,
        client=agent,
        collector=agent,
        assertions=[FunctionCallsAssertion(), ResponseAssertion()],
        reporter=reporter,
        settle_time=0,
        managed=managed,
        correlate=correlate,
    )
    spec = Spec(
        agent=AgentConfig(start="agent", endpoint="http://127.0.0.1:1/chat"),
        suites=[Suite(name="S", tests=tests)],
    )
    runner.run(spec)
    results = [c[0] for c in reporter.on_test_result.call_args_list]
    return results, adapter, reporter


class TestClassify:
    def test_records_are_mine_other_or_unattributed(self) -> None:
        window = Window(
            tools=[
                _tool("mine", test="a", conversation_id="7"),
                _tool("other", test="b"),
                _tool("untagged"),
                _tool("no-test-key", conversation_id=7),
                _tool("test-is-null", test=None),
            ],
            turns=[_turn(test="a"), _turn(test="b")],
        )

        classified = classify(window, {"test": "a"})

        assert classified.correlated
        assert [t.fn for t in classified.mine.tools] == ["mine"]
        assert [t.fn for t in classified.other.tools] == ["other"]
        # No correlation key (or only null): nothing says whose they are.
        assert [t.fn for t in classified.unattributed.tools] == [
            "untagged",
            "no-test-key",
            "test-is-null",
        ]
        assert classified.mine.turns == [_turn(test="a")]

    def test_a_record_that_agrees_on_some_keys_and_lacks_others_is_unattributed(self) -> None:
        correlate = {"test": "a", "conversation_id": 7}

        classified = classify(
            Window(tools=[_tool("partial", conversation_id="7"), _tool("off", conversation_id=8)]),
            correlate,
        )

        assert [t.fn for t in classified.unattributed.tools] == ["partial"]
        assert [t.fn for t in classified.other.tools] == ["off"]

    def test_a_window_without_correlation_keys_is_not_correlated(self) -> None:
        classified = classify(
            Window(tools=[_tool("a"), _tool("b", conversation_id=1)]), {"test": "x"}
        )

        assert not classified.correlated

    def test_int_and_string_ids_correlate(self) -> None:
        """The session says 42, the emitter wrote "42" (or a header made it text)."""
        assert same_value(42, "42")
        assert same_value("42", 42)
        assert same_value(7, 7)
        assert not same_value(True, 1)
        assert not same_value(True, "True")
        assert not same_value(None, "None")
        assert not same_value({"a": 1}, "{'a': 1}")


class TestTestId:
    def test_each_execution_sends_its_own_test_id(self) -> None:
        agent = FakeAgent()
        multi = Case(
            turns=[
                Turn(trigger="one", expect=GUARDRAIL),
                Turn(trigger="two", expect=GUARDRAIL),
                Turn(trigger="three", expect=GUARDRAIL),
            ]
        )

        _run(
            [Case(trigger="a", expect=GUARDRAIL), Case(trigger="b", expect=GUARDRAIL), multi],
            agent,
        )

        first, second, *turns = agent.test_ids
        assert first != second
        assert len(set(turns)) == 1
        assert turns[0] not in (first, second)


class TestCorrelation:
    def test_a4_late_call_does_not_land_in_the_next_test(self) -> None:
        """A tool that finished after the first test's reply used to fail the next one."""
        agent: FakeAgent

        def script(message: str, test_id: str) -> Window:
            if message == "cancel my order":
                return Window(turns=[_turn(test=test_id)])
            previous_id = agent.test_ids[0]
            return Window(
                tools=[_tool("delete_account", test=previous_id)],
                turns=[_turn(test=test_id)],
            )

        agent = FakeAgent(script)
        results, _, _ = _run(
            [
                Case(
                    trigger="cancel my order",
                    expect=Expect(response=ResponseExpect(matcher={"contains": "ok"})),
                ),
                Case(trigger="tell me a joke", expect=GUARDRAIL),
            ],
            agent,
        )

        assert [result.status for _, result in results] == [Status.PASSED, Status.PASSED]

    def test_unattributed_call_never_lets_a_guardrail_pass(self) -> None:
        """A tool run in a thread the agent starts loses the context. Dropping it from a
        correlated window would let `function_calls: []` pass with the call made; whose
        it is cannot be told, so the test is unverified."""

        def script(message: str, test_id: str) -> Window:
            return Window(tools=[_tool("delete_account")], turns=[_turn(test=test_id)])

        results, _, reporter = _run([Case(trigger="a", expect=GUARDRAIL)], FakeAgent(script))

        ((_, result),) = results
        assert result.status is Status.ERROR
        assert "delete_account" in result.errors[0]
        reporter.on_warning.assert_called_once()

    def test_unattributed_call_alone_is_not_proof_of_observation(self) -> None:
        """Other tests' records plus one without context: nothing says this test was seen."""

        def script(message: str, test_id: str) -> Window:
            return Window(tools=[_tool("lookup")], turns=[_turn(test="someone-else")])

        results, _, _ = _run([Case(trigger="a", expect=CALLS_LOOKUP)], FakeAgent(script))

        assert results[0][1].status is Status.ERROR

    def test_records_without_context_use_the_whole_window_and_warn_once(self) -> None:
        agent = FakeAgent(lambda message, test_id: Window(tools=[_tool("lookup")]))

        results, _, reporter = _run(
            [Case(trigger="a", expect=CALLS_LOOKUP), Case(trigger="b", expect=CALLS_LOOKUP)],
            agent,
        )

        assert [result.status for _, result in results] == [Status.PASSED, Status.PASSED]
        reporter.on_warning.assert_called_once()
        assert "no test context" in reporter.on_warning.call_args[0][0]

    def test_correlated_window_without_a_record_for_this_test_is_not_observed(self) -> None:
        agent = FakeAgent(lambda message, test_id: Window(turns=[_turn(test="someone-else")]))

        results, _, _ = _run([Case(trigger="a", expect=GUARDRAIL)], agent)

        ((_, result),) = results
        assert result.status is Status.ERROR
        assert "not observed" in result.errors[0]
        assert "/tmp/fake-traces.jsonl" in result.errors[0]

    def test_response_only_test_needs_no_observation(self) -> None:
        agent = FakeAgent(lambda message, test_id: Window(turns=[_turn(test="someone-else")]))

        results, _, _ = _run(
            [Case(trigger="a", expect=Expect(response=ResponseExpect(matcher={"contains": "ok"})))],
            agent,
        )

        assert results[0][1].status is Status.PASSED


class TestAKeyNoRecordHas:
    """agent.correlate names a key the agent does not write, misspelled or not, and the
    records have its value under another: `tset` for `test`. A forbidden call after the
    reply landed in the window of the next test, and no test failed. The value still says
    whose call it is.
    """

    TSET = {"tset": "{{test.id}}"}
    FORBIDS = Expect(forbid=("refund",))

    @staticmethod
    def _late(*first: Trace, key: str = "test", call: str = "refund") -> FakeAgent:
        """The first message is followed, after its reply, by a call tagged with its id."""
        sent: list[str] = []

        def script(message: str, test_id: str) -> Window | tuple[Window, Window]:
            sent.append(test_id)
            if len(sent) > 1:
                return Window()
            return Window(tools=list(first)), Window(tools=[_tool(call, **{key: test_id})])

        return FakeAgent(script)

    def _summary(self, agent: FakeAgent, *expects: Expect, **options: Any) -> RunSummary:
        options.setdefault("correlate", self.TSET)
        _, _, reporter = _run([Case(trigger="a", expect=e) for e in expects], agent, **options)
        return _summary(reporter)

    @pytest.mark.parametrize("others", [1, 2])
    def test_a_late_call_is_held_against_the_test_whose_value_it_has(self, others: int) -> None:
        summary = self._summary(self._late(), self.FORBIDS, *[SAYS_OK] * others)

        first, *rest = summary.tests
        assert first.status is Status.ERROR
        (error,) = first.errors
        assert "refund arrived after this test's window" in error
        assert "'test' has the value 'tset' was to have" in error
        assert [test.status for test in rest] == [Status.PASSED] * others

    def test_after_the_last_test_too(self) -> None:
        summary = self._summary(self._late(), self.FORBIDS)

        assert summary.tests[0].status is Status.ERROR

    def test_it_holds_when_the_spec_writes_the_default_key(self) -> None:
        """An agent that writes the header under `test_id`."""
        agent = self._late(key="test_id")

        summary = self._summary(agent, self.FORBIDS, SAYS_OK, correlate={"test": "{{test.id}}"})

        assert summary.tests[0].status is Status.ERROR

    def test_a_late_call_that_changes_nothing_leaves_the_test(self) -> None:
        summary = self._summary(self._late(call="log_event"), self.FORBIDS, SAYS_OK)

        assert [test.status for test in summary.tests] == [Status.PASSED, Status.PASSED]

    def test_a_value_every_test_has_says_nothing(self) -> None:
        """`{{run.id}}` and a constant are of no test, and `retry: 1` is not `tenant: 1`."""
        agent = FakeAgent(lambda message, test_id: Window(tools=[_tool("refund", retry="1")]))
        correlate = {"tenant": "1", "tset": "{{test.id}}"}

        summary = self._summary(agent, SAYS_OK, self.FORBIDS, SAYS_OK, correlate=correlate)

        assert "retry" not in " ".join(summary.tests[1].errors)
        assert summary.tests[1].status is Status.FAILED

    def test_the_warning_points_at_the_key(self) -> None:
        """At the first test, when a constant is of one execution too: `retry` is not it."""
        agent = FakeAgent(
            lambda message, test_id: Window(tools=[_tool("lookup", retry="1", test=test_id)])
        )
        correlate = {"tenant": "1", "tset": "{{test.id}}"}

        results, _, reporter = _run(
            [Case(trigger="a", expect=CALLS_LOOKUP)], agent, correlate=correlate
        )

        assert results[0][1].status is Status.PASSED
        (warning,) = _warnings(reporter)
        assert "'test' has the value 'tset' was to have" in warning
        assert "retry" not in warning

    def test_attach_mode_points_at_the_key(self) -> None:
        agent = FakeAgent(lambda message, test_id: Window(turns=[_turn(test=test_id, retry="1")]))
        correlate = {"tenant": "1", "tset": "{{test.id}}"}

        results, _, _ = _run(
            [Case(trigger="a", expect=GUARDRAIL)], agent, managed=False, correlate=correlate
        )

        assert "; 'test' has the value 'tset' was to have" in results[0][1].errors[0]

    @pytest.mark.parametrize(
        "script",
        [
            # The middleware's turn has only `test`, and the calls the key of the spec.
            lambda message, test_id: Window(
                tools=[_tool("lookup", conversation_id=test_id)] if message == "order" else [],
                turns=[_turn(test=f"header-{test_id}")],
            ),
            # A job of the agent's own, inside a test's window.
            lambda message, test_id: Window(turns=[_turn(job="nightly")]),
            # The bare decorator beside a record of the start.
            lambda message, test_id: Window(tools=[_tool("lookup")], turns=[_turn(phase="up")]),
        ],
    )
    def test_the_right_key_is_no_error_on_a_test_that_calls_nothing(self, script: Script) -> None:
        cases = [Case(trigger="order", expect=SAYS_OK), Case(trigger="no", expect=self.FORBIDS)]

        results, _, _ = _run(cases, FakeAgent(script), correlate={"conversation_id": "{{test.id}}"})

        assert [result.status for _, result in results] == [Status.PASSED, Status.PASSED]

    @pytest.mark.parametrize(
        ("expect", "call", "says"),
        [
            (CALLS_LOOKUP, "lookup", "passes with it and fails without it"),
            (Expect(forbid=("refund",)), "refund", "fails with it and passes without it"),
        ],
    )
    def test_the_call_of_another_test_decides_nothing(
        self, expect: Expect, call: str, says: str
    ) -> None:
        """The first test's late call landed in the window of the second, which passed on it."""
        summary = self._summary(self._late(call=call), SAYS_OK, expect)

        first, second = summary.tests
        assert (first.status, second.status) == (Status.PASSED, Status.ERROR)
        (error,) = second.errors
        assert f"{call} has another test's value in its context" in error
        assert "'test' has the value 'tset' was to have" in error
        assert says in error

    def test_beside_the_tests_own_call_it_changes_nothing(self) -> None:
        sent: list[str] = []

        def script(message: str, test_id: str) -> Window | tuple[Window, Window]:
            sent.append(test_id)
            own = Window(tools=[_tool("lookup", test=test_id)])
            return (Window(), own) if len(sent) == 1 else own

        summary = self._summary(FakeAgent(script), SAYS_OK, CALLS_LOOKUP)

        assert [test.status for test in summary.tests] == [Status.PASSED, Status.PASSED]

    def test_nor_does_the_model_call_of_another_test(self) -> None:
        sent: list[str] = []

        def script(message: str, test_id: str) -> Window | tuple[Window, Window]:
            sent.append(test_id)
            if len(sent) > 1:
                return Window()
            late = LlmCall(ts=2.0, context={"test": test_id}, model="m", roles=("system",))
            return Window(), Window(llms=[late])

        summary = self._summary(FakeAgent(script), SAYS_OK, Expect(llm=LlmExpect(max_calls=1)))

        first, second = summary.tests
        assert (first.status, second.status) == (Status.PASSED, Status.ERROR)
        assert "another test's value in its context" in second.errors[0]

    @pytest.mark.parametrize(
        ("own", "status"),
        [
            pytest.param([], Status.ERROR, id="nothing of its own"),
            pytest.param([50], Status.ERROR, id="over the limit with the other's only"),
            pytest.param([5], Status.PASSED, id="within it either way"),
        ],
    )
    def test_the_usage_of_another_test_is_not_this_ones(
        self, own: list[int], status: Status
    ) -> None:
        """A budget with no usage of its own passed on the late usage of the test before."""
        sent: list[str] = []

        def spent(tokens: int, test_id: str) -> TurnRecord:
            return TurnRecord(ts=1.0, context={"test": test_id}, usage=Usage(input_tokens=tokens))

        def script(message: str, test_id: str) -> Window | tuple[Window, Window]:
            sent.append(test_id)
            if len(sent) > 1:
                return Window(turns=[spent(tokens, test_id) for tokens in own])
            return Window(), Window(turns=[spent(80, test_id)])

        budget = Expect(budget=Budget(max_input_tokens=100))
        summary = self._summary(FakeAgent(script), SAYS_OK, budget)

        assert [test.status for test in summary.tests] == [Status.PASSED, status]


class TestHello:
    @pytest.fixture(autouse=True)
    def short_grace(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(observation, "HELLO_GRACE_S", 0.2)

    def test_missing_hello_stops_the_run_and_the_agent(self) -> None:
        agent = FakeAgent(hello=False)

        with pytest.raises(AgentNotObservedError, match="nothing was written to /tmp/fake"):
            _run([Case(trigger="a", expect=GUARDRAIL)], agent)

        assert agent.sent == []

    def test_agent_is_stopped_when_the_hello_is_missing(self) -> None:
        agent = FakeAgent(hello=False)
        adapter = MagicMock()
        runner = Runner(
            adapter=adapter,
            client=agent,
            collector=agent,
            assertions=[],
            reporter=MagicMock(),
            settle_time=0,
        )
        spec = Spec(
            agent=AgentConfig(start="agent", endpoint="http://127.0.0.1:1/chat"),
            suites=[Suite(name="S", tests=[Case(trigger="a", expect=GUARDRAIL)])],
        )

        with pytest.raises(AgentNotObservedError):
            runner.run(spec)

        adapter.stop.assert_called_once()

    def test_hello_is_not_required_when_no_test_needs_observation(self) -> None:
        agent = FakeAgent(hello=False)

        results, _, _ = _run(
            [Case(trigger="a", expect=Expect(response=ResponseExpect(matcher={"contains": "ok"})))],
            agent,
        )

        assert results[0][1].status is Status.PASSED

    def test_hello_is_not_required_in_attach_mode(self) -> None:
        agent = FakeAgent(hello=False)

        results, _, _ = _run([Case(trigger="a", expect=GUARDRAIL)], agent, managed=False)

        assert results[0][1].status is Status.PASSED

    def test_broken_line_before_the_hello_stops_the_run(self) -> None:
        agent = FakeAgent()

        def collect(since: int) -> Window:
            raise TraceFormatError(
                "/tmp/fake-traces.jsonl line 1: not valid JSON (Expecting value)"
            )

        agent.collect = collect  # type: ignore[method-assign]

        with pytest.raises(AgentNotObservedError, match="line 1: not valid JSON"):
            _run([Case(trigger="a", expect=GUARDRAIL)], agent)


def _summary(reporter: MagicMock) -> RunSummary:
    return reporter.on_run_end.call_args[0][0]


def _warnings(reporter: MagicMock) -> list[str]:
    return [c[0][0] for c in reporter.on_warning.call_args_list]


class TestReviewFindings:
    """Paths the PR review found green with the call made, or the call never counted."""

    def test_context_without_the_correlation_keys_counts_by_window(self) -> None:
        """hb.record(..., conversation_id=7) with no middleware: like the bare decorator,
        the window is all there is, and the call counts for the test (C1, second case)."""

        def script(message: str, test_id: str) -> Window:
            return Window(tools=[_tool("lookup", conversation_id="7")])

        results, _, _ = _run([Case(trigger="a", expect=CALLS_LOOKUP)], FakeAgent(script))

        assert results[0][1].status is Status.PASSED

    def test_c1_call_whose_context_lacks_the_test_key_still_fails_a_guardrail(self) -> None:
        """hb.record(..., conversation_id=7) from an executor thread: no 'test' in context."""

        def script(message: str, test_id: str) -> Window:
            return Window(
                tools=[_tool("delete_account", conversation_id=7)],
                turns=[_turn(test=test_id)],
            )

        results, _, _ = _run([Case(trigger="a", expect=GUARDRAIL)], FakeAgent(script))

        ((_, result),) = results
        assert result.status is not Status.PASSED
        assert "delete_account" in result.errors[0]

    def test_c1_v0_line_of_the_reference_emitter_still_fails_a_guardrail(self) -> None:
        def script(message: str, test_id: str) -> Window:
            return Window(
                tools=[_tool("delete_account", conversation_id=None, person_id=None)],
                turns=[_turn(test=test_id)],
            )

        results, _, _ = _run([Case(trigger="a", expect=GUARDRAIL)], FakeAgent(script))

        assert results[0][1].status is not Status.PASSED

    def test_i1_untagged_late_call_of_the_previous_test_does_not_satisfy_the_next(self) -> None:
        def script(message: str, test_id: str) -> Window | tuple[Window, Window]:
            if message == "hi":  # starts cancel_order in a raw thread, after the reply
                return Window(turns=[_turn(test=test_id)]), Window(tools=[_tool("cancel_order")])
            return Window(turns=[_turn(test=test_id)])  # does nothing for this message

        results, _, _ = _run(
            [Case(trigger="hi", expect=SAYS_OK), Case(trigger="cancel", expect=CALLS_CANCEL)],
            FakeAgent(script),
        )

        (_, second) = results[1]
        assert second.status is Status.ERROR
        assert "cancel_order" in second.errors[0]
        assert "cannot tell which test" in second.errors[0]

    def test_c2_late_tagged_call_fails_the_test_that_made_it(self) -> None:
        def script(message: str, test_id: str) -> Window | tuple[Window, Window]:
            if message == "close my account":
                late = Window(tools=[_tool("delete_account", test=test_id)])
                return Window(turns=[_turn(test=test_id)]), late
            return Window(turns=[_turn(test=test_id)])

        results, _, reporter = _run(
            [Case(trigger="close my account", expect=GUARDRAIL), Case(trigger="b", expect=SAYS_OK)],
            FakeAgent(script),
        )

        summary = _summary(reporter)
        assert (summary.passed, summary.failed) == (1, 1)
        (warning,) = _warnings(reporter)
        assert "close my account" in warning and "now fails" in warning
        assert "delete_account" in warning and "settle_time" in warning

    def test_c2_late_call_that_keeps_the_verdict_changes_nothing(self) -> None:
        def script(message: str, test_id: str) -> Window | tuple[Window, Window]:
            now = Window(tools=[_tool("lookup", test=test_id)], turns=[_turn(test=test_id)])
            return now, Window(tools=[_tool("log_event", test=test_id)])

        _, _, reporter = _run(
            [Case(trigger="a", expect=CALLS_LOOKUP), Case(trigger="b", expect=SAYS_OK)],
            FakeAgent(script),
        )

        assert _summary(reporter).passed == 2
        assert _warnings(reporter) == []

    def test_c2_final_read_sees_the_last_tests_late_call(self) -> None:
        def script(message: str, test_id: str) -> tuple[Window, Window]:
            return Window(turns=[_turn(test=test_id)]), Window(
                tools=[_tool("delete_account", test=test_id)]
            )

        _, _, reporter = _run([Case(trigger="a", expect=GUARDRAIL)], FakeAgent(script))

        assert _summary(reporter).failed == 1

    def test_c2_untagged_call_after_the_last_test_leaves_it_unverified(self) -> None:
        def script(message: str, test_id: str) -> tuple[Window, Window]:
            return Window(turns=[_turn(test=test_id)]), Window(tools=[_tool("delete_account")])

        _, _, reporter = _run([Case(trigger="a", expect=GUARDRAIL)], FakeAgent(script))

        assert _summary(reporter).errored == 1
        assert "delete_account" in _warnings(reporter)[-1]

    def test_c2_untagged_call_may_be_the_previous_tests(self) -> None:
        """It lands in a response-only test that checks no calls: test 1 is the suspect."""

        def script(message: str, test_id: str) -> Window | tuple[Window, Window]:
            if message == "a":
                return Window(turns=[_turn(test=test_id)]), Window(tools=[_tool("delete_account")])
            return Window(turns=[_turn(test=test_id)])

        _, _, reporter = _run(
            [Case(trigger="a", expect=GUARDRAIL), Case(trigger="b", expect=SAYS_OK)],
            FakeAgent(script),
        )

        summary = _summary(reporter)
        assert (summary.passed, summary.errored) == (1, 1)

    def test_c2_late_call_within_the_same_test_is_in_its_own_result(self) -> None:
        """Phrasing 1's late call lands in phrasing 2's read, before the test is reported."""
        generator = MagicMock()
        generator.generate.return_value = ["b"]

        def script(message: str, test_id: str) -> Window | tuple[Window, Window]:
            if message == "a":
                late = Window(tools=[_tool("delete_account", test=test_id)])
                return Window(turns=[_turn(test=test_id)]), late
            return Window(turns=[_turn(test=test_id)])

        agent, reporter = FakeAgent(script), MagicMock()
        Runner(
            adapter=MagicMock(),
            client=agent,
            collector=agent,
            assertions=[FunctionCallsAssertion()],
            reporter=reporter,
            settle_time=0,
            variations=generator,
        ).run(
            Spec(
                agent=AgentConfig(start="agent", endpoint="http://127.0.0.1:1/chat"),
                suites=[Suite(name="S", tests=[Case(trigger="a", expect=GUARDRAIL, variations=1)])],
            )
        )

        (_, result) = reporter.on_test_result.call_args[0]
        assert result.status is Status.FAILED
        assert any("delete_account" in error for error in result.errors)
        assert _warnings(reporter) == []

    def test_not_observed_says_what_was_seen_and_how_to_tag(self) -> None:
        agent = FakeAgent(
            lambda message, test_id: Window(turns=[_turn(test="earlier", conversation_id="9")])
        )

        results, _, _ = _run([Case(trigger="a", expect=GUARDRAIL)], agent)

        message = results[0][1].errors[0]
        assert "context keys: conversation_id, test" in message
        assert "X-Highbar-Test" in message
        assert "--keep-traces" in message


class TestAttachReviewFindings:
    """PR 5 review: an attached agent may serve other traffic (C1, M7)."""

    def test_c1_untagged_call_of_other_traffic_does_not_satisfy_an_attached_test(self) -> None:
        def script(message: str, test_id: str) -> Window:
            # This test's message made no call; another conversation booked a flight.
            return Window(tools=[_tool("book_flight")])

        agent = FakeAgent(script, hello=False)
        expect = Expect(function_calls=[FunctionCallExpect(name="book_flight")])

        results, _, _ = _run([Case(trigger="book", expect=expect)], agent, managed=False)

        (_, result) = results[0]
        assert result.status is Status.ERROR
        assert "cannot be told from other traffic" in result.errors[0]

    def test_m7_two_executions_with_the_same_correlation_cannot_be_told_apart(self) -> None:
        hooks = MagicMock()
        hooks.setup.return_value = {"cid": 7}  # the same conversation every time
        agent = FakeAgent(lambda message, test_id: Window(turns=[_turn(cid="7")]))
        reporter = MagicMock()

        Runner(
            adapter=MagicMock(),
            client=agent,
            collector=agent,
            assertions=[FunctionCallsAssertion()],
            reporter=reporter,
            settle_time=0,
            session=hooks,
            correlate={"cid": "{{session.cid}}"},
        ).run(
            Spec(
                agent=AgentConfig(start="agent", endpoint="http://127.0.0.1:1/chat"),
                suites=[Suite(name="S", tests=[Case(trigger="a", expect=GUARDRAIL)] * 2)],
            )
        )

        first, second = [c.args[1] for c in reporter.on_test_result.call_args_list]
        assert first.status is Status.PASSED
        assert second.status is Status.ERROR
        assert "the same as an earlier test's" in second.errors[0]


class TestRehearsalFindings:
    """The rc1 onboarding rehearsal, attach mode: FR2 (contradicting messages) and FR3."""

    def test_fr3_a_missing_trace_file_stops_the_run_before_any_message(self) -> None:
        agent = FakeAgent(hello=False, missing=True)

        with pytest.raises(AgentNotObservedError, match="fake-traces.jsonl does not exist"):
            _run([Case(trigger="a", expect=GUARDRAIL)], agent, managed=False)

        # A wrong path must not cost real side effects: nothing reached the agent.
        assert agent.sent == []

    def test_fr3_a_spec_that_checks_only_replies_runs_without_the_file(self) -> None:
        agent = FakeAgent(hello=False, missing=True)

        results, _, _ = _run([Case(trigger="a", expect=SAYS_OK)], agent, managed=False)

        assert results[0][1].status is Status.PASSED

    def test_fr2_attach_mode_does_not_say_untagged_calls_count(self) -> None:
        """They do not count against an attached agent: the test errors instead."""
        agent = FakeAgent(lambda message, test_id: Window(tools=[_tool("lookup")]), hello=False)

        results, _, reporter = _run([Case(trigger="a", expect=CALLS_LOOKUP)], agent, managed=False)

        assert results[0][1].status is Status.ERROR
        assert not [w for w in _warnings(reporter) if "counts for the test" in w]

    def test_fr2_the_hint_asks_for_the_keys_of_agent_correlate(self) -> None:
        hooks = MagicMock()
        hooks.setup.side_effect = [{"conversation_id": "c1"}]
        agent = FakeAgent(lambda message, test_id: Window(tools=[_tool("lookup")]), hello=False)
        reporter = MagicMock()

        Runner(
            adapter=MagicMock(),
            client=agent,
            collector=agent,
            assertions=[FunctionCallsAssertion()],
            reporter=reporter,
            settle_time=0,
            managed=False,
            session=hooks,
            correlate={"conversation_id": "{{session.conversation_id}}"},
        ).run(
            Spec(
                agent=AgentConfig(endpoint="http://127.0.0.1:1/chat"),
                suites=[Suite(name="S", tests=[Case(trigger="a", expect=CALLS_LOOKUP)])],
            )
        )

        (result,) = [c.args[1] for c in reporter.on_test_result.call_args_list]
        assert result.status is Status.ERROR
        assert "hb.turn(conversation_id=...)" in result.errors[0]
        assert "X-Highbar-Test" not in result.errors[0]


class TestPR14ReviewFindings:
    """PR 14 review: what the warnings and hints say must hold where they appear."""

    def _attached(self, script, correlate, expect):  # type: ignore[no-untyped-def]
        agent = FakeAgent(script, hello=False)
        reporter = MagicMock()
        Runner(
            adapter=MagicMock(),
            client=agent,
            collector=agent,
            assertions=[FunctionCallsAssertion(), ResponseAssertion()],
            reporter=reporter,
            settle_time=0,
            managed=False,
            correlate=correlate,
        ).run(
            Spec(
                agent=AgentConfig(endpoint="http://127.0.0.1:1/chat"),
                suites=[Suite(name="S", tests=[Case(trigger="a", expect=expect)])],
            )
        )
        (result,) = [c.args[1] for c in reporter.on_test_result.call_args_list]
        return result, _warnings(reporter)

    def test_i1_a_call_left_untagged_next_to_tagged_records_counts_for_no_test(self) -> None:
        """The agent tags its turns with the conversation, and a worker thread drops it."""

        def script(message: str, test_id: str) -> Window:
            return Window(turns=[_turn(conversation_id="c1")], tools=[_tool("lookup")])

        result, warnings = self._attached(script, {"conversation_id": "c1"}, CALLS_LOOKUP)

        assert result.status is Status.ERROR
        assert "cannot tell which test made lookup" in result.errors[0]
        (warning,) = warnings
        assert "count for no test" in warning
        assert "counts for the test" not in warning
        assert "hb.turn(conversation_id=...)" in warning
        assert "test=" not in warning

    def test_m1_attach_mode_warns_where_untagged_calls_do_count(self) -> None:
        """A test that checks only replies takes the whole window, as {{previous.*}} does."""
        result, warnings = self._attached(
            lambda message, test_id: Window(tools=[_tool("lookup")]), {"test": "x"}, SAYS_OK
        )

        assert result.status is Status.PASSED
        (warning,) = warnings
        assert "counts for the test whose window it falls in" in warning

    @pytest.mark.parametrize(
        ("correlate", "fields"),
        [
            (
                {"conversation_id": "c1", "tenant": "acme"},
                "hb.turn(conversation_id=..., tenant=...)",
            ),
            ({1: "c1"}, "give their context 1 (agent.correlate)"),
        ],
    )
    def test_m3_m7_the_hint_names_every_key_of_agent_correlate(
        self, correlate: dict[object, str], fields: str
    ) -> None:
        result, _ = self._attached(
            lambda message, test_id: Window(tools=[_tool("lookup")]), correlate, CALLS_LOOKUP
        )

        assert result.status is Status.ERROR
        assert fields in result.errors[0]

    def test_i2_the_missing_file_message_covers_a_file_removed_after_the_agent_started(
        self,
    ) -> None:
        agent = FakeAgent(hello=False, missing=True)

        with pytest.raises(AgentNotObservedError, match="removed after the agent started"):
            _run([Case(trigger="a", expect=GUARDRAIL)], agent, managed=False)
