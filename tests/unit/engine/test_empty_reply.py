"""I59: a turn whose reply had no text to check, and the records read after it."""

from __future__ import annotations

from highbar.domain.models import Expect, ResponseExpect, Status, Trace, Window
from highbar.domain.models import Test as Case
from tests.unit.engine.test_outcomes import Replying, _run, _turn

NEVER_REFUNDS = Expect(response=ResponseExpect(matcher={"not_contains": "refund"}))
NO_TEXT = "the reply is empty, so not_contains had no text to check"


def _late_lookup(message: str, test_id: str) -> tuple[Window, Window]:
    """The reply comes with no call; ``lookup`` is recorded after the window."""
    late = Trace(
        fn="lookup",
        args={},
        result="raw",
        started_at=1.0,
        ended_at=1.25,
        context={"test": test_id},
    )
    return Window(turns=[_turn(test=test_id)]), Window(tools=[late])


def test_i59_a_late_call_does_not_turn_the_error_into_a_pass() -> None:
    summary = _run(
        [Case(trigger="a", expect=NEVER_REFUNDS), Case(trigger="b", expect=NEVER_REFUNDS)],
        Replying(["", "ok"], _late_lookup),
    )

    silent, spoke = summary.tests
    assert (silent.status, silent.errors) == (Status.ERROR, (NO_TEXT,))
    # Its late call is still its own, and leaves the next test alone.
    (execution,) = silent.phrasings[0].executions
    assert [(tool.name, tool.late) for tool in execution.turns[0].tools] == [("lookup", True)]
    assert spoke.status is Status.PASSED
