"""Where runtime data lives, whether this process should write there, and who owns what it wrote."""

import errno
import os
import re
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from netbench_ci.errors import HostEnvironmentError

DEFAULT_WORKDIR = Path(".netbench")
_ID = re.compile(r"[0-9]{1,10}")
# Never follow a link, never wait on a FIFO, never take a terminal. Opening only reads.
_OPEN = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC

FChown = Callable[[int, int, int], None]
"""``os.fchown``: changes the file an open descriptor refers to, whatever its name is now."""


@dataclass(frozen=True, slots=True)
class Owner:
    """The user and group to give files back to."""

    uid: int
    gid: int


def sudo_owner(*, euid: int, environ: Mapping[str, str]) -> Owner | None:
    """The user who ran ``sudo netbench …``, or None when files need no new owner (F-32).

    Only root started by sudo for a user other than root. Anything odd in ``SUDO_UID`` or
    ``SUDO_GID`` means None: giving files to the wrong user is worse than leaving them to root.
    """
    if euid != 0:
        return None
    uid, gid = environ.get("SUDO_UID", ""), environ.get("SUDO_GID", "")
    if not (_ID.fullmatch(uid) and _ID.fullmatch(gid)) or int(uid) == 0:
        return None
    return Owner(int(uid), int(gid))


@dataclass(frozen=True, slots=True)
class Destination:
    """A directory a run is about to write into, as it was before the run.

    ``anchor`` is the deepest part of it that exists, with links and ``..`` resolved. ``below``
    names the directories the run will create under it, outermost first. ``identity`` is the
    anchor's device and inode, so a directory put in its place during the run is noticed. None: the
    anchor could not be read, and nothing will be given back there.
    """

    anchor: Path
    identity: tuple[int, int] | None
    below: tuple[str, ...] = field(default=())


def destination(directory: Path) -> Destination:
    """Look at ``directory`` before a run writes into it. Only reads, and never raises."""
    try:
        anchor = Path(os.path.realpath(directory))
        below: list[str] = []
        while not os.path.lexists(anchor) and anchor.parent != anchor:
            below.append(anchor.name)
            anchor = anchor.parent
        info = anchor.stat()
    except (OSError, ValueError):
        return Destination(directory, None)
    identity = (info.st_dev, info.st_ino) if stat.S_ISDIR(info.st_mode) else None
    return Destination(anchor, identity, tuple(reversed(below)))


def give_back(
    targets: Sequence[tuple[Destination, Sequence[str]]],
    owner: Owner,
    fchown: FChown = os.fchown,
) -> list[str]:
    """Give ``owner`` what this process made in each destination, children first (F-32).

    First each named entry, with all that is in it, then the directories the run created, deepest
    first. Only in the user's tree: a destination whose anchor does not belong to ``owner``, or was
    replaced during the run, is left alone. Everything goes through file descriptors opened level
    by level without following a link, so neither a link nor a directory swapped in during the run
    can send a change elsewhere. Only what this process owns changes owner, never a link, and never
    a file with other hard links.

    Args:
        targets: each destination, with the names in it to give back (a file, or a directory).
        owner: from ``sudo_owner``.
        fchown: ``os.fchown``; tests record the calls instead.

    Returns:
        A line for each thing that should have changed owner and did not.
    """
    giver = _Giver(owner, fchown)
    try:
        created: dict[Path, tuple[int, str]] = {}
        for target, names in targets:
            chain = giver.open_chain(target)
            if chain is None:
                continue
            here, descriptor = chain[-1]
            for name in names:
                giver.give(descriptor, name, here / name, recursive=True)
            for (parent, parent_descriptor), name in zip(chain, target.below, strict=False):
                created.setdefault(parent / name, (parent_descriptor, name))
        for path in sorted(created, key=lambda path: len(path.parts), reverse=True):
            parent_descriptor, name = created[path]
            giver.give(parent_descriptor, name, path, recursive=False)
    finally:
        giver.close()
    return giver.problems


class _Giver:
    def __init__(self, owner: Owner, fchown: FChown) -> None:
        self.owner = owner
        self.fchown = fchown
        self.creator = os.geteuid()
        self.problems: list[str] = []
        self._open: list[int] = []

    def close(self) -> None:
        for descriptor in self._open:
            os.close(descriptor)

    def _note(self, path: Path, err: OSError) -> None:
        self.problems.append(f"{path}: {err.strerror or err}")

    def open_chain(self, target: Destination) -> list[tuple[Path, int]] | None:
        """The anchor and each directory the run created below it, open, or None to leave it."""
        if target.identity is None:
            return None
        try:
            descriptor = os.open(target.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except OSError as err:
            self._note(target.anchor, err)
            return None
        self._open.append(descriptor)
        info = os.fstat(descriptor)
        if (info.st_dev, info.st_ino) != target.identity:
            self.problems.append(f"{target.anchor}: replaced during the run, so left alone")
            return None
        if info.st_uid != self.owner.uid:
            return None  # not the user's tree
        chain = [(target.anchor, descriptor)]
        path = target.anchor
        for name in target.below:
            path = path / name
            try:
                descriptor = os.open(name, _OPEN | os.O_DIRECTORY, dir_fd=descriptor)
            except FileNotFoundError:
                return None  # the run stopped before it made this
            except OSError as err:
                self._note(path, err)
                return None
            self._open.append(descriptor)
            if os.fstat(descriptor).st_uid != self.creator:
                self.problems.append(f"{path}: not made by this run, so left alone")
                return None
            chain.append((path, descriptor))
        return chain

    def give(self, parent: int, name: str, path: Path, *, recursive: bool) -> None:
        """Give ``name`` in the open directory ``parent`` back, children first if ``recursive``."""
        try:
            descriptor = os.open(name, _OPEN, dir_fd=parent)
        except FileNotFoundError:
            return
        except OSError as err:
            if err.errno != errno.ELOOP:  # ELOOP: a link, which a run never makes
                self._note(path, err)
            return
        try:
            info = os.fstat(descriptor)
            if info.st_uid != self.creator:
                return  # not made by this process
            if stat.S_ISDIR(info.st_mode):
                if recursive:
                    for entry in sorted(os.listdir(descriptor)):  # noqa: PTH208  (a descriptor)
                        self.give(descriptor, entry, path / entry, recursive=True)
            elif not stat.S_ISREG(info.st_mode):
                return
            elif info.st_nlink != 1:
                self.problems.append(f"{path}: has other hard links, so left alone")
                return
            self.fchown(descriptor, self.owner.uid, self.owner.gid)
        except OSError as err:
            self._note(path, err)
        finally:
            os.close(descriptor)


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
