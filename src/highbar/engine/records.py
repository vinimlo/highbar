"""The record types beyond tool calls that an expectation checks: `llm` and `retrieval`
(HB-11, HB-3; decision E1), and what the ones with no context change in a test.

A record that lacks a key of agent.correlate, next to records that have it, counts for no
test. It may still be of the one being judged: a result it would change is not known.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from highbar.assertions.llm import check_llm
from highbar.assertions.records import RecordNotObserved
from highbar.assertions.retrieval import check_retrieval
from highbar.domain.models import Expect, LlmCall, Retrieval, Window

# agent.llm_proxy (HB-30): the `source` of the records highbar's proxy writes.
PROXY = "proxy"


@dataclass(frozen=True)
class Kind:
    """A record type, and the part of ``expect`` that checks it."""

    name: str  # its `type` in the trace, and its key in `expect`
    one: str
    many: str
    of: Callable[[Window], list[Any]]
    asked: Callable[[Expect], Any]  # what `expect` asks of it, None for nothing
    check: Callable[[list[Any], Any], list[str]]

    def count(self, records: list[Any]) -> str:
        return self.one if len(records) == 1 else f"{len(records)} {self.many}"


KINDS = (
    Kind(
        "llm",
        "a model call",
        "model calls",
        # expect.llm reads the agent's own records: the proxy's feed usage only (P8).
        lambda window: [call for call in window.llms if call.source != PROXY],
        lambda expect: expect.llm,
        check_llm,
    ),
    Kind(
        "retrieval",
        "a retrieval",
        "retrievals",
        lambda window: window.retrievals,
        lambda expect: expect.retrieval,
        check_retrieval,
    ),
)


@dataclass(frozen=True)
class Read:
    """A record read for a test: its own, or one with no context that may be its own."""

    record: LlmCall | Retrieval
    own: bool


# The records read for a test, by the name of their kind, in the order they were written.
Reads = Mapping[str, list[Read]]


@dataclass(frozen=True)
class Doubt:
    """``records`` have no context, and the result of the test depends on whose they are."""

    kind: Kind
    records: list[Any]
    # None when the test has no record of its own: there is nothing to check without them.
    without: list[str] | None = None  # its failures
    with_them: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class Judged:
    failures: list[str]  # whatever the records with no context are
    unseen: list[str]  # why a check had no record to read
    doubts: list[Doubt]


def judge(expect: Expect, reads: Reads, since: Mapping[str, int] | None = None) -> Judged:
    """``expect`` against the records of ``reads``.

    A record with no context is tried alone and with the others: `model` reads the last call
    that answered, so one can hide what another shows. ``since`` leaves out of the trials
    alone what an earlier judgement of the same records, by kind, has tried.
    """
    judged = Judged([], [], [])
    for kind in KINDS:
        asked = kind.asked(expect)
        if asked is None:
            continue
        read = reads.get(kind.name, [])
        own = [r.record for r in read if r.own]
        strays = [r for r in read if not r.own]
        if not own and strays:
            judged.doubts.append(Doubt(kind, [r.record for r in strays]))
            continue
        try:
            without = kind.check(own, asked)
        except RecordNotObserved as e:
            judged.unseen.append(str(e))
            continue
        changed: list[Any] = []
        with_them = without
        tried = (since or {}).get(kind.name, 0)
        for stray in (r for r in read[tried:] if not r.own):
            alone = kind.check([r.record for r in read if r.own or r is stray], asked)
            if bool(alone) != bool(without):
                changed.append(stray.record)
                with_them = alone
        if len(strays) > 1:
            together = kind.check([r.record for r in read], asked)
            if bool(together) != bool(without):
                changed = changed or [r.record for r in strays]
                with_them = together
        if changed:
            judged.doubts.append(Doubt(kind, changed, without, with_them))
        else:
            judged.failures.extend(without)
    return judged
