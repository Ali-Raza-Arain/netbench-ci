"""Where runtime data lives, and whether this process should write there."""

from collections.abc import Mapping
from pathlib import Path

from netbench_ci.errors import HostEnvironmentError

DEFAULT_WORKDIR = Path(".netbench")


def portable_path(path: Path, cwd: Path) -> str:
    """A path for a document meant to be shared: never the user's home directory (FR-RES-004).

    Relative to ``cwd`` if the file is inside it. Otherwise only the file name, since a relative
    path out of ``cwd`` such as ``../../home/you/x.o`` would spell out what this is meant to hide.
    """
    resolved_cwd = cwd.resolve()
    resolved = (resolved_cwd / path).resolve()
    if resolved.is_relative_to(resolved_cwd):
        return resolved.relative_to(resolved_cwd).as_posix()
    return resolved.name


def portable_from_here(path: Path) -> str:
    """``portable_path`` from the working directory. If that was removed, only the file name."""
    try:
        return portable_path(path, Path.cwd())
    except OSError:
        return path.name


def foreign_owner(owner: int, *, euid: int, sudo_uid: int | None) -> bool:
    """Whether a workdir belongs to another non-root user (SECURITY_MODEL T8)."""
    return owner not in (euid, 0, sudo_uid)


def check_workdir(workdir: Path, *, euid: int, environ: Mapping[str, str]) -> None:
    """Refuse a workdir owned by someone else. A workdir that does not exist yet is fine.

    Raises:
        HostEnvironmentError: another non-root user owns it, or it cannot be inspected.
    """
    try:
        owner = workdir.stat().st_uid
    except FileNotFoundError:
        return
    except OSError as err:
        raise HostEnvironmentError(f"cannot use workdir {workdir}: {err.strerror or err}") from err
    sudo_uid = environ.get("SUDO_UID", "")
    if foreign_owner(owner, euid=euid, sudo_uid=int(sudo_uid) if sudo_uid.isdecimal() else None):
        raise HostEnvironmentError(
            f"workdir {workdir} is owned by another user (uid {owner})",
            hint="use a directory of your own with --workdir",
        )
