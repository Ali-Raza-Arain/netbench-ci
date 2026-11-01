"""Read and write NetBench documents: version policy, hostile input, atomic writes.

Loading validates the whole document and reports every problem with its field path (FR-RES-003).
An unknown major version is refused; a newer minor loads with a warning and its unknown fields are
ignored (FR-RES-005). Writes are atomic: a crash leaves the old file or the new one, never a
partial one (NFR-REL-005).
"""

import contextlib
import json
import logging
import os
import re
import secrets
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from netbench_ci.errors import HostEnvironmentError
from netbench_ci.issues import DocumentError, Issue, dedupe_sorted, issue_from_pydantic, shown
from netbench_ci.results.models import (
    DOCUMENT_MODELS,
    IGNORE_UNKNOWN_FIELDS,
    SCHEMA_VERSION,
    Document,
)

logger = logging.getLogger(__name__)

MAX_DOCUMENT_BYTES = 64 * 1024 * 1024
"""Larger files are refused before parsing (SECURITY_MODEL T7)."""

MAX_DOCUMENT_DEPTH = 64
"""A real document nests about 10 levels. Pydantic's JSON writer gives up at about 255 (T7)."""

_MAJOR, _MINOR = (int(part) for part in SCHEMA_VERSION.split("."))


class _BadJsonError(Exception):
    """Valid for Python's parser, but not something a document may contain."""


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    document: dict[str, Any] = {}
    for key, value in pairs:
        if key in document:
            raise _BadJsonError(f"JSON: duplicate key {key!r}")
        document[key] = value
    return document


def _no_constants(name: str) -> None:
    raise _BadJsonError(f"JSON: {name} is not valid JSON")


def _too_deep(document: Any) -> bool:  # Any: arbitrary JSON
    """Whether JSON nests deeper than the limit. Without recursion: the point is hostile depth."""
    pending = [(document, 1)]
    while pending:
        node, depth = pending.pop()
        children = node.values() if isinstance(node, dict) else node
        if depth > MAX_DOCUMENT_DEPTH:
            return True
        pending += [(child, depth + 1) for child in children if isinstance(child, dict | list)]
    return False


def _parse_json(data: bytes, source: str) -> dict[str, Any]:
    """Parse the bytes into a JSON object (Any: arbitrary JSON) or fail with one issue."""

    def fail(problem: str) -> DocumentError:
        return DocumentError(source, [Issue("", problem)])

    if len(data) > MAX_DOCUMENT_BYTES:
        raise fail(f"the file is larger than the limit of {MAX_DOCUMENT_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as err:
        raise fail("the file is not UTF-8 text") from err
    try:
        document = json.loads(
            text, object_pairs_hook=_no_duplicate_keys, parse_constant=_no_constants
        )
        json.dumps(document, ensure_ascii=False).encode("utf-8")  # a lone surrogate cannot be saved
    except json.JSONDecodeError as err:
        raise fail(f"JSON: line {err.lineno}, column {err.colno}: {err.msg}") from err
    except _BadJsonError as err:
        raise fail(str(err)) from err
    except RecursionError as err:
        raise fail("JSON: the document is nested too deeply") from err
    except UnicodeEncodeError as err:
        raise fail("JSON: a string holds an invalid Unicode escape") from err
    except ValueError as err:  # int() refuses very long numbers
        raise fail("JSON: a number has too many digits") from err
    if not isinstance(document, dict):
        raise fail(f"a document must be a JSON object, not a {type(document).__name__}")
    if _too_deep(document):
        raise fail("JSON: the document is nested too deeply")
    return document


def is_newer_minor(schema_version: str) -> bool:
    """Whether a valid ``MAJOR.MINOR`` of this major is newer than what this NetBench writes."""
    return int(schema_version.split(".")[1]) > _MINOR


def _check_kind(document: Mapping[str, Any], path: str, allowed: Sequence[str]) -> Issue | None:
    if "kind" not in document:
        return Issue(f"{path}kind", "required field is missing")
    kind = document["kind"]
    if not isinstance(kind, str) or kind not in DOCUMENT_MODELS:
        return Issue(f"{path}kind", f"{shown(kind)} is not one of {', '.join(DOCUMENT_MODELS)}")
    if kind not in allowed:
        return Issue(f"{path}kind", f"expected {' or '.join(allowed)}, found {kind}")
    return None


def _check_version(document: Mapping[str, Any], path: str, newer: list[str]) -> Issue | None:
    """Apply the version policy; a version newer than ours is added to ``newer``."""
    if "schema_version" not in document:
        return Issue(f"{path}schema_version", "required field is missing")
    version = document["schema_version"]
    pattern = r"([0-9]{1,9})\.([0-9]{1,9})"
    match = re.fullmatch(pattern, version) if isinstance(version, str) else None
    if match is None:
        return Issue(f"{path}schema_version", f"{shown(version)} is not MAJOR.MINOR")
    major, minor = int(match.group(1)), int(match.group(2))
    if major != _MAJOR:
        return Issue(
            f"{path}schema_version",
            f"major version {major} is not supported; this NetBench reads {_MAJOR}.x",
            "use the NetBench CI version that wrote this file, or a newer one",
        )
    if minor > _MINOR:
        newer.append(version)
    return None


def parse_document(data: bytes, *, source: str, expect: Sequence[str] | None = None) -> Document:
    """Validate the bytes of a document and return its model.

    Args:
        data: The file content.
        source: How the user named the document, for messages.
        expect: The acceptable ``kind`` values (default: any document kind).

    Raises:
        DocumentError: the document is broken, of the wrong kind or version, or invalid.
    """
    document = _parse_json(data, source)
    newer: list[str] = []
    issues = [
        _check_kind(document, "", list(DOCUMENT_MODELS) if expect is None else expect),
        _check_version(document, "", newer),
    ]
    nested = document.get("result")
    if document.get("kind") == "netbench.baseline" and isinstance(nested, dict):
        issues += [
            _check_kind(nested, "result.", ["netbench.result"]),
            _check_version(nested, "result.", newer),
        ]
    found = [issue for issue in issues if issue is not None]
    if found:
        raise DocumentError(source, found)

    for version in newer:
        logger.warning(
            "%s: schema_version %s is newer than %s: unknown fields are ignored",
            source,
            version,
            SCHEMA_VERSION,
        )
    try:
        return DOCUMENT_MODELS[document["kind"]].model_validate(
            document, context={IGNORE_UNKNOWN_FIELDS: bool(newer)}
        )
    except ValidationError as err:
        issues_found = [issue_from_pydantic(error) for error in err.errors()]
        raise DocumentError(source, dedupe_sorted(issues_found)) from err


def load_document(
    path: Path, *, expect: Sequence[str] | None = None, source: str | None = None
) -> Document:
    """Read and validate a document file. See ``parse_document``."""
    source = str(path) if source is None else source
    try:
        with path.open("rb") as file:
            data = file.read(MAX_DOCUMENT_BYTES + 1)
    except OSError as err:
        problem = f"cannot read {path}: {err.strerror or err}"
        raise DocumentError(source, [Issue("", problem)]) from err
    return parse_document(data, source=source, expect=expect)


def check_writable(path: Path) -> None:
    """Find out before the work, not after it, that ``path`` could not be written. Only reads.

    Raises:
        HostEnvironmentError: the file could not be written.
    """
    hint = "check that the directory exists or can be created, and is writable"
    try:
        if path.is_dir():
            raise HostEnvironmentError(f"cannot write {path}: it is a directory", hint=hint)
        # The write is a rename: as root, it would turn /dev/null into a file. A link is replaced.
        if os.path.lexists(path) and not (path.is_symlink() or path.is_file()):
            raise HostEnvironmentError(
                f"cannot write {path}: it is not a regular file",
                hint="choose a path that does not exist yet, or a regular file",
            )
        existing = path.parent
        while not existing.exists():
            existing = existing.parent
        if not existing.is_dir() or not os.access(existing, os.W_OK):
            raise HostEnvironmentError(
                f"cannot write {path}: {existing} is not writable", hint=hint
            )
    except OSError as err:
        raise HostEnvironmentError(
            f"cannot write {path}: {err.strerror or err}", hint=hint
        ) from err


def append_text(path: Path, text: str) -> None:
    """Add ``text`` at the end of a file someone else keeps, such as a CI job summary.

    Raises:
        HostEnvironmentError: the file cannot be appended to. A FIFO would block for ever.
    """
    try:
        if path.exists() and not path.is_file():
            raise HostEnvironmentError(f"cannot append to {path}: it is not a regular file")
        with path.open("a", encoding="utf-8") as file:
            file.write(text)
    except OSError as err:
        raise HostEnvironmentError(f"cannot append to {path}: {err.strerror or err}") from err


def write_atomic(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` so that a crash never leaves a partial file there.

    Raises:
        HostEnvironmentError: the file cannot be written.
    """
    temp = path.parent / f".{path.name}.{secrets.token_hex(4)}.tmp"

    def failed(err: OSError) -> HostEnvironmentError:
        return HostEnvironmentError(
            f"cannot write {path}: {err.strerror or err}",
            hint="check that the directory exists or can be created, is writable, and has space",
        )

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # O_EXCL never reuses or follows an existing file. Mode 0666 + the kernel's umask.
        descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    except OSError as err:
        raise failed(err) from err
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        temp.replace(path)
    except BaseException as err:
        temp.unlink(missing_ok=True)
        if isinstance(err, OSError):
            raise failed(err) from err
        raise
    with contextlib.suppress(OSError):  # the new file is in place; this only hardens power loss
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def save_document(document: Document, path: Path) -> None:
    """Write a document atomically, in the portable format of FR-RES-004.

    Raises:
        HostEnvironmentError: the file cannot be written.
    """
    write_atomic(path, (document.to_json() + "\n").encode("utf-8"))


def default_result_path(workdir: Path, scenario: str, started_at: str, run_id: str) -> Path:
    """``<workdir>/results/<scenario>-<yyyymmddThhmmssZ>-<run_id8>.json`` (FR-RES-006).

    ``started_at`` is a ``Timestamp``: 2026-11-15T10:15:00.123Z gives 20261115T101500Z.
    """
    stamp = started_at[:19].replace("-", "").replace(":", "")
    return workdir / "results" / f"{scenario}-{stamp}Z-{run_id[:8]}.json"
