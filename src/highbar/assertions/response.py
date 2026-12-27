"""Response text assertion — the reply checked with the matchers of ``params`` (D8)."""

from __future__ import annotations

import re
from typing import Any

from highbar.assertions._match import value_match
from highbar.assertions.schema import SCHEMA_KEY, misfit, parse_json
from highbar.domain.models import AssertionResult, Expect, Trace
from highbar.engine.secrets import ELLIPSIS

# The matchers that only say what the reply must not have. Each holds on a reply with
# no text, which shows nothing about what the agent says (I59).
# A limit is one of them (I28): it says how long a reply must not be.
NEGATIVE_KEYS = frozenset(
    {"not_contains", "not_icontains", "not_matches", "not_imatches", "chars_lte"}
)


def truncate(text: str, limit: int = 300) -> str:
    """Cut ``text`` at ``limit`` characters, ending with an ellipsis only when it cut."""
    if len(text) <= limit:
        return text
    return text[:limit] + ELLIPSIS


def no_text_to_check(response: str, expect: Expect) -> str | None:
    """Why the reply could not be checked: it has no text, and ``expect`` only says what
    it must not have. ``None`` when it could.

    Any other key decides by itself: ``contains`` fails on "", and ``equals: ""`` or
    ``matches: '\\A'`` is how a spec accepts silence.
    """
    if response.strip() or expect.response is None:
        return None
    keys = list(expect.response.matcher)
    if not keys or not NEGATIVE_KEYS.issuperset(keys):
        return None
    *others, last = keys
    named = f"{', '.join(others)} and {last}" if others else last
    return f"the reply is empty, so {named} had no text to check"


class ResponseAssertion:
    """Evaluates the response text: one result per condition of its matcher."""

    def evaluate(self, traces: list[Trace], response: str, expect: Expect) -> list[AssertionResult]:
        if expect.response is None:
            return []

        # What the agent said is the first thing anyone asks when this fails.
        got = repr(truncate(response))
        results: list[AssertionResult] = []
        for key, operand in expect.response.matcher.items():
            if key == SCHEMA_KEY:
                failed = _schema_failure(operand, response)
            else:
                holds = value_match({key: operand}, response)
                failed = None if holds else _why(key, operand, response)
            if failed is None:
                results.append(AssertionResult(passed=True, message=""))
            else:
                condition, why = failed
                message = f"{why}. Got: {got}"
                results.append(AssertionResult(passed=False, message=message, condition=condition))
        return results


def _schema_failure(schema: dict[str, Any], response: str) -> tuple[str, str] | None:
    """``_why`` for a schema (I29), which the reply has to fit as JSON, whole."""
    try:
        value = parse_json(response)
    except ValueError:
        return "Response is not JSON", "Response is not JSON"
    found = misfit(schema, value)
    if found is None:
        return None
    condition = "Response does not fit the schema"
    return condition, f"{condition}{found}"


def _why(key: str, operand: Any, response: str) -> tuple[str, str]:
    """The condition that failed, and the same with what the reply had, for the message.

    The runs of a test are grouped by the condition, so it is the same for any reply.
    """
    if key == "chars_lte":
        why = f"Response has {len(response)} characters, over chars_lte {operand}"
        return f"Response is over chars_lte {operand}", why
    if key in ("not_matches", "not_imatches"):
        ignore_case = key == "not_imatches"
        found = re.search(str(operand), response, re.IGNORECASE if ignore_case else 0)
        snippet = found.group(0) if found else ""
        how = " (ignoring case)" if ignore_case else ""
        condition = f"Response matches forbidden pattern '{operand}'{how}"
        return condition, f"{condition} (found '{truncate(snippet, 80)}')"
    condition = {
        "contains": f"Response does not contain '{operand}'",
        "icontains": f"Response does not contain '{operand}' (ignoring case)",
        "not_contains": f"Response contains forbidden text '{operand}'",
        "not_icontains": f"Response contains forbidden text '{operand}' (ignoring case)",
        "matches": f"Response does not match pattern '{operand}'",
        "imatches": f"Response does not match pattern '{operand}' (ignoring case)",
        "equals": f"Response is not '{operand}'",
    }[key]
    return condition, condition
