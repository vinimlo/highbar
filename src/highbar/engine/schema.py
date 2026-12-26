"""Spec schema — every key and every type is checked before anything runs.

A misspelled key used to be skipped, and a test whose checks were all misspelled ran
and passed: green for something nobody looked at. Here an unknown key is an error that
names where it is and what was probably meant.
"""

from __future__ import annotations

import difflib
from collections.abc import Mapping
from typing import Any

from highbar.assertions._match import TEXT_MATCHER_KEYS, is_opposite


class SpecError(ValueError):
    """A spec that cannot run as written. The message is always ``<where>: <problem>``."""


ALLOWED_KEYS: dict[str, frozenset[str]] = {
    "spec": frozenset({"agent", "suites", "defaults"}),
    "defaults": frozenset({"runs", "min_pass", "budget", "session"}),
    "agent": frozenset(
        {
            "start",
            "endpoint",
            "health",
            "startup_timeout",
            "settle_time",
            "watch",
            "timeout",
            "request",
            "response",
            "reply",
            "traces",
            "session",
            "run",
            "correlate",
            "llm_proxy",
        }
    ),
    "traces": frozenset({"path", "format", "tools"}),
    "llm_proxy": frozenset({"openai", "anthropic"}),
    "request": frozenset({"method", "headers", "body"}),
    "session": frozenset({"setup", "teardown"}),
    "run": frozenset({"setup", "teardown"}),
    "hook": frozenset({"python", "http"}),
    "http_hook": frozenset({"url", "method", "headers", "body"}),
    "suite": frozenset({"name", "tests", "session", "tags"}),
    "test": frozenset(
        {
            "id",
            "name",
            "trigger",
            "expect",
            "turns",
            "variations",
            "runs",
            "min_pass",
            "session",
            "history",
            "expect_status",
            "tags",
        }
    ),
    "test_session": frozenset({"args"}),
    "history_message": frozenset({"role", "content"}),
    "turn": frozenset({"name", "trigger", "expect", "variations"}),
    "expect": frozenset(
        {
            "function_calls",
            "response",
            "ordered",
            "exclusive",
            "forbid",
            "budget",
            "max_duration_ms",
            "check",
            "llm",
            "retrieval",
        }
    ),
    "llm": frozenset({"model", "fallback", "last_role", "max_calls"}),
    "retrieval": frozenset({"includes", "excludes", "max_items", "max_tokens", "chunks_in_order"}),
    "retrieval_item": frozenset({"id", "title", "source"}),
    "check": frozenset({"python"}),
    "budget": frozenset({"max_input_tokens", "max_cost"}),
    "function_call": frozenset({"name", "params", "result", "returns", "error"}),
    "response": TEXT_MATCHER_KEYS,
}

# Keys starting with this are the author's own (YAML anchors, notes), as in compose
# files and OpenAPI. They are skipped at every level.
EXTENSION_PREFIX = "x-"


def check_keys(raw: Mapping[str, Any], kind: str, where: str) -> None:
    """Reject any key that ``kind`` does not define, suggesting the closest one."""
    allowed = ALLOWED_KEYS[kind]
    for key in raw:
        name = str(key)
        if name in allowed or name.startswith(EXTENSION_PREFIX):
            continue
        close = difflib.get_close_matches(name, allowed, n=1, cutoff=0.6)
        if close and not is_opposite(name):
            msg = f"{where}: unknown key '{name}' — did you mean '{close[0]}'?"
        else:
            msg = f"{where}: unknown key '{name}' (allowed: {', '.join(sorted(allowed))})"
        raise SpecError(msg)


def require_type(value: Any, expected: type | tuple[type, ...], where: str, what: str) -> None:
    """Raise ``<where>: <what>, got <type>`` unless ``value`` is of ``expected`` type.

    ``bool`` is not accepted as an ``int``: ``startup_timeout: yes`` is a mistake, not 1.
    """
    types = expected if isinstance(expected, tuple) else (expected,)
    is_bool_for_int = isinstance(value, bool) and bool not in types
    if is_bool_for_int or not isinstance(value, types):
        raise SpecError(f"{where}: {what}, got {type(value).__name__}")


def user_keys(raw: Mapping[str, Any]) -> list[str]:
    """The keys that carry meaning, without the ``x-`` extension keys."""
    return [str(key) for key in raw if not str(key).startswith(EXTENSION_PREFIX)]
