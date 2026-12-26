"""Shared matching utilities for assertions."""

from __future__ import annotations

import json
import math
import operator
import re
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from highbar._narrow import as_dict, as_list
from highbar.assertions.schema import SCHEMA_KEY, misfit, parse_json, read_schema


def subset_match(expected: dict[str, Any] | None, actual: Any) -> bool:
    """Check that all expected keys are present in actual with matching values.

    Returns True if expected is None (no constraint).
    Returns False if actual is not a dict.
    """
    if expected is None:
        return True
    if not isinstance(actual, dict):
        return False
    return all(k in actual and value_match(v, actual[k]) for k, v in expected.items())


def value_match(expected: Any, actual: Any) -> bool:
    """Compare one expected value against the actual one.

    A plain value compares by equality. A nested dict is subset-matched, so matchers
    work at any depth.

    A dict whose keys are ALL matcher keys is treated as a matcher instead:

        params:
          product_name: {icontains: "coca"}    # case-insensitive substring
          order_id:     {matches: "^[0-9]+$"}  # regex

    This exists because tool arguments are written by a language model, and case is
    the model's whim, not semantics: the same agent writes `coca-cola` on one run and
    `Coca-Cola` on the next. Exact equality turns that into a red test with no defect
    behind it — and a red test with no defect behind it teaches the team to ignore red.

    To compare against a literal dict that happens to look like a matcher, wrap it:
    ``{equals: {contains: "x"}}``.
    """
    if _is_matcher(expected):
        return _apply_matcher(expected, actual)
    expected_dict, actual_dict = as_dict(expected), as_dict(actual)
    if expected_dict is not None and actual_dict is not None:
        return subset_match(expected_dict, actual_dict)
    return same_value(expected, actual)


def same_value(expected: Any, actual: Any) -> bool:
    """Equality where a boolean is never a number (HB-38), at any depth.

    In Python ``True == 1`` and ``False == 0``, so ``retries: 0`` held on ``false``. A
    model that sends ``1`` where the tool takes a boolean made the mistake the test is
    there to catch. A number still equals a number (``1 == 1.0``).
    """
    if isinstance(expected, bool) or isinstance(actual, bool):
        return isinstance(expected, bool) and isinstance(actual, bool) and expected == actual
    expected_dict, actual_dict = as_dict(expected), as_dict(actual)
    if expected_dict is not None and actual_dict is not None:
        return expected_dict.keys() == actual_dict.keys() and all(
            same_value(v, actual_dict[k]) for k, v in expected_dict.items()
        )
    expected_items, actual_items = _items(expected), _items(actual)
    if expected_items is not None and actual_items is not None:
        return len(expected_items) == len(actual_items) and all(
            same_value(e, a) for e, a in zip(expected_items, actual_items, strict=True)
        )
    return bool(expected == actual)


def _as_text(actual: Any) -> str | None:
    """Text form of a scalar, or None when the value has no meaningful text form.

    None and containers are deliberately left out: ``str(None)`` is ``"None"``, which
    happily matches ``^[a-zA-Z]+$``, and a dict's repr contains its keys. So is a
    boolean (HB-46): ``"True"`` held ``contains: "Tr"``, and a negative matcher on it
    checked no text at all.
    """
    if isinstance(actual, str):
        return actual
    if isinstance(actual, bool):
        return None
    if isinstance(actual, (int, float)):
        return str(actual)
    return None


def _same_but_for_type(a: Any, b: Any) -> bool:
    """A text and the value it writes: "42" and 42, "10.00" and 10.0, "true" and True."""
    if isinstance(a, str) == isinstance(b, str):
        return False
    text, value = (a, b) if isinstance(a, str) else (b, a)
    if value is None or isinstance(value, bool):
        return text.casefold() == ("null" if value is None else str(value).casefold())
    if not isinstance(value, (int, float)):
        return False
    try:
        # Not float(text): two ids of 17 digits that differ in the last one are one float.
        return Decimal(text) == Decimal(str(value))
    except InvalidOperation:
        return False


def _in_another_type(value: Any) -> list[Any]:
    """What a text may write (`"42"`, 42), or the text that writes a scalar."""
    if isinstance(value, str):
        try:
            return [parse_json(value)]
        except ValueError:
            return []
    return [] if isinstance(value, (dict, list, tuple)) else [json.dumps(value)]


def _may_be(operand: Any, item: Any, *, ignore_case: bool, whole: bool) -> bool:
    """The item is not the operand, and no evidence that the operand is absent either.

    It says the same in another type, or it is an object with every field asked for:
    `{id: 1}` against `{id: 1, title: "x"}`, unless ``whole`` asks for those fields only.
    """
    if as_dict(operand) or as_list(operand):
        return _not_ruled_out(operand, item, ignore_case=ignore_case, whole=whole)
    return _same_but_for_type(operand, item)


def _not_ruled_out(expected: Any, actual: Any, *, ignore_case: bool, whole: bool) -> bool:
    """`value_match`, where a field that cannot be told counts as one that may match."""

    def again(value: Any, other: Any, *, whole: bool = whole) -> bool:
        return _not_ruled_out(value, other, ignore_case=ignore_case, whole=whole)

    if not whole and _is_matcher(expected):
        return all(_may_hold(key, operand, actual) for key, operand in expected.items())
    fields, actual_fields = as_dict(expected), as_dict(actual)
    if fields is not None:
        return (
            actual_fields is not None
            and not (whole and len(fields) != len(actual_fields))
            and all(key in actual_fields for key in fields)
            and all(again(value, actual_fields[key]) for key, value in fields.items())
        )
    items, actual_items = as_list(expected), as_list(actual)
    if items is not None and actual_items is not None:
        # A list is compared whole, wherever it is.
        return len(items) == len(actual_items) and all(
            again(a, b, whole=True) for a, b in zip(items, actual_items, strict=True)
        )
    if isinstance(expected, str) and isinstance(actual, str):
        if not whole:
            # `|` keeps the last line break of a block, and the value may not have it.
            expected, actual = expected.removesuffix("\n"), actual.removesuffix("\n")
        return expected == actual or (ignore_case and expected.casefold() == actual.casefold())
    return same_value(expected, actual) or _same_but_for_type(expected, actual)


def _may_hold(key: str, operand: Any, actual: Any) -> bool:
    """Whether a matcher holds, or fails only because the value is of another type."""
    if _CONDITIONS[key](actual, operand):
        return True
    if key in NEGATIVE_KEYS:
        # Neither it nor its positive holds: the value has no text to look at.
        return not _CONDITIONS[key.removeprefix("not_")](actual, operand)
    if key in ("contains", "icontains") and as_list(actual) is not None:
        return _contains(actual, operand, ignore_case=key == "icontains") is None
    if key in NUMBER_KEYS and isinstance(actual, str):
        try:
            return _CONDITIONS[key](float(actual), operand)
        except ValueError:
            return False
    if key in CHARACTER_KEYS:
        text = _as_text(actual)
        return text is not None and _CONDITIONS[key](text, operand)
    if key == SCHEMA_KEY:
        return any(misfit(operand, other) is None for other in _in_another_type(actual))
    if key in ("equals", "in"):
        options = cast("list[Any]", operand) if key == "in" else [operand]
        return any(_may_be(option, actual, ignore_case=False, whole=True) for option in options)
    return False


def _whole(operand: Any) -> dict[Any, Any] | None:
    """The operand as `{equals: value}`: that value as one item, compared whole."""
    mapping = as_dict(operand)
    return mapping if mapping is not None and set(mapping) == {"equals"} else None


def _contains(actual: Any, operand: Any, *, ignore_case: bool) -> bool | None:
    """Substring for scalars, membership for lists. None when it cannot be evaluated."""
    whole = _whole(operand)
    if whole is not None:
        operand = whole["equals"]
    if isinstance(actual, (list, tuple)):
        items: list[Any] = list(cast("list[Any] | tuple[Any, ...]", actual))
        if ignore_case and isinstance(operand, str):
            folded = operand.casefold()
            found = any(isinstance(item, str) and item.casefold() == folded for item in items)
        else:
            found = any(same_value(operand, item) for item in items)
        if found:
            return True
        exact = whole is not None
        may_be = any(_may_be(operand, i, ignore_case=ignore_case, whole=exact) for i in items)
        return None if may_be else False

    if whole is not None:
        return None  # one whole item, of what has no items
    text = _as_text(actual)
    if text is None or isinstance(operand, bool) or not isinstance(operand, (str, int, float)):
        # Nothing else is text either: `contains: true` held on "untrue", and
        # `not_contains: [a, b]` looked for "['a', 'b']", which is in no text.
        return None
    needle = str(operand)
    found = needle.casefold() in text.casefold() if ignore_case else needle in text
    return None if not found and _same_but_for_type(operand, actual) else found


def _positive(ignore_case: bool) -> Callable[[Any, Any], bool]:
    return lambda actual, operand: _contains(actual, operand, ignore_case=ignore_case) is True


def _negative(ignore_case: bool) -> Callable[[Any, Any], bool]:
    # `is False`, not `not ...`: a negative assertion that could not be evaluated (the
    # value is None or a dict) must fail, otherwise it is green without checking anything.
    return lambda actual, operand: _contains(actual, operand, ignore_case=ignore_case) is False


def _found(actual: Any, operand: Any, *, ignore_case: bool) -> bool | None:
    """Whether the regex is in the value. None when the value has no text form."""
    text = _as_text(actual)
    if text is None:
        return None
    return re.search(str(operand), text, re.IGNORECASE if ignore_case else 0) is not None


def _regex_positive(ignore_case: bool) -> Callable[[Any, Any], bool]:
    return lambda actual, operand: _found(actual, operand, ignore_case=ignore_case) is True


def _regex_negative(ignore_case: bool) -> Callable[[Any, Any], bool]:
    # Like the other negatives, a value with no text form fails rather than passing.
    return lambda actual, operand: _found(actual, operand, ignore_case=ignore_case) is False


def _number(value: Any) -> int | float | None:
    """The value as a number, or None when it is not one.

    A bool is left out although Python counts it as an int (``True < 3``), and so is a
    numeric string: a model that writes ``"2"`` where the tool takes an integer has made
    the mistake a bound is there to catch.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _bound(holds: Callable[[Any, Any], Any]) -> Callable[[Any, Any], bool]:
    def check(actual: Any, operand: Any) -> bool:
        # A value that is not a number fails, as a negative fails on a value with no text.
        number = _number(actual)
        return number is not None and bool(holds(number, operand))

    return check


def _length(holds: Callable[[Any, Any], Any]) -> Callable[[Any, Any], bool]:
    def check(actual: Any, operand: Any) -> bool:
        # Lists only: a string has a length too, but a list that arrived as a string is
        # the defect, and an object's length is its number of keys, which nobody means.
        if not isinstance(actual, (list, tuple)):
            return False
        items = cast("list[Any] | tuple[Any, ...]", actual)
        return bool(holds(len(items), operand))

    return check


def _at_most_characters(actual: Any, operand: Any) -> bool:
    # Texts only (I28), as `len` is for lists only. Code points, line breaks included.
    return isinstance(actual, str) and len(actual) <= operand


def _one_of(actual: Any, operand: Any) -> bool:
    # The same comparison as `equals`, against each listed value.
    return any(same_value(option, actual) for option in operand)


def _contains_all(actual: Any, operand: Any) -> bool:
    return all(_contains(actual, item, ignore_case=False) is True for item in operand)


def _items(actual: Any) -> list[Any] | None:
    if not isinstance(actual, (list, tuple)):
        return None
    return list(cast("list[Any] | tuple[Any, ...]", actual))


def _any_item(actual: Any, operand: Any) -> bool:
    items = _items(actual)
    return items is not None and any(value_match(operand, item) for item in items)


def _every_item(actual: Any, operand: Any) -> bool:
    # An empty list fails: every item of nothing matched, and nothing was checked. Python's
    # all([]) is True, which here would be a green with no evidence behind it.
    items = _items(actual)
    return bool(items) and all(value_match(operand, item) for item in items or ())


# Mirrors the vocabulary `response:` already uses (contains / not_contains / matches),
# with the same case-sensitive semantics, so a spec author doesn't have to learn a second
# dialect. The `i` variants ignore case. `equals` is the escape hatch for a literal value
# that happens to look like a matcher.
_TEXT_CONDITIONS: dict[str, Callable[[Any, Any], bool]] = {
    "equals": lambda actual, operand: same_value(operand, actual),
    "contains": _positive(ignore_case=False),
    "icontains": _positive(ignore_case=True),
    "not_contains": _negative(ignore_case=False),
    "not_icontains": _negative(ignore_case=True),
    "matches": _regex_positive(ignore_case=False),
    "imatches": _regex_positive(ignore_case=True),
    "not_matches": _regex_negative(ignore_case=False),
    "not_imatches": _regex_negative(ignore_case=True),
    "chars_lte": _at_most_characters,
}

# Bounds on a number and on the length of a list (HB-7): "at most 3 documents", "up to
# 6000 tokens". Only values of params and result have them; a reply and an error are text,
# and `chars_lte` is their only limit.
_CONDITIONS: dict[str, Callable[[Any, Any], bool]] = {
    **_TEXT_CONDITIONS,
    "lt": _bound(operator.lt),
    "lte": _bound(operator.le),
    "gt": _bound(operator.gt),
    "gte": _bound(operator.ge),
    "len": _length(operator.eq),
    "len_lte": _length(operator.le),
    # One of a list of values, all of a list of pieces, and the items of a list matched
    # one by one: "some document has id X and chunks [0, 1, 2]".
    "in": _one_of,
    "contains_all": _contains_all,
    "any": _any_item,
    "all": _every_item,
    # The value itself: an object that arrived as a text does not fit `type: object`.
    SCHEMA_KEY: lambda actual, operand: misfit(operand, actual) is None,
}

MATCHER_KEYS = frozenset(_CONDITIONS)
# What `response` and `error` accept: the matchers that read text.
TEXT_MATCHER_KEYS = frozenset(_TEXT_CONDITIONS)
# `response` also takes a schema (I29), and reads the reply as JSON for it.
RESPONSE_KEYS = TEXT_MATCHER_KEYS | {SCHEMA_KEY}
# Their operand is a regex, so a spec has to find out it is broken before a run does.
REGEX_KEYS = ("matches", "imatches", "not_matches", "not_imatches")
NUMBER_KEYS = ("lt", "lte", "gt", "gte")
LENGTH_KEYS = ("len", "len_lte")
# The text matcher whose operand is a number (I28). `len` does not measure a text: a list
# that arrived as one is the defect it is there to catch.
CHARACTER_KEYS = ("chars_lte",)
# Their operand is a list of values: an empty one would make a check that cannot hold
# (`in`) or cannot fail (`contains_all`).
LIST_OPERAND_KEYS = ("in", "contains_all")
# They look for one value in the list or the text, compared as written.
ONE_VALUE_NEGATIVES = ("not_contains", "not_icontains")
SUBSTRING_KEYS = ("contains", "icontains", *ONE_VALUE_NEGATIVES)
NEGATIVE_KEYS = (*ONE_VALUE_NEGATIVES, "not_matches", "not_imatches")
# Their operand is an expected value for each item, matchers included.
ITEM_KEYS = ("any", "all")


def is_length(value: Any) -> bool:
    """Whether a value can be the operand of a length matcher: a whole number, 0 or more."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_matcher(expected: Any) -> bool:
    mapping = as_dict(expected)
    return mapping is not None and len(mapping) > 0 and set(mapping) <= MATCHER_KEYS


def _apply_matcher(matcher: dict[str, Any], actual: Any) -> bool:
    """Every condition in the matcher must hold."""
    return all(_CONDITIONS[key](actual, operand) for key, operand in matcher.items())


def _stem(key: str) -> str:
    """Fold the slips people actually make: case, hyphens, a dropped or extra plural."""
    stem = key.lower().replace("-", "_")
    for suffix in ("es", "s"):
        if stem.endswith(suffix):
            return stem[: -len(suffix)]
    return stem


# `contain`, `Matches`, `not-contains`... A dict keyed by one of these is not a matcher,
# so without this check it would silently be compared as a literal.
_NEAR_MISSES = {_stem(key): key for key in MATCHER_KEYS}

# The likeliest slip of `matches_schema` is two letters away from it (I29).
_SCHEMA_SLIP = "match_schema"

# The names a typo is checked against (I27). The short ones (in, lt, gt, lte, gte, len,
# any, all) are left out: one letter from them are ordinary argument names (id, min, many).
_LONG_MATCHER_KEYS = sorted(key for key in MATCHER_KEYS if len(key) > 3)
# A letter missing, extra or wrong counts only in names (or stems) this long. In the
# shorter ones it makes ordinary words: `math` and `matchers` from `matches`, `batches`
# and `matched` too, `quals` from `equals`. Nothing a tool takes is one letter from
# `contains` or the `not_` names. Two letters swapped make no word, and count in all.
_ONE_LETTER_FROM = 8

# A minimum there is no matcher for (I28).
_CHARACTER_MINIMUMS = ("chars_gt", "chars_gte")
# Close to `chars_lte` or `matches_schema` in letters and the opposite of it: never a "did
# you mean".
_OPPOSITES = frozenset(
    {*_CHARACTER_MINIMUMS, "chars_min", "not_chars_lte", "not_matches_schema", "not_match_schema"}
)


def is_opposite(key: str) -> bool:
    """Whether the closest matcher to ``key`` would check the opposite of what it says."""
    return key.lower().replace("-", "_") in _OPPOSITES


def _one_edit(typed: str, name: str) -> bool:
    """Two letters swapped; one missing, extra or wrong only in a long name."""
    if len(typed) == len(name):
        diff = [i for i, (a, b) in enumerate(zip(typed, name, strict=True)) if a != b]
        if len(diff) == 1:
            return len(name) >= _ONE_LETTER_FROM
        return (
            len(diff) == 2
            and diff[1] == diff[0] + 1
            and (typed[diff[0]], typed[diff[1]]) == (name[diff[1]], name[diff[0]])
        )
    if len(name) < _ONE_LETTER_FROM:
        return False
    shorter, longer = sorted((typed, name), key=len)
    if len(longer) - len(shorter) != 1:
        return False
    return any(longer[:i] + longer[i + 1 :] == shorter for i in range(len(longer)))


def _intended_matcher(key: str) -> str | None:
    """The matcher a key that is not one was most likely meant to be, if any."""
    if is_opposite(key):
        return None
    stem = _stem(key)
    if stem in _NEAR_MISSES:
        return _NEAR_MISSES[stem]
    if stem == _SCHEMA_SLIP:
        return SCHEMA_KEY
    # A typo the folding misses, `not_contian` or `mathces`, compared as typed and as a
    # stem, so a plural on top of it (`contians`) is still one letter off.
    typed = key.lower().replace("-", "_")
    for name in _LONG_MATCHER_KEYS:
        if _one_edit(typed, name) or _one_edit(stem, _stem(name)):
            return name
    return None


# The parts matcher names are built from (I56): `not_` and then `len_` or `i` before a
# base, `_all` or `_any` after it. A key built the same way that is not a matcher,
# `not_equals`, `len_gte`, `contains_any`, was compared as a literal dict.
_NEGATION = "not_"
_MODIFIERS = ("len_", "i")
_SUFFIXES = ("_all", "_any")


def _strip_affixes(name: str) -> str:
    name = name.removeprefix(_NEGATION)
    for modifier in _MODIFIERS:
        # `in` starts with an `i` that is not one: the rest has to be a name too.
        if name.startswith(modifier) and name[len(modifier) :] in MATCHER_KEYS:
            name = name[len(modifier) :]
    for suffix in _SUFFIXES:
        if name.endswith(suffix) and name[: -len(suffix)] in MATCHER_KEYS:
            name = name[: -len(suffix)]
    return name


_BASES = frozenset(_strip_affixes(key) for key in MATCHER_KEYS)
# A dropped plural (`not_equal`) counts only at the end of a key: `match_all` is an
# Elasticsearch query, not `matches_all`.
_FINAL_BASES = _BASES | {_stem(base) for base in _BASES} | {_SCHEMA_SLIP}


def _is_base(rest: str) -> bool:
    for suffix in _SUFFIXES:
        if rest.endswith(suffix) and rest[: -len(suffix)] in _BASES:
            return True
    return rest in _FINAL_BASES or rest in _CHARACTER_MINIMUMS


def _built_like_a_matcher(key: str) -> bool:
    """Whether a key that is not a matcher is made of the parts of matcher names."""
    rest = key.lower().replace("-", "_").removeprefix(_NEGATION)
    return _is_base(rest) or any(
        rest.startswith(modifier) and _is_base(rest[len(modifier) :]) for modifier in _MODIFIERS
    )


def _is_a_word(key: str, value: Any) -> bool:
    """Whether a key the plural fold reaches is a name of its own, by the value it has (I57).

    `{query: {match: {title: x}}}` is Elasticsearch's most common query, and a camera has a
    `lens`. They are also the likeliest slips of `matches` and `len`, so each is a word only
    with a value nobody writes for the matcher. A regex left without quotes is a number, a
    date or nothing in YAML, so only an object or a list tells `match` apart. `equal` is
    never a word here: `equals` takes any value. What stays open is `lens: {gte: 1}`, meant
    as a length: it reads like `lens: {contains: "50"}`, which is a real check.
    """
    if key == "match":
        return isinstance(value, (dict, list))
    return key == "lens" and not is_length(value)


def validate_expected(expected: Any, where: str) -> None:
    """Reject expected values whose matchers are malformed or ambiguous.

    Called by the parser so that a bad matcher fails at `highbar validate` instead of
    blowing up — or, worse, silently comparing as a literal — in the middle of a run.

    ``where`` names the field being checked (e.g. ``params.order_id``) for the message.
    """
    mapping = as_dict(expected)
    if mapping is None:
        return

    keys = [str(key) for key in mapping]
    known = [key for key in keys if key in MATCHER_KEYS]
    unknown = [key for key in keys if key not in MATCHER_KEYS]

    if known and unknown:
        msg = (
            f"{where}: mixes matcher keys {sorted(known)} with other keys {sorted(unknown)}. "
            "Use only matcher keys, or wrap a literal dict as {equals: {...}}"
        )
        raise ValueError(msg)

    if not known:
        for name, value in mapping.items():
            key = str(name)
            if _is_a_word(key, value):
                continue
            intended = _intended_matcher(key)
            if intended:
                msg = (
                    f"{where}: unknown matcher '{key}' — did you mean '{intended}'? "
                    "For a literal dict with this key, wrap it as {equals: {...}}"
                )
                raise ValueError(msg)
            if _built_like_a_matcher(key):
                msg = (
                    f"{where}: unknown matcher '{key}' — highbar has no matcher by that name "
                    f"(the matchers are {', '.join(sorted(MATCHER_KEYS))}). "
                    "For a literal dict with this key, wrap it as {equals: {...}}"
                )
                raise ValueError(msg)
        for key, value in mapping.items():
            validate_expected(value, f"{where}.{key}")
        return

    # A matcher. The operand of `equals` is a literal and is deliberately not inspected.
    for key in TEXT_MATCHER_KEYS - {"equals", *CHARACTER_KEYS}:
        if mapping.get(key) == "":
            # "" is in every text and an empty pattern matches every text: a positive check
            # that cannot fail, or a negative one that cannot pass, as `response` refuses.
            msg = f"{where}: '{key}' cannot be empty"
            raise ValueError(msg)

    for key in ONE_VALUE_NEGATIVES:
        operand = mapping.get(key)
        if as_list(operand) is not None or (_is_matcher(operand) and _whole(operand) is None):
            # Written to say "none of these", and green on a list that has one of them:
            # the operand is compared whole with each item.
            msg = (
                f"{where}: '{key}' looks for one value as written, so {operand!r} would "
                "hardly ever fail; for none of several texts use not_matches: 'a|b' "
                "(inside 'all' for the items of a list), and for this value as one item "
                "{equals: ...}"
            )
            raise ValueError(msg)
        # Matched against each item, so a matcher in it is one, and so is a misspelled one.
        validate_expected(operand, f"{where}.{key}")

    for key in REGEX_KEYS:
        if key not in mapping:
            continue
        pattern = mapping[key]
        if not isinstance(pattern, str):
            msg = f"{where}: '{key}' needs a regex string, got {type(pattern).__name__}"
            raise ValueError(msg)
        try:
            re.compile(pattern)
        except re.error as exc:
            msg = f"{where}: invalid regex in '{key}' ({pattern!r}): {exc}"
            raise ValueError(msg) from exc

    for key in NUMBER_KEYS:
        if key not in mapping:
            continue
        bound = mapping[key]
        if _number(bound) is None:
            msg = f"{where}: '{key}' needs a number, got {type(bound).__name__}"
            raise ValueError(msg)
        if isinstance(bound, float) and not math.isfinite(bound):
            # `lte: .inf` holds for every number, and nothing is ever below `.nan`. An int
            # is always finite, and math.isfinite would overflow on a huge one.
            msg = f"{where}: '{key}' needs a finite number, got {bound!r}"
            raise ValueError(msg)

    for key in (*LENGTH_KEYS, *CHARACTER_KEYS):
        if key not in mapping:
            continue
        size = mapping[key]
        if not is_length(size):
            msg = f"{where}: '{key}' needs a whole number, 0 or more, got {size!r}"
            raise ValueError(msg)

    for key in LIST_OPERAND_KEYS:
        if key in mapping and not as_list(mapping[key]):
            msg = f"{where}: '{key}' needs a non-empty list, got {mapping[key]!r}"
            raise ValueError(msg)
    if "contains_all" in mapping and "" in mapping["contains_all"]:
        # "" is in every text: one piece that can never fail.
        msg = f"{where}: 'contains_all' has an empty text, which every value contains"
        raise ValueError(msg)

    for key in ITEM_KEYS:
        if key not in mapping:
            continue
        if as_dict(mapping[key]) == {}:
            # `all: {}` subset-matches nothing, so it only says "these are objects".
            msg = f"{where}: '{key}' needs something to match in each item, got {{}}"
            raise ValueError(msg)
        validate_expected(mapping[key], f"{where}.{key}")


def read_schemas(expected: Any, where: str) -> Any:
    """``expected`` with the schema of each `matches_schema` read, and refused if it is bad.

    It goes where ``validate_expected`` finds a matcher, and is called after it. What the
    test keeps is the schema and not its path: a file that changes gives another
    ``definition_sha256``, and no check changes during a run.
    """
    mapping = as_dict(expected)
    if mapping is None:
        return expected
    if not _is_matcher(mapping):
        return {key: read_schemas(value, f"{where}.{key}") for key, value in mapping.items()}
    read = dict(mapping)
    for key, operand in mapping.items():
        if key == SCHEMA_KEY:
            read[key] = read_schema(operand, f"{where}.{key}")
        elif key in ITEM_KEYS or key in ONE_VALUE_NEGATIVES:
            read[key] = read_schemas(operand, f"{where}.{key}")
    return read
