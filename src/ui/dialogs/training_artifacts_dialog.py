"""
Read-only window: space taken by the intermediate files of the trainings
of the open project (EF-09, first step).

Strictly informative: it never deletes, moves or modifies anything and
offers no clean-up command. The analysis runs on a plain daemon
``threading.Thread`` (same choice as CaptionCheckWorker: a QThread
destroyed while running aborts the process), reports progress, can be
cancelled, and its result is applied only if it belongs to the latest
request and to the project that is still open -- a result computed for a
project that is no longer open is never shown as the current one's.
"""

import threading
import time
from typing import Callable, Optional

from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from src.infrastructure.storage.training_artifacts import ScanCancelled
from src.managers.lora_assessment import CHECK_CONTENT_VERIFIED
from src.managers.training_artifacts_analysis import (
    BUCKET_RETENTION_PENDING,
    BUCKET_STATE_PROTECTED,
    BUCKET_UNSATISFACTORY,
    NoProjectOpenError,
    analyse_training_artifacts,
)
from src.ui.lora_assessment_text import STATUS_LABELS, describe_appraisal

TITLE = "Espace occupé par les entraînements"
INFORMATIVE_NOTICE = (
    "Fenêtre informative : aucun fichier n'est supprimé, déplacé ni modifié. "
    "Les volumes sont des tailles logiques relevées au moment de l'analyse "
    "(1 Go = 1 milliard d'octets) ; ils ne garantissent pas l'espace qui serait "
    "réellement libéré. Tous les points de reprise restent conservés : l'appréciation "
    "d'un LoRA final (non évalué, évaluation en cours, validé, insatisfaisant) est une "
    "déclaration de l'utilisateur ; elle ne les rend pas éligibles au nettoyage, ne signifie "
    "ni « sauvegardé » ni « inutile pour reprendre un entraînement » et n'autorise aucune "
    "suppression. "
    "Si des fichiers sont modifiés pendant l'analyse, les résultats peuvent être "
    "inexacts. Ces modifications ne sont pas détectées."
)
ELIGIBLE_LABEL = "Points de reprise répondant aux critères de conservation :"
ELIGIBLE_NONE_NOTE = (
    "Aucune éligibilité au nettoyage n'est déterminée dans cette version. "
    "Tous les points de reprise restent conservés. "
    "Ce classement ne constitue pas une autorisation de suppression."
)
PROJECT_CHANGED_MESSAGE = (
    "Le projet ouvert a changé pendant l'analyse : ses résultats ont été ignorés. "
    "Cliquez sur « Actualiser »."
)
NO_PROJECT_MESSAGE = "Aucun projet ouvert : rien à analyser."

STATE_LABELS = {
    "starting": "Actif",
    "running": "Actif",
    "succeeded": "Réussi",
    "failed": "Échoué",
    "cancelled": "Annulé",
    "unknown": "Inconnu (interrompu)",
    "": "Hors projet",
}

COLUMNS = [
    "Entraînement",
    "Job",
    "État",
    "Créé le",
    "LoRA final",
    "Importé",
    "Appréciation du LoRA",
    "Points",
    "Taille des points",
    "Dernier point",
    "Total",
    "Décision de conservation non prise",
    "Éligible",
    "Protection",
]

PROTECTION_COLUMN = COLUMNS.index("Protection")
JOB_COLUMN = COLUMNS.index("Job")
APPRAISAL_COLUMN = COLUMNS.index("Appréciation du LoRA")

# Window size: a share of the screen's available area, capped, so the
# window fits small screens and Windows display scaling.
SCREEN_SHARE = 0.9
MAX_WINDOW_SIZE = QSize(1400, 950)
# Table / detail split of the splitter height, and their minimum heights
# (in text lines), each also capped to a share of the available height so
# they never push the window or its buttons off a small screen.
TABLE_STRETCH, DETAIL_STRETCH = 2, 1
TABLE_MIN_LINES, DETAIL_MIN_LINES = 5, 8
MIN_HEIGHT_SCREEN_SHARE = 0.12
# Width cap of the Protection and appraisal columns, in average characters;
# longer text is elided ("…") and stays readable in the tooltip and the
# detail.
PROTECTION_COLUMN_CHARS = 48
APPRAISAL_COLUMN_CHARS = 34

_LIVE_WORKERS = set()
_LIVE_LOCK = threading.Lock()


def initial_window_size(available: QSize) -> QSize:
    return QSize(
        min(MAX_WINDOW_SIZE.width(), int(available.width() * SCREEN_SHARE)),
        min(MAX_WINDOW_SIZE.height(), int(available.height() * SCREEN_SHARE)),
    )


def minimum_heights(line_height: int, available_height: int):
    """(table, detail) minimum heights: a few lines of text, never more
    than a small share of the available screen height."""
    cap = int(available_height * MIN_HEIGHT_SCREEN_SHARE)
    return (
        min((TABLE_MIN_LINES + 1) * line_height, cap),  # + the header row
        min(DETAIL_MIN_LINES * line_height, cap),
    )


def format_size(size) -> str:
    if size is None:
        return "indisponible"
    if size >= 1_000_000_000:
        return f"{size / 1_000_000_000:.2f} Go".replace(".", ",")
    if size >= 1_000_000:
        return f"{size / 1_000_000:.0f} Mo"
    if size >= 1_000:
        return f"{size / 1_000:.0f} ko"
    return f"{size} o"


def _format_time(timestamp) -> str:
    if not timestamp:
        return "non renseigné"
    return time.strftime("%d/%m/%Y %H:%M:%S", time.localtime(timestamp))


class _SortableItem(QTableWidgetItem):
    """Sorts on a hidden key (numbers sort as numbers)."""

    def __init__(self, text, key):
        super().__init__(text)
        self.setData(Qt.UserRole, key)
        self.setFlags(self.flags() & ~Qt.ItemIsEditable)

    def __lt__(self, other):
        mine, theirs = self.data(Qt.UserRole), other.data(Qt.UserRole)
        try:
            return mine < theirs
        except TypeError:
            return str(mine) < str(theirs)


class TrainingArtifactsWorker(QObject):
    """Runs one analysis off the Qt thread. Emits nothing once cancelled."""

    progressed = Signal(int, int, int)  # serial, done, total
    finished_with_result = Signal(int, object)  # serial, analysis
    failed = Signal(int, str)  # serial, message

    def __init__(self, analyse: Callable, serial: int):
        super().__init__(None)
        self._analyse = analyse
        self.serial = serial
        self._cancelled = threading.Event()
        self._thread = None

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def start(self) -> None:
        with _LIVE_LOCK:
            _LIVE_WORKERS.add(self)
        self._thread = threading.Thread(target=self._run, name="training-artifacts", daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        self._cancelled.set()

    def join(self, timeout=None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _emit(self, signal, *args) -> None:
        if self._cancelled.is_set():
            return
        try:
            signal.emit(*args)
        except RuntimeError:
            pass  # the receiving side no longer exists

    def _run(self) -> None:
        try:
            try:
                result = self._analyse(
                    self._cancelled.is_set,
                    lambda done, total: self._emit(self.progressed, self.serial, done, total),
                )
            except ScanCancelled:
                return
            except NoProjectOpenError:
                self._emit(self.failed, self.serial, NO_PROJECT_MESSAGE)
                return
            except Exception as exc:  # noqa: BLE001 — reported, never reassuring
                self._emit(self.failed, self.serial, f"Analyse impossible : {type(exc).__name__}: {exc}")
                return
            self._emit(self.finished_with_result, self.serial, result)
        finally:
            with _LIVE_LOCK:
                _LIVE_WORKERS.discard(self)


class TrainingArtifactsDialog(QDialog):
    """
    analyse: optional callable (should_cancel, progress) -> analysis, and
    project_key: optional callable returning the root of the open project
    (or None) -- both default to the real managers; tests inject doubles.
    """

    def __init__(
        self,
        workspace_manager=None,
        training_manager=None,
        lora_library_manager=None,
        parent=None,
        analyse: Optional[Callable] = None,
        project_key: Optional[Callable] = None,
        start: bool = True,
    ):
        super().__init__(parent)
        self.setWindowTitle(TITLE)
        screen = (parent.screen() if parent is not None else None) or QGuiApplication.primaryScreen()
        available = screen.availableGeometry().size() if screen is not None else QSize(1280, 720)
        self.resize(initial_window_size(available))

        if analyse is None:
            def analyse(should_cancel, progress):
                return analyse_training_artifacts(
                    workspace_manager, training_manager, lora_library_manager,
                    should_cancel=should_cancel, progress=progress,
                )
        if project_key is None:
            def project_key():
                workspace = workspace_manager.current_workspace if workspace_manager else None
                return str(workspace.root) if workspace is not None else None
        self._analyse = analyse
        self._project_key = project_key
        self._serial = 0
        self._worker = None
        self._requested_key = None
        self.analysis = None

        layout = QVBoxLayout(self)

        self.notice_label = QLabel(INFORMATIVE_NOTICE)
        self.notice_label.setWordWrap(True)
        self.notice_label.setStyleSheet("font-weight:bold;")
        layout.addWidget(self.notice_label)

        self.general_form = QFormLayout()
        self.project_label = QLabel("")
        self.location_label = QLabel("")
        self.location_label.setWordWrap(True)
        self.free_space_label = QLabel("")
        self.analysed_at_label = QLabel("")
        self.counts_label = QLabel("")
        # Long values wrap instead of widening the window past a small screen.
        for label in (self.project_label, self.free_space_label, self.analysed_at_label, self.counts_label):
            label.setWordWrap(True)
        self.general_form.addRow("Projet :", self.project_label)
        self.general_form.addRow("Emplacement :", self.location_label)
        self.general_form.addRow("Espace libre du disque :", self.free_space_label)
        self.general_form.addRow("Analyse du :", self.analysed_at_label)
        self.general_form.addRow("Entraînements :", self.counts_label)
        layout.addLayout(self.general_form)

        self.summary_form = QFormLayout()
        self.summary_labels = {}
        for key, label in (
            ("backups_total", "Points de reprise (total) :"),
            ("state_protected", "Protégés par l'état de l'entraînement :"),
            ("retention_pending", "Protégés, décision de conservation non prise :"),
            ("unsatisfactory_protected", "Protégés, LoRA jugé insatisfaisant :"),
            ("eligible_now", ELIGIBLE_LABEL),
            ("anomaly_protected", "Protégés pour anomalie ou rôle inconnu :"),
            ("other_intermediate", "Autres fichiers intermédiaires (hors points de reprise) :"),
        ):
            value = QLabel("")
            value.setWordWrap(True)
            self.summary_labels[key] = value
            self.summary_form.addRow(label, value)
        # On a narrow window a value goes under its label instead of
        # widening the window past the screen.
        for form in (self.general_form, self.summary_form):
            form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        layout.addLayout(self.summary_form)

        splitter = QSplitter(Qt.Vertical)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSortingEnabled(True)
        self.table.itemSelectionChanged.connect(self._show_detail)
        splitter.addWidget(self.table)
        self.detail_text = QPlainTextEdit()
        self.detail_text.setReadOnly(True)
        splitter.addWidget(self.detail_text)
        line_height = self.fontMetrics().lineSpacing() + 6
        table_min, detail_min = minimum_heights(line_height, available.height())
        self.table.setMinimumHeight(table_min)
        self.detail_text.setMinimumHeight(detail_min)
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, TABLE_STRETCH)
        splitter.setStretchFactor(1, DETAIL_STRETCH)
        splitter.setSizes([TABLE_STRETCH * 1000, DETAIL_STRETCH * 1000])
        self.splitter = splitter
        layout.addWidget(splitter, 1)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        buttons = QHBoxLayout()
        self.refresh_button = QPushButton("Actualiser")
        self.refresh_button.clicked.connect(self.refresh)
        self.cancel_button = QPushButton("Annuler l'analyse")
        self.cancel_button.clicked.connect(self.cancel_analysis)
        self.cancel_button.setEnabled(False)
        self.close_button = QPushButton("Fermer")
        self.close_button.clicked.connect(self.reject)
        buttons.addWidget(self.refresh_button)
        buttons.addWidget(self.cancel_button)
        buttons.addStretch()
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)

        if start:
            self.refresh()

    # --- analysis lifecycle ------------------------------------------------

    @property
    def running(self) -> bool:
        return self._worker is not None

    def refresh(self) -> None:
        self._stop_worker()
        self._serial += 1
        self._requested_key = self._project_key()
        if self._requested_key is None:
            self._clear_results()
            self.status_label.setText(NO_PROJECT_MESSAGE)
            return
        worker = TrainingArtifactsWorker(self._analyse, self._serial)
        worker.progressed.connect(self._on_progress)
        worker.finished_with_result.connect(self._on_finished)
        worker.failed.connect(self._on_failed)
        self._worker = worker
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(True)
        self.cancel_button.setEnabled(True)
        self.status_label.setText("Analyse en cours…")
        worker.start()

    def cancel_analysis(self) -> None:
        if self._worker is None:
            return
        self._stop_worker()
        self.status_label.setText("Analyse annulée : aucun résultat n'est affiché pour cette demande.")

    def _stop_worker(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            self._worker = None
        self.progress_bar.setVisible(False)
        self.cancel_button.setEnabled(False)

    def _on_progress(self, serial, done, total) -> None:
        if serial != self._serial or self._worker is None:
            return
        self.progress_bar.setRange(0, max(total, 1))
        self.progress_bar.setValue(done)

    def _on_failed(self, serial, message) -> None:
        if serial != self._serial:
            return
        self._worker = None
        self.progress_bar.setVisible(False)
        self.cancel_button.setEnabled(False)
        self._clear_results()
        self.status_label.setText(message)

    def _on_finished(self, serial, analysis) -> None:
        if serial != self._serial:
            return
        self._worker = None
        self.progress_bar.setVisible(False)
        self.cancel_button.setEnabled(False)
        current = self._project_key()
        if current is None or current != self._requested_key or analysis.project_root != current:
            self._clear_results()
            self.status_label.setText(PROJECT_CHANGED_MESSAGE)
            return
        self._show(analysis)

    def done(self, result) -> None:
        self._stop_worker()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._stop_worker()
        super().closeEvent(event)

    # --- presentation ------------------------------------------------------

    def _clear_results(self) -> None:
        self.analysis = None
        self.table.setRowCount(0)
        self.detail_text.clear()
        for label in (self.project_label, self.location_label, self.free_space_label,
                      self.analysed_at_label, self.counts_label, *self.summary_labels.values()):
            label.setText("")

    def _show(self, analysis) -> None:
        self.analysis = analysis
        self.project_label.setText(analysis.project_name)
        self.location_label.setText(analysis.project_root)
        self.free_space_label.setText(f"{format_size(analysis.free_bytes)} (disque {analysis.volume})")
        self.analysed_at_label.setText(
            f"{_format_time(analysis.analysed_at)} — résultat instantané ; cliquez sur « Actualiser » pour le refaire"
        )
        self.counts_label.setText(
            f"{analysis.training_count} entraînement(s), {analysis.job_count} exécution(s) : "
            f"{analysis.analysed_count} analysée(s) entièrement, {analysis.incomplete_count} incomplète(s) ou non analysable(s)"
        )
        values = {
            "backups_total": format_size(analysis.backups_total),
            "state_protected": format_size(analysis.state_protected),
            "retention_pending": format_size(analysis.retention_pending),
            "unsatisfactory_protected": (
                f"{format_size(analysis.unsatisfactory_protected)} "
                "(conservés : ils peuvent servir à reprendre ou poursuivre un entraînement)"
            ),
            "eligible_now": f"{format_size(analysis.eligible_now)} — {ELIGIBLE_NONE_NOTE}",
            "anomaly_protected": format_size(analysis.anomaly_protected),
            "other_intermediate": (
                f"{format_size(analysis.other_intermediate)} (caches, copies du dataset, journaux ; protégés)"
            ),
        }
        for key, text in values.items():
            self.summary_labels[key].setText(text)

        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(analysis.jobs))
        for row, job in enumerate(analysis.jobs):
            cells = [
                (job.training_name or job.training_id, (job.training_name or job.training_id).lower()),
                (job.job_id[:8], job.job_id),
                (STATE_LABELS.get(job.state, job.state), job.state),
                (_format_time(job.created_at), job.created_at),
                (format_size(job.final_lora_size) if job.final_lora_present else "absent",
                 job.final_lora_size if job.final_lora_present else -1),
                ({True: "oui", False: "non", None: "non vérifié"}[job.imported], str(job.imported)),
                (self._appraisal_text(job, short=True), self._appraisal_key(job)),
                (str(job.backup_count), job.backup_count),
                (format_size(job.backup_size), job.backup_size),
                (format_size(job.last_backup_size) if job.backup_count else "—", job.last_backup_size),
                (format_size(job.total_size), job.total_size),
                (format_size(job.retention_pending), job.retention_pending),
                (format_size(job.eligible), job.eligible),
                ("; ".join(job.reasons) or "—", "; ".join(job.reasons)),
            ]
            for column, (text, key) in enumerate(cells):
                item = _SortableItem(text, key)
                # Full text on hover: the complete job identifier and every
                # protection reason (also shown in the detail).
                item.setToolTip(
                    job.job_id if column == JOB_COLUMN
                    else self._appraisal_text(job, short=False) if column == APPRAISAL_COLUMN
                    else text
                )
                if column == 0:
                    item.setData(Qt.UserRole + 1, row)
                self.table.setItem(row, column, item)
        self.table.setSortingEnabled(True)
        self.table.resizeColumnsToContents()
        protection_cap = self.fontMetrics().averageCharWidth() * PROTECTION_COLUMN_CHARS
        if self.table.columnWidth(PROTECTION_COLUMN) > protection_cap:
            self.table.setColumnWidth(PROTECTION_COLUMN, protection_cap)
        appraisal_cap = self.fontMetrics().averageCharWidth() * APPRAISAL_COLUMN_CHARS
        if self.table.columnWidth(APPRAISAL_COLUMN) > appraisal_cap:
            self.table.setColumnWidth(APPRAISAL_COLUMN, appraisal_cap)

        status = "Analyse terminée."
        if analysis.partial:
            status = "Analyse terminée avec des résultats partiels (voir les anomalies)."
        if analysis.notes:
            status += " " + " ".join(analysis.notes)
        self.status_label.setText(status)

    def _appraisal_text(self, job, short: bool) -> str:
        verified_at = self.analysis.analysed_at if self.analysis is not None else None
        return describe_appraisal(
            job.assessment, job.assessment_at, job.assessment_check,
            detail=job.assessment_check_detail,
            verified_at=verified_at if job.assessment_check == CHECK_CONTENT_VERIFIED else None,
            short=short,
        )

    @staticmethod
    def _appraisal_key(job):
        """Sort key: undecided first, then by status, then by decision date."""
        order = list(STATUS_LABELS).index(job.assessment) if job.assessment in STATUS_LABELS else 0
        return f"{order}-{job.assessment_at:020.3f}"

    def _selected_job(self):
        if self.analysis is None:
            return None
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        item = self.table.item(rows[0].row(), 0)
        index = item.data(Qt.UserRole + 1) if item is not None else None
        return self.analysis.jobs[index] if index is not None else None

    def _show_detail(self) -> None:
        job = self._selected_job()
        if job is None:
            self.detail_text.clear()
            return
        bucket_text = {
            BUCKET_STATE_PROTECTED: "protégés (état de l'entraînement)",
            BUCKET_RETENTION_PENDING: "protégés, décision de conservation non prise",
            BUCKET_UNSATISFACTORY: (
                "protégés, LoRA jugé insatisfaisant (conservés : ils peuvent servir à reprendre "
                "ou poursuivre un entraînement)"
            ),
        }.get(job.bucket, "protégés (anomalie)")
        lines = [
            f"Entraînement : {job.training_name or job.training_id}",
            f"Exécution (job) : {job.job_id}",
            f"Dossier : {job.folder}",
            f"État : {STATE_LABELS.get(job.state, job.state)}",
            f"Créé le : {_format_time(job.created_at)} ; terminé le : {_format_time(job.ended_at)}",
            f"LoRA final : {'présent, ' + format_size(job.final_lora_size) if job.final_lora_present else 'absent'} — toujours protégé",
            f"Import dans la bibliothèque : {({True: 'oui', False: 'non', None: 'non vérifié'})[job.imported]} (une copie dans la bibliothèque n'est pas une sauvegarde)",
            f"Appréciation du LoRA final : {self._appraisal_text(job, short=False)} "
            "(déclaration de l'utilisateur ; elle ne rend aucun point éligible et n'autorise aucune suppression)",
            f"Points de reprise : {job.backup_count} ({format_size(job.backup_size)}), dont {job.incomplete_backup_count} incomplet(s) ; dernier point : {format_size(job.last_backup_size) if job.backup_count else '—'}",
            f"Points de reprise complets : {bucket_text}",
            f"Caches : {format_size(job.cache_size)} ; copie du dataset : {format_size(job.concept_size)} ; journaux : {format_size(job.logs_size)} ; configuration : {format_size(job.config_size)} ; rôle inconnu : {format_size(job.unclassified_size)}",
            f"Total relevé : {format_size(job.total_size)}",
            f"Raisons : {'; '.join(job.reasons) or '—'}",
            f"Anomalies : {'; '.join(job.anomalies) or 'aucune'}",
        ]
        self.detail_text.setPlainText("\n".join(lines))
