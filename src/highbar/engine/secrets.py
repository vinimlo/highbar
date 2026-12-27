"""Values that came from ``${VAR}`` where a secret goes never reach the output (D5).

Tokens go in headers and bodies, and API keys in a URL's query, and highbar's output ends
up in CI logs. A message that would carry one shows the variable instead:
``Bearer ${AGENT_TOKEN}`` is as useful to read, and safe to print. Which places hold a
secret is the parser's call (``_secret_place``, HB-6): a traces path or a host is shown.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, cast
from urllib.parse import quote, quote_plus

# Shorter values (a port, a flag) are rarely secret, and masking them would turn every
# "8000" in every message into ${PORT}.
MIN_LENGTH = 6

# What ends a message cut at its limit (``truncate``).
ELLIPSIS = "…"
# A cut value is told by this many characters: with fewer, every message that happens
# to stop at a letter some value starts with would show a mask for nothing.
MIN_CUT = 3


# How JSON names a control character, after a backslash.
_SHORT = {"\b": "b", "\f": "f", "\n": "n", "\r": "r", "\t": "t"}
# What an encoder writes with a backslash before it: JSON its double quote, PHP the slash
# too, and ``repr`` the quote it uses around the text.
_MAY_BE_QUOTED = "\"'/"
_BACKSLASH = "u005c"
_ONE_BACKSLASH = r"\\"
# Not in the middle of a run of backslashes, which would be read again from each of them.
_AT_A_RUN = r"(?:(?<!\\)|(?!\\))"


def redact(text: str, secrets: Mapping[str, str]) -> str:
    """``text`` with each secret value, in each form it is printed in, as ``${NAME}``.

    The forms: as is, stripped (a value read with its newline), URL-quoted, escaped the
    way ``repr`` shows it, and as JSON writes it, for an agent that says it back in a JSON
    reply. A message is cut before it gets here, so a value that the cut split is matched
    by its start, against the ellipsis.
    """
    forms: dict[str, str] = {}
    values: dict[str, str] = {}
    for value, name in secrets.items():
        for form in (value, value.strip(), quote(value, safe=""), quote_plus(value),
                     repr(value)[1:-1]):  # fmt: skip
            if len(form) >= MIN_LENGTH:
                forms.setdefault(form, name)
        for form in (value, value.strip()):
            if len(form) >= MIN_LENGTH:
                values.setdefault(form, name)
    if "\\" in text:
        # As long as its longest literal form and before it, so that none of them takes the
        # end of a value that has an escape before it.
        steps = [(len(repr(value)) - 2, True, value, name) for value, name in values.items()]
    else:
        steps = []
    steps += [(len(form), False, form, name) for form, name in forms.items()]
    for _, in_json, form, name in sorted(steps, key=lambda step: step[:2], reverse=True):
        mask = f"${{{name}}}"
        if in_json:
            text = _in_json(form).whole.sub(lambda _, mask=mask: mask, text)
        else:
            text = text.replace(form, mask)
    if ELLIPSIS in text:
        *parts, last = text.split(ELLIPSIS)
        text = ELLIPSIS.join([*(_mask_cut(part, forms, values) for part in parts), last])
    return text


def _mask_cut(text: str, forms: Mapping[str, str], values: Mapping[str, str]) -> str:
    """``text``, which was cut at its end, with the start of a value it ends with masked.

    The longest one: the end of a cut value can look like the start of another.
    """
    starts: list[tuple[int, str]] = []
    for form, name in forms.items():
        longest = min(len(form) - 1, len(text))
        shown = next((n for n in range(longest, MIN_CUT - 1, -1) if text.endswith(form[:n])), 0)
        if shown:
            starts.append((len(text) - shown, name))
    if "\\" in text:
        for value, name in values.items():
            start = _in_json(value).cut_start(text)
            if start is not None:
                starts.append((start, name))
    if not starts:
        return text
    start = min(at for at, _ in starts)
    name = [name for at, name in starts if at == start][-1]
    return f"{text[:start]}${{{name}}}"


@dataclass(frozen=True)
class _Piece:
    """A character of a value, with the backslashes right before it: how each is written.

    They go together because their escapes run into each other: a double quote after a
    backslash is three backslashes and the quote in JSON, and six in the ``repr`` of it.
    """

    size: int
    backslashes: int
    pattern: re.Pattern[str]
    codes: tuple[str, ...]  # what may follow a backslash, for one that was cut

    def shown_in(self, rest: str) -> int | None:
        r"""How many characters show in ``rest``, a piece the cut fell inside. ``None`` when
        it is something else. ``\u00`` of ``\u00f6`` shows none yet."""
        code = rest.replace("\\", "").lower()
        while self.backslashes and code.startswith(_BACKSLASH):
            code = code.removeprefix(_BACKSLASH)
        if not rest.startswith("\\") or not any(known.startswith(code) for known in self.codes):
            return None
        return min(self.backslashes, rest.count("\\"))


@dataclass(frozen=True)
class _InJson:
    """A value as JSON writes it: any character may be escaped, whichever the encoder is.

    ``repr`` doubles each backslash, and so does JSON inside JSON, so any number of them
    counts as one.
    """

    whole: re.Pattern[str]
    head: re.Pattern[str]  # where it may start: its first characters, at most ``MIN_CUT``
    pieces: tuple[_Piece, ...]

    def cut_start(self, text: str) -> int | None:
        """Where in ``text`` a value starts that goes on past its end, if one does."""
        # No escape of a character is this long, however many times it was doubled.
        nearby = max(0, len(text) - 32 * sum(piece.size for piece in self.pieces))
        for found in self.head.finditer(text, nearby):
            if self._runs_out(text, found.start()):
                return found.start()
        return None

    def _runs_out(self, text: str, at: int) -> bool:
        shown = 0
        for piece in self.pieces:
            if at == len(text):
                return shown >= MIN_CUT
            found = piece.pattern.match(text, at)
            if found is None:
                more = piece.shown_in(text[at:])
                return more is not None and shown + more >= MIN_CUT
            at = found.end()
            shown += piece.size
        return False


@lru_cache(maxsize=256)
def _in_json(value: str) -> _InJson:
    pieces = [_piece(m[1], m[2]) for m in re.finditer(r"(?s)(\\*)([^\\]|\Z)", value) if m[0]]
    head = ""
    size = 0
    for piece in pieces:
        size += piece.size
        if size > MIN_CUT:
            break
        head += piece.pattern.pattern
    return _InJson(
        whole=re.compile(_AT_A_RUN + "".join(piece.pattern.pattern for piece in pieces)),
        # The first piece alone is longer when the value starts with many backslashes.
        head=re.compile(f"{_AT_A_RUN}(?={head or _ONE_BACKSLASH})"),
        pieces=tuple(pieces),
    )


def _piece(backslashes: str, char: str) -> _Piece:
    codes = _codes(char) if char else ()
    plain, escapes = re.escape(char), "|".join(f"(?i:{code})" for code in codes)
    if not backslashes:
        quoted = r"\\*+" if char in _MAY_BE_QUOTED else ""
        pattern = rf"(?:{quoted}{plain}|\\++(?:{escapes}))"
    else:
        # The run takes the backslashes of the character's own escape with it.
        run = rf"(?:\\++(?i:{_BACKSLASH})?+)++"
        then = f"(?:{plain}|{escapes})"
        pattern = rf"(?:\\++{then}|{run}{then})" if char else run
        codes = (*codes, _BACKSLASH)
    return _Piece(
        size=len(backslashes) + len(char),
        backslashes=len(backslashes),
        pattern=re.compile(pattern),
        codes=tuple(code.replace(r"\\++", "") for code in codes),
    )


def _codes(char: str) -> tuple[str, ...]:
    """What names ``char`` after a backslash, in JSON and in ``repr``, in lower case."""
    units = char.encode("utf-16-be", "surrogatepass")
    # Two for a character past U+FFFF, each with its own backslash.
    pair = r"\\++".join(f"u{units[i]:02x}{units[i + 1]:02x}" for i in range(0, len(units), 2))
    point = ord(char)
    in_repr = f"x{point:02x}" if point < 0x100 else f"u{point:08x}"
    return tuple(code for code in (pair, in_repr, _SHORT.get(char)) if code)


def redact_value(value: Any, secrets: Mapping[str, str]) -> Any:
    """``value`` with ``redact`` applied all the way down: strings, keys, numbers.

    A number that holds a secret becomes the masked text: a PIN in a tool's arguments
    is as secret as a token.
    """
    if not secrets:
        return value
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, dict):
        mapping = cast("dict[Any, Any]", value)
        return {redact_value(k, secrets): redact_value(v, secrets) for k, v in mapping.items()}
    if isinstance(value, (list, tuple)):
        items = cast("list[Any] | tuple[Any, ...]", value)
        return type(items)(redact_value(item, secrets) for item in items)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        text = str(value)
        masked = redact(text, secrets)
        return value if masked == text else masked
    return value
