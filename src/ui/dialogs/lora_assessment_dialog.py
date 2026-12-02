"""
Window in which the user records, changes or withdraws their appraisal of
the final LoRA of a succeeded training job.

The appraisal is the user's own declaration. It is tied to the fingerprint
of the file it is made on, computed off the Qt thread (the file is read in
full), and it never changes the protection of any file: it does not mean
"saved", "useless to resume a training" or "deletion authorised".

Nothing is recorded unless every step succeeds:

* the fingerprint is computed from a stable read (see file_fingerprint);
  a changed file, an error or a cancellation gives no fingerprint;
* right before recording, the file is looked at again and must still have
  the size and date seen during the computation;
* the project is saved by TrainingManager in one operation that is rolled
  back if the save fails.

In every failure case the previous appraisal is left exactly as it was.
"""

import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSize
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
)

from src.infrastructure.storage.file_fingerprint import (
    FileState,
    FileUnreadableError,
    read_state,
    states_match,
)
from src.managers.lora_assessment import (
    ASSESSMENT_EVALUATING,
    ASSESSMENT_NONE,
    ASSESSMENT_UNSATISFACTORY,
    ASSESSMENT_VALIDATED,
    check_assessment,
    normalise_status,
)
from src.managers.training_manager import TrainingJobError
from src.managers.workspace_manager import WorkspaceManagerError
from src.ui.fingerprint_worker import FingerprintWorker
from src.ui.lora_assessment_text import (
    APPRAISAL_MEANING,
    STATUS_LABELS,
    describe_appraisal,
)

TITLE = "Appréciation du LoRA final"
COMPUTING_TEXT = "Calcul de l'empreinte du fichier en cours…"
WITHDRAW_TEXT = "Non évalué (retirer mon appréciation)"
CHANGED_BEFORE_RECORDING = (
    "Le fichier a changé depuis le calcul de son empreinte. Aucune décision n'a été "
    "enregistrée ; l'empreinte est recalculée."
)
# Initial width: a share of the screen's available width, capped, so the
# window fits small screens and Windows display scaling (a long unbroken
# path would otherwise make it far wider than the screen).
SCREEN_SHARE = 0.9
PREFERRED_WIDTH = 640
RADIO_TEXTS = {
    ASSESSMENT_NONE: WITHDRAW_TEXT,
    ASSESSMENT_EVALUATING: STATUS_LABELS[ASSESSMENT_EVALUATING],
    ASSESSMENT_VALIDATED: STATUS_LABELS[ASSESSMENT_VALIDATED],
    ASSESSMENT_UNSATISFACTORY: STATUS_LABELS[ASSESSMENT_UNSATISFACTORY],
}


def initial_width(available: QSize) -> int:
    return min(PREFERRED_WIDTH, int(available.width() * SCREEN_SHARE))


def format_octets(size: int) -> str:
    """198020960 -> "198 020 960 octets" (thousands grouped by spaces)."""
    return f"{size:,}".replace(",", " ") + " octets"


def _format_mtime(mtime_ns: int) -> str:
    return time.strftime("%d/%m/%Y %H:%M:%S", time.localtime(mtime_ns / 1_000_000_000))


class LoraAssessmentDialog(QDialog):
    def __init__(self, training_manager, workspace_manager, job, parent=None, start: bool = True):
        super().__init__(parent)
        self.setWindowTitle(TITLE)
        self.training_manager = training_manager
        self.workspace_manager = workspace_manager
        self.job = job
        self._path = job.final_output_path
        self._fingerprint = None
        self._worker: Optional[FingerprintWorker] = None
        self._serial = 0
        self._computing = False
        self._project_key = self._current_project_key()

        layout = QVBoxLayout(self)

        self.file_label = QLabel(
            f"Fichier : {Path(self._path).name or '—'} (exécution {job.job_id[:8]})"
        )
        self.file_label.setToolTip(self._path)
        self.file_label.setWordWrap(True)
        layout.addWidget(self.file_label)

        self.current_label = QLabel("")
        self.current_label.setWordWrap(True)
        layout.addWidget(self.current_label)

        self.meaning_label = QLabel(APPRAISAL_MEANING)
        self.meaning_label.setWordWrap(True)
        layout.addWidget(self.meaning_label)

        self.progress_label = QLabel(COMPUTING_TEXT)
        self.progress_label.setWordWrap(True)
        layout.addWidget(self.progress_label)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)  # unknown duration: never a promised time
        layout.addWidget(self.progress_bar)
        self.cancel_compute_button = QPushButton("Annuler le calcul")
        self.cancel_compute_button.clicked.connect(self.cancel_computation)
        layout.addWidget(self.cancel_compute_button)

        self.fingerprint_label = QLabel("")
        self.fingerprint_label.setWordWrap(True)
        layout.addWidget(self.fingerprint_label)

        self.radios = {}
        self.radio_group = QButtonGroup(self)
        for status in (ASSESSMENT_NONE, ASSESSMENT_EVALUATING, ASSESSMENT_VALIDATED, ASSESSMENT_UNSATISFACTORY):
            radio = QRadioButton(RADIO_TEXTS[status])
            self.radios[status] = radio
            self.radio_group.addButton(radio)
            radio.toggled.connect(self._refresh_state)
            layout.addWidget(radio)

        self.recap_label = QLabel("")
        self.recap_label.setWordWrap(True)
        layout.addWidget(self.recap_label)

        self.error_label = QLabel("")
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet("color: #b00020;")
        layout.addWidget(self.error_label)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.confirm_button = QPushButton("Confirmer l'appréciation")
        self.confirm_button.clicked.connect(self.confirm)
        buttons.addWidget(self.confirm_button)
        self.close_button = QPushButton("Annuler")
        self.close_button.clicked.connect(self.reject)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)

        screen = (parent.screen() if parent is not None else None) or QGuiApplication.primaryScreen()
        available = screen.availableGeometry().size() if screen is not None else QSize(1280, 720)
        self.resize(initial_width(available), 10)

        self.radios[self.recorded_status].setChecked(True)
        self._refresh_current_label()
        if start and self._can_compute():
            self._start_computation()
        else:
            self._refresh_state()

    # --- what is recorded now ---------------------------------------------

    @property
    def recorded_status(self) -> str:
        return normalise_status(self.job.validation_status)

    def _has_decision(self) -> bool:
        return self.recorded_status != ASSESSMENT_NONE

    def _recorded_fingerprint_matches(self) -> bool:
        fp = self._fingerprint
        return (
            fp is not None
            and self.job.validated_file_size == fp.size
            and self.job.validated_file_mtime_ns == fp.mtime_ns
            and self.job.validated_file_sha256 == fp.sha256
        )

    def _refresh_current_label(self) -> None:
        check = check_assessment(self.job, self._path, check_content=False)
        self.current_label.setText(
            "Appréciation enregistrée : "
            + describe_appraisal(self.job.validation_status, self.job.validation_at, check.result, check.detail)
        )

    def _current_project_key(self):
        workspace = getattr(self.workspace_manager, "current_workspace", None)
        return str(workspace.root) if workspace is not None else None

    def _can_compute(self) -> bool:
        return bool(self._path)

    # --- fingerprint -------------------------------------------------------

    def _start_computation(self) -> None:
        self._stop_worker()
        self._serial += 1
        self._fingerprint = None
        self._computing = True
        self.error_label.setText("")
        self.fingerprint_label.setText("")
        worker = FingerprintWorker(self._path, self._serial)
        worker.finished_with_result.connect(self._on_result)
        worker.failed.connect(self._on_failed)
        self._worker = worker
        self._refresh_state()
        worker.start()

    def _stop_worker(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            self._worker = None

    def cancel_computation(self) -> None:
        """Cancels the running computation: no fingerprint, no decision."""
        if not self._computing:
            return
        self._stop_worker()
        self._computing = False
        self._fingerprint = None
        self.error_label.setText(
            "Calcul annulé : aucune décision ne peut être enregistrée sans empreinte "
            "(vous pouvez seulement retirer votre appréciation)."
        )
        self._refresh_state()

    def _result_is_current(self, serial: int) -> bool:
        return (
            serial == self._serial
            and self._worker is not None
            and self._current_project_key() == self._project_key
        )

    def _on_result(self, serial: int, fingerprint) -> None:
        if not self._result_is_current(serial):
            return
        self._computing = False
        self._fingerprint = fingerprint
        short = fingerprint.sha256[:16] + "…"
        self.fingerprint_label.setText(
            f"Fichier évalué : {format_octets(fingerprint.size)}"
            f", modifié le {_format_mtime(fingerprint.mtime_ns)}, SHA-256 {short}"
        )
        self.fingerprint_label.setToolTip(f"SHA-256 complet : {fingerprint.sha256}")
        self._refresh_state()

    def _on_failed(self, serial: int, message: str) -> None:
        if not self._result_is_current(serial):
            return
        self._computing = False
        self._fingerprint = None
        self.error_label.setText(
            f"L'empreinte du fichier n'a pas pu être calculée : {message}. Aucune décision "
            "ne peut être enregistrée (vous pouvez seulement retirer votre appréciation)."
        )
        self._refresh_state()

    # --- state of the controls ---------------------------------------------

    def selected_status(self) -> str:
        for status, radio in self.radios.items():
            if radio.isChecked():
                return status
        return self.recorded_status

    def _refresh_state(self, *_args) -> None:
        computing = self._computing
        self.progress_label.setVisible(computing)
        self.progress_bar.setVisible(computing)
        self.cancel_compute_button.setVisible(computing)

        can_record = self._fingerprint is not None and not computing
        for status, radio in self.radios.items():
            if status == ASSESSMENT_NONE:
                radio.setEnabled(not computing)
            else:
                radio.setEnabled(can_record)

        selected = self.selected_status()
        if selected == ASSESSMENT_NONE:
            enabled = self._has_decision() and not computing
            self.recap_label.setText(
                "Vous allez retirer votre appréciation : le LoRA redeviendra « Non évalué » "
                "(aucun historique n'est conservé)."
                if self._has_decision() else "Aucune appréciation n'est enregistrée."
            )
        else:
            enabled = can_record and (
                selected != self.recorded_status or not self._recorded_fingerprint_matches()
            )
            if self._fingerprint is not None:
                self.recap_label.setText(
                    f"Vous allez enregistrer « {STATUS_LABELS[selected]} » pour ce fichier "
                    f"({format_octets(self._fingerprint.size)}, "
                    f"SHA-256 {self._fingerprint.sha256[:12]}…). " + APPRAISAL_MEANING
                )
            else:
                self.recap_label.setText("")
        self.confirm_button.setEnabled(enabled)

    # --- recording ---------------------------------------------------------

    def confirm(self) -> None:
        """Records the selected appraisal, or leaves everything unchanged and
        says why."""
        if self._computing:
            return
        if self._current_project_key() != self._project_key:
            self.error_label.setText(
                "Le projet ouvert a changé : aucune décision n'a été enregistrée."
            )
            return
        selected = self.selected_status()
        try:
            if selected == ASSESSMENT_NONE:
                self.training_manager.clear_job_validation(self.job.job_id)
            else:
                fingerprint = self._fingerprint
                if fingerprint is None:
                    return
                try:
                    now = read_state(self._path)
                except FileUnreadableError as exc:
                    self.error_label.setText(
                        f"Le fichier n'est plus lisible ({exc}). Aucune décision n'a été enregistrée."
                    )
                    return
                if not states_match(FileState(fingerprint.size, fingerprint.mtime_ns), now):
                    self.error_label.setText(CHANGED_BEFORE_RECORDING)
                    self._start_computation()
                    self.error_label.setText(CHANGED_BEFORE_RECORDING)
                    return
                self.training_manager.set_job_validation(self.job.job_id, selected, fingerprint)
        except (WorkspaceManagerError, TrainingJobError) as exc:
            self.error_label.setText(
                f"La décision n'a pas pu être enregistrée : {exc}. "
                "L'appréciation précédente est conservée."
            )
            return
        self.accept()

    # --- closing ------------------------------------------------------------

    def done(self, result: int) -> None:
        self._stop_worker()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._stop_worker()
        super().closeEvent(event)
