"""
Mission 191 (EF-09): the read-only window "Espace occupé par les
entraînements" -- real widgets, real background thread.

Analyses are either real (temporary project, real managers) or injected
doubles that block on an event, so cancellation, refresh, a project
change and a close during the analysis are exercised deterministically.

MainWindowTrainingArtifactsTest is a test exemption for Mission 191 only
(same protections as Mission 190): settings, projects and the LoRA
library live in a temporary folder (LOCALAPPDATA / USERPROFILE
redirected), any network request or process launch fails the test, no
engine is started and no GPU is used.
"""

import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QApplication, QPushButton

from src.core.event_bus import EventBus
from src.managers.character_manager import CharacterManager
from src.managers.training_artifacts_analysis import NoProjectOpenError
from src.managers.training_manager import TrainingManager
from src.managers.workspace_manager import WorkspaceManager
from src.ui.dialogs import training_artifacts_dialog as dialog_module
from src.ui.dialogs.training_artifacts_dialog import (
    COLUMNS,
    ELIGIBLE_LABEL,
    ELIGIBLE_NONE_NOTE,
    DETAIL_STRETCH,
    INFORMATIVE_NOTICE,
    JOB_COLUMN,
    NO_PROJECT_MESSAGE,
    PROJECT_CHANGED_MESSAGE,
    PROTECTION_COLUMN,
    PROTECTION_COLUMN_CHARS,
    TABLE_STRETCH,
    TITLE,
    TrainingArtifactsDialog,
    format_size,
    initial_window_size,
    minimum_heights,
)
from tests.integration.test_training_artifacts_analysis import _Project, _job
from tests.integration.test_training_artifacts_scan import make_job, snapshot

_app = QApplication.instance() or QApplication([])


def wait_until(condition, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    QApplication.processEvents()
    return condition()


def no_live_worker():
    with dialog_module._LIVE_LOCK:
        return not dialog_module._LIVE_WORKERS


class _Gate:
    """An analysis double that blocks until released, then returns `result`."""

    def __init__(self, result):
        self.result = result
        self.release = threading.Event()
        self.started = threading.Event()
        self.saw_cancel = threading.Event()
        self.calls = 0

    def __call__(self, should_cancel, progress):
        self.calls += 1
        progress(0, 2)
        self.started.set()
        self.release.wait(10)
        if should_cancel():
            self.saw_cancel.set()
        progress(2, 2)
        return self.result


class _DialogTest(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        jobs = {
            "t1": [_job("a" * 32, "succeeded", str(self.tmp / "p" / "training" / "t1" / "jobs" / ("a" * 32) / "output" / "lora.safetensors")),
                   _job("b" * 32, "unknown")],
            "t2": [_job("c" * 32, "failed")],
        }
        self.project = _Project(self.tmp / "p", jobs)
        for tid, items in jobs.items():
            for item in items:
                make_job(self.project.job_folder(tid, item["job_id"]), points=((10, 20), (30, 40)) if tid == "t2" else ((10, 20),))
        self.workspace_manager = WorkspaceManager(event_bus=EventBus())
        self.workspace_manager.open(self.project.root)
        self.training_manager = TrainingManager(
            CharacterManager(self.workspace_manager), self.workspace_manager,
        )
        self.dialogs = []

    def tearDown(self):
        for dialog in self.dialogs:
            dialog.reject()
            dialog.deleteLater()
        QApplication.processEvents()
        self.assertTrue(wait_until(no_live_worker), "a worker thread is still alive")

    def _dialog(self, **kwargs):
        dialog = TrainingArtifactsDialog(self.workspace_manager, self.training_manager, None, **kwargs)
        self.dialogs.append(dialog)
        return dialog

    def _real_analysis(self):
        dialog = self._dialog()
        self.assertTrue(wait_until(lambda: dialog.analysis is not None))
        return dialog.analysis


class PresentationTest(_DialogTest):

    def test_real_analysis_is_shown_and_nothing_is_written(self):
        before = snapshot(self.project.root)

        dialog = self._dialog()
        self.assertTrue(dialog.running)
        self.assertTrue(wait_until(lambda: dialog.analysis is not None))

        self.assertEqual(dialog.windowTitle(), TITLE)
        self.assertEqual(dialog.notice_label.text(), INFORMATIVE_NOTICE)
        self.assertFalse(dialog.running)
        self.assertFalse(dialog.progress_bar.isVisible())
        self.assertEqual(dialog.project_label.text(), "Projet d'essai")
        self.assertEqual(dialog.location_label.text(), str(self.project.root))
        self.assertIn("(disque ", dialog.free_space_label.text())
        self.assertIn("résultat instantané", dialog.analysed_at_label.text())
        self.assertIn("Actualiser", dialog.analysed_at_label.text())
        self.assertTrue(dialog.counts_label.text().startswith("2 entraînement(s), 3 exécution(s)"))
        analysis = dialog.analysis
        self.assertEqual(dialog.summary_labels["backups_total"].text(), format_size(analysis.backups_total))
        self.assertEqual(dialog.summary_labels["state_protected"].text(), format_size(analysis.state_protected))
        # No appraisal anywhere in this project: every backup point of a
        # succeeded job is kept with "retention decision not taken".
        self.assertEqual(dialog.summary_labels["retention_pending"].text(), format_size(analysis.retention_pending))
        self.assertNotIn("recoverable_after_validation", dialog.summary_labels)
        self.assertNotIn("awaiting_validation", dialog.summary_labels)
        self.assertEqual(dialog.summary_labels["eligible_now"].text(), f"0 o — {ELIGIBLE_NONE_NOTE}")
        self.assertTrue(ELIGIBLE_NONE_NOTE.startswith(
            "Aucune éligibilité au nettoyage n'est déterminée dans cette version. "
            "Tous les points de reprise restent conservés."
        ))
        eligible_row = dialog.summary_form.labelForField(dialog.summary_labels["eligible_now"])
        self.assertEqual(eligible_row.text(), ELIGIBLE_LABEL)
        self.assertIn("Ce classement ne constitue pas une autorisation de suppression.", ELIGIBLE_NONE_NOTE)
        self.assertTrue(INFORMATIVE_NOTICE.endswith(
            "Si des fichiers sont modifiés pendant l'analyse, les résultats peuvent être "
            "inexacts. Ces modifications ne sont pas détectées."
        ))
        self.assertTrue(dialog.status_label.text().startswith("Analyse terminée."))
        self.assertEqual(dialog.table.rowCount(), 3)
        self.assertEqual([dialog.table.horizontalHeaderItem(i).text() for i in range(len(COLUMNS))], COLUMNS)
        appraisal = COLUMNS.index("Appréciation du LoRA")
        self.assertEqual({dialog.table.item(r, appraisal).text() for r in range(3)}, {"Non évalué"})
        self.assertEqual(snapshot(self.project.root), before)

    def test_the_window_offers_no_deletion(self):
        dialog = self._dialog()
        wait_until(lambda: dialog.analysis is not None)
        labels = [button.text() for button in dialog.findChildren(QPushButton)]

        self.assertEqual(labels, ["Actualiser", "Annuler l'analyse", "Fermer"])
        self.assertIn("aucun fichier n'est supprimé, déplacé ni modifié", dialog.notice_label.text())

    def test_sorting_and_detail_follow_the_selected_job(self):
        dialog = self._dialog()
        wait_until(lambda: dialog.analysis is not None)
        total = COLUMNS.index("Total")

        dialog.table.sortItems(total, Qt.DescendingOrder)
        keys = [dialog.table.item(r, total).data(Qt.UserRole) for r in range(3)]
        self.assertEqual(keys, sorted(keys, reverse=True))

        for row in range(3):
            dialog.table.selectRow(row)
            job_cell = dialog.table.item(row, COLUMNS.index("Job")).data(Qt.UserRole)
            detail = dialog.detail_text.toPlainText()
            self.assertIn(f"Exécution (job) : {job_cell}", detail)
            self.assertIn("Appréciation du LoRA final : Non évalué", detail)
            self.assertIn("toujours protégé", detail)
        dialog.table.clearSelection()
        self.assertEqual(dialog.detail_text.toPlainText(), "")

    def test_every_cell_shows_its_full_text_on_hover(self):
        dialog = self._dialog()
        wait_until(lambda: dialog.analysis is not None)
        dialog.table.sortItems(COLUMNS.index("Total"), Qt.DescendingOrder)
        jobs = {job.job_id: job for job in dialog.analysis.jobs}

        for row in range(dialog.table.rowCount()):
            job = jobs[dialog.table.item(row, JOB_COLUMN).data(Qt.UserRole)]
            self.assertEqual(dialog.table.item(row, JOB_COLUMN).toolTip(), job.job_id)
            self.assertEqual(dialog.table.item(row, PROTECTION_COLUMN).toolTip(), "; ".join(job.reasons))
            for column in range(len(COLUMNS)):
                if column != JOB_COLUMN:
                    item = dialog.table.item(row, column)
                    self.assertEqual(item.toolTip(), item.text())
            dialog.table.selectRow(row)
            self.assertIn(f"Raisons : {'; '.join(job.reasons)}", dialog.detail_text.toPlainText())

    def test_the_protection_column_is_capped_and_elided(self):
        dialog = self._dialog()
        wait_until(lambda: dialog.analysis is not None)
        cap = dialog.fontMetrics().averageCharWidth() * PROTECTION_COLUMN_CHARS

        self.assertEqual(dialog.table.columnWidth(PROTECTION_COLUMN), cap)
        self.assertEqual(dialog.table.textElideMode(), Qt.ElideRight)

    def test_format_size(self):
        self.assertEqual(format_size(None), "indisponible")
        self.assertEqual(format_size(0), "0 o")
        self.assertEqual(format_size(1_500), "2 ko")
        self.assertEqual(format_size(198_000_000), "198 Mo")
        self.assertEqual(format_size(21_390_000_000), "21,39 Go")


class LayoutTest(_DialogTest):
    """Window size and table / detail split (the offscreen screen is a
    small one: its font is wider than Windows' Segoe UI)."""

    def test_initial_size_is_a_capped_share_of_the_screen(self):
        self.assertEqual(initial_window_size(QSize(1920, 1040)), QSize(1400, 936))
        self.assertEqual(initial_window_size(QSize(1280, 680)), QSize(1152, 612))
        self.assertEqual(initial_window_size(QSize(800, 600)), QSize(720, 540))

    def test_minimum_heights_never_exceed_a_share_of_the_screen(self):
        self.assertEqual(minimum_heights(20, 2000), (120, 160))
        self.assertEqual(minimum_heights(20, 1040), (120, 124))
        self.assertEqual(minimum_heights(20, 600), (72, 72))

    def test_the_window_fits_the_screen_with_its_buttons(self):
        dialog = self._dialog()
        dialog.show()
        wait_until(lambda: dialog.analysis is not None)
        available = QApplication.primaryScreen().availableGeometry().size()

        self.assertLessEqual(dialog.width(), available.width())
        self.assertLessEqual(dialog.height(), available.height())
        self.assertLessEqual(dialog.minimumSizeHint().width(), available.width())
        self.assertLessEqual(dialog.minimumSizeHint().height(), available.height())
        for button in (dialog.refresh_button, dialog.cancel_button, dialog.close_button):
            self.assertTrue(dialog.rect().contains(button.geometry()), button.text())

    def test_the_table_gets_more_height_than_the_detail(self):
        dialog = self._dialog()
        dialog.resize(1400, 936)
        dialog.show()
        wait_until(lambda: dialog.analysis is not None)

        table, detail = dialog.splitter.sizes()
        self.assertGreater(table, detail)
        self.assertAlmostEqual(table / detail, TABLE_STRETCH / DETAIL_STRETCH, delta=0.2)
        self.assertGreaterEqual(detail, dialog.detail_text.minimumHeight())
        self.assertFalse(dialog.splitter.childrenCollapsible())


class LifecycleTest(_DialogTest):

    def test_progress_then_result(self):
        result = self._real_analysis()
        gate = _Gate(result)
        dialog = self._dialog(analyse=gate, project_key=lambda: result.project_root)

        self.assertTrue(gate.started.wait(5))
        self.assertTrue(wait_until(lambda: dialog.progress_bar.maximum() == 2))
        self.assertTrue(dialog.progress_bar.isVisible() or not dialog.isVisible())
        self.assertTrue(dialog.cancel_button.isEnabled())
        self.assertEqual(dialog.status_label.text(), "Analyse en cours…")
        gate.release.set()

        self.assertTrue(wait_until(lambda: dialog.analysis is result))
        self.assertFalse(dialog.cancel_button.isEnabled())

    def test_cancellation_discards_the_result(self):
        result = self._real_analysis()
        gate = _Gate(result)
        dialog = self._dialog(analyse=gate, project_key=lambda: result.project_root)
        self.assertTrue(gate.started.wait(5))

        dialog.cancel_analysis()
        gate.release.set()

        self.assertTrue(wait_until(no_live_worker))
        self.assertTrue(gate.saw_cancel.is_set())
        QApplication.processEvents()
        self.assertIsNone(dialog.analysis)
        self.assertFalse(dialog.running)
        self.assertIn("Analyse annulée", dialog.status_label.text())
        self.assertEqual(dialog.table.rowCount(), 0)

    def test_refresh_ignores_the_previous_request(self):
        result = self._real_analysis()
        first, second = _Gate("stale result"), _Gate(result)
        gates = iter([first, second])
        dialog = self._dialog(analyse=lambda c, p: next(gates)(c, p), project_key=lambda: result.project_root)
        self.assertTrue(first.started.wait(5))

        dialog.refresh()
        self.assertTrue(second.started.wait(5))
        first.release.set()
        time.sleep(0.05)
        QApplication.processEvents()
        self.assertIsNone(dialog.analysis)
        second.release.set()

        self.assertTrue(wait_until(lambda: dialog.analysis is result))
        self.assertTrue(first.saw_cancel.is_set())

    def test_refresh_after_a_result_recomputes(self):
        dialog = self._dialog()
        wait_until(lambda: dialog.analysis is not None)
        first = dialog.analysis

        dialog.refresh_button.click()

        self.assertTrue(wait_until(lambda: dialog.analysis is not None and dialog.analysis is not first))
        self.assertEqual(dialog.analysis.backups_total, first.backups_total)

    def test_project_change_during_the_analysis(self):
        result = self._real_analysis()
        current = {"key": result.project_root}
        gate = _Gate(result)
        dialog = self._dialog(analyse=gate, project_key=lambda: current["key"])
        self.assertTrue(gate.started.wait(5))

        current["key"] = str(self.tmp / "autre projet")
        gate.release.set()

        self.assertTrue(wait_until(lambda: dialog.status_label.text() == PROJECT_CHANGED_MESSAGE))
        self.assertIsNone(dialog.analysis)
        self.assertEqual(dialog.table.rowCount(), 0)
        self.assertEqual(dialog.project_label.text(), "")

    def test_project_closed_during_the_analysis(self):
        result = self._real_analysis()
        current = {"key": result.project_root}
        gate = _Gate(result)
        dialog = self._dialog(analyse=gate, project_key=lambda: current["key"])
        self.assertTrue(gate.started.wait(5))

        current["key"] = None
        gate.release.set()

        self.assertTrue(wait_until(lambda: dialog.status_label.text() == PROJECT_CHANGED_MESSAGE))
        self.assertIsNone(dialog.analysis)

    def test_a_result_for_another_project_is_never_shown(self):
        result = self._real_analysis()
        dialog = self._dialog(analyse=lambda c, p: result, project_key=lambda: str(self.tmp / "autre projet"))

        self.assertTrue(wait_until(lambda: dialog.status_label.text() == PROJECT_CHANGED_MESSAGE))
        self.assertIsNone(dialog.analysis)

    def test_close_during_the_analysis(self):
        result = self._real_analysis()
        gate = _Gate(result)
        dialog = self._dialog(analyse=gate, project_key=lambda: result.project_root)
        self.assertTrue(gate.started.wait(5))

        dialog.close_button.click()
        gate.release.set()

        self.assertTrue(wait_until(no_live_worker))
        self.assertTrue(gate.saw_cancel.is_set())
        QApplication.processEvents()
        self.assertIsNone(dialog.analysis)

    def test_dialog_destroyed_during_the_analysis(self):
        result = self._real_analysis()
        gate = _Gate(result)
        dialog = TrainingArtifactsDialog(analyse=gate, project_key=lambda: result.project_root)
        self.assertTrue(gate.started.wait(5))

        dialog.reject()
        dialog.deleteLater()
        QApplication.processEvents()
        gate.release.set()

        self.assertTrue(wait_until(no_live_worker))

    def test_failures_are_reported(self):
        def broken(should_cancel, progress):
            raise RuntimeError("disque illisible")

        dialog = self._dialog(analyse=broken, project_key=lambda: "x")
        self.assertTrue(wait_until(lambda: not dialog.running))
        self.assertEqual(dialog.status_label.text(), "Analyse impossible : RuntimeError: disque illisible")
        self.assertIsNone(dialog.analysis)

        def closed(should_cancel, progress):
            raise NoProjectOpenError()

        dialog = self._dialog(analyse=closed, project_key=lambda: "x")
        self.assertTrue(wait_until(lambda: not dialog.running))
        self.assertEqual(dialog.status_label.text(), NO_PROJECT_MESSAGE)

    def test_no_project_starts_nothing(self):
        calls = []
        dialog = self._dialog(analyse=lambda c, p: calls.append(1), project_key=lambda: None)

        self.assertFalse(dialog.running)
        self.assertEqual(dialog.status_label.text(), NO_PROJECT_MESSAGE)
        self.assertEqual(calls, [])


class MainWindowTrainingArtifactsTest(unittest.TestCase):
    """Test exemption for Mission 191 only (see the module docstring)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        home = self.tmp / "home"
        home.mkdir()
        env = patch.dict(os.environ, {"LOCALAPPDATA": str(home / "local"), "USERPROFILE": str(home)})
        env.start()
        self.addCleanup(env.stop)
        self.network_mock = patch("urllib.request.urlopen", side_effect=AssertionError("network used")).start()
        self.process_mock = patch("subprocess.Popen", side_effect=AssertionError("process launched")).start()
        self.addCleanup(patch.stopall)

        from src.ui.main_window import MainWindow
        self.window = MainWindow()
        self.addCleanup(self._close_window)

    def _close_window(self):
        self.window.close()
        self.window.deleteLater()
        QApplication.processEvents()
        self.assertTrue(wait_until(no_live_worker), "a worker thread is still alive")

    def _settings_row(self, label):
        nav = self.window.settings_page.settings_nav_list
        for row in range(nav.count()):
            if nav.item(row).text() == label:
                return row
        self.fail(f"No nav row labeled {label!r}")

    def test_without_project_the_button_explains_instead_of_opening(self):
        nav = self.window.settings_page.settings_nav_list
        nav.setCurrentRow(self._settings_row("Espace disque"))
        self.assertIn(self.window.settings_page.disk_space_button,
                      self.window.settings_page.settings_stack.currentWidget().findChildren(QPushButton))

        with patch("src.ui.main_window.QMessageBox.information") as information, \
                patch.object(TrainingArtifactsDialog, "exec") as exec_mock:
            self.window.settings_page.disk_space_button.click()

        information.assert_called_once()
        self.assertEqual(information.call_args.args[1], TITLE)
        exec_mock.assert_not_called()
        self.network_mock.assert_not_called()
        self.process_mock.assert_not_called()

    def test_the_button_opens_the_read_only_window_on_the_open_project(self):
        project = _Project(self.tmp / "p", {"t": [_job("d" * 32, "failed"), _job("e" * 32, "succeeded")]})
        make_job(project.job_folder("t", "d" * 32))
        make_job(project.job_folder("t", "e" * 32))
        with patch("src.ui.main_window.QFileDialog.getExistingDirectory", return_value=str(project.root)), \
                patch("src.ui.main_window.QMessageBox.critical") as critical:
            self.window.open_project()
        critical.assert_not_called()
        before = snapshot(project.root)
        seen = {}

        def fake_exec(dialog):
            seen["finished"] = wait_until(lambda: dialog.analysis is not None)
            seen["analysis"] = dialog.analysis
            seen["parent"] = dialog.parent()
            dialog.reject()
            return 0

        with patch.object(TrainingArtifactsDialog, "exec", fake_exec):
            self.window.settings_page.disk_space_button.click()

        self.assertTrue(seen["finished"])
        self.assertIs(seen["parent"], self.window)
        self.assertEqual(Path(seen["analysis"].project_root), project.root)
        self.assertEqual(seen["analysis"].job_count, 2)
        self.assertEqual(seen["analysis"].eligible_now, 0)
        self.assertEqual(snapshot(project.root), before)
        self.network_mock.assert_not_called()
        self.process_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
