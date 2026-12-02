"""
The user's appraisal of the final LoRA of a training job, and how it is
checked against the file as it is now.

Manager layer, no widget. The appraisal itself is a declaration of the
user: the Toolkit never infers one (not from the success of the training,
not from an import, not from the age of a file) and an appraisal does not
mean "saved", "useless to resume a training" or "deletion authorised".

An appraisal is tied to the fingerprint of the file it was made on (size,
modification time, SHA-256). Looking at the file again can be done at two
levels that are never confused:

* the quick check compares size and modification time only: it says
  whether anything seems to have changed, and never proves that the
  content is the same;
* the content check recomputes the SHA-256 and is the only one that may
  say the content is identical.

Nothing here writes, repairs or erases an appraisal, whatever the result.
"""

from dataclasses import dataclass
from typing import Callable, Optional

from src.infrastructure.storage.file_fingerprint import (
    FileChangedError,
    FileFingerprintError,
    FileState,
    FileUnreadableError,
    compute_fingerprint,
    read_state,
    states_match,
)

ASSESSMENT_NONE = ""
ASSESSMENT_EVALUATING = "evaluating"
ASSESSMENT_VALIDATED = "validated"
ASSESSMENT_UNSATISFACTORY = "unsatisfactory"
ASSESSMENT_DECISIONS = (
    ASSESSMENT_EVALUATING,
    ASSESSMENT_VALIDATED,
    ASSESSMENT_UNSATISFACTORY,
)

CHECK_NOT_ASSESSED = "not_assessed"
# Size and modification time unchanged; the content was not read again.
CHECK_QUICK_OK = "quick_ok"
# Same size, different modification time, content not read again (quick
# check only): nothing can be said about the content.
CHECK_DATE_DIFFERS = "date_differs"
# The SHA-256 was recomputed and is equal to the recorded one.
CHECK_CONTENT_VERIFIED = "content_verified"
CHECK_MODIFIED = "modified"
CHECK_MISSING = "missing"
CHECK_UNVERIFIABLE = "unverifiable"


def normalise_status(value) -> str:
    """The status the Toolkit understands: one of the three decisions, or
    ASSESSMENT_NONE for anything else (empty, unknown, badly typed). An
    unknown value is never read as a decision."""
    if isinstance(value, str) and value in ASSESSMENT_DECISIONS:
        return value
    return ASSESSMENT_NONE


@dataclass(frozen=True)
class AssessmentCheck:
    result: str
    # Cause, for CHECK_MISSING and CHECK_UNVERIFIABLE.
    detail: str = ""
    # True only when the SHA-256 was recomputed (the file was read).
    content_read: bool = False
    # True when the content is verified although the modification time
    # differs from the recorded one.
    date_differs: bool = False


def check_assessment(
    job,
    file_path,
    check_content: bool = False,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> AssessmentCheck:
    """
    Compares the file at `file_path` with the fingerprint recorded on `job`.
    Read-only. The content is read again only when `check_content` is
    true, the job has a decision, the size is equal and the modification
    time differs; every other case is answered by the quick check.

    FingerprintCancelled propagates unchanged when `should_cancel` fires.
    """
    if normalise_status(job.validation_status) == ASSESSMENT_NONE:
        return AssessmentCheck(CHECK_NOT_ASSESSED)

    if job.validated_file_size <= 0 or not job.validated_file_sha256:
        return AssessmentCheck(
            CHECK_UNVERIFIABLE, "l'empreinte du fichier jugé n'est pas enregistrée"
        )
    if not file_path:
        return AssessmentCheck(CHECK_MISSING, "aucun chemin de fichier")

    try:
        current = read_state(file_path)
    except FileUnreadableError as exc:
        return AssessmentCheck(CHECK_MISSING, str(exc))

    recorded = FileState(job.validated_file_size, job.validated_file_mtime_ns)
    if current.size != recorded.size:
        return AssessmentCheck(CHECK_MODIFIED)
    if states_match(recorded, current):
        return AssessmentCheck(CHECK_QUICK_OK)
    if not check_content:
        return AssessmentCheck(CHECK_DATE_DIFFERS)

    try:
        fingerprint = compute_fingerprint(file_path, should_cancel=should_cancel)
    except FileChangedError as exc:
        return AssessmentCheck(CHECK_UNVERIFIABLE, str(exc))
    except FileFingerprintError as exc:
        return AssessmentCheck(CHECK_UNVERIFIABLE, str(exc))
    if fingerprint.size == recorded.size and fingerprint.sha256.lower() == job.validated_file_sha256.lower():
        return AssessmentCheck(CHECK_CONTENT_VERIFIED, content_read=True, date_differs=True)
    return AssessmentCheck(CHECK_MODIFIED, content_read=True)
