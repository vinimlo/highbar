"""Terminal reporter — rich-formatted test output."""

from __future__ import annotations

from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.text import Text

from highbar.domain.models import RunSummary, Status, Suite, TestResult, UsageTotals
from highbar.engine.usage import amount

# Mark and color per outcome. An error gets its own mark: it is neither a pass nor a
# failure of the agent, and reading it as either is the mistake this is here to stop.
_MARKS = {
    Status.PASSED: ("green", "✓"),
    Status.FAILED: ("red", "✗"),
    Status.ERROR: ("yellow", "!"),
}


# A detail line under a test: what failed, wrapped under its own text, not at column 0.
_DETAIL = "      → "


def new_console(**options: Any) -> Console:
    """A console that colors only what highbar marks up.

    Rich's highlighter colors every number, path and quoted string it finds, so a version,
    a duration or a log's timestamp came out half white and half cyan.
    """
    return Console(highlight=False, **options)


def _usage_parts(totals: UsageTotals) -> list[str]:
    """Tokens and cost as far as they are known, and whether that is all of them."""
    parts: list[str] = []
    if totals.input_tokens is not None:
        cached = f" ({totals.cached_input_tokens} cached)" if totals.cached_input_tokens else ""
        parts.append(f"{totals.input_tokens} input tokens{cached}")
    if totals.output_tokens is not None:
        parts.append(f"{totals.output_tokens} output tokens")
    if totals.cost:
        costs = sorted(totals.cost.items())
        parts.append(" + ".join(f"{amount(cost)} {currency}" for currency, cost in costs))
    if not totals.complete:
        parts.append("incomplete")
    return parts


def _spent(totals: UsageTotals | None) -> str | None:
    """The cost of ``totals`` in words, or None when none is known.

    ``incomplete`` as in the summary line: part of the sum is unknown.
    """
    if totals is None or not any(cost > 0 for cost in totals.cost.values()):
        return None
    costs = sorted(totals.cost.items())
    partial = "" if totals.complete else " (incomplete)"
    return " + ".join(f"{amount(cost)} {currency}" for currency, cost in costs) + partial


def unfinished_line(totals: UsageTotals | None) -> str | None:
    """What the tests a run stopped in the middle of had spent, or None when nothing known.

    They are no result, so the cost is in no total: without this line, money spent on
    them shows nowhere in the terminal (I19). A turn whose record the run stopped before
    reading makes it incomplete.
    """
    spent = _spent(totals)
    if spent is None:
        return None
    return f"Tests still running had spent {spent}, in no total because they did not finish."


def untagged_line(totals: UsageTotals | None) -> str | None:
    """What the agent spent in records of no test, or None when nothing known.

    ``--max-cost`` counts it and no total does: without this line, only a run stopped by
    the ceiling says it (I58).
    """
    spent = _spent(totals)
    if spent is None:
        return None
    return (
        f"The agent also spent {spent} in records that count for no test of this run, in no total."
    )


def format_summary(summary: RunSummary, *, styled: bool = False) -> str:
    """``N passed | N failed | N error | N variations | 1.23s``, without zero counts.

    ``passed`` is always shown, so a run where nothing passed says so. ``styled`` adds
    Rich markup with the same colors as the marks. A run that reported usage ends with
    its tokens and cost, marked ``incomplete`` when they are only part of the sum.
    """
    parts = [(f"{summary.passed} passed", "green")]
    if summary.failed:
        parts.append((f"{summary.failed} failed", "red"))
    if summary.errored:
        parts.append((f"{summary.errored} error", "yellow"))
    if summary.variations:
        # Executions, not tests: a test with 5 variations still counts as one test.
        parts.append((f"{summary.variations} variations", "dim"))
    parts.append((f"{summary.duration_ms / 1000:.2f}s", ""))
    usage = _usage_parts(summary.totals) if summary.totals is not None else []
    if not styled:
        return " | ".join([*(text for text, _ in parts), *usage])
    # A currency is the agent's text: unescaped, Rich would read one in brackets as a tag.
    parts.extend((escape(part), "yellow" if part == "incomplete" else "") for part in usage)
    return " | ".join(f"[{style}]{text}[/{style}]" if style else text for text, style in parts)


def format_watched(watched_ms: float) -> str:
    """How long the calls the tests forbid were watched for, the shortest of them."""
    seconds = watched_ms / 1000
    return f"Forbidden calls watched {seconds:.1f}s after each reply (agent.watch), not later."


class TerminalReporter:
    """Formats test results for terminal output using rich."""

    def __init__(self) -> None:
        self._console = new_console()

    def on_suite_start(self, suite: Suite) -> None:
        self._console.print(f"\n  [bold]{escape(suite.name)}[/bold]")

    def on_test_result(self, test_name: str, result: TestResult) -> None:
        duration = f"{result.duration_ms:.0f}ms"
        # Names and errors carry user text — triggers, tool payloads, the
        # `[variation: "..."]` prefix. Unescaped, Rich reads anything in square brackets
        # as a style tag and silently drops it from the output.
        test_name = escape(test_name)
        if result.counts is not None:
            passed, runs, min_pass = result.counts
            test_name += f" {passed}/{runs}" + (f" (min {min_pass})" if min_pass != runs else "")
        if result.expected is not None:
            test_name += f" (expected {result.expected})"
        color, mark = _MARKS[result.status]
        self._console.print(f"    [{color}]{mark}[/{color}] {test_name}  [dim]{duration}[/dim]")
        if result.expected is not None and result.status is Status.PASSED:
            # A negative control that ended as it should: what made it fail is the
            # expected part, and it stays in the report.
            return
        for error in result.errors:
            self._detail(error, color)

    def _detail(self, error: str, color: str) -> None:
        """``→ error``, each line past the first indented under the text, to fit the width."""
        width = max(self._console.width - len(_DETAIL), 20)
        # A Text, not markup: the error is the agent's text, square brackets included.
        lines = Text(error, style=color).wrap(self._console, width)
        for index, line in enumerate(lines):
            lead = _DETAIL if index == 0 else " " * len(_DETAIL)
            line.rstrip()  # the space the line was broken at
            self._console.print(Text.assemble(Text(lead, style=color), line), soft_wrap=True)

    def on_warning(self, message: str) -> None:
        self._console.print(f"  [yellow]! {escape(message)}[/yellow]", soft_wrap=True)

    def on_run_end(self, summary: RunSummary) -> None:
        self._console.print()
        # One write from the summary line to its blank line (rich buffers inside `with`).
        # rich exits 1 when a write finds the pipe closed, so a reader that leaves at the
        # summary must find nothing after it in a write of its own (HB-35).
        with self._console:
            self._console.print(f"  {format_summary(summary, styled=True)}")
            if summary.watched_ms is not None:
                # HB-53: a call a test forbids is seen only while highbar reads the trace.
                self._console.print(f"  [dim]{format_watched(summary.watched_ms)}[/dim]")
            for warning in summary.totals.warnings if summary.totals is not None else ():
                self.on_warning(f"incomplete sum: {warning}")
            self._console.print()
