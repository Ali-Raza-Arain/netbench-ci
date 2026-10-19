"""Validation problems in a document: one shape and one layout for every file NetBench reads."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from netbench_ci.errors import InputError

_MAX_SHOWN_VALUE = 80
_MAX_ISSUE_TEXT = 500
_MAX_LISTED_ISSUES = 100
_TYPE_NAMES = {
    "int_type": "an integer",
    "float_type": "a number",
    "string_type": "a string",
    "bool_type": "true or false",
    "dict_type": "a mapping",
    "model_type": "a mapping",
    "model_attributes_type": "a mapping",
    "list_type": "a list",
}


@dataclass(frozen=True, slots=True)
class Issue:
    """One validation problem. An empty ``path`` means the document as a whole."""

    path: str
    problem: str
    hint: str | None = None


class DocumentError(InputError):
    """A document is invalid (CLI_SPEC § 3.2 layout). Its file may be hostile (threats T6, T7).

    Every issue is escaped and shortened here, so no check has to remember to. ``issues`` holds all
    of them; the message lists the first 100, so a huge file cannot flood the terminal.
    """

    def __init__(self, source: str, issues: Sequence[Issue]) -> None:
        """Render ``issues`` for ``source`` (the document as the user named it)."""
        self.issues = tuple(_cleaned(issue) for issue in issues)
        count = len(self.issues)
        lines = [f"{printable(source)}: {count} error{'' if count == 1 else 's'}"]
        for issue in self.issues[:_MAX_LISTED_ISSUES]:
            lines.append(f"  {issue.path}: {issue.problem}" if issue.path else f"  {issue.problem}")
            if issue.hint:
                lines.append(f"      hint: {issue.hint}")
        if count > _MAX_LISTED_ISSUES:
            lines.append(f"  ... and {count - _MAX_LISTED_ISSUES} more")
        super().__init__("\n".join(lines))


def _cleaned(issue: Issue) -> Issue:
    return Issue(
        short_and_printable(issue.path),
        short_and_printable(issue.problem),
        None if issue.hint is None else short_and_printable(issue.hint),
    )


def short_and_printable(text: str, limit: int = _MAX_ISSUE_TEXT) -> str:
    """``text`` escaped and cut, so a value from a file can neither forge a line nor flood one."""
    shortened = printable(text[:limit])
    return f"{shortened}…" if len(text) > limit else shortened


def format_path(loc: Sequence[int | str]) -> str:
    """``("packets", 0, "name")`` → ``packets[0].name``. Pydantic's ``[key]`` marker is dropped."""
    path = ""
    for part in loc:
        if part == "[key]":
            continue
        path += f"[{part}]" if isinstance(part, int) else (f".{part}" if path else str(part))
    return path


def _number(value: object) -> str:
    """``5.0`` → ``5`` for messages; other values unchanged."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def printable(text: str) -> str:
    """``text`` with every non-printable character escaped.

    Values from a file reach the terminal. A newline or a terminal escape could forge or hide a
    line, and a lone surrogate would crash the output encoder.
    """
    if text.isprintable():
        return text
    return "".join(
        char if char.isprintable() else char.encode("unicode_escape").decode("ascii")
        for char in text
    )


def shown(value: object) -> str:
    """``repr`` of an offending value, shortened so a huge value cannot flood the terminal."""
    try:
        text = repr(value)
    except (RecursionError, ValueError):  # too deep, or an integer past Python's digit limit
        return "a value too large to show"
    return text if len(text) <= _MAX_SHOWN_VALUE else f"{text[:_MAX_SHOWN_VALUE]}…"


def issue_from_pydantic(error: Mapping[str, Any]) -> Issue:
    """Translate one pydantic error (Any: its error dict) into plain words."""
    kind = error["type"]
    value = shown(error.get("input"))
    ctx = error.get("ctx") or {}
    hint = None
    if kind == "missing":
        problem = "required field is missing"
    elif kind == "extra_forbidden":
        problem = "unknown key"
    elif kind in _TYPE_NAMES:
        problem = f"{value} is not {_TYPE_NAMES[kind]}"
        raw = error.get("input")
        if isinstance(raw, str) and re.fullmatch(r"-?\d+(\.\d+)?", raw):
            hint = "remove the quotes to write a number"
    elif kind == "greater_than_equal":
        problem = f"{value} is less than the minimum of {_number(ctx['ge'])}"
    elif kind == "greater_than":
        problem = f"{value} must be greater than {_number(ctx['gt'])}"
    elif kind == "less_than_equal":
        problem = f"{value} is more than the maximum of {_number(ctx['le'])}"
    elif kind == "literal_error":
        expected = str(ctx.get("expected", "")).replace("'", "").replace(" or ", ", ")
        problem = f"{value} is not one of {expected}"
    elif kind == "string_pattern_mismatch":
        problem = f"{value} does not match the pattern {ctx['pattern']}"
    elif kind == "string_too_long":
        problem = f"is longer than {ctx['max_length']} characters"
    elif kind == "string_too_short":
        problem = "must not be empty"
    elif kind == "too_short":
        problem = (
            f"needs at least {ctx['min_length']} entr{'y' if ctx['min_length'] == 1 else 'ies'}"
        )
    elif kind == "too_long":
        problem = f"has more than {ctx['max_length']} entries"
    elif kind == "finite_number":
        problem = f"{value} is not a finite number"
    elif kind == "value_error":
        problem = str(error["msg"]).removeprefix("Value error, ")
    else:
        problem = str(error["msg"])
    return Issue(format_path(error["loc"]), problem, hint)


def _path_sort_key(issue: Issue) -> list[object]:
    # Digit runs sort as numbers (a9 before a10). re.split puts them at the odd positions, so two
    # keys always compare like with like, whatever a file uses as a key.
    parts = re.split(r"([0-9]{1,18})", issue.path)
    return [int(part) if index % 2 else part for index, part in enumerate(parts)]


def dedupe_sorted(issues: Sequence[Issue]) -> list[Issue]:
    """One issue per path (the first one), in natural path order."""
    unique: dict[str, Issue] = {}
    for issue in issues:
        unique.setdefault(issue.path, issue)
    return sorted(unique.values(), key=_path_sort_key)
