"""Tests that an agent doing nothing useful would pass (HB-47).

highbar makes sure what it observed is honest; this makes sure a test can fail. Each
test is judged, with the assertions a run uses, against what built-in trivial agents
would have done. A test one of them passes is vacuous: green on it says nothing about
the agent under test.

No agent runs. Each trivial agent's observation is built here, as if it had written
honest traces: a `turn` for each message, and its own calls. So the probe is exact and
free, and it needs neither the spec's agent nor its sessions.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

from highbar.assertions.function_calls import FunctionCallsAssertion
from highbar.assertions.response import ResponseAssertion, no_text_to_check
from highbar.domain.models import Expect, Spec, Test, Trace, Turn

# Response matchers whose text operand a reply could hold word for word.
_POSITIVE_TEXT = ("contains", "icontains")


@dataclass(frozen=True)
class Finding:
    """One test: the trivial agents that pass it, and what could not be judged."""

    suite: str
    test: str
    passes_on: tuple[str, ...]
    not_judged: str | None = None


@dataclass(frozen=True)
class _Doing:
    """What a trivial agent does with one message: its reply, and the tools it calls."""

    reply: str
    calls: tuple[str, ...] = ()


TrivialAgent = Callable[[Turn], _Doing]


def probe_spec(spec: Spec) -> list[Finding]:
    """Every test but the negative controls (``expect_status``), in spec order.

    "every option" names every text the replies of the test's suite look for.
    """
    tools = _tool_names(spec)
    findings: list[Finding] = []
    for suite in spec.suites:
        # The options a reply could list are the answers to related questions, which a
        # suite groups: a guardrail's "can't" is not beaten by an order's "in transit".
        every_text = _texts_looked_for(turn.expect for test in suite.tests for turn in _turns(test))
        for test in suite.tests:
            if test.expect_status is not None:
                continue  # a test meant to fail is a control, not a claim
            not_judged = _beyond_trivial(test)
            agents = _agents(tools, every_text, test)
            passes_on = (
                ()
                if not_judged
                else tuple(name for name, agent in agents.items() if _passes(test, agent))
            )
            findings.append(Finding(suite.name, test.plain_name, passes_on, not_judged))
    return findings


def _agents(tools: tuple[str, ...], every_text: list[str], test: Test) -> dict[str, TrivialAgent]:
    agents: dict[str, TrivialAgent] = {
        "silent": lambda _turn: _Doing(reply=""),
        "echo": lambda turn: _Doing(reply=turn.trigger),
    }
    # Calling exactly the tools the test expects is its right answer, not a vacuum
    # (re-review of #80): "every tool" counts only when it calls more in some turn.
    if any(len(_every_tool(tools, turn)) > len(_expected(turn)) for turn in _turns(test)):
        agents["every tool"] = lambda turn: _Doing(
            reply=_least_reply(turn.expect), calls=_every_tool(tools, turn)
        )
    # "every option" names each text the spec looks for, this test's among them. It
    # says something only when it also names one this test does not ask for: alone,
    # the test's own text is just the right answer (review of #76).
    own = _texts_looked_for(turn.expect for turn in _turns(test))
    if any(not _same_answer(text, own) for text in every_text):
        everything = " · ".join(every_text)
        agents["every option"] = lambda _turn: _Doing(reply=everything)
    return agents


def _passes(test: Test, agent: TrivialAgent) -> bool:
    """Every turn of the test holds on what the agent did with its message."""
    return all(_holds(turn.expect, agent(turn)) for turn in _turns(test))


def _holds(expect: Expect, doing: _Doing) -> bool:
    if no_text_to_check(doing.reply, expect) is not None:
        return False  # a run makes it an error, not a pass (I59)
    calls = [
        Trace(fn=name, args={}, result=None, started_at=n, ended_at=n + 0.5)
        for n, name in enumerate(doing.calls)
    ]
    # A budget holds: a trivial agent spends nothing, which is under any limit.
    return all(
        result.passed
        for assertion in (FunctionCallsAssertion(), ResponseAssertion())
        for result in assertion.evaluate(calls, doing.reply, expect)
    )


def _least_reply(expect: Expect) -> str:
    """Nothing, or a word where a run could not check nothing (I59): what "every tool"
    shows is about the calls, and any reply at all would leave it to them. The word is cut
    to the test's ``chars_lte`` (I28), which is 1 or more."""
    if expect.response is None or no_text_to_check("", expect) is None:
        return ""
    return "OK"[: expect.response.matcher.get("chars_lte")]


def _beyond_trivial(test: Test) -> str | None:
    """What a trivial agent cannot satisfy, so the test is not judged vacuous.

    A trivial agent records no call to the model and nothing that entered a prompt, and
    the author's own check reads state no trivial agent changes: those parts fail on it.
    """
    for turn in _turns(test):
        if turn.expect.check is not None:
            return "expect.check"
        if turn.expect.llm is not None:
            return "expect.llm"
        if turn.expect.retrieval is not None:
            return "expect.retrieval"
    return None


def _every_tool(tools: tuple[str, ...], turn: Turn) -> tuple[str, ...]:
    """Every tool the spec names: the ones this turn expects first, in its order, then
    the rest. A test that checks the order by name alone, and does not rule out other
    calls, holds on it at any length (review of #80)."""
    return tuple(dict.fromkeys([*_expected(turn), *tools]))


def _expected(turn: Turn) -> tuple[str, ...]:
    """The tools the turn expects, once each, in its order."""
    names = [call.accepted_names[0] for call in turn.expect.function_calls or []]
    return tuple(dict.fromkeys(names))


def _same_answer(text: str, own: list[str]) -> bool:
    """Whether ``text`` is one of the test's own answers in other words: either holds the
    other, case aside ("Paris", "paris", "Paris is the capital"). Only a text that is
    none of them is another option (re-review of #76)."""
    folded = text.casefold()
    return any(folded in o.casefold() or o.casefold() in folded for o in own)


def _turns(test: Test) -> list[Turn]:
    if test.turns:
        return list(test.turns)
    return [Turn(trigger=test.trigger or "", expect=test.expect or Expect())]


def _expects(spec: Spec) -> Iterator[Expect]:
    for suite in spec.suites:
        for test in suite.tests:
            for turn in _turns(test):
                yield turn.expect


def _tool_names(spec: Spec) -> tuple[str, ...]:
    """Each tool the spec names, expected or forbidden: what "every tool" calls."""
    names: dict[str, None] = {}
    for expect in _expects(spec):
        for call in expect.function_calls or []:
            names.update(dict.fromkeys(call.accepted_names))
        names.update(dict.fromkeys(expect.forbid))
    return tuple(names)


def _texts_looked_for(expects: Iterable[Expect]) -> list[str]:
    """Every text these replies must contain: what "every option" names at once."""
    texts: dict[str, None] = {}
    for expect in expects:
        if expect.response is None:
            continue
        for key in _POSITIVE_TEXT:
            operand = expect.response.matcher.get(key)
            if isinstance(operand, str):
                texts[operand] = None
    return list(texts)
