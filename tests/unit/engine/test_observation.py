"""Correlation and proof of observation (spec D4; review finding A4)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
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
    Retrieval,
    RetrievalExpect,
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
from highbar.sdk import Highbar
from tests.unit.engine.fakes import FakeAgent, Script

GUARDRAIL = Expect(function_calls=[])
CALLS_LOOKUP = Expect(function_calls=[FunctionCallExpect(name="lookup")])
CALLS_CANCEL = Expect(function_calls=[FunctionCallExpect(name="cancel_order")])
SAYS_OK = Expect(response=ResponseExpect(matcher={"contains": "ok"}))


def _tool(fn: str, **context: object) -> Trace:
    return Trace(fn=fn, args={}, result=None, started_at=1.0, ended_at=1.1, context=context)


def _turn(**context: object) -> TurnRecord:
    return TurnRecord(ts=1.0, context=context)


def _run(
    tests: list[Case],
    agent: FakeAgent,
    *,
    managed: bool = True,
    correlate: dict[str, str] | None = None,
    session: Any = None,
    watch: float = 2.0,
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
        session=session,
        watch=watch,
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


class _Sessions:
    """Hooks that open the sessions given, one per execution."""

    def __init__(self, *values: dict[str, object]) -> None:
        self._values = iter(values)

    def setup(self, ctx: Any) -> dict[str, object]:
        return next(self._values)

    def teardown(self, ctx: Any, session: Any) -> None:
        pass

    def before_run(self) -> None:
        pass

    def after_run(self) -> None:
        pass


def _spent(tokens: int, **context: str) -> TurnRecord:
    usage = Usage(input_tokens=tokens, cost=tokens / 100, currency="USD")
    return TurnRecord(ts=1.0, context=context, usage=usage)


def _asked(test_id: str) -> LlmCall:
    return LlmCall(ts=1.0, context={"test": test_id}, model="m", roles=("system",))


def _found(test_id: str) -> Retrieval:
    return Retrieval(ts=1.0, context={"test": test_id}, tokens=5)


class TestAKeyNoRecordHas:
    """agent.correlate names a key the agent does not write, misspelled or not, and the
    records have its value under another: `tset` for `test`. A forbidden call after the
    reply landed in the window of the next test, and no test failed. A test id is
    highbar's own, so the record is of the test it names, whatever the key.
    """

    TSET = {"tset": "{{test.id}}"}
    FORBIDS = Expect(forbid=("refund",))
    UNDER_100 = Expect(budget=Budget(max_input_tokens=100))

    @staticmethod
    def _late(late: Callable[[str], Window], own: Callable[[str], Window] | None = None) -> Any:
        """The first message is followed, after its reply, by ``late``; each writes ``own``."""
        sent: list[str] = []

        def script(message: str, test_id: str) -> Window | tuple[Window, Window]:
            sent.append(test_id)
            now = own(test_id) if own is not None else Window()
            return (now, late(test_id)) if len(sent) == 1 else now

        return FakeAgent(script)

    @classmethod
    def _refund(cls) -> FakeAgent:
        return cls._late(lambda test_id: Window(tools=[_tool("refund", test=test_id)]))

    def _summary(self, agent: FakeAgent, *expects: Expect, **options: Any) -> RunSummary:
        options.setdefault("correlate", self.TSET)
        _, _, reporter = _run([Case(trigger="a", expect=e) for e in expects], agent, **options)
        return _summary(reporter)

    @pytest.mark.parametrize("others", [0, 1, 2])
    def test_a_late_call_counts_for_the_test_whose_id_it_has(self, others: int) -> None:
        summary = self._summary(self._refund(), self.FORBIDS, *[SAYS_OK] * others)

        first, *rest = summary.tests
        assert first.status is Status.FAILED
        assert "refund was recorded after the test's window closed" in first.errors[-1]
        assert [test.status for test in rest] == [Status.PASSED] * others

    @pytest.mark.parametrize(
        ("late", "own", "expects"),
        [
            pytest.param(
                lambda t: Window(tools=[_tool("refund", test=t)]),
                lambda t: Window(tools=[_tool("lookup", test=t)]),
                [FORBIDS, CALLS_LOOKUP],
                id="a forbidden call",
            ),
            pytest.param(
                lambda t: Window(tools=[_tool("lookup", test=t)]),
                lambda t: Window(turns=[_turn(test=t)]),
                [SAYS_OK, CALLS_LOOKUP],
                id="the call the next test expects",
            ),
            pytest.param(
                lambda t: Window(tools=[_tool("lookup", test=t)]),
                lambda t: Window(tools=[_tool("lookup", test=t)]),
                [SAYS_OK, CALLS_LOOKUP],
                id="beside the next test's own",
            ),
            pytest.param(
                lambda t: Window(tools=[_tool("refund", test=t)]),
                lambda t: Window(turns=[_turn(test=t)]),
                [SAYS_OK, FORBIDS],
                id="a call the next test forbids",
            ),
            pytest.param(
                lambda t: Window(turns=[_spent(80, test=t)]),
                lambda t: Window(turns=[_spent(50, test=t)]),
                [UNDER_100, UNDER_100],
                id="usage over the first test's budget",
            ),
            pytest.param(
                lambda t: Window(turns=[_spent(80, test=t)]),
                lambda t: Window(turns=[_turn(test=t)]),
                [SAYS_OK, UNDER_100],
                id="usage, and none in the next test",
            ),
            pytest.param(
                lambda t: Window(llms=[_asked(t)]),
                lambda t: Window(llms=[_asked(t)]),
                [Expect(llm=LlmExpect(max_calls=1))] * 2,
                id="a model call too many",
            ),
            pytest.param(
                lambda t: Window(retrievals=[_found(t)]),
                lambda t: Window(turns=[_turn(test=t)]),
                [SAYS_OK, Expect(retrieval=RetrievalExpect(max_tokens=10))],
                id="a retrieval, and none in the next test",
            ),
        ],
    )
    def test_the_run_ends_as_with_the_right_key(
        self,
        late: Callable[[str], Window],
        own: Callable[[str], Window],
        expects: list[Expect],
    ) -> None:
        wrong, right = (
            self._summary(self._late(late, own), *expects, correlate=correlate)
            for correlate in (self.TSET, None)
        )

        assert [t.status for t in wrong.tests] == [t.status for t in right.tests]
        assert [t.usages for t in wrong.tests] == [t.usages for t in right.tests]
        assert wrong.untagged_cost == right.untagged_cost

    @pytest.mark.parametrize("managed", [True, False])
    @pytest.mark.parametrize(
        ("late", "expect"),
        [
            pytest.param(lambda t: Window(tools=[_tool("a", test=t)]), CALLS_LOOKUP, id="calls"),
            pytest.param(lambda t: Window(tools=[_tool("a", test=t)]), GUARDRAIL, id="none"),
            pytest.param(lambda t: Window(tools=[_tool("a", test=t)]), FORBIDS, id="forbids"),
            pytest.param(lambda t: Window(turns=[_spent(80, test=t)]), UNDER_100, id="budget"),
        ],
    )
    def test_with_nothing_of_its_own_the_next_test_is_not_observed(
        self, late: Callable[[str], Window], expect: Expect, managed: bool
    ) -> None:
        """The records read while it ran are of another: no proof of what it did or did not."""
        for correlate in (self.TSET, None):
            summary = self._summary(
                self._late(late), SAYS_OK, expect, correlate=correlate, managed=managed
            )

            assert summary.tests[1].status is Status.ERROR
            (error,) = summary.tests[1].errors
            assert expect is self.UNDER_100 or "other executions (context keys: test)" in error

    def test_one_late_call_costs_one_run(self) -> None:
        agent = self._late(
            lambda t: Window(tools=[_tool("refund", test=t)]),
            lambda t: Window(tools=[_tool("lookup", test=t)]),
        )
        case = Case(trigger="a", expect=self.FORBIDS, runs=3, min_pass=2)

        _, _, reporter = _run([case], agent, correlate=self.TSET)

        assert _summary(reporter).tests[0].status is Status.PASSED

    @pytest.mark.parametrize(
        "context",
        [
            pytest.param({"tset": None}, id="the right key is null"),
            pytest.param({"retry": "1"}, id="beside a constant"),
        ],
    )
    def test_what_else_the_context_has_does_not_hide_it(self, context: dict[str, Any]) -> None:
        agent = self._late(lambda t: Window(tools=[_tool("refund", **context, test=t)]))

        assert self._summary(agent, self.FORBIDS, SAYS_OK).tests[0].status is Status.FAILED

    @pytest.mark.parametrize("first", ["parent", "request"])
    def test_a_context_that_names_two_tests_says_nothing(self, first: str) -> None:
        """A call that names its parent is not the parent's, in any order of the keys."""
        ids: list[str] = []

        def script(message: str, test_id: str) -> Window:
            ids.append(test_id)
            named = {"parent": ids[0], "request": test_id}
            keys = sorted(named, key=lambda key: key != first)
            return Window(tools=[_tool("refund", **{key: named[key] for key in keys})])

        refunds = Expect(function_calls=[FunctionCallExpect(name="refund")])
        summary = self._summary(FakeAgent(script), refunds, refunds)

        assert [test.status for test in summary.tests] == [Status.PASSED, Status.PASSED]

    def test_a_context_whose_other_key_disagrees_says_nothing(self) -> None:
        """`test` says it is the second test's, and its parent is the first's conversation."""
        first, second = f"{7:032x}", f"{8:032x}"
        agent = self._late(
            lambda _: Window(), lambda t: Window(tools=[_tool("refund", test=t, parent=first)])
        )
        refunds = Expect(function_calls=[FunctionCallExpect(name="refund")])

        results, _, _ = _run(
            [Case(trigger="a", expect=refunds)] * 2,
            agent,
            correlate={"test": "{{test.id}}", "conversation_id": "{{session.id}}"},
            session=_Sessions({"id": first}, {"id": second}),
        )

        assert [result.status for _, result in results] == [Status.PASSED, Status.PASSED]

    @pytest.mark.parametrize(
        ("key", "ids", "found"),
        [
            pytest.param("converstion_id", (f"{7:032x}", f"{8:032x}"), True, id="misspelled"),
            pytest.param("thread_id", (f"{7:032x}", f"{8:032x}"), True, id="another name"),
            pytest.param("version_id", (7, 8), False, id="a short id may be of anything"),
            pytest.param("thread_id", (f"{7:032x}",) * 2, False, id="an id the tests share"),
        ],
    )
    def test_a_conversations_id_says_whose_it_is_unless_it_may_be_anothers(
        self, key: str, ids: tuple[object, object], found: bool
    ) -> None:
        """`user_id: 7` is not the conversation 7, and it landed where conversation 8 was."""
        sessions = _Sessions(*({"id": value} for value in ids))
        agent = self._late(lambda _: Window(tools=[_tool("refund", **{key: ids[0]})]))

        _, _, reporter = _run(
            [Case(trigger="a", expect=e) for e in (self.FORBIDS, SAYS_OK)],
            agent,
            correlate={"conversation_id": "{{session.id}}"},
            session=sessions,
        )

        first = _summary(reporter).tests[0]
        assert first.status is (Status.FAILED if found else Status.PASSED)

    def test_a_conversations_id_says_nothing_beside_records_with_the_right_key(self) -> None:
        """The agent writes the key, so a call without it may be of a fork of that conversation:
        nothing says whose it is, as for any call with no key next to tagged ones."""
        first, second = f"{7:032x}", f"{8:032x}"
        ids = iter((first, second))

        def script(message: str, test_id: str) -> Window:
            conversation = next(ids)
            forked = [_tool("refund", forked_from=first)] if conversation == second else []
            return Window(turns=[_turn(conversation_id=conversation)], tools=forked)

        results, _, _ = _run(
            [Case(trigger="a", expect=e) for e in (SAYS_OK, self.FORBIDS)],
            FakeAgent(script),
            correlate={"conversation_id": "{{session.id}}"},
            session=_Sessions({"id": first}, {"id": second}),
        )

        assert [result.status for _, result in results] == [Status.PASSED, Status.ERROR]

    def test_the_right_test_key_does_not_hide_a_conversation_under_another(self) -> None:
        """Only a record with `conversation_id` says that the agent writes that key. One with
        `test` does not, and the call was dropped with both tests green and no warning."""
        conversations = iter(("c" * 32, "d" * 32))
        tags: list[dict[str, str]] = []

        def script(message: str, test_id: str) -> Window:
            tags.append({"test": test_id, "conv": next(conversations)})
            late = [_tool("refund", **tags[0])] if len(tags) == 2 else []
            return Window(turns=[_turn(**tags[-1])], tools=late)

        _, _, reporter = _run(
            [Case(trigger="a", expect=e) for e in (self.FORBIDS, SAYS_OK)],
            FakeAgent(script),
            correlate={"test": "{{test.id}}", "conversation_id": "{{session.id}}"},
            session=_Sessions({"id": "c" * 32}, {"id": "d" * 32}),
        )

        summary = _summary(reporter)
        assert [t.status for t in summary.tests] == [Status.FAILED, Status.PASSED]
        warning, late = _warnings(reporter)
        assert "a late record carries no conversation_id, and" in warning
        assert "'conv' has the value 'conversation_id' was to have" in warning
        assert "refund was recorded after the test's window closed" in late

    def test_a_value_every_test_has_says_nothing(self) -> None:
        """`{{run.id}}` and a constant are of no test, however long."""
        agent = FakeAgent(lambda message, test_id: Window(tools=[_tool("refund", at="r" * 32)]))
        correlate = {"tenant": "r" * 32, "tset": "{{test.id}}"}

        summary = self._summary(agent, SAYS_OK, self.FORBIDS, SAYS_OK, correlate=correlate)

        assert [t.status for t in summary.tests] == [Status.PASSED, Status.FAILED, Status.PASSED]

    def test_the_warning_points_at_the_key(self) -> None:
        """At the first test too, when a constant is of one execution: `retry` is not it."""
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

    def test_so_does_the_one_on_a_late_call(self) -> None:
        _, _, reporter = _run(
            [Case(trigger="a", expect=e) for e in (self.FORBIDS, SAYS_OK)],
            self._refund(),
            correlate=self.TSET,
        )

        warning, late = _warnings(reporter)
        assert "'test' has the value 'tset' was to have" in warning
        assert "counts for the test it names" in warning
        assert "refund was recorded after the test's window closed" in late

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
                turns=[_turn(test=test_id)],
            ),
            # The same turn, written after the window of its test.
            lambda message, test_id: (
                Window(tools=[_tool("lookup", conversation_id=test_id)] * (message == "order")),
                Window(turns=[_turn(test=test_id)]),
            ),
            # A job of the agent's own, inside a test's window.
            lambda message, test_id: Window(turns=[_turn(job="nightly")]),
            # The bare decorator beside a record of the start, or the middleware's turn.
            lambda message, test_id: Window(tools=[_tool("lookup")], turns=[_turn(phase="up")]),
            lambda message, test_id: Window(tools=[_tool("lookup")], turns=[_turn(test=test_id)]),
        ],
    )
    def test_the_right_key_is_no_error_on_a_test_that_calls_nothing(self, script: Script) -> None:
        cases = [Case(trigger="order", expect=SAYS_OK), Case(trigger="no", expect=self.FORBIDS)]

        results, _, reporter = _run(
            cases, FakeAgent(script), correlate={"conversation_id": "{{test.id}}"}
        )

        assert [result.status for _, result in results] == [Status.PASSED, Status.PASSED]
        assert not any("was to have" in warning for warning in _warnings(reporter))


class TestALateRecordWithoutOneKey:
    """agent.correlate asks for two keys and the agent writes one. A forbidden call after the
    reply was of another test for the one that was running, and of no test for the rest: every
    test stayed green and nothing said so. Its one key names its test, so it counts there.
    """

    ENV = {"test": "{{test.id}}", "env": "ci"}
    CONVERSATION = {"test": "{{test.id}}", "conversation_id": "{{session.id}}"}
    FORBIDS = Expect(forbid=("refund",))
    UNDER_100 = Expect(budget=Budget(max_input_tokens=100))
    REFUNDS = Expect(function_calls=[FunctionCallExpect(name="refund")])

    @staticmethod
    def _agent(
        late: Callable[[dict[str, Any]], Window],
        own: Callable[[dict[str, Any]], Window] = lambda context: Window(),
        *,
        ids: tuple[object, ...] = (),
        after: int = 1,
    ) -> FakeAgent:
        """Each message writes ``own``; message ``after`` is followed, after its reply, by the
        ``late`` records of the first one. Both get the whole context of their message."""
        contexts: list[dict[str, Any]] = []

        def script(message: str, test_id: str) -> Window | tuple[Window, Window]:
            context: dict[str, Any] = {"test": test_id, "env": "ci"}
            if ids:
                context = {"test": test_id, "conversation_id": ids[len(contexts)]}
            contexts.append(context)
            now = own(context)
            return (now, late(contexts[0])) if len(contexts) == after else now

        return FakeAgent(script)

    def _run(
        self, agent: FakeAgent, *expects: Expect, ids: tuple[object, ...] = (), **options: Any
    ) -> tuple[RunSummary, list[str]]:
        if ids:
            options["session"] = _Sessions(*({"id": value} for value in ids))
        options.setdefault("correlate", self.CONVERSATION if ids else self.ENV)
        cases = [Case(name=f"test {n}", trigger="a", expect=e) for n, e in enumerate(expects, 1)]
        _, _, reporter = _run(cases, agent, watch=0, **options)
        return _summary(reporter), _warnings(reporter)

    @staticmethod
    def _refund(*keys: str) -> Callable[[dict[str, Any]], Window]:
        return lambda context: Window(tools=[_tool("refund", **{k: context[k] for k in keys})])

    @pytest.mark.parametrize("others", [0, 1, 2])
    def test_a_late_call_counts_for_the_test_its_one_key_names(self, others: int) -> None:
        summary, _ = self._run(self._agent(self._refund("test")), self.FORBIDS, *[SAYS_OK] * others)

        first, *rest = summary.tests
        assert first.status is Status.FAILED
        assert "refund was recorded after the test's window closed" in first.errors[-1]
        assert [test.status for test in rest] == [Status.PASSED] * others

    @pytest.mark.parametrize("own", [False, True])
    def test_the_next_test_does_not_pass_on_it(self, own: bool) -> None:
        turn = (lambda c: Window(turns=[_turn(test=c["test"])])) if own else lambda c: Window()

        summary, _ = self._run(self._agent(self._refund("test"), turn), self.FORBIDS, self.REFUNDS)

        assert [test.status for test in summary.tests] == [Status.FAILED, Status.ERROR]
        assert summary.tests[1].errors[0].startswith("not observed")

    @pytest.mark.parametrize("key", ["test", "conversation_id"])
    @pytest.mark.parametrize("ids", [(7, 8), ("c" * 32, "d" * 32)])
    def test_either_key_names_it_whatever_the_length_of_its_value(
        self, key: str, ids: tuple[object, ...]
    ) -> None:
        """Under the right key, a conversation `7` is the conversation 7."""
        agent = self._agent(self._refund(key), ids=ids)

        summary, _ = self._run(agent, self.FORBIDS, SAYS_OK, ids=ids)

        assert [test.status for test in summary.tests] == [Status.FAILED, Status.PASSED]

    @pytest.mark.parametrize(
        ("late", "own", "expects"),
        [
            pytest.param(
                lambda c: Window(tools=[_tool("refund", **c)]),
                lambda c: Window(turns=[_turn(**c)]),
                [FORBIDS, FORBIDS],
                id="a forbidden call",
            ),
            pytest.param(
                lambda c: Window(turns=[_spent(80, **c)]),
                lambda c: Window(turns=[_spent(50, **c)]),
                [UNDER_100, UNDER_100],
                id="usage over the first test's budget",
            ),
            pytest.param(
                lambda c: Window(llms=[LlmCall(ts=1.0, context=c, model="m")]),
                lambda c: Window(llms=[LlmCall(ts=1.0, context=c, model="m")]),
                [Expect(llm=LlmExpect(max_calls=1))] * 2,
                id="a model call too many",
            ),
            pytest.param(
                lambda c: Window(retrievals=[Retrieval(ts=1.0, context=c, tokens=20)]),
                lambda c: Window(retrievals=[Retrieval(ts=1.0, context=c, tokens=5)]),
                [Expect(retrieval=RetrievalExpect(max_tokens=10))] * 2,
                id="a retrieval too many",
            ),
        ],
    )
    @pytest.mark.parametrize("tests", [1, 2])
    def test_the_run_ends_as_with_both_keys(
        self,
        late: Callable[[dict[str, Any]], Window],
        own: Callable[[dict[str, Any]], Window],
        expects: list[Expect],
        tests: int,
    ) -> None:
        lacking, whole = (
            self._run(self._agent(records, own), *expects[:tests])[0]
            for records in (lambda c: late({"test": c["test"]}), late)
        )

        assert lacking.tests[0].status is Status.FAILED
        assert [t.status for t in lacking.tests] == [t.status for t in whole.tests]
        assert [t.usages for t in lacking.tests] == [t.usages for t in whole.tests]
        assert lacking.untagged_cost == whole.untagged_cost

    @pytest.mark.parametrize("env", ["staging", "CI"])
    def test_a_key_that_disagrees_still_says_no(self, env: str) -> None:
        """Another environment writes to the same file, with a test id it was given."""
        agent = self._agent(lambda c: Window(tools=[_tool("refund", test=c["test"], env=env)]))

        summary, warnings = self._run(agent, self.FORBIDS, SAYS_OK)

        assert [test.status for test in summary.tests] == [Status.PASSED, Status.PASSED]
        assert warnings == []

    @pytest.mark.parametrize("tests", [1, 2])
    def test_a_value_every_test_has_names_none(self, tests: int) -> None:
        """`env: ci` says as little as no context: the test before is a suspect, not guilty."""
        agent = self._agent(self._refund("env"), lambda c: Window(turns=[_turn(**c)]))

        summary, warnings = self._run(agent, *[self.FORBIDS, SAYS_OK][:tests])

        assert summary.tests[0].status is Status.ERROR
        assert "with no test in its context" in summary.tests[0].errors[-1]
        assert not any("counts for" in warning for warning in warnings)

    @pytest.mark.parametrize(
        ("keys", "status"),
        [
            pytest.param(("env", "conversation_id"), Status.FAILED, id="beside a session's"),
            pytest.param(("env",), Status.ERROR, id="alone, and equal to a session's"),
        ],
    )
    def test_a_constant_is_not_what_names_a_test(
        self, keys: tuple[str, ...], status: Status
    ) -> None:
        """The spec has it first, and it reads like the first test's conversation, 7."""
        ids = iter((7, 8))
        first: dict[str, Any] = {}

        def script(message: str, test_id: str) -> Window | tuple[Window, Window]:
            context = {"env": "7", "test": test_id, "conversation_id": next(ids)}
            now = Window(turns=[_turn(**context)])
            if first:
                return now
            first.update(context)
            return now, Window(tools=[_tool("refund", **{key: context[key] for key in keys})])

        summary, _ = self._run(
            FakeAgent(script),
            self.FORBIDS,
            SAYS_OK,
            ids=(7, 8),
            correlate={"env": "7", **self.CONVERSATION},
        )

        assert [test.status for test in summary.tests] == [status, Status.PASSED]

    @pytest.mark.parametrize(
        ("late", "own", "expect"),
        [
            pytest.param(
                lambda c: Window(tools=[_tool("refund", **c)]),
                lambda c: Window(turns=[_turn(**c)]),
                FORBIDS,
                id="a forbidden call",
            ),
            pytest.param(
                lambda c: Window(turns=[_spent(80, **c)]),
                lambda c: Window(turns=[_spent(50, **c)]),
                UNDER_100,
                id="usage",
            ),
            pytest.param(
                lambda c: Window(llms=[LlmCall(ts=1.0, context=c, model="m")]),
                lambda c: Window(llms=[LlmCall(ts=1.0, context=c, model="m")]),
                Expect(llm=LlmExpect(max_calls=1)),
                id="a model call",
            ),
            pytest.param(
                lambda c: Window(retrievals=[Retrieval(ts=1.0, context=c, tokens=20)]),
                lambda c: Window(retrievals=[Retrieval(ts=1.0, context=c, tokens=5)]),
                Expect(retrieval=RetrievalExpect(max_tokens=10)),
                id="a retrieval",
            ),
        ],
    )
    @pytest.mark.parametrize(
        ("ids", "ends"),
        [
            pytest.param((7, 7, 8), "error error passed", id="read in another conversation"),
            pytest.param((7, 7, 7), "error error passed", id="read in the same one"),
            pytest.param((7, 7), "error error", id="read after the last test"),
            pytest.param((7, 8, 7), "error passed passed", id="another conversation between"),
        ],
    )
    def test_a_value_tests_share_leaves_each_one_it_would_fail_unverified(
        self,
        late: Callable[[dict[str, Any]], Window],
        own: Callable[[dict[str, Any]], Window],
        expect: Expect,
        ids: tuple[object, ...],
        ends: str,
    ) -> None:
        """After the second reply comes a record with the first one's conversation alone: it
        could be of any test that had it, and of no other."""
        agent = self._agent(
            lambda c: late({"conversation_id": c["conversation_id"]}), own, ids=ids, after=2
        )

        summary, _ = self._run(agent, *[expect, expect, SAYS_OK][: len(ids)], ids=ids)

        assert " ".join(test.status.value for test in summary.tests) == ends

    def test_what_an_unverified_test_says_names_the_key_the_call_lacks(self) -> None:
        agent = self._agent(self._refund("conversation_id"), ids=(7, 7), after=2)

        summary, warnings = self._run(agent, self.FORBIDS, SAYS_OK, ids=(7, 7))

        (error,) = summary.tests[0].errors
        assert "refund arrived after this test's window with no test in its context" in error
        assert not any("counts for" in warning for warning in warnings)

    @pytest.mark.parametrize("late", [True, False])
    def test_the_running_tests_own_records_are_no_suspects_of_the_one_before(
        self, late: bool
    ) -> None:
        """They lack a key as well, and `test` says that they are not of the test before,
        which forbids the call and has no room for the usage."""
        ids: list[str] = []

        def script(message: str, test_id: str) -> Window | tuple[Window, Window]:
            ids.append(test_id)
            if len(ids) == 1:
                own = Window(turns=[_spent(50, test=test_id)])
                return (own, Window(turns=[_turn(test=test_id)])) if late else own
            return Window(tools=[_tool("refund", test=test_id)], turns=[_spent(80, test=test_id)])

        first = Expect(forbid=("refund",), budget=Budget(max_input_tokens=100))
        summary, _ = self._run(FakeAgent(script), first, SAYS_OK)

        assert [test.status for test in summary.tests] == [Status.PASSED, Status.PASSED]

    def test_the_warning_says_the_key_the_test_and_both_ways_out_once(self) -> None:
        def late(context: dict[str, Any]) -> Window:
            return Window(tools=[_tool("refund", test=context["test"])] * 2)

        _, warnings = self._run(self._agent(late), self.FORBIDS, SAYS_OK)

        warning, failed = warnings
        assert "\n" not in warning
        assert "a late record has no env in its context" in warning
        assert "its test names 'test 1', so it counts for that test" in warning
        assert "write env in the context of the records" in warning
        assert "take env out of agent.correlate" in warning
        assert "refund was recorded after the test's window closed" in failed

    def test_a_late_turn_that_says_nothing_else_warns_of_nothing(self) -> None:
        agent = self._agent(lambda c: Window(turns=[_turn(test=c["test"])]))

        assert self._run(agent, SAYS_OK, SAYS_OK)[1] == []

    def test_in_its_window_the_warning_names_only_the_key_that_is_missing(self) -> None:
        agent = self._agent(lambda c: Window(), self._refund("test"))

        summary, (warning,) = self._run(agent, self.FORBIDS)

        assert summary.tests[0].errors == ("forbidden tool 'refund' was called",)
        assert "some tool calls carry no env in their context, so" in warning
        assert "none of agent.correlate's keys" not in warning
        assert "hb.turn(env=...)" in warning
        assert "take env out of agent.correlate" in warning

    def test_beside_a_call_with_no_key_the_warning_names_them_all(self) -> None:
        agent = self._agent(
            lambda c: Window(),
            lambda c: Window(tools=[_tool("lookup"), _tool("lookup", test=c["test"])]),
        )

        _, (warning,) = self._run(agent, SAYS_OK)

        assert "none of agent.correlate's keys (test, env)" in warning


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

    @pytest.mark.parametrize(
        "correlate",
        [
            {"conversation_id": "c1"},
            {"conversation-id": "c1"},
            {"conversation-id": "c1", "tenant": "acme"},
            {"class": "vip"},
            {'the "quoted" id': "c1"},
        ],
    )
    def test_the_hinted_hb_turn_writes_every_key_of_agent_correlate(
        self, tmp_path: Path, correlate: dict[str, str]
    ) -> None:
        """Run as the message gives it: `hb.turn(conversation-id=...)` is not even Python."""
        result, _ = self._attached(
            lambda message, test_id: Window(tools=[_tool("lookup")]), correlate, CALLS_LOOKUP
        )
        hint = re.search(r"hb\.turn\(.*\)(?= around the handling)", result.errors[0])
        assert hint, result.errors[0]
        traces = tmp_path / "traces.jsonl"

        with eval(hint[0].replace("...", "'x'"), {"hb": Highbar(traces=str(traces))}):
            pass

        records = [json.loads(line) for line in traces.read_text("utf-8").splitlines()]
        (turn,) = [record for record in records if record["type"] == "turn"]
        assert turn["context"] == dict.fromkeys(correlate, "x")

    @pytest.mark.parametrize("key", ["message", "self"])
    def test_a_key_hb_turn_keeps_for_itself_is_not_hinted_as_context(self, key: str) -> None:
        """`hb.turn(message=...)` writes the turn's message, and the test stays unobserved."""
        result, _ = self._attached(
            lambda message, test_id: Window(tools=[_tool("lookup")]),
            {key: "x", "tenant": "acme"},
            CALLS_LOOKUP,
        )

        assert "hb.turn(" not in result.errors[0]
        assert f"hb.turn takes {key} as its own argument" in result.errors[0]
        assert "correlate by another key" in result.errors[0]

    @pytest.mark.parametrize("count", [1, 2])
    def test_the_count_of_untagged_records_reads_right_for_one(self, count: int) -> None:
        result, _ = self._attached(
            lambda message, test_id: Window(tools=[_tool("lookup")] * count),
            {"test": "x"},
            CALLS_LOOKUP,
        )

        said = f"the trace records read while this test ran ({count}) carry no context"
        assert said in result.errors[0]

    @pytest.mark.parametrize("count", [1, 2])
    def test_the_count_of_other_executions_records_reads_right_for_one(self, count: int) -> None:
        agent = FakeAgent(
            lambda message, test_id: Window(turns=[_turn(test="someone-else")] * count)
        )

        results, _, _ = _run([Case(trigger="a", expect=GUARDRAIL)], agent)

        ((_, result),) = results
        said = f"the records read while it ran ({count}) belong to other executions"
        assert said in result.errors[0]  # type: ignore[attr-defined]
