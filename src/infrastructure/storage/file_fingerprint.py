"""
Fingerprint of a single file: size, modification time and SHA-256.

Infrastructure layer, no Qt, no Domain. It exchanges plain values and never
writes, moves or deletes anything.

Two levels of knowledge are kept strictly apart:

* ``read_state`` is the *quick check* input: size and modification time
  (nanoseconds) of the file as it is now. Two equal states say that
  nothing seems to have changed; they never prove that the content is the
  same.
* ``compute_fingerprint`` reads the file in full and returns its SHA-256
  together with the size and date seen while reading. It is the only way
  to establish the content of a file.

``compute_fingerprint`` refuses to return anything if the file may have
changed while it was being read: the state of the file is taken before
the read, on the opened handle before and after the read, and on the path
after the read; all of them must agree and the number of bytes read must
be the size announced. The read can be cancelled between two blocks; a
cancelled or failed read yields no fingerprint at all.
"""

import hashlib
import os
import stat
from dataclasses import dataclass
from typing import Callable, Optional

from src.infrastructure.storage.training_artifacts import is_link_or_reparse_point

DEFAULT_CHUNK_SIZE = 1024 * 1024


class FileFingerprintError(Exception):
    """The file could not be fingerprinted; no fingerprint exists."""


class FileUnreadableError(FileFingerprintError):
    """Missing, empty, not a regular file, a link, or not readable."""


class FileChangedError(FileFingerprintError):
    """The file changed (or was replaced) while it was being read."""


class FingerprintCancelled(Exception):
    """The caller asked to stop; nothing is returned."""


@dataclass(frozen=True)
class FileState:
    size: int
    mtime_ns: int
    # NTFS file index when the system reports one (0 means "unknown").
    file_id: int = 0


@dataclass(frozen=True)
class FileFingerprint:
    size: int
    mtime_ns: int
    sha256: str


def states_match(first: FileState, second: FileState) -> bool:
    """Quick check: equal size and equal modification time, and the same
    file index when both are known. It is not a proof of identical content."""
    if first.size != second.size or first.mtime_ns != second.mtime_ns:
        return False
    if first.file_id and second.file_id and first.file_id != second.file_id:
        return False
    return True


def _state_from(info: os.stat_result) -> FileState:
    return FileState(size=info.st_size, mtime_ns=info.st_mtime_ns, file_id=info.st_ino or 0)


def read_state(path) -> FileState:
    """Size and modification time of a regular, non-empty file. The file
    itself is not opened. Raises FileUnreadableError otherwise."""
    if is_link_or_reparse_point(path):
        raise FileUnreadableError(f"{path} est un lien ou un point de réanalyse")
    try:
        info = os.stat(path)
    except FileNotFoundError as exc:
        raise FileUnreadableError(f"{path} est introuvable") from exc
    except OSError as exc:
        raise FileUnreadableError(f"{path} est inaccessible : {exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise FileUnreadableError(f"{path} n'est pas un fichier")
    if info.st_size == 0:
        raise FileUnreadableError(f"{path} est vide")
    return _state_from(info)


def compute_fingerprint(
    path,
    should_cancel: Optional[Callable[[], bool]] = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> FileFingerprint:
    """
    Reads `path` in full and returns its size, modification time and
    SHA-256. `should_cancel` is polled before every block.

    Raises FingerprintCancelled when cancelled, FileUnreadableError when
    the file cannot be read, and FileChangedError when anything indicates
    that the file changed during the read.
    """
    before = read_state(path)
    digest = hashlib.sha256()
    total = 0
    try:
        with open(path, "rb") as handle:
            opened = _state_from(os.fstat(handle.fileno()))
            if not states_match(before, opened):
                raise FileChangedError(f"{path} a changé avant le début de la lecture")
            while True:
                if should_cancel is not None and should_cancel():
                    raise FingerprintCancelled()
                block = handle.read(chunk_size)
                if not block:
                    break
                digest.update(block)
                total += len(block)
            closed = _state_from(os.fstat(handle.fileno()))
    except OSError as exc:
        raise FileUnreadableError(f"{path} n'a pas pu être lu : {exc}") from exc

    if not states_match(opened, closed):
        raise FileChangedError(f"{path} a changé pendant le calcul de son empreinte")
    if total != before.size:
        raise FileChangedError(
            f"{path} : {total} octets lus pour {before.size} annoncés"
        )
    after = read_state(path)
    if not states_match(before, after):
        raise FileChangedError(f"{path} a changé ou a été remplacé pendant le calcul")
    return FileFingerprint(size=before.size, mtime_ns=before.mtime_ns, sha256=digest.hexdigest())
