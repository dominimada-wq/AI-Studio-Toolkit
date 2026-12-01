"""
Read-only survey of the files of one training job folder.

Infrastructure: no Qt, no Domain object. Given the folder of one
TrainingJob (``<project>/training/<training_id>/jobs/<job_id>``), it
reports, by **position in the known layout** -- never by file extension --
the logical size of each category of files, the OneTrainer backup points
with their completeness, the links and reparse points met (never
followed), and the access errors. It only reads metadata: no file content
is read, no fingerprint is computed, nothing is written, moved or deleted.

Layout of a job folder (written by TrainingManager.create_job() and by
OneTrainer in the folders the Toolkit gives it):

* ``output/lora.safetensors``           final LoRA
* ``workspace/backup/<point>/...``      one OneTrainer backup point each
* ``cache/...``                         latent and text caches
* ``concept/...``                       frozen copy of the concept
* ``workspace/tensorboard/...``, ``debug/...``   logs
* ``onetrainer_config.json``, ``command.pipe``, ``workspace/config/...``
                                        configuration
* anything else                         unclassified (role unknown)

Sizes are logical sizes (``st_size``). A file reached under several paths
through hard links is counted once when its physical identity is known
(``st_dev``, ``st_ino`` with ``st_nlink`` > 1); independent copies are
distinct files and are counted separately.
"""

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

CATEGORY_FINAL_LORA = "final_lora"
CATEGORY_BACKUP = "backup"
CATEGORY_CACHE = "cache"
CATEGORY_CONCEPT = "concept"
CATEGORY_LOGS = "logs"
CATEGORY_CONFIG = "config"
CATEGORY_UNCLASSIFIED = "unclassified"
CATEGORIES = (
    CATEGORY_FINAL_LORA,
    CATEGORY_BACKUP,
    CATEGORY_CACHE,
    CATEGORY_CONCEPT,
    CATEGORY_LOGS,
    CATEGORY_CONFIG,
    CATEGORY_UNCLASSIFIED,
)

FINAL_LORA_RELATIVE = ("output", "lora.safetensors")
BACKUP_RELATIVE = ("workspace", "backup")

_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


class ScanCancelled(Exception):
    """The caller asked to stop; the partial result is discarded."""


@dataclass
class BackupPoint:
    """One folder of ``workspace/backup``. complete: meta.json, a non-empty
    lora/ and a non-empty optimizer/ are all present."""

    name: str
    size: int = 0
    file_count: int = 0
    newest_mtime: float = 0.0
    has_meta: bool = False
    has_lora: bool = False
    has_optimizer: bool = False

    @property
    def complete(self) -> bool:
        return self.has_meta and self.has_lora and self.has_optimizer


@dataclass
class JobFolderSurvey:
    folder: str
    exists: bool = False
    sizes: Dict[str, int] = field(default_factory=lambda: {c: 0 for c in CATEGORIES})
    file_counts: Dict[str, int] = field(default_factory=lambda: {c: 0 for c in CATEGORIES})
    backups: List[BackupPoint] = field(default_factory=list)
    final_lora_size: Optional[int] = None
    unclassified_paths: List[str] = field(default_factory=list)
    skipped_links: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    unknown_identity_count: int = 0
    shared_file_count: int = 0

    @property
    def partial(self) -> bool:
        return bool(self.errors or self.skipped_links)

    @property
    def total_size(self) -> int:
        return sum(self.sizes.values())


def is_link_or_reparse_point(path) -> bool:
    """True for a symbolic link, a Windows junction or any reparse point.
    The path itself is examined, never what it points to."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)


def _classify(parts: Tuple[str, ...]) -> Tuple[str, Optional[str]]:
    """(category, backup point name) for a file path relative to the job
    folder. Position only, never the extension."""
    if parts == FINAL_LORA_RELATIVE:
        return CATEGORY_FINAL_LORA, None
    head = parts[0]
    if head == "workspace" and len(parts) >= 2:
        if parts[1] == "backup":
            if len(parts) >= 4:
                return CATEGORY_BACKUP, parts[2]
            return CATEGORY_UNCLASSIFIED, None
        if parts[1] == "tensorboard" and len(parts) >= 3:
            return CATEGORY_LOGS, None
        if parts[1] == "config" and len(parts) >= 3:
            return CATEGORY_CONFIG, None
        return CATEGORY_UNCLASSIFIED, None
    if head == "cache" and len(parts) >= 2:
        return CATEGORY_CACHE, None
    if head == "concept" and len(parts) >= 2:
        return CATEGORY_CONCEPT, None
    if head == "debug" and len(parts) >= 2:
        return CATEGORY_LOGS, None
    if len(parts) == 1 and head in ("onetrainer_config.json", "command.pipe"):
        return CATEGORY_CONFIG, None
    return CATEGORY_UNCLASSIFIED, None


def survey_job_folder(
    folder,
    seen_identities: Optional[Set[Tuple[int, int]]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> JobFolderSurvey:
    """
    Surveys one job folder. seen_identities is shared by the caller across
    folders so that a hard-linked file is counted once in a whole analysis.
    Raises ScanCancelled when should_cancel() becomes true (checked before
    each directory). Never raises for a missing folder or an access error:
    they are recorded in the survey.
    """
    root = Path(folder)
    survey = JobFolderSurvey(folder=str(root))
    seen = seen_identities if seen_identities is not None else set()

    if is_link_or_reparse_point(root):
        survey.exists = True
        survey.skipped_links.append(".")
        return survey
    if not root.is_dir():
        return survey
    survey.exists = True

    backups: Dict[str, BackupPoint] = {}
    pending = [root]
    while pending:
        if should_cancel is not None and should_cancel():
            raise ScanCancelled()
        directory = pending.pop()
        relative_dir = directory.relative_to(root).parts
        try:
            with os.scandir(directory) as entries:
                listing = sorted(entries, key=lambda entry: entry.name)
        except OSError as error:
            survey.errors.append(f"{'/'.join(relative_dir) or '.'}: {error.strerror or error}")
            continue

        for entry in listing:
            parts = relative_dir + (entry.name,)
            relative = "/".join(parts)
            path = os.path.join(directory, entry.name)
            if is_link_or_reparse_point(path):
                survey.skipped_links.append(relative)
                continue
            try:
                info = os.stat(path, follow_symlinks=False)
            except OSError as error:
                survey.errors.append(f"{relative}: {error.strerror or error}")
                continue

            if stat.S_ISDIR(info.st_mode):
                pending.append(Path(path))
                if len(parts) == 3 and parts[:2] == BACKUP_RELATIVE:
                    backups.setdefault(entry.name, BackupPoint(name=entry.name))
                continue
            if not stat.S_ISREG(info.st_mode):
                survey.unclassified_paths.append(relative)
                continue

            # A hard-linked file already met (same physical identity) keeps
            # its role and presence here, but its bytes are counted once.
            counted = True
            if info.st_nlink > 1:
                if info.st_ino == 0:
                    survey.unknown_identity_count += 1
                else:
                    identity = (info.st_dev, info.st_ino)
                    if identity in seen:
                        survey.shared_file_count += 1
                        counted = False
                    else:
                        seen.add(identity)
            size = info.st_size if counted else 0

            category, point_name = _classify(parts)
            survey.sizes[category] += size
            survey.file_counts[category] += 1
            if category == CATEGORY_FINAL_LORA:
                survey.final_lora_size = info.st_size
            elif category == CATEGORY_UNCLASSIFIED:
                survey.unclassified_paths.append(relative)
            elif category == CATEGORY_BACKUP:
                point = backups.setdefault(point_name, BackupPoint(name=point_name))
                point.size += size
                point.file_count += 1
                point.newest_mtime = max(point.newest_mtime, info.st_mtime)
                if len(parts) == 4 and parts[3] == "meta.json":
                    point.has_meta = True
                elif len(parts) >= 5 and parts[3] == "lora":
                    point.has_lora = True
                elif len(parts) >= 5 and parts[3] == "optimizer":
                    point.has_optimizer = True

    survey.backups = sorted(backups.values(), key=lambda point: point.name)
    return survey


def survey_folder_size(folder, seen_identities=None, should_cancel=None) -> Tuple[int, List[str], List[str]]:
    """(logical size, skipped links, errors) of any folder, same rules, no
    classification. Used for the training-level concept snapshot."""
    root = Path(folder)
    if is_link_or_reparse_point(root):
        return 0, ["."], []
    if not root.is_dir():
        return 0, [], []
    seen = seen_identities if seen_identities is not None else set()
    total, skipped, errors = 0, [], []
    pending = [root]
    while pending:
        if should_cancel is not None and should_cancel():
            raise ScanCancelled()
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                listing = sorted(entries, key=lambda entry: entry.name)
        except OSError as error:
            errors.append(f"{directory}: {error.strerror or error}")
            continue
        for entry in listing:
            path = os.path.join(directory, entry.name)
            if is_link_or_reparse_point(path):
                skipped.append(path)
                continue
            try:
                info = os.stat(path, follow_symlinks=False)
            except OSError as error:
                errors.append(f"{path}: {error.strerror or error}")
                continue
            if stat.S_ISDIR(info.st_mode):
                pending.append(Path(path))
            elif stat.S_ISREG(info.st_mode):
                if info.st_nlink > 1 and info.st_ino:
                    identity = (info.st_dev, info.st_ino)
                    if identity in seen:
                        continue
                    seen.add(identity)
                total += info.st_size
    return total, skipped, errors
