"""Golden-file comparison.

Run ``pytest --update-golden`` to rewrite the files, then review the diff before committing.
"""

from pathlib import Path


def assert_golden(path: Path, actual: str, *, update: bool) -> None:
    """Compare ``actual`` with the file at ``path``, or rewrite the file when ``update`` is set."""
    if update:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(actual, encoding="utf-8")
        return
    assert path.exists(), f"missing golden file {path}; run pytest --update-golden"
    assert actual == path.read_text(encoding="utf-8"), (
        f"{path} differs; review, then --update-golden"
    )
