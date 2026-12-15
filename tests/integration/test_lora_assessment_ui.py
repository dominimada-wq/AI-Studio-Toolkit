"""
Mission 192: the appraisal of a job's final LoRA in the windows.

Three things are exercised on real widgets (offscreen), real managers and
temporary projects:

* the Training page: the appraisal button, the job list line (quick check
  only, never a read of the file), the refresh after a decision and the
  selection kept by job id -- on the page's own action and on the project
  save event that MainWindow wires to ``update_trainings``;
* the appraisal window: the fingerprint is computed off the Qt thread; a
  changed file, an error, a cancellation, a failed save or a changed
  project record nothing and leave the previous decision intact;
* the training artifacts window (Mission 191): the appraisal shown next to
  each job, "identique" only for a verified SHA-256, and every backup point
  still protected (the eligible line stays at zero).

No MainWindow, no engine, no generation, no training, no network. The
decisions are recorded in temporary copies, never in a real project.
"""

import os
import shutil
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QPushButton

from src.core.event_bus import EventBus
from src.domain.image import Image
from src.infrastructure.storage.file_fingerprint import (
    FileChangedError,
    compute_fingerprint,
)
from src.managers import lora_assessment
from src.managers.application_settings_manager import ApplicationSettingsManager
from src.managers.character_manager import CharacterManager
from src.managers.dataset_manager import DatasetManager
from src.managers.lora_assessment import (
    ASSESSMENT_EVALUATING,
    ASSESSMENT_NONE,
    ASSESSMENT_UNSATISFACTORY,
    ASSESSMENT_VALIDATED,
)
from src.managers.lora_library_manager import LoRALibraryManager
from src.managers.training_manager import (
    TRAINING_ARCHITECTURE_SD15,
    TRAINING_JOB_STATE_FAILED,
    TRAINING_JOB_STATE_SUCCEEDED,
    TrainingManager,
)
from src.managers.workspace_lifecycle import create_workspace_with_default_character
from src.managers.workspace_manager import WORKSPACE_SAVED, WorkspaceManager, WorkspaceManagerError
from src.ui import fingerprint_worker
from src.ui.dialogs import lora_assessment_dialog as assessment_module
from src.ui.dialogs.lora_assessment_dialog import (
    CHANGED_BEFORE_RECORDING,
    LoraAssessmentDialog,
)
from src.ui.dialogs.training_artifacts_dialog import (
    APPRAISAL_COLUMN,
    ELIGIBLE_NONE_NOTE,
)
from src.ui.lora_assessment_text import APPRAISAL_MEANING
from src.ui.pages.training_page import TrainingPage
from tests.integration.test_training_artifacts_dialog import _DialogTest, wait_until

_app = QApplication.instance() or QApplication([])

LORA_BYTES = bytes(range(256)) * 20
LATER_NS = 10_000_000_000


def no_live_fingerprint_worker():
    return fingerprint_worker.live_worker_count() == 0


class _PageCase(unittest.TestCase):

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "Project"
        library_root = Path(self.tmp_dir) / "Library"
        library_root.mkdir(parents=True, exist_ok=True)

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.character_manager = CharacterManager(self.workspace_manager, event_bus=self.event_bus)
        self.dataset_manager = DatasetManager(
            self.character_manager, self.workspace_manager, event_bus=self.event_bus
        )
        self.training_manager = TrainingManager(
            self.character_manager, self.workspace_manager, event_bus=self.event_bus
        )
        self.lora_library_manager = LoRALibraryManager(
            storage_directory=Path(self.tmp_dir) / "lora_library_registry", event_bus=self.event_bus
        )
        self.application_settings_manager = ApplicationSettingsManager(
            storage_directory=Path(self.tmp_dir) / "app_settings"
        )
        self.application_settings_manager.update(lora_library_path=str(library_root))

        create_workspace_with_default_character(self.workspace_manager, self.character_manager, self.folder)
        self.dataset = self.dataset_manager.create("Portraits")
        source_dir = Path(self.tmp_dir) / "Source"
        source_dir.mkdir(parents=True, exist_ok=True)
        image_path = source_dir / "a.png"
        image_path.write_bytes(b"fake-png-bytes")
        self.dataset.images = [Image(image_id=str(image_path), file_path=str(image_path))]
        self.training = self.training_manager.create("Session 1", self.dataset.dataset_id)
        self.training_manager.select(self.training.training_id)
        self.training_manager.update(
            base_model_source="models/v1-5-pruned.safetensors",
            architecture=TRAINING_ARCHITECTURE_SD15,
            resolution=512,
        )
        self.training_manager.prepare_onetrainer_config(self.training.training_id)

        self.page = TrainingPage(
            self.training_manager, self.dataset_manager, self.workspace_manager,
            self.application_settings_manager, self.lora_library_manager,
        )
        # Same wiring as MainWindow (WORKSPACE_SAVED -> update_trainings).
        self.event_bus.subscribe(WORKSPACE_SAVED, self.page.update_trainings)
        self.page.update_trainings()
        self.addCleanup(self._close_page)
        self.dialogs = []
        self.addCleanup(self._close_dialogs)

    def _close_page(self):
        self.page.deleteLater()
        QApplication.processEvents()

    def _close_dialogs(self):
        for dialog in self.dialogs:
            dialog.reject()
            dialog.deleteLater()
        QApplication.processEvents()
        self.assertTrue(wait_until(no_live_fingerprint_worker), "a fingerprint worker is still alive")

    def _job(self, state=TRAINING_JOB_STATE_SUCCEEDED, file=True, content=LORA_BYTES):
        job = self.training_manager.create_job(self.training.training_id)
        if file:
            output = Path(job.expected_output_path)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(content)
        self.training_manager.update_job_state(
            job.job_id, state, final_output_path=job.expected_output_path if file else ""
        )
        self.page.update_trainings()
        return job

    def _select(self, job_id):
        for i in range(self.page.jobs_list.count()):
            item = self.page.jobs_list.item(i)
            if item.data(Qt.UserRole) == job_id:
                self.page.jobs_list.setCurrentItem(item)
                return
        self.fail(f"no row for {job_id!r}")

    def _row(self, job_id):
        for i in range(self.page.jobs_list.count()):
            item = self.page.jobs_list.item(i)
            if item.data(Qt.UserRole) == job_id:
                return item.text()
        self.fail(f"no row for {job_id!r}")

    def _current_id(self):
        item = self.page.jobs_list.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def _dialog(self, job, **kwargs):
        dialog = LoraAssessmentDialog(
            self.training_manager, self.workspace_manager, job, **kwargs
        )
        self.dialogs.append(dialog)
        return dialog

    def _record(self, job, status=ASSESSMENT_VALIDATED, at=1_700_000_000.0):
        fingerprint = compute_fingerprint(job.final_output_path)
        self.training_manager.set_job_validation(job.job_id, status, fingerprint, at=at)
        return fingerprint

    @staticmethod
    def _recorded(job):
        return (job.validation_status, job.validation_at, job.validated_file_size,
                job.validated_file_mtime_ns, job.validated_file_sha256)


class TrainingPageTest(_PageCase):

    def test_the_button_follows_the_selected_job(self):
        self.assertFalse(self.page.assess_lora_button.isEnabled())  # nothing selected
        failed = self._job(state=TRAINING_JOB_STATE_FAILED, file=False)
        nofile = self._job(file=False)
        ok = self._job()
        for job, expected in ((failed, False), (nofile, False), (ok, True)):
            with self.subTest(job=job.job_id):
                self._select(job.job_id)
                self.assertEqual(self.page.assess_lora_button.isEnabled(), expected)

    def test_a_decision_can_be_withdrawn_even_when_the_file_is_gone(self):
        job = self._job()
        self._record(job)
        os.remove(job.final_output_path)
        self.page.update_trainings()
        self._select(job.job_id)
        self.assertTrue(self.page.assess_lora_button.isEnabled())

    def test_the_label_of_the_button_says_it_is_an_appraisal(self):
        self.assertEqual(self.page.assess_lora_button.text(), "Apprécier le LoRA final…")

    def test_a_job_never_judged_reads_not_assessed_and_the_line_still_ends_with_the_import_state(self):
        job = self._job()
        row = self._row(job.job_id)
        self.assertIn("Non évalué", row)
        self.assertTrue(row.endswith("importable"), row)

    @staticmethod
    def _date(job):
        return datetime.fromtimestamp(job.created_at).strftime("%Y-%m-%d %H:%M")

    def test_the_line_shows_the_short_job_identifier_after_the_date(self):
        job = self._job()
        self.assertEqual(
            self._row(job.job_id),
            f"{self._date(job)} — {job.job_id[:8]} — succeeded — Non évalué — importable",
        )

    def test_jobs_that_did_not_succeed_are_told_apart_by_their_identifier(self):
        first = self._job(state=TRAINING_JOB_STATE_FAILED, file=False)
        second = self._job(state=TRAINING_JOB_STATE_FAILED, file=False)
        self.assertNotEqual(first.job_id[:8], second.job_id[:8])
        for job in (first, second):
            with self.subTest(job=job.job_id):
                self.assertEqual(
                    self._row(job.job_id), f"{self._date(job)} — {job.job_id[:8]} — failed"
                )

    def test_an_empty_or_non_text_identifier_is_left_out_and_the_list_still_builds(self):
        job = self._job()
        for value in ("", None, 42):
            with self.subTest(job_id=value):
                job.job_id = value
                self.page.update_trainings()
                self.assertEqual(self.page.jobs_list.count(), 1)
                self.assertEqual(
                    self.page.jobs_list.item(0).text(),
                    f"{self._date(job)} — succeeded — Non évalué — importable",
                )

    def test_a_stored_state_that_is_not_text_is_shown_as_before_and_the_list_still_builds(self):
        job = self._job(state=TRAINING_JOB_STATE_FAILED, file=False)
        for value in (None, 42, ["failed"]):
            with self.subTest(state=value):
                job.state = value
                self.page.update_trainings()
                self.assertEqual(self.page.jobs_list.count(), 1)
                self.assertEqual(
                    self.page.jobs_list.item(0).text(),
                    f"{self._date(job)} — {job.job_id[:8]} — {value}",
                )

    def test_the_list_shows_the_quick_check_and_never_says_identical(self):
        job = self._job()
        self._record(job)
        self.page.update_trainings()

        row = self._row(job.job_id)

        self.assertIn("Validé le", row)
        self.assertIn("contrôle rapide", row)
        self.assertNotIn("identique", row)
        self.assertTrue(row.endswith("importable"), row)

    def test_the_list_never_reads_the_file(self):
        job = self._job()
        info = os.stat(job.final_output_path)
        self._record(job)
        os.utime(job.final_output_path, ns=(info.st_atime_ns, info.st_mtime_ns + LATER_NS))
        with patch.object(lora_assessment, "compute_fingerprint",
                          side_effect=AssertionError("the list must not read the file")):
            self.page.update_trainings()
        row = self._row(job.job_id)
        self.assertIn("date différente", row)
        self.assertNotIn("identique", row)

    def test_a_changed_file_is_flagged_in_the_list_and_the_decision_is_kept(self):
        job = self._job()
        self._record(job)
        Path(job.final_output_path).write_bytes(LORA_BYTES + b"more")
        self.page.update_trainings()

        self.assertIn("Validé le", self._row(job.job_id))
        self.assertIn("fichier modifié", self._row(job.job_id))
        self.assertEqual(job.validation_status, ASSESSMENT_VALIDATED)

    def test_a_missing_file_does_not_repeat_itself_in_the_line(self):
        job = self._job()
        self._record(job)
        os.remove(job.final_output_path)
        self.page.update_trainings()

        row = self._row(job.job_id)

        self.assertIn("Validé le", row)
        self.assertEqual(row.count("introuvable"), 1, row)

    def test_a_decision_made_elsewhere_refreshes_the_page_and_keeps_the_selection(self):
        first = self._job()
        second = self._job()
        self._select(second.job_id)

        self._record(first, ASSESSMENT_UNSATISFACTORY)  # save event -> update_trainings

        self.assertIn("Insatisfaisant le", self._row(first.job_id))
        self.assertEqual(self._current_id(), second.job_id)
        self.assertTrue(self.page.assess_lora_button.isEnabled())

    def test_a_decision_through_the_window_updates_the_row_and_keeps_the_selection(self):
        first = self._job()
        second = self._job()
        self._select(first.job_id)

        def drive(dialog):
            self.assertTrue(wait_until(lambda: dialog._fingerprint is not None))
            dialog.radios[ASSESSMENT_VALIDATED].setChecked(True)
            self.assertTrue(dialog.confirm_button.isEnabled())
            dialog.confirm_button.click()
            return dialog.result()

        with patch.object(LoraAssessmentDialog, "exec", drive):
            self.page.assess_selected_job()

        self.assertEqual(first.validation_status, ASSESSMENT_VALIDATED)
        self.assertIn("Validé le", self._row(first.job_id))
        self.assertIn("Non évalué", self._row(second.job_id))
        self.assertEqual(self._current_id(), first.job_id)
        self.assertTrue(wait_until(no_live_fingerprint_worker))

    def test_cancelling_the_window_records_nothing_and_leaves_the_row_alone(self):
        job = self._job()
        self._select(job.job_id)
        before = self._row(job.job_id)

        with patch.object(LoraAssessmentDialog, "exec", lambda dialog: dialog.reject()):
            self.page.assess_selected_job()

        self.assertEqual(self._recorded(job), (ASSESSMENT_NONE, 0.0, 0, 0, ""))
        self.assertEqual(self._row(job.job_id), before)
        self.assertEqual(self._current_id(), job.job_id)

    def test_nothing_happens_when_no_job_can_be_appraised(self):
        failed = self._job(state=TRAINING_JOB_STATE_FAILED, file=False)
        self._select(failed.job_id)
        with patch.object(LoraAssessmentDialog, "exec", side_effect=AssertionError("no window")):
            self.page.assess_selected_job()


class AppraisalWindowTest(_PageCase):

    def _ready(self, job, **kwargs):
        dialog = self._dialog(job, **kwargs)
        self.assertTrue(wait_until(lambda: dialog._fingerprint is not None))
        return dialog

    def test_the_fingerprint_is_computed_off_the_interface_and_nothing_is_decided_meanwhile(self):
        job = self._job()
        gate = threading.Event()
        real = fingerprint_worker.compute_fingerprint

        def slow(path, should_cancel=None, **kwargs):
            gate.wait(10)
            return real(path, should_cancel=should_cancel, **kwargs)

        with patch.object(fingerprint_worker, "compute_fingerprint", side_effect=slow):
            dialog = self._dialog(job)
            QApplication.processEvents()
            self.assertTrue(dialog._computing)
            self.assertTrue(dialog.cancel_compute_button.isVisibleTo(dialog))
            self.assertFalse(dialog.confirm_button.isEnabled())
            for status in (ASSESSMENT_EVALUATING, ASSESSMENT_VALIDATED, ASSESSMENT_UNSATISFACTORY):
                self.assertFalse(dialog.radios[status].isEnabled(), status)
            gate.set()
            self.assertTrue(wait_until(lambda: dialog._fingerprint is not None))
        self.assertFalse(dialog._computing)
        self.assertTrue(dialog.radios[ASSESSMENT_VALIDATED].isEnabled())
        self.assertEqual(self._recorded(job), (ASSESSMENT_NONE, 0.0, 0, 0, ""))

    def test_the_window_fits_a_small_screen_and_never_shows_a_long_path_inline(self):
        # The initial width is a capped share of the available width.
        from PySide6.QtCore import QSize
        self.assertEqual(assessment_module.initial_width(QSize(1920, 1040)), 640)
        self.assertEqual(assessment_module.initial_width(QSize(800, 600)), 640)
        self.assertEqual(assessment_module.initial_width(QSize(500, 400)), 450)

        job = self._job()
        dialog = self._dialog(job)
        dialog.show()
        QApplication.processEvents()
        screen = dialog.screen().availableGeometry().size()
        # A long unbroken path would force a window wider than the screen:
        # only the file name is shown, the full path is on hover.
        self.assertNotIn(str(self.folder), dialog.file_label.text())
        self.assertEqual(dialog.file_label.toolTip(), job.final_output_path)
        self.assertLessEqual(dialog.width(), screen.width())
        self.assertLessEqual(dialog.height(), screen.height())
        self.assertLessEqual(dialog.minimumSizeHint().width(), screen.width())
        self.assertLessEqual(dialog.minimumSizeHint().width(), 700)
        for button in (dialog.confirm_button, dialog.close_button):
            self.assertTrue(dialog.rect().contains(button.geometry()), button.text())

    def test_the_recap_keeps_its_comma_and_groups_the_size_by_thousands(self):
        self.assertEqual(assessment_module.format_octets(198020960), "198 020 960 octets")
        self.assertEqual(assessment_module.format_octets(7), "7 octets")
        job = self._job()
        dialog = self._ready(job)
        dialog.radios[ASSESSMENT_VALIDATED].setChecked(True)
        recap = dialog.recap_label.text()
        size = f"{len(LORA_BYTES):,}".replace(",", " ")
        # "(<size> octets, SHA-256 xxxxxxxxxxxx…)": one comma, one space.
        self.assertIn(f"({size} octets, SHA-256 {dialog._fingerprint.sha256[:12]}…)", recap)
        self.assertNotIn("octets  ", recap)
        self.assertIn(f"Fichier évalué : {size} octets, modifié le", dialog.fingerprint_label.text())

    def test_the_meaning_of_an_appraisal_is_always_visible_and_there_is_no_deletion(self):
        dialog = self._dialog(self._job())
        self.assertEqual(dialog.meaning_label.text(), APPRAISAL_MEANING)
        for phrase in ("sauvegardé", "inutile pour reprendre un entraînement", "suppression autorisée"):
            self.assertIn(phrase, APPRAISAL_MEANING)
        labels = [b.text() for b in dialog.findChildren(QPushButton)]
        self.assertEqual(labels, ["Annuler le calcul", "Confirmer l'appréciation", "Annuler"])

    def test_validating_records_status_date_and_fingerprint(self):
        job = self._job()
        dialog = self._ready(job)
        dialog.radios[ASSESSMENT_VALIDATED].setChecked(True)
        self.assertTrue(dialog.confirm_button.isEnabled())

        before = time.time()
        dialog.confirm_button.click()

        fingerprint = compute_fingerprint(job.final_output_path)
        self.assertEqual(dialog.result(), QDialog.Accepted)
        self.assertEqual(job.validation_status, ASSESSMENT_VALIDATED)
        self.assertGreaterEqual(job.validation_at, before)
        self.assertEqual(
            (job.validated_file_size, job.validated_file_mtime_ns, job.validated_file_sha256),
            (fingerprint.size, fingerprint.mtime_ns, fingerprint.sha256),
        )
        # An appraisal changes nothing else about the job or its file.
        self.assertEqual(job.state, TRAINING_JOB_STATE_SUCCEEDED)
        self.assertEqual(Path(job.final_output_path).read_bytes(), LORA_BYTES)

    def test_the_same_decision_on_the_same_file_cannot_be_confirmed_again(self):
        job = self._job()
        self._record(job)
        dialog = self._ready(job)
        self.assertTrue(dialog.radios[ASSESSMENT_VALIDATED].isChecked())
        self.assertFalse(dialog.confirm_button.isEnabled())

    def test_a_decision_can_be_renewed_when_the_file_changed(self):
        job = self._job()
        self._record(job)
        Path(job.final_output_path).write_bytes(LORA_BYTES[::-1])
        dialog = self._ready(job)
        self.assertTrue(dialog.confirm_button.isEnabled())
        dialog.confirm_button.click()
        self.assertEqual(job.validated_file_sha256, compute_fingerprint(job.final_output_path).sha256)

    def test_a_decision_can_be_changed_and_withdrawn_with_no_history(self):
        job = self._job()
        self._record(job, ASSESSMENT_VALIDATED, at=10.0)
        dialog = self._ready(job)
        dialog.radios[ASSESSMENT_UNSATISFACTORY].setChecked(True)
        dialog.confirm_button.click()
        self.assertEqual(job.validation_status, ASSESSMENT_UNSATISFACTORY)

        again = self._ready(job)
        again.radios[ASSESSMENT_NONE].setChecked(True)
        self.assertTrue(again.confirm_button.isEnabled())
        again.confirm_button.click()
        self.assertEqual(self._recorded(job), (ASSESSMENT_NONE, 0.0, 0, 0, ""))

    def test_withdrawing_needs_no_file_and_no_fingerprint(self):
        job = self._job()
        self._record(job)
        os.remove(job.final_output_path)
        dialog = self._dialog(job)
        self.assertTrue(wait_until(lambda: dialog.error_label.text() != ""))
        self.assertIsNone(dialog._fingerprint)
        for status in (ASSESSMENT_EVALUATING, ASSESSMENT_VALIDATED, ASSESSMENT_UNSATISFACTORY):
            self.assertFalse(dialog.radios[status].isEnabled())
        dialog.radios[ASSESSMENT_NONE].setChecked(True)
        self.assertTrue(dialog.confirm_button.isEnabled())
        dialog.confirm_button.click()
        self.assertEqual(self._recorded(job), (ASSESSMENT_NONE, 0.0, 0, 0, ""))

    def test_a_failed_computation_records_nothing_and_leaves_the_decision_intact(self):
        job = self._job()
        self._record(job, ASSESSMENT_VALIDATED, at=10.0)
        before = self._recorded(job)
        with patch.object(fingerprint_worker, "compute_fingerprint",
                          side_effect=FileChangedError("a changé pendant le calcul")):
            dialog = self._dialog(job)
            self.assertTrue(wait_until(lambda: dialog.error_label.text() != ""))
        self.assertIn("a changé pendant le calcul", dialog.error_label.text())
        self.assertIsNone(dialog._fingerprint)
        self.assertFalse(dialog.radios[ASSESSMENT_UNSATISFACTORY].isEnabled())
        dialog.radios[ASSESSMENT_UNSATISFACTORY].setChecked(True)
        self.assertFalse(dialog.confirm_button.isEnabled())
        dialog.confirm_button.click()  # disabled: nothing happens
        self.assertEqual(self._recorded(job), before)

    def test_cancelling_the_computation_gives_no_fingerprint_and_no_decision(self):
        job = self._job()
        started, release = threading.Event(), threading.Event()
        real = fingerprint_worker.compute_fingerprint

        def blocked(path, should_cancel=None, **kwargs):
            started.set()
            release.wait(10)
            return real(path, should_cancel=should_cancel, **kwargs)

        with patch.object(fingerprint_worker, "compute_fingerprint", side_effect=blocked):
            dialog = self._dialog(job)
            self.assertTrue(started.wait(5))
            dialog.cancel_compute_button.click()
            release.set()
            self.assertTrue(wait_until(no_live_fingerprint_worker))
        QApplication.processEvents()
        self.assertIsNone(dialog._fingerprint)
        self.assertFalse(dialog._computing)
        self.assertIn("Calcul annulé", dialog.error_label.text())
        self.assertFalse(dialog.radios[ASSESSMENT_VALIDATED].isEnabled())
        self.assertEqual(self._recorded(job), (ASSESSMENT_NONE, 0.0, 0, 0, ""))

    def test_closing_during_the_computation_records_nothing(self):
        job = self._job()
        started, release = threading.Event(), threading.Event()
        real = fingerprint_worker.compute_fingerprint

        def blocked(path, should_cancel=None, **kwargs):
            started.set()
            release.wait(10)
            return real(path, should_cancel=should_cancel, **kwargs)

        with patch.object(fingerprint_worker, "compute_fingerprint", side_effect=blocked):
            dialog = self._dialog(job)
            self.assertTrue(started.wait(5))
            dialog.reject()
            release.set()
            self.assertTrue(wait_until(no_live_fingerprint_worker))
        self.assertEqual(self._recorded(job), (ASSESSMENT_NONE, 0.0, 0, 0, ""))

    def test_a_file_that_changes_between_the_computation_and_the_recording_is_refused(self):
        job = self._job()
        dialog = self._ready(job)
        dialog.radios[ASSESSMENT_VALIDATED].setChecked(True)
        Path(job.final_output_path).write_bytes(LORA_BYTES + b"changed")

        dialog.confirm_button.click()

        self.assertEqual(self._recorded(job), (ASSESSMENT_NONE, 0.0, 0, 0, ""))
        self.assertEqual(dialog.error_label.text(), CHANGED_BEFORE_RECORDING)
        self.assertNotEqual(dialog.result(), QDialog.Accepted)
        # The fingerprint is recomputed on the new file, so a fresh
        # confirmation is possible and records the new file, not the old one.
        self.assertTrue(wait_until(lambda: dialog._fingerprint is not None))
        self.assertEqual(dialog._fingerprint.size, len(LORA_BYTES) + 7)

    def test_a_file_rewritten_with_a_new_date_between_the_two_is_also_refused(self):
        job = self._job()
        dialog = self._ready(job)
        dialog.radios[ASSESSMENT_VALIDATED].setChecked(True)
        info = os.stat(job.final_output_path)
        os.utime(job.final_output_path, ns=(info.st_atime_ns, info.st_mtime_ns + LATER_NS))

        dialog.confirm_button.click()

        self.assertEqual(self._recorded(job), (ASSESSMENT_NONE, 0.0, 0, 0, ""))
        self.assertEqual(dialog.error_label.text(), CHANGED_BEFORE_RECORDING)

    def test_a_failed_save_keeps_the_previous_decision_and_the_window_open(self):
        job = self._job()
        self._record(job, ASSESSMENT_VALIDATED, at=10.0)
        before = self._recorded(job)
        dialog = self._ready(job)
        dialog.radios[ASSESSMENT_UNSATISFACTORY].setChecked(True)

        with patch.object(self.workspace_manager, "save", side_effect=WorkspaceManagerError("disque plein")):
            dialog.confirm_button.click()

        self.assertEqual(self._recorded(job), before)
        self.assertIn("disque plein", dialog.error_label.text())
        self.assertIn("conservée", dialog.error_label.text())
        self.assertNotEqual(dialog.result(), QDialog.Accepted)

    def test_a_result_for_a_superseded_request_or_another_project_is_ignored(self):
        job = self._job()
        dialog = self._ready(job)
        stale = compute_fingerprint(job.final_output_path)
        dialog._fingerprint = None
        dialog._on_result(dialog._serial + 5, stale)
        self.assertIsNone(dialog._fingerprint)
        dialog._project_key = "somewhere-else"
        dialog._on_result(dialog._serial, stale)
        self.assertIsNone(dialog._fingerprint)
        dialog.radios[ASSESSMENT_VALIDATED].setChecked(True)
        dialog.confirm()
        self.assertEqual(self._recorded(job), (ASSESSMENT_NONE, 0.0, 0, 0, ""))

    def test_the_current_appraisal_is_shown_with_the_quick_check_only(self):
        job = self._job()
        self._record(job)
        dialog = self._dialog(job)
        text = dialog.current_label.text()
        self.assertIn("Validé le", text)
        self.assertIn("contenu non revérifié", text)
        self.assertNotIn("identique", text)

    def test_when_the_manager_reports_nothing_changed_nothing_is_claimed(self):
        job = self._job()
        dialog = self._ready(job)
        dialog.radios[ASSESSMENT_VALIDATED].setChecked(True)
        with patch.object(self.training_manager, "set_job_validation", return_value=False):
            dialog.confirm_button.click()
        # The manager reported "nothing changed": the job is untouched.
        self.assertEqual(self._recorded(job), (ASSESSMENT_NONE, 0.0, 0, 0, ""))


class ArtifactsWindowTest(_DialogTest):
    """The Mission 191 window with appraisals in the project."""

    def _manager_with_decisions(self, status=ASSESSMENT_VALIDATED, at=1_700_000_000.0):
        job = next(j for t in self.training_manager.trainings for j in t.jobs if j.job_id == "a" * 32)
        fingerprint = compute_fingerprint(job.final_output_path)
        self.training_manager.set_job_validation(job.job_id, status, fingerprint, at=at)
        return job, fingerprint

    def _row_of(self, dialog, job_id):
        for row in range(dialog.table.rowCount()):
            if dialog.table.item(row, 1).data(Qt.UserRole) == job_id:
                return row
        self.fail(job_id)

    def _show(self):
        dialog = self._dialog()
        self.assertTrue(wait_until(lambda: dialog.analysis is not None))
        return dialog

    def test_a_validated_job_shows_the_quick_check_and_stays_fully_protected(self):
        job, _ = self._manager_with_decisions()
        dialog = self._show()

        row = self._row_of(dialog, job.job_id)
        cell = dialog.table.item(row, APPRAISAL_COLUMN)
        self.assertIn("Validé le", cell.text())
        self.assertIn("contrôle rapide", cell.text())
        self.assertNotIn("identique", cell.text() + cell.toolTip())
        self.assertIn("contenu non revérifié", cell.toolTip())
        self.assertEqual(dialog.summary_labels["eligible_now"].text(), f"0 o — {ELIGIBLE_NONE_NOTE}")
        self.assertEqual(dialog.analysis.eligible_now, 0)
        dialog.table.selectRow(row)
        detail = dialog.detail_text.toPlainText()
        self.assertIn("Appréciation du LoRA final : Validé le", detail)
        self.assertIn("ne rend aucun point éligible", detail)
        self.assertIn("décision de conservation non prise", detail)

    def test_a_verified_content_is_the_only_case_worded_identical(self):
        job, fingerprint = self._manager_with_decisions()
        info = os.stat(job.final_output_path)
        os.utime(job.final_output_path, ns=(info.st_atime_ns, info.st_mtime_ns + LATER_NS))
        dialog = self._show()

        row = self._row_of(dialog, job.job_id)
        cell = dialog.table.item(row, APPRAISAL_COLUMN)
        self.assertIn("SHA-256 vérifié", cell.text())
        dialog.table.selectRow(row)
        self.assertIn("contenu identique (SHA-256 vérifié à l'analyse de", dialog.detail_text.toPlainText())

    def test_a_modified_file_is_flagged_and_the_decision_is_kept(self):
        job, _ = self._manager_with_decisions()
        Path(job.final_output_path).write_bytes(b"much longer than seven bytes")
        dialog = self._show()

        cell = dialog.table.item(self._row_of(dialog, job.job_id), APPRAISAL_COLUMN)

        self.assertIn("Validé le", cell.text())
        self.assertIn("fichier modifié", cell.text())
        self.assertEqual(job.validation_status, ASSESSMENT_VALIDATED)

    def test_an_unsatisfactory_job_has_its_own_protected_line(self):
        job, _ = self._manager_with_decisions(ASSESSMENT_UNSATISFACTORY)
        dialog = self._show()

        text = dialog.summary_labels["unsatisfactory_protected"].text()

        self.assertIn("reprendre ou poursuivre un entraînement", text)
        self.assertEqual(dialog.analysis.eligible_now, 0)
        self.assertGreater(dialog.analysis.unsatisfactory_protected, 0)

    def test_the_window_shows_a_decision_made_after_it_was_opened_on_refresh(self):
        dialog = self._show()
        job_id = "a" * 32
        self.assertEqual(dialog.table.item(self._row_of(dialog, job_id), APPRAISAL_COLUMN).text(), "Non évalué")

        job, _ = self._manager_with_decisions(ASSESSMENT_EVALUATING)
        dialog.refresh()
        self.assertTrue(wait_until(lambda: not dialog.running))

        cell = dialog.table.item(self._row_of(dialog, job_id), APPRAISAL_COLUMN)
        self.assertIn("Évaluation en cours le", cell.text())

    def test_no_summary_line_promises_a_recovery_any_more(self):
        dialog = self._show()
        self.assertNotIn("recoverable_after_validation", dialog.summary_labels)
        self.assertNotIn("awaiting_validation", dialog.summary_labels)
        self.assertNotIn("Récupérable après validation", [
            dialog.table.horizontalHeaderItem(i).text() for i in range(dialog.table.columnCount())
        ])


if __name__ == "__main__":
    unittest.main()
