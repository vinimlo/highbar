"""The record types beyond tool calls that an expectation checks: `llm` and `retrieval`
(HB-11, HB-3; decision E1), and what the ones with no context change in a test.

A record that lacks a key of agent.correlate, next to records that have it, counts for no
test. It may still be of the one being judged: a result it would change is not known.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from highbar.assertions.llm import check_llm
from highbar.assertions.records import RecordNotObserved
from highbar.assertions.retrieval import check_retrieval
from highbar.domain.models import Expect, LlmCall, LlmExpect, Retrieval, Window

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
    # What was asked, for a list with this many records left out of it. A check may read each
    # record, the one before it, the last ones and how many there are, and nothing else of
    # those left out (``Read.latest``).
    without: Callable[[Any, int], Any] = lambda asked, _: asked

    def count(self, records: list[Any]) -> str:
        return self.one if len(records) == 1 else f"{len(records)} {self.many}"


def _fewer_calls(asked: LlmExpect, left_out: int) -> LlmExpect:
    if asked.max_calls is None:
        return asked
    return replace(asked, max_calls=asked.max_calls - left_out)


KINDS = (
    Kind(
        "llm",
        "a model call",
        "model calls",
        # expect.llm reads the agent's own records: the proxy's feed usage only (P8).
        lambda window: [call for call in window.llms if call.source != PROXY],
        lambda expect: expect.llm,
        check_llm,
        _fewer_calls,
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


@dataclass
class Read:
    """The records of a kind read for a test: its own, and those with no context that may be."""

    own: list[Any] = field(default_factory=list[Any])
    strays: list[Any] = field(default_factory=list[Any])
    # How many of ``own`` were written before each of ``strays``.
    places: list[int] = field(default_factory=list[int])

    def add(self, record: LlmCall | Retrieval, *, own: bool) -> None:
        """``record`` was written after all that is here."""
        if own:
            self.own.append(record)
        else:
            self.strays.append(record)
            self.places.append(len(self.own))

    def with_one(self, n: int) -> list[Any]:
        """Its own and the stray ``n``, in the order they were written."""
        place = self.places[n]
        return [*self.own[:place], self.strays[n], *self.own[place:]]

    def together(self) -> list[Any]:
        """Its own and every stray, in the order they were written."""
        if not self.places or self.places[0] == len(self.own):
            return [*self.own, *self.strays]
        order = [*((n, 1) for n in range(len(self.own))), *((place, 0) for place in self.places)]
        records = [*self.own, *self.strays]
        return [records[n] for n in sorted(range(len(records)), key=order.__getitem__)]

    def latest(self, tried: int) -> tuple[list[Any], int]:
        """Its own, the strays after the first ``tried`` and the one they came after, and how
        many that leaves out. The later ones were written after all of its own."""
        kept = tried - (tried > 0 and self.places[tried - 1] == len(self.own))
        return [*self.own, *self.strays[kept:]], kept


# What was read for a test, by the name of its kind: only of the kinds its `expect` checks.
Reads = dict[str, Read]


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
    that answered, so one can hide what another shows. ``since`` says how many of them, by
    kind, were there when an earlier judgement passed the test whoever made them. With --jobs a
    test is judged again at every read that finds more, so what they said is not read again.
    """
    judged = Judged([], [], [])
    for kind in KINDS:
        asked = kind.asked(expect)
        if asked is None:
            continue
        read = reads.get(kind.name) or Read()
        if not read.own and read.strays:
            judged.doubts.append(Doubt(kind, [*read.strays]))
            continue
        try:
            without = kind.check(read.own, asked)
        except RecordNotObserved as e:
            judged.unseen.append(str(e))
            continue
        changed: list[Any] = []
        with_them = without
        tried = (since or {}).get(kind.name, 0)
        for n in range(tried, len(read.strays)):
            alone = kind.check(read.with_one(n), asked)
            if bool(alone) != bool(without):
                changed.append(read.strays[n])
                with_them = alone
        latest, left_out = read.latest(tried)
        settled = left_out > 0 and not kind.check(latest, kind.without(asked, left_out))
        if len(read.strays) > 1 and not settled:
            together = kind.check(read.together(), asked)
            if bool(together) != bool(without):
                changed = changed or [*read.strays]
                with_them = together
        if changed:
            judged.doubts.append(Doubt(kind, changed, without, with_them))
        else:
            judged.failures.extend(without)
    return judged
