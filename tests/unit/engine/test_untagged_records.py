"""A model call or a retrieval with no context, next to records that have one.

It was left out in silence: a test of `max_calls: 1` passed with two calls when the second came
from a thread that lost the context. It follows the rule of tool calls: it counts for no test,
and a test whose result it would change is an error.
"""

from __future__ import annotations

import json
import random
import re
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from highbar.domain.models import (
    Budget,
    Expect,
    FunctionCallExpect,
    ItemRef,
    LlmCall,
    LlmExpect,
    ResponseExpect,
    Retrieval,
    RetrievalExpect,
    RetrievedItem,
    RunSummary,
    Status,
    Trace,
    Turn,
    TurnRecord,
    Usage,
    Window,
)
from highbar.domain.models import Test as Case
from highbar.engine import records
from highbar.sdk import Highbar
from tests.unit.engine.fakes import FakeAgent, Script
from tests.unit.engine.test_jobs import TIMEOUT, _Agent, _runner, _seen, _spec
from tests.unit.engine.test_observation import _run, _summary, _warnings

ONE_CALL = Expect(llm=LlmExpect(max_calls=1))
FEW_TOKENS = Expect(retrieval=RetrievalExpect(max_tokens=100))
SAYS_OK = Expect(response=ResponseExpect(matcher={"contains": "ok"}))
ENV = {"test": "{{test.id}}", "env": "ci"}
WARNING = "so they count for no test"


def _llm(model: str = "m", *, error: str | None = None, **context: Any) -> LlmCall:
    return LlmCall(ts=1.0, model=model, error=error, context=context)


def _docs(*ids: str, tokens: int = 5, **context: Any) -> Retrieval:
    items = tuple(RetrievedItem(id=name) for name in ids)
    return Retrieval(ts=1.0, tokens=tokens, items=items, context=context)


def _window(*records: LlmCall | Retrieval, turn: str | None = None) -> Window:
    return Window(
        turns=[TurnRecord(ts=1.0, context={"test": turn})] if turn else [],
        llms=[r for r in records if isinstance(r, LlmCall)],
        retrievals=[r for r in records if isinstance(r, Retrieval)],
    )


def _ran(script: Script, *expects: Expect, **options: Any) -> tuple[RunSummary, list[str]]:
    tests = [Case(trigger=f"message {n}", expect=e) for n, e in enumerate(expects)]
    _, _, reporter = _run(tests, FakeAgent(script), **options)
    return _summary(reporter), _warnings(reporter)


KINDS = pytest.mark.parametrize(
    ("expect", "own", "stray", "what"),
    [
        pytest.param(ONE_CALL, _llm, _llm, "a model call", id="llm"),
        pytest.param(
            FEW_TOKENS, _docs, lambda **c: _docs(tokens=500, **c), "a retrieval", id="retrieval"
        ),
    ],
)


class TestInTheWindow:
    @KINDS
    def test_one_that_would_fail_the_test_leaves_it_unverified(
        self, expect: Expect, own: Any, stray: Any, what: str
    ) -> None:
        summary, warnings = _ran(lambda _, test: _window(own(test=test), stray()), expect)

        (test,) = summary.tests
        assert test.status is Status.ERROR, test.errors
        assert (
            f"cannot tell which test made {what}: no test in its context, and this test "
            "fails with it and passes without it" in test.errors[0]
        )
        assert len([w for w in warnings if WARNING in w]) == 1, warnings

    @KINDS
    def test_one_that_lacks_a_single_key_does_too(
        self, expect: Expect, own: Any, stray: Any, what: str
    ) -> None:
        summary, warnings = _ran(
            lambda _, test: _window(own(test=test, env="ci"), stray(test=test)),
            expect,
            correlate=ENV,
        )

        (test,) = summary.tests
        assert test.status is Status.ERROR, test.errors
        assert f"which test made {what}: no env in its context" in test.errors[0]
        (warning,) = [w for w in warnings if WARNING in w]
        assert "carry no env in their context" in warning

    @pytest.mark.parametrize(
        ("expect", "own", "stray", "what"),
        [
            pytest.param(
                Expect(retrieval=RetrievalExpect(includes=(ItemRef("b"),))),
                lambda **c: _docs("a", **c),
                _docs("b"),
                "a retrieval",
                id="retrieval",
            ),
            pytest.param(
                Expect(llm=LlmExpect(model={"equals": "large"})),
                lambda **c: _llm("small", **c),
                _llm("large"),
                "a model call",
                id="llm",
            ),
        ],
    )
    def test_one_that_would_pass_the_test_leaves_it_unverified(
        self, expect: Expect, own: Any, stray: Any, what: str
    ) -> None:
        summary, _ = _ran(lambda _, test: _window(own(test=test), stray), expect)

        (test,) = summary.tests
        assert test.status is Status.ERROR, test.errors
        assert f"which test made {what}" in test.errors[0]
        assert "passes with it and fails without it" in test.errors[0]

    def test_one_that_changes_nothing_leaves_the_test_as_it_was(self) -> None:
        two = Expect(llm=LlmExpect(max_calls=2))
        summary, warnings = _ran(lambda _, test: _window(_llm(test=test), _llm()), two)

        assert [t.status for t in summary.tests] == [Status.PASSED]
        assert len([w for w in warnings if WARNING in w]) == 1

    def test_a_test_that_fails_on_its_own_records_stays_failed(self) -> None:
        summary, _ = _ran(
            lambda _, test: _window(_llm(test=test), _llm(test=test), _llm()), ONE_CALL
        )

        (test,) = summary.tests
        assert test.status is Status.FAILED
        assert test.errors == ("llm: 2 calls to the model, at most 1",)

    def test_a_failure_of_another_check_outranks_it_and_the_doubt_is_said(self) -> None:
        both = Expect(
            llm=LlmExpect(max_calls=1), response=ResponseExpect(matcher={"contains": "no"})
        )
        summary, _ = _ran(lambda _, test: _window(_llm(test=test), _llm()), both)

        (test,) = summary.tests
        assert test.status is Status.FAILED
        assert "cannot tell which test made a model call" in test.errors[-1]

    def test_one_is_not_hidden_by_another_that_came_after_it(self) -> None:
        """`model` reads the last call that answered. With both the test passes, and with only
        the first, which may be the one that is its own, it fails."""
        large = Expect(llm=LlmExpect(model={"equals": "large"}))
        summary, _ = _ran(
            lambda _, test: _window(_llm("large", test=test), _llm("small"), _llm("large")), large
        )

        (test,) = summary.tests
        assert test.status is Status.ERROR, test.errors

    def test_it_is_judged_in_the_place_it_was_recorded(self) -> None:
        """A failed call is a fallback only for the call that comes after it."""
        steady = Expect(llm=LlmExpect(fallback=False))
        failed = _llm(error="timeout")
        before, _ = _ran(lambda _, test: _window(failed, _llm(test=test)), steady)
        after, _ = _ran(lambda _, test: _window(_llm(test=test), failed), steady)

        assert [t.status for t in before.tests] == [Status.ERROR]
        assert [t.status for t in after.tests] == [Status.PASSED]

    def test_two_are_judged_in_the_place_they_were_recorded(self) -> None:
        """The last call that answered is the test's own, whoever made the two before it."""
        large = Expect(llm=LlmExpect(model={"equals": "large"}))
        summary, _ = _ran(
            lambda _, test: _window(_llm("small"), _llm("small"), _llm("large", test=test)), large
        )

        (test,) = summary.tests
        assert test.status is Status.PASSED, test.errors

    def test_each_turn_is_judged_with_its_own(self) -> None:
        def script(message: str, test: str) -> Window:
            stray = [_llm()] if message == "first" else []
            return _window(_llm(test=test), *stray)

        turns = [Turn(trigger=name, expect=ONE_CALL) for name in ("first", "second")]
        _, _, reporter = _run([Case(turns=turns)], FakeAgent(script))

        (test,) = _summary(reporter).tests
        assert test.status is Status.ERROR
        assert len([e for e in test.errors if "cannot tell which test" in e]) == 1, test.errors

    def test_the_proxys_records_are_no_part_of_it(self) -> None:
        proxied = LlmCall(ts=1.0, model="m", source="proxy", call="model")
        summary, warnings = _ran(lambda _, test: _window(_llm(test=test), proxied), ONE_CALL)

        assert [t.status for t in summary.tests] == [Status.PASSED]
        assert not warnings


class TestOnlyUntaggedRecords:
    @KINDS
    def test_the_error_says_they_are_there(
        self, expect: Expect, own: Any, stray: Any, what: str
    ) -> None:
        summary, _ = _ran(lambda _, test: _window(stray(), stray(), turn=test), expect)

        (test,) = summary.tests
        name = "llm" if expect is ONE_CALL else "retrieval"
        assert test.status is Status.ERROR
        assert f"expect.{name}: no `{name}` record for this test" in test.errors[0]
        assert "2 read while it ran have no test in their context" in test.errors[0]

    def test_next_to_the_records_of_another_test_only(self) -> None:
        def script(message: str, test: str) -> Window:
            return _window(_llm(), turn="another")

        summary, _ = _ran(script, ONE_CALL)

        (test,) = summary.tests
        assert test.status is Status.ERROR
        assert test.errors[0].startswith("not observed: ")
        assert "1 `llm` record read while it ran has no test in its context" in test.errors[0]
        assert test.errors[0].endswith("so nothing says which test it is of")

    def test_two_next_to_the_records_of_another_test_are_said_as_two(self) -> None:
        summary, _ = _ran(lambda *_: _window(_llm(), _llm(), turn="another"), ONE_CALL)

        (test,) = summary.tests
        assert "2 `llm` records read while it ran have no test in their context" in test.errors[0]
        assert test.errors[0].endswith("so nothing says which test they are of")

    def test_of_an_attached_agent(self) -> None:
        """It said that nothing was written while the test ran."""
        summary, _ = _ran(lambda *_: _window(_llm()), ONE_CALL, managed=False)

        (test,) = summary.tests
        assert test.status is Status.ERROR
        assert "nothing was written" not in test.errors[0]
        assert "the trace records read while this test ran (1) carry no context" in test.errors[0]

    def test_with_no_tagged_record_at_all_they_count_by_window_and_a_warning_says_so(self) -> None:
        summary, warnings = _ran(lambda *_: _window(_llm()), ONE_CALL, ONE_CALL)

        assert [t.status for t in summary.tests] == [Status.PASSED] * 2
        (warning,) = warnings
        assert "some `llm` records carry no test context, so each counts for the test" in warning


class TestLate:
    @KINDS
    @pytest.mark.parametrize("others", [0, 1])
    def test_one_that_would_fail_the_test_before_leaves_it_unverified(
        self, expect: Expect, own: Any, stray: Any, what: str, others: int
    ) -> None:
        def script(message: str, test: str) -> Window | tuple[Window, Window]:
            now = _window(own(test=test), turn=test)
            return (now, _window(stray())) if message == "message 0" else now

        summary, _ = _ran(script, expect, *[SAYS_OK] * others)

        first, *rest = summary.tests
        assert first.status is Status.ERROR, first.errors
        assert f"{what} arrived after this test's window with no context" in first.errors[-1]
        assert [t.status for t in rest] == [Status.PASSED] * others

    def test_it_adds_up_with_the_one_in_the_window(self) -> None:
        """Each alone keeps to the limit, and the two together do not."""

        def script(message: str, test: str) -> tuple[Window, Window]:
            return _window(_llm(test=test), _llm()), _window(_llm())

        summary, _ = _ran(script, Expect(llm=LlmExpect(max_calls=2)))

        (test,) = summary.tests
        assert test.status is Status.ERROR, test.errors

    def test_a_late_tagged_one_adds_up_with_it_too(self) -> None:
        def script(message: str, test: str) -> tuple[Window, Window]:
            return _window(_llm(test=test), _llm()), _window(_llm(test=test))

        summary, _ = _ran(script, Expect(llm=LlmExpect(max_calls=2)))

        (test,) = summary.tests
        assert test.status is Status.ERROR, test.errors
        assert "cannot tell which test made a model call" in test.errors[-1]

    @pytest.mark.parametrize("stray_is_late", [False, True])
    @pytest.mark.parametrize("fails_by", ["a model call", "a tool call", "usage"])
    def test_a_late_record_of_the_test_that_fails_it_outranks_the_doubt(
        self, fails_by: str, stray_is_late: bool
    ) -> None:
        """Whoever made the untagged call, the test fails: it was failed before, and stays so."""
        expect = Expect(
            llm=LlmExpect(max_calls=1), forbid=("refund",), budget=Budget(max_input_tokens=100)
        )

        def script(message: str, test: str) -> tuple[Window, Window]:
            context = {"test": test}
            spent = TurnRecord(ts=1.0, context=context, usage=Usage(input_tokens=60))
            refund = Trace(
                fn="refund", args={}, result=None, started_at=1.0, ended_at=1.1, context=context
            )
            late = {
                "a model call": Window(llms=[_llm(test=test)]),
                "a tool call": Window(tools=[refund]),
                "usage": Window(turns=[spent]),
            }[fails_by]
            stray = [_llm()]
            now = Window(turns=[spent], llms=[_llm(test=test), *([] if stray_is_late else stray)])
            return now, replace(late, llms=[*late.llms, *(stray if stray_is_late else [])])

        summary, _ = _ran(script, expect, watch=0)

        (test,) = summary.tests
        assert test.status is Status.FAILED, test.errors

    def test_nor_does_a_doubt_that_came_before_it(self) -> None:
        """The untagged call is read in the window of the second test, its own in the third's."""
        ids: list[str] = []

        def script(message: str, test: str) -> Window | tuple[Window, Window]:
            ids.append(test)
            now = _window(_llm(test=test), turn=test)
            if message == "message 0":
                return now, _window(_llm())
            return now if message == "message 1" else _window(_llm(test=ids[0]), turn=test)

        summary, _ = _ran(script, ONE_CALL, SAYS_OK, SAYS_OK)

        first, *_ = summary.tests
        assert first.status is Status.FAILED, first.errors
        assert "with no context" in first.errors[0]
        assert "llm: 2 calls to the model, at most 1" in first.errors[1]

    def test_one_that_changes_nothing_leaves_the_test_before_as_it_was(self) -> None:
        def script(message: str, test: str) -> tuple[Window, Window]:
            return _window(_llm(test=test)), _window(_llm())

        summary, warnings = _ran(script, Expect(llm=LlmExpect(max_calls=2)))

        assert [t.status for t in summary.tests] == [Status.PASSED]
        assert len([w for w in warnings if WARNING in w]) == 1


FORBIDS = Expect(forbid=("refund",))


def _refund(**context: Any) -> Trace:
    return Trace(fn="refund", args={}, result=None, started_at=1.0, ended_at=1.1, context=context)


class TestTheHint:
    """What a message says to write is run as it says it, with the real SDK."""

    WRITERS = pytest.mark.parametrize(
        ("writer", "expect", "stray"),
        [
            pytest.param("llm", ONE_CALL, _llm, id="llm"),
            pytest.param("retrieval", FEW_TOKENS, lambda: _docs(tokens=500), id="retrieval"),
            pytest.param("record", FORBIDS, _refund, id="tool"),
        ],
    )

    @staticmethod
    def _error(expect: Expect, stray: Any, correlate: dict[str, str], *, own: bool = True) -> str:
        """Of a test with a turn of its own, and a record of its own kind if ``own``."""

        def script(_: str, test: str) -> Window:
            mine = {key: value.replace("{{test.id}}", test) for key, value in correlate.items()}
            window = _window(*([_llm(**mine), _docs(**mine)] if own else []))
            stray_one = stray()
            return replace(
                window,
                turns=[TurnRecord(ts=1.0, context=mine)],
                tools=[stray_one] if isinstance(stray_one, Trace) else [],
                llms=[*window.llms, *([stray_one] if isinstance(stray_one, LlmCall) else [])],
                retrievals=[
                    *window.retrievals,
                    *([stray_one] if isinstance(stray_one, Retrieval) else []),
                ],
            )

        summary, _ = _ran(script, expect, correlate=correlate)
        (test,) = summary.tests
        assert test.status is Status.ERROR, test.errors
        return test.errors[0]

    @staticmethod
    def _written(call: str, traces: Path) -> dict[str, Any]:
        eval(call.replace("...", "'x'"), {"hb": Highbar(traces=str(traces))})
        lines = [json.loads(line) for line in traces.read_text("utf-8").splitlines()]
        (record,) = [r for r in lines if r["type"] in ("llm", "retrieval", "tool")]
        return record["context"]

    @WRITERS
    @pytest.mark.parametrize("own", [True, False])
    @pytest.mark.parametrize(
        "correlate",
        [
            {"conversation-id": "{{test.id}}"},
            {"test": "{{test.id}}", "conversation-id": "c1"},
            {"class": "{{test.id}}", 'the "quoted" id': "c1"},
        ],
    )
    def test_a_key_that_is_no_argument_name_is_given_in_python_that_runs(
        self,
        tmp_path: Path,
        writer: str,
        expect: Expect,
        stray: Any,
        own: bool,
        correlate: dict[str, str],
    ) -> None:
        error = self._error(expect, stray, correlate, own=own)

        hint = re.search(
            rf"hb\.{writer}\(\) can also be given it, as (hb\.{writer}\(.*\}}\))", error
        )
        assert hint, error
        assert self._written(hint[1], tmp_path / "t.jsonl") == dict.fromkeys(correlate, "x")

    @WRITERS
    @pytest.mark.parametrize("key", ["test", "conversation_id", "message"])
    def test_a_key_that_is_an_argument_name_needs_no_more_words(
        self, tmp_path: Path, writer: str, expect: Expect, stray: Any, key: str
    ) -> None:
        """`message` too: only `hb.turn` keeps that one for itself."""
        error = self._error(expect, stray, {key: "{{test.id}}"})

        assert error.endswith(f"to keep the tag; hb.{writer}() can also be given it")
        fn = "..., " if writer == "record" else ""
        assert self._written(f"hb.{writer}({fn}{key}=...)", tmp_path / "t.jsonl") == {key: "x"}

    @pytest.mark.parametrize(
        ("writer", "expect", "stray", "key"),
        [
            ("llm", ONE_CALL, _llm, "model"),
            ("retrieval", FEW_TOKENS, lambda: _docs(tokens=500), "query"),
            ("record", FORBIDS, _refund, "args"),
            ("llm", ONE_CALL, _llm, "self"),
        ],
    )
    def test_a_key_the_writer_keeps_for_itself_is_not_offered(
        self, writer: str, expect: Expect, stray: Any, key: str
    ) -> None:
        """`hb.llm(model=...)` writes the model of the call, and the record stays untagged."""
        error = self._error(expect, stray, {"test": "{{test.id}}", key: "x"})

        assert f"hb.{writer}(" not in error
        said = f"hb.{writer} takes {key} as its own argument, not as context"
        assert f"{said}, so it cannot be given the tag" in error

    @pytest.mark.parametrize(
        ("key", "said"),
        [
            ("conversation-id", 'hb.turn(**{"conversation-id": ...}) around the handling'),
            ("message", "hb.turn takes message as its own argument, not as context, so correlate"),
        ],
    )
    def test_the_warning_of_a_record_that_lacks_one_key_hints_the_same_way(
        self, key: str, said: str
    ) -> None:
        correlate = {"test": "{{test.id}}", key: "x"}
        _, warnings = _ran(
            lambda _, test: _window(_llm(**{"test": test, key: "x"}), _llm(test=test)),
            ONE_CALL,
            correlate=correlate,
        )

        (warning,) = [w for w in warnings if WARNING in w]
        assert f"carry no {key} in their context" in warning
        assert said in warning
        assert f"or take {key} out of agent.correlate" in warning


class TestTheWarning:
    def test_it_comes_once_in_a_run(self) -> None:
        both = Expect(llm=LlmExpect(max_calls=9), retrieval=RetrievalExpect(max_tokens=100))

        def script(message: str, test: str) -> tuple[Window, Window]:
            now = _window(_llm(test=test), _docs(test=test), _llm(), _docs())
            return now, _window(_llm())

        summary, warnings = _ran(script, both, both, both)

        assert [t.status for t in summary.tests] == [Status.PASSED] * 3
        (warning,) = warnings
        assert "some `llm` and `retrieval` records carry no test context" in warning

    def test_it_comes_once_whether_or_not_the_window_had_a_tagged_record(self) -> None:
        def script(message: str, test: str) -> Window:
            return _window(_llm()) if message == "message 0" else _window(_llm(test=test), _llm())

        nine = Expect(llm=LlmExpect(max_calls=9))
        summary, warnings = _ran(script, nine, nine)

        assert [t.status for t in summary.tests] == [Status.PASSED] * 2
        assert len(warnings) == 1, warnings

    @pytest.mark.parametrize("late", [False, True])
    def test_no_test_that_checks_them_no_warning(self, late: bool) -> None:
        calls = Expect(function_calls=[])

        def script(message: str, test: str) -> Window | tuple[Window, Window]:
            stray = _window(_llm(), _docs())
            tagged = _window(_llm(test=test), turn=test)
            if late:
                return tagged, stray
            return Window(turns=tagged.turns, llms=stray.llms, retrievals=stray.retrievals)

        summary, warnings = _ran(script, calls, SAYS_OK)

        assert [t.status for t in summary.tests] == [Status.PASSED] * 2
        assert not warnings

    def test_only_the_kind_a_test_checks_is_named(self) -> None:
        _, warnings = _ran(lambda _, test: _window(_llm(test=test), _llm(), _docs()), ONE_CALL)

        (warning,) = warnings
        assert "some `llm` records carry" in warning

    def test_a_tool_call_with_no_context_still_has_its_own(self) -> None:
        def script(message: str, test: str) -> Window:
            stray = Trace(fn="lookup", args={}, result=None, started_at=1.0, ended_at=1.1)
            return Window(tools=[stray], llms=[_llm(test=test), _llm()])

        calls = Expect(
            llm=LlmExpect(max_calls=2), function_calls=[FunctionCallExpect(name="lookup")]
        )
        summary, warnings = _ran(script, calls)

        (test,) = summary.tests
        assert "cannot tell which test made lookup" in test.errors[0]
        assert [w.split(" carry ")[0] for w in warnings] == [
            "some tool calls",
            "some `llm` records",
        ]


class TestTheCost:
    """With --jobs, each test that ended is a suspect of each record with no context: 400 tests
    took 6 s instead of 0.7 when each read looked again at all of them."""

    @pytest.mark.parametrize("jobs", [1, 2])
    def test_a_test_keeps_only_the_kinds_it_checks(self, jobs: int) -> None:
        def script(agent: _Agent, message: str, test_id: str) -> None:
            agent.write(_window(_llm(test=test_id), _llm(), _docs(test=test_id), _docs()))
            if message == "1" and jobs == 1:  # and one of the first test, late
                agent.write(_window(_llm(test=agent.ids["0"])))

        runner = _runner(_Agent(script), jobs=jobs, watch=0)
        nine = Expect(llm=LlmExpect(max_calls=9))
        runner.run(_spec(*(Case(trigger=str(n), expect=e) for n, e in enumerate([SAYS_OK, nine]))))

        kept = [set(e.records) for e in sorted(runner._executions, key=lambda e: e.test_index)]
        assert kept == [set(), {"llm"}]

    def test_what_was_judged_before_is_not_read_again(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lengths: list[int] = []
        llm = records.KINDS[0]

        def check(calls: list[Any], asked: Any) -> list[str]:
            lengths.append(len(calls))
            return llm.check(calls, asked)

        monkeypatch.setattr(records, "KINDS", (replace(llm, check=check),))
        read = records.Read(own=[_llm(test="a")])
        for tried in range(200):
            read.add(_llm(), own=False)
            expect = Expect(llm=LlmExpect(max_calls=999, fallback=False))
            assert not records.judge(expect, {"llm": read}, since={"llm": tried}).doubts

        assert max(lengths) == 3  # its own, the last one judged, and the new one
        assert len(lengths) <= 3 * 200  # its own alone, with the new one, and those three

    def test_it_says_what_reading_them_all_says(self) -> None:
        """Random records in random batches: the short way and the long way agree on each."""
        draw = random.Random(7)
        doubted = agreed = 0
        for _ in range(3000):
            asked = {
                "max_calls": draw.choice([None, 2, 4, 6]),
                "fallback": draw.choice([None, True, False]),
                "last_role": draw.choice([None, "system"]),
                "model": draw.choice([None, {"equals": "m"}]),
            }
            documents = RetrievalExpect(
                includes=(ItemRef("a"),) if draw.random() < 0.5 else (),
                excludes=("z",),
                max_items=draw.choice([None, 1]),
            )
            expect = Expect(llm=LlmExpect(**asked), retrieval=documents)

            def one(kind: str) -> LlmCall | Retrieval:
                if kind == "retrieval":
                    return _docs(
                        *draw.choices(["a", "b", "z"], [6, 6, 1], k=draw.choice([1, 1, 2]))
                    )
                return LlmCall(
                    ts=1.0,
                    model=draw.choice(["m"] * 9 + ["other"]),
                    error=draw.choice([None] * 6 + ["timeout"]),
                    attempt=draw.choice([None] * 12 + [2]),
                    roles=draw.choice([("system",)] * 9 + [("user",)]),
                )

            reads = {kind: records.Read(own=[one(kind)]) for kind in ("llm", "retrieval")}
            judged = records.judge(expect, reads)
            while not (judged.failures or judged.doubts) and len(reads["llm"].strays) < 12:
                tried = {kind: len(read.strays) for kind, read in reads.items()}
                for kind, read in reads.items():
                    for _ in range(draw.randint(0, 3)):
                        read.add(one(kind), own=False)
                judged = records.judge(expect, reads, since=tried)
                assert judged == records.judge(expect, reads), (expect, reads, tried)
                agreed += not judged.doubts
                if not judged.doubts and draw.random() < 0.3:
                    reads["llm"].add(one("llm"), own=True)
                    judged = records.judge(expect, reads)
            doubted += bool(judged.doubts)
        assert doubted > 500 and agreed > 500, (doubted, agreed)


class TestJobs:
    @KINDS
    def test_it_is_suspected_of_each_that_ended_and_each_in_flight(
        self, expect: Expect, own: Any, stray: Any, what: str
    ) -> None:
        """a ended when b's read takes in the record, and c is in flight."""
        a_read, b_read = threading.Event(), threading.Event()

        def script(agent: _Agent, message: str, test_id: str) -> None:
            agent.wait_sent("a", "b", "c")
            if message == "b":
                a_read.wait(TIMEOUT)
                agent.write(_window(stray()))
            elif message == "c":
                b_read.wait(TIMEOUT)
            agent.write(_window(own(test=test_id), turn=test_id))

        agent = _Agent(script)

        def read(window: Window) -> None:
            for message, event in (("a", a_read), ("b", b_read)):
                if any(t.context["test"] == agent.ids.get(message) for t in window.turns):
                    event.set()

        agent.after_read = read
        summary = _runner(agent, jobs=3, watch=0).run(
            _spec(*(Case(trigger=name, expect=expect) for name in "abc"))
        )

        a, b, c = summary.tests
        assert [t.status for t in (a, b, c)] == [Status.ERROR] * 3, [t.errors for t in (a, b, c)]
        assert f"{what} arrived after this test's window with no context" in a.errors[-1]
        assert f"cannot tell which test made {what}" in b.errors[0]
        assert f"cannot tell which test made {what}" in c.errors[0]

    def test_one_another_test_read_is_judged_in_the_place_it_was_recorded(self) -> None:
        """b's read takes in a's own call, and then a failed one with no context. No call came
        after that one, so it is no fallback of a."""
        written, b_read = threading.Event(), threading.Event()

        def script(agent: _Agent, message: str, test_id: str) -> None:
            if message == "a":
                agent.write(_window(_llm(test=test_id)))
                failed = LlmCall(ts=2.0, model="m", error="timeout")
                agent.write(_window(failed))
                written.set()
                b_read.wait(TIMEOUT)
            else:
                written.wait(TIMEOUT)
            agent.write(_window(turn=test_id))

        agent = _Agent(script)
        _seen(agent, "b", b_read)
        summary = _runner(agent, jobs=2, watch=0).run(
            _spec(
                Case(trigger="a", expect=Expect(llm=LlmExpect(fallback=False))),
                Case(trigger="b", expect=SAYS_OK),
            )
        )

        assert [t.status for t in summary.tests] == [Status.PASSED] * 2, summary.tests[0].errors

    def test_one_read_after_the_last_test_leaves_every_one_it_would_fail_unverified(self) -> None:
        """The first read after the last test: every test ended by then."""
        ended = threading.Event()

        def script(agent: _Agent, message: str, test_id: str) -> None:
            agent.write(_window(_llm(test=test_id), turn=test_id))

        agent = _Agent(script)
        reads: list[int] = []

        def before() -> None:
            reads.append(1)
            if len(reads) == 3 and not ended.is_set():
                ended.set()
                agent.write(_window(_llm()))

        agent.before_read = before
        summary = _runner(agent, jobs=2, watch=0).run(
            _spec(
                Case(trigger="a", expect=ONE_CALL),
                Case(trigger="b", expect=Expect(llm=LlmExpect(max_calls=2))),
            )
        )

        assert [t.status for t in summary.tests] == [Status.ERROR, Status.PASSED], [
            t.errors for t in summary.tests
        ]
