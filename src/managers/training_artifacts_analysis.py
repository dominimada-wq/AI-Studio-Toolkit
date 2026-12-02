"""
Read-only analysis of the space taken by the intermediate files of the
trainings of the open project (EF-09, first step).

Manager layer, no widget. It reads the trainings and jobs through
TrainingManager, surveys each job folder with the Infrastructure survey,
and applies the protection policy: **every OneTrainer backup point stays
protected**. The user's appraisal of a job's final LoRA (not assessed,
being evaluated, validated, unsatisfactory) is shown next to the job and
checked against the file as it is now, but it never makes a backup point
eligible: the retention of the backup points is a separate decision that
belongs to a later cleanup mission, so the "eligible" bucket exists but
nothing can enter it. Nothing is written, no job state is changed,
nothing is saved, no event is published. Every figure is an estimate
built from logical file sizes, recomputed at each analysis.

The backup bytes of every job fall in exactly one of five buckets
(state-protected, retention decision pending, kept because the LoRA was
judged unsatisfactory, eligible, anomaly), so these five add up to the
total of the backup points.

The appraisal check is read-only and two-level: size and modification
time are compared first (a quick check that never proves the content);
the SHA-256 of the file is recomputed only for a job with a decision
whose size is equal and whose modification time differs.
"""

import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional

from src.infrastructure.storage.training_artifacts import (
    CATEGORY_BACKUP,
    CATEGORY_CACHE,
    CATEGORY_CONCEPT,
    CATEGORY_CONFIG,
    CATEGORY_FINAL_LORA,
    CATEGORY_LOGS,
    CATEGORY_UNCLASSIFIED,
    JobFolderSurvey,
    ScanCancelled,
    is_link_or_reparse_point,
    survey_folder_size,
    survey_job_folder,
)
from src.infrastructure.storage.file_fingerprint import FingerprintCancelled
from src.managers.lora_assessment import (
    ASSESSMENT_EVALUATING,
    ASSESSMENT_NONE,
    ASSESSMENT_UNSATISFACTORY,
    ASSESSMENT_VALIDATED,
    CHECK_MISSING,
    CHECK_NOT_ASSESSED,
    CHECK_UNVERIFIABLE,
    AssessmentCheck,
    check_assessment,
    normalise_status,
)
from src.managers.training_manager import (
    TRAINING_JOB_STATE_CANCELLED,
    TRAINING_JOB_STATE_FAILED,
    TRAINING_JOB_STATE_RUNNING,
    TRAINING_JOB_STATE_STARTING,
    TRAINING_JOB_STATE_SUCCEEDED,
    TRAINING_JOB_STATE_UNKNOWN,
)

BUCKET_STATE_PROTECTED = "state_protected"
BUCKET_RETENTION_PENDING = "retention_pending"
BUCKET_UNSATISFACTORY = "unsatisfactory"
# Never produced in this version: no rule makes a backup point eligible.
BUCKET_ELIGIBLE = "eligible"
BUCKET_ANOMALY = "anomaly"

STATE_PROTECTION_REASONS = {
    TRAINING_JOB_STATE_STARTING: "Entraînement actif",
    TRAINING_JOB_STATE_RUNNING: "Entraînement actif",
    TRAINING_JOB_STATE_UNKNOWN: "État inconnu (entraînement interrompu)",
    TRAINING_JOB_STATE_FAILED: "Entraînement échoué",
    TRAINING_JOB_STATE_CANCELLED: "Entraînement annulé",
}

_RETENTION_PENDING = "décision de conservation des points de reprise non prise"
REASON_RETENTION_NOT_ASSESSED = f"LoRA final non évalué ; {_RETENTION_PENDING}"
REASON_RETENTION_EVALUATING = f"Évaluation du LoRA final en cours ; {_RETENTION_PENDING}"
REASON_RETENTION_VALIDATED = (
    f"LoRA final validé par l'utilisateur ; {_RETENTION_PENDING} "
    "(une validation n'autorise aucun nettoyage)"
)
REASON_UNSATISFACTORY = (
    "LoRA final jugé insatisfaisant par l'utilisateur : points de reprise conservés "
    "(ils peuvent servir à reprendre ou poursuivre un entraînement)"
)
RETENTION_REASONS = {
    ASSESSMENT_NONE: REASON_RETENTION_NOT_ASSESSED,
    ASSESSMENT_EVALUATING: REASON_RETENTION_EVALUATING,
    ASSESSMENT_VALIDATED: REASON_RETENTION_VALIDATED,
}
REASON_FINAL_MISSING = "Entraînement réussi, mais LoRA final introuvable ou vide"
REASON_FINAL_ELSEWHERE = "Résultat final enregistré à un autre emplacement que celui attendu"
REASON_STATE_UNRECOGNIZED = "État de l'entraînement non reconnu"
REASON_INCOMPLETE_POINT = "Point de reprise incomplet"
REASON_ORPHAN = "Dossier absent du projet (propriété incertaine)"
REASON_UNSAFE_PATH = "Chemin non sûr (lien, jonction ou hors du dossier du projet) : non analysé"
REASON_SHARED_PATH = "Dossier partagé avec un autre entraînement : non analysé"
REASON_PARTIAL = "Relevé partiel (fichiers inaccessibles ou liens ignorés)"
REASON_MISSING_FOLDER = "Dossier de l'entraînement absent"


class NoProjectOpenError(Exception):
    """The analysis needs an open project."""


@dataclass
class JobArtifacts:
    training_id: str
    training_name: str
    job_id: str
    state: str
    created_at: float = 0.0
    ended_at: float = 0.0
    in_project: bool = True
    folder: str = ""
    analysed: bool = False
    final_lora_present: bool = False
    final_lora_size: int = 0
    imported: Optional[bool] = None
    # The user's appraisal of the final LoRA, as the Toolkit understands it
    # (never inferred), and what looking at the file again gave.
    assessment: str = ASSESSMENT_NONE
    assessment_at: float = 0.0
    assessment_check: str = CHECK_NOT_ASSESSED
    assessment_check_detail: str = ""
    # True when the content was verified although the date differs.
    assessment_date_differs: bool = False
    # True when the file was read again (SHA-256 recomputed) for this analysis.
    assessment_content_read: bool = False
    backup_count: int = 0
    backup_size: int = 0
    last_backup_size: int = 0
    incomplete_backup_count: int = 0
    incomplete_backup_size: int = 0
    cache_size: int = 0
    concept_size: int = 0
    logs_size: int = 0
    config_size: int = 0
    unclassified_size: int = 0
    total_size: int = 0
    bucket: str = BUCKET_ANOMALY
    bucket_size: int = 0
    reasons: List[str] = field(default_factory=list)
    anomalies: List[str] = field(default_factory=list)
    partial: bool = False

    @property
    def retention_pending(self) -> int:
        return self.bucket_size if self.bucket == BUCKET_RETENTION_PENDING else 0

    @property
    def unsatisfactory_protected(self) -> int:
        return self.bucket_size if self.bucket == BUCKET_UNSATISFACTORY else 0

    @property
    def eligible(self) -> int:
        return self.bucket_size if self.bucket == BUCKET_ELIGIBLE else 0

    @property
    def protected_backup_size(self) -> int:
        return self.backup_size - self.eligible


@dataclass
class TrainingArtifactsAnalysis:
    project_name: str
    project_root: str
    volume: str
    free_bytes: Optional[int]
    analysed_at: float
    jobs: List[JobArtifacts] = field(default_factory=list)
    training_count: int = 0
    training_level_size: int = 0
    notes: List[str] = field(default_factory=list)

    def _sum(self, attribute) -> int:
        return sum(getattr(job, attribute) for job in self.jobs)

    def _bucket(self, bucket) -> int:
        return sum(job.bucket_size for job in self.jobs if job.bucket == bucket) + (
            sum(job.incomplete_backup_size for job in self.jobs)
            if bucket == BUCKET_ANOMALY else 0
        )

    @property
    def backups_total(self) -> int:
        return self._sum("backup_size")

    @property
    def state_protected(self) -> int:
        return self._bucket(BUCKET_STATE_PROTECTED)

    @property
    def retention_pending(self) -> int:
        return self._bucket(BUCKET_RETENTION_PENDING)

    @property
    def unsatisfactory_protected(self) -> int:
        return self._bucket(BUCKET_UNSATISFACTORY)

    @property
    def eligible_now(self) -> int:
        return self._bucket(BUCKET_ELIGIBLE)

    @property
    def anomaly_backups(self) -> int:
        return self._bucket(BUCKET_ANOMALY)

    @property
    def anomaly_protected(self) -> int:
        return self.anomaly_backups + self._sum("unclassified_size")

    @property
    def other_intermediate(self) -> int:
        return self._sum("cache_size") + self._sum("concept_size") + self._sum("logs_size") + self.training_level_size

    @property
    def job_count(self) -> int:
        return len(self.jobs)

    @property
    def analysed_count(self) -> int:
        return sum(1 for job in self.jobs if job.analysed and not job.partial)

    @property
    def incomplete_count(self) -> int:
        return sum(1 for job in self.jobs if not job.analysed or job.partial)

    @property
    def partial(self) -> bool:
        return self.incomplete_count > 0


def _imported(job, lora_library_manager) -> Optional[bool]:
    if lora_library_manager is None:
        return None
    if not job.imported_lora_id:
        return False
    try:
        return lora_library_manager.get(job.imported_lora_id) is not None
    except Exception:
        return None


def _unsafe_components(training_root: Path, job_folder: Path) -> bool:
    """True when the job folder or a folder between it and training/ is a
    link or reparse point, or resolves outside training/."""
    current = job_folder
    while True:
        if is_link_or_reparse_point(current):
            return True
        if current == training_root or current.parent == current:
            break
        current = current.parent
    try:
        job_folder.resolve(strict=False).relative_to(training_root.resolve(strict=False))
    except ValueError:
        return True
    return False


def _fill_from_survey(job: JobArtifacts, survey: JobFolderSurvey) -> None:
    complete = [point for point in survey.backups if point.complete]
    incomplete = [point for point in survey.backups if not point.complete]
    job.backup_count = len(survey.backups)
    job.backup_size = survey.sizes[CATEGORY_BACKUP]
    job.last_backup_size = survey.backups[-1].size if survey.backups else 0
    job.incomplete_backup_count = len(incomplete)
    job.incomplete_backup_size = sum(point.size for point in incomplete)
    job.cache_size = survey.sizes[CATEGORY_CACHE]
    job.concept_size = survey.sizes[CATEGORY_CONCEPT]
    job.logs_size = survey.sizes[CATEGORY_LOGS]
    job.config_size = survey.sizes[CATEGORY_CONFIG]
    job.unclassified_size = survey.sizes[CATEGORY_UNCLASSIFIED]
    job.total_size = survey.total_size
    job.final_lora_present = bool(survey.final_lora_size)
    job.final_lora_size = survey.final_lora_size or 0
    job.partial = survey.partial
    job.bucket_size = sum(point.size for point in complete)
    if incomplete:
        job.anomalies.append(f"{len(incomplete)} {REASON_INCOMPLETE_POINT.lower()}(s)")
    if survey.unclassified_paths:
        job.anomalies.append(f"{len(survey.unclassified_paths)} fichier(s) de rôle inconnu")
    if survey.skipped_links:
        job.anomalies.append(f"{len(survey.skipped_links)} lien(s) ou jonction(s) ignoré(s)")
    if survey.errors:
        job.anomalies.append(f"{len(survey.errors)} erreur(s) d'accès : {survey.errors[0]}")
    if survey.unknown_identity_count:
        job.anomalies.append(
            f"{survey.unknown_identity_count} fichier(s) à liens multiples d'identité indéterminée"
        )


def _apply_assessment(item: JobArtifacts, job, file_path, analysed, should_cancel) -> None:
    """Copies the user's appraisal onto the analysed item and checks it
    against the file, read-only. A folder that was not analysed (unsafe,
    shared or missing) is never opened."""
    item.assessment = normalise_status(job.validation_status)
    if item.assessment == ASSESSMENT_NONE:
        return
    item.assessment_at = job.validation_at
    if not analysed:
        outcome = AssessmentCheck(CHECK_UNVERIFIABLE, "dossier de l'exécution non analysé")
    elif not item.final_lora_present:
        outcome = AssessmentCheck(CHECK_MISSING, "LoRA final introuvable ou vide")
    else:
        try:
            outcome = check_assessment(
                job, file_path, check_content=True, should_cancel=should_cancel
            )
        except FingerprintCancelled:
            raise ScanCancelled()
    item.assessment_check = outcome.result
    item.assessment_check_detail = outcome.detail
    item.assessment_date_differs = outcome.date_differs
    item.assessment_content_read = outcome.content_read


def _apply_policy(job: JobArtifacts, expected_output: str, final_output: str) -> None:
    if not job.in_project:
        job.bucket, job.reasons = BUCKET_ANOMALY, [REASON_ORPHAN]
    elif job.partial:
        job.bucket, job.reasons = BUCKET_ANOMALY, [REASON_PARTIAL]
    elif job.state in STATE_PROTECTION_REASONS:
        job.bucket, job.reasons = BUCKET_STATE_PROTECTED, [STATE_PROTECTION_REASONS[job.state]]
    elif job.state != TRAINING_JOB_STATE_SUCCEEDED:
        job.bucket, job.reasons = BUCKET_ANOMALY, [REASON_STATE_UNRECOGNIZED]
    elif not job.final_lora_present:
        job.bucket, job.reasons = BUCKET_ANOMALY, [REASON_FINAL_MISSING]
    elif final_output and Path(final_output) != Path(expected_output):
        job.bucket, job.reasons = BUCKET_ANOMALY, [REASON_FINAL_ELSEWHERE]
    elif job.assessment == ASSESSMENT_UNSATISFACTORY:
        job.bucket, job.reasons = BUCKET_UNSATISFACTORY, [REASON_UNSATISFACTORY]
    else:
        # Whatever the appraisal (none, being evaluated, validated), the
        # points stay protected: no rule makes them eligible yet.
        job.bucket, job.reasons = BUCKET_RETENTION_PENDING, [RETENTION_REASONS[job.assessment]]
    if job.incomplete_backup_count:
        job.reasons.append(REASON_INCOMPLETE_POINT)


def analyse_training_artifacts(
    workspace_manager,
    training_manager,
    lora_library_manager=None,
    should_cancel: Optional[Callable[[], bool]] = None,
    progress: Optional[Callable[[int, int], None]] = None,
    clock: Callable[[], float] = time.time,
) -> TrainingArtifactsAnalysis:
    """
    Analyses the open project. Raises NoProjectOpenError without one, and
    ScanCancelled (from the Infrastructure survey) when cancelled. Reads
    only; never writes, saves, publishes or changes a job state.
    """
    workspace = workspace_manager.current_workspace
    if workspace is None:
        raise NoProjectOpenError("Aucun projet ouvert.")

    root = Path(workspace.root)
    training_root = root / "training"
    try:
        free_bytes = shutil.disk_usage(root).free
    except OSError:
        free_bytes = None
    analysis = TrainingArtifactsAnalysis(
        project_name=workspace.name,
        project_root=str(root),
        volume=root.anchor or str(root),
        free_bytes=free_bytes,
        analysed_at=clock(),
    )
    if free_bytes is None:
        analysis.notes.append("Espace libre du disque indisponible.")

    trainings = list(training_manager.trainings)
    analysis.training_count = len(trainings)
    planned = [(training, job) for training in trainings for job in training.jobs]
    unsafe_root = is_link_or_reparse_point(training_root)
    if unsafe_root:
        analysis.notes.append("Le dossier training du projet est un lien ou une jonction : non analysé.")

    seen = set()
    known_folders = {}
    total_steps = len(planned) + 1
    for step, (training, job) in enumerate(planned):
        if progress is not None:
            progress(step, total_steps)
        paths = training_manager.job_paths(training.training_id, job.job_id)
        folder = Path(paths.config_snapshot_path).parent
        item = JobArtifacts(
            training_id=training.training_id,
            training_name=training.name,
            job_id=job.job_id,
            state=job.state,
            created_at=job.created_at,
            ended_at=job.ended_at,
            folder=str(folder),
            imported=_imported(job, lora_library_manager),
        )
        resolved = str(folder.resolve(strict=False)).lower()
        analysed = False
        if unsafe_root or _unsafe_components(training_root, folder):
            item.reasons = [REASON_UNSAFE_PATH]
            item.anomalies.append(REASON_UNSAFE_PATH)
        elif resolved in known_folders:
            item.reasons = [REASON_SHARED_PATH]
            item.anomalies.append(f"{REASON_SHARED_PATH} ({known_folders[resolved]})")
        else:
            known_folders[resolved] = job.job_id
            survey = survey_job_folder(folder, seen_identities=seen, should_cancel=should_cancel)
            if not survey.exists:
                item.reasons = [REASON_MISSING_FOLDER]
                item.anomalies.append(REASON_MISSING_FOLDER)
            else:
                item.analysed = True
                analysed = True
                _fill_from_survey(item, survey)
                _apply_assessment(
                    item, job, job.final_output_path or paths.expected_output_path,
                    analysed, should_cancel,
                )
                _apply_policy(item, paths.expected_output_path, job.final_output_path)
        if not analysed:
            _apply_assessment(item, job, "", False, should_cancel)
        analysis.jobs.append(item)

    # Concept snapshot of each training's last Prepare (protected, shown
    # with the other intermediate files), measured once per training.
    if not unsafe_root:
        for training in trainings:
            concept = training_root / training.training_id / "concept"
            if not _unsafe_components(training_root, concept.parent):
                size, _, _ = survey_folder_size(concept, seen_identities=seen, should_cancel=should_cancel)
                analysis.training_level_size += size
        _add_orphans(analysis, training_root, known_folders, seen, should_cancel)

    if progress is not None:
        progress(total_steps, total_steps)
    return analysis


def _add_orphans(analysis, training_root, known_folders, seen, should_cancel) -> None:
    """Job folders on disk that project.json does not list: measured for
    information, always protected (ownership uncertain)."""
    if not training_root.is_dir():
        return
    for training_folder in sorted(training_root.iterdir(), key=lambda path: path.name):
        if not training_folder.is_dir() or is_link_or_reparse_point(training_folder):
            continue
        jobs_folder = training_folder / "jobs"
        if not jobs_folder.is_dir() or is_link_or_reparse_point(jobs_folder):
            continue
        for folder in sorted(jobs_folder.iterdir(), key=lambda path: path.name):
            if not folder.is_dir():
                continue
            if str(folder.resolve(strict=False)).lower() in known_folders:
                continue
            item = JobArtifacts(
                training_id=training_folder.name,
                training_name="",
                job_id=folder.name,
                state="",
                in_project=False,
                folder=str(folder),
            )
            if is_link_or_reparse_point(folder):
                item.reasons = [REASON_UNSAFE_PATH]
                item.anomalies.append(REASON_UNSAFE_PATH)
            else:
                survey = survey_job_folder(folder, seen_identities=seen, should_cancel=should_cancel)
                item.analysed = True
                _fill_from_survey(item, survey)
                _apply_policy(item, "", "")
            analysis.jobs.append(item)
