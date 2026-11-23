"""
Narrow coverage for MainWindow.new_project()'s wiring to
NewProjectDialog (Mission 016) — the first test file touching
MainWindow directly, deliberately scoped to this one method only (no
general MainWindow test suite is introduced here). NewProjectDialog
itself is always patched: a real exec() would block the test process
(same lesson as Mission 014/015's modal dialogs) — this file validates
the wiring, not the dialog (see test_new_project_dialog.py for that).

Mission 069 extends this file with MainWindowConfirmContextChangeTest,
covering the new PromptsPage.confirm_context_change() guard wired into
both new_project() and open_project() — real Workspace/Character/Prompt
state on the real MainWindow, only the modal dialogs mocked.
"""

import json
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from src.domain.image import Image
from src.infrastructure.storage.workspace_storage import WorkspaceStorage, WorkspaceStorageError
from src.managers.training_manager import (
    TRAINING_ARCHITECTURE_SD15,
    TRAINING_JOB_STATE_RUNNING,
    TRAINING_JOB_STATE_SUCCEEDED,
    TrainingActiveError,
)
from src.managers.workspace_manager import WorkspaceManager, WorkspaceManagerError
from src.managers.workspace_lifecycle import create_workspace_with_default_character
from src.ui.main_window import MainWindow

from tests.integration._qt_dialog_safety_net import (
    UnexpectedDialogError,
    assert_dialog_guard_intercepts_promptly,
    start_dialog_guard,
    stop_dialog_guard,
)


def _wait_until(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        QApplication.processEvents()
        time.sleep(0.01)
    return predicate()


def _write_real_png(path, width: int = 64, height: int = 64) -> None:
    """
    A genuine, readable image: a received file that cannot be read is
    reported as an error (never offered as a successful result), so a
    scenario about a generation that succeeds must produce a real one.
    """
    from PIL import Image as PILImage

    PILImage.new("RGB", (width, height), (120, 80, 200)).save(str(path), format="PNG")


def _controlled_generate(output_path, started_evt, release_evt, timeout: float = 30.0):
    """
    Mission 085: a GenerationManager.generate() replacement whose start
    and completion are known with certainty (threading.Event), so the
    genuinely-active-generation scenarios below never depend on a
    fragile sleep() — same methodology as the mini-audit.
    """
    def _generate(prompt_text, output_directory, reference_images=None, reference_strength=None, **kwargs):
        started_evt.set()
        if not release_evt.wait(timeout=timeout):
            raise RuntimeError("release_evt never set - test harness bug")
        _write_real_png(output_path)
        return str(output_path)
    return _generate

_app = QApplication.instance() or QApplication([])


class MainWindowNewProjectTest(unittest.TestCase):

    def setUp(self):
        self.window = MainWindow()
        self.addCleanup(self.window.close)

    @staticmethod
    def _mock_dialog(accepted, target_path=None):
        dialog = MagicMock()
        dialog.exec.return_value = QDialog.Accepted if accepted else QDialog.Rejected
        dialog.target_path = target_path
        return dialog

    def test_cancel_never_calls_workspace_manager_create(self):
        dialog = self._mock_dialog(accepted=False)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(self.window.workspace_manager, "create") as create_mock:
            self.window.new_project()

            create_mock.assert_not_called()

    def test_accept_calls_create_exactly_once_with_dialog_target_path(self):
        # Mission 137: new_project() now goes through the product-level
        # workspace_lifecycle.create_workspace_with_default_character()
        # operation instead of calling WorkspaceManager.create() directly
        # — that operation is what carries the full Character invariant.
        target_path = Path("C:/SomeParent/SomeProject")
        dialog = self._mock_dialog(accepted=True, target_path=target_path)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch("src.ui.main_window.create_workspace_with_default_character") as create_mock:
            self.window.new_project()

            create_mock.assert_called_once_with(
                self.window.workspace_manager, self.window.character_manager, target_path
            )

    def test_workspace_manager_error_is_shown_via_message_box(self):
        target_path = Path("C:/SomeParent/SomeProject")
        dialog = self._mock_dialog(accepted=True, target_path=target_path)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch(
                    "src.ui.main_window.create_workspace_with_default_character",
                    side_effect=WorkspaceManagerError("boom"),
                ), \
                patch("src.ui.main_window.QMessageBox.critical") as critical_mock:
            self.window.new_project()

            critical_mock.assert_called_once()

    def test_open_project_and_save_project_are_unaffected(self):
        with patch(
            "src.ui.main_window.QFileDialog.getExistingDirectory",
            return_value="C:/SomeFolder",
        ), patch.object(self.window.workspace_manager, "open") as open_mock:
            open_mock.return_value = MagicMock()
            self.window.open_project()

            open_mock.assert_called_once_with("C:/SomeFolder")

        self.window.workspace_manager.current_workspace = MagicMock()

        with patch.object(self.window.workspace_manager, "save") as save_mock:
            self.window.save_project()

            save_mock.assert_called_once()


class MainWindowConfirmContextChangeTest(unittest.TestCase):
    """
    Mission 069: the PromptsPage.confirm_context_change() guard wired
    into MainWindow.new_project() and open_project() — must run after
    the picker is accepted but before workspace_manager.create()/open()
    replaces current_workspace. Real Workspace/Character/Prompt state on
    the real window; only the modal dialogs (NewProjectDialog,
    QFileDialog.getExistingDirectory, and PromptsPage's own internal
    Save/Discard/Cancel QMessageBox) are mocked to avoid blocking.
    """

    def setUp(self):
        self.window = MainWindow()
        self.addCleanup(self.window.close)

        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.old_folder = Path(self.tmp_dir) / "OldProject"
        self.new_folder = Path(self.tmp_dir) / "NewProject"

    def _make_dirty_prompt(self):
        self.window.workspace_manager.create(self.old_folder)
        character = self.window.character_manager.create("Aria")
        self.window.character_manager.select(character.character_id)
        prompt = self.window.prompt_manager.create("Master", text="original")
        self.window.prompt_manager.select(prompt.prompt_id)
        self.window.prompts_page.text_edit.setPlainText("edited draft, not saved")
        self.assertTrue(self.window.prompts_page._dirty)
        return prompt

    def _read_old_project_prompt_text(self):
        with open(self.old_folder / "project.json", encoding="utf-8") as f:
            on_disk = json.load(f)
        aria = next(c for c in on_disk["characters"] if c["name"] == "Aria")
        return aria["prompts"][0]["text"]

    @staticmethod
    def _mock_new_project_dialog(target_path):
        dialog = MagicMock()
        dialog.exec.return_value = QDialog.Accepted
        dialog.target_path = target_path
        return dialog

    # ------------------------------------------------------------
    # new_project()
    # ------------------------------------------------------------

    def test_new_project_dirty_save_persists_into_old_workspace_then_switches(self):
        self._make_dirty_prompt()
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.prompts_page, "_confirm_discard_before_switch",
                    return_value=QMessageBox.Save,
                ):
            self.window.new_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        self.assertEqual(self._read_old_project_prompt_text(), "edited draft, not saved")

    def test_new_project_dirty_discard_switches_without_persisting(self):
        self._make_dirty_prompt()
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.prompts_page, "_confirm_discard_before_switch",
                    return_value=QMessageBox.Discard,
                ):
            self.window.new_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        self.assertEqual(self._read_old_project_prompt_text(), "original")

    def test_new_project_dirty_cancel_abandons_new_project_entirely(self):
        prompt = self._make_dirty_prompt()
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.prompts_page, "_confirm_discard_before_switch",
                    return_value=QMessageBox.Cancel,
                ), patch.object(self.window.workspace_manager, "create") as create_mock:
            self.window.new_project()

            create_mock.assert_not_called()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.old_folder)
        self.assertTrue(self.window.prompts_page._dirty)
        self.assertEqual(self.window.prompts_page.text_edit.toPlainText(), "edited draft, not saved")
        self.assertEqual(self.window.prompt_manager.active_prompt_id, prompt.prompt_id)
        self.assertEqual(self._read_old_project_prompt_text(), "original")

        # Mission 079: closeEvent() now also consults confirm_context_change()
        # — this test's whole point is a real dirty draft surviving until
        # here, so leave that state untouched and only neutralize the
        # teardown close() itself (registered after setUp()'s, so it runs
        # first in LIFO order, before window.close() would otherwise show
        # a real, unmocked confirmation dialog).
        self.addCleanup(setattr, self.window.prompts_page, "_dirty", False)

    def test_new_project_guard_false_never_calls_workspace_manager_create(self):
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.prompts_page, "confirm_context_change", return_value=False
                ), \
                patch.object(self.window.workspace_manager, "create") as create_mock:
            self.window.new_project()

            create_mock.assert_not_called()

    def test_new_project_picker_cancelled_never_calls_guard(self):
        dialog = self._mock_new_project_dialog(self.new_folder)
        dialog.exec.return_value = QDialog.Rejected

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(self.window.prompts_page, "confirm_context_change") as guard_mock:
            self.window.new_project()

            guard_mock.assert_not_called()

    def test_new_project_guard_runs_before_workspace_manager_create(self):
        dialog = self._mock_new_project_dialog(self.new_folder)
        order = []

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.prompts_page, "confirm_context_change",
                    side_effect=lambda: order.append("guard") or True,
                ), \
                patch(
                    "src.ui.main_window.create_workspace_with_default_character",
                    side_effect=lambda *a, **k: order.append("create"),
                ):
            self.window.new_project()

        self.assertEqual(order, ["guard", "create"])

    # ------------------------------------------------------------
    # open_project()
    # ------------------------------------------------------------

    def _precreate_new_folder_project(self):
        # A standalone, unwired WorkspaceManager — creating it via
        # self.window.workspace_manager would publish WORKSPACE_CREATED
        # and wipe the dirty draft through PromptsPage's own
        # reset_for_context_change() before open_project() is even
        # called. This only produces a valid project.json on disk for
        # self.window.workspace_manager.open() to load for real.
        WorkspaceManager().create(self.new_folder)

    def test_open_project_dirty_save_persists_into_old_workspace_then_switches(self):
        self._precreate_new_folder_project()
        self._make_dirty_prompt()

        with patch(
            "src.ui.main_window.QFileDialog.getExistingDirectory",
            return_value=str(self.new_folder),
        ), patch.object(
            self.window.prompts_page, "_confirm_discard_before_switch",
            return_value=QMessageBox.Save,
        ):
            self.window.open_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        self.assertEqual(self._read_old_project_prompt_text(), "edited draft, not saved")

    def test_open_project_dirty_discard_switches_without_persisting(self):
        self._precreate_new_folder_project()
        self._make_dirty_prompt()

        with patch(
            "src.ui.main_window.QFileDialog.getExistingDirectory",
            return_value=str(self.new_folder),
        ), patch.object(
            self.window.prompts_page, "_confirm_discard_before_switch",
            return_value=QMessageBox.Discard,
        ):
            self.window.open_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        self.assertEqual(self._read_old_project_prompt_text(), "original")

    def test_open_project_dirty_cancel_abandons_open_project_entirely(self):
        self._precreate_new_folder_project()
        prompt = self._make_dirty_prompt()

        with patch(
            "src.ui.main_window.QFileDialog.getExistingDirectory",
            return_value=str(self.new_folder),
        ), patch.object(
            self.window.prompts_page, "_confirm_discard_before_switch",
            return_value=QMessageBox.Cancel,
        ), patch.object(self.window.workspace_manager, "open") as open_mock:
            self.window.open_project()

            open_mock.assert_not_called()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.old_folder)
        self.assertTrue(self.window.prompts_page._dirty)
        self.assertEqual(self.window.prompts_page.text_edit.toPlainText(), "edited draft, not saved")
        self.assertEqual(self.window.prompt_manager.active_prompt_id, prompt.prompt_id)
        self.assertEqual(self._read_old_project_prompt_text(), "original")

        # Mission 079: same teardown neutralization as the new_project()
        # Cancel test above — see its comment for the full rationale.
        self.addCleanup(setattr, self.window.prompts_page, "_dirty", False)

    def test_open_project_guard_false_never_calls_workspace_manager_open(self):
        with patch(
            "src.ui.main_window.QFileDialog.getExistingDirectory",
            return_value=str(self.new_folder),
        ), patch.object(
            self.window.prompts_page, "confirm_context_change", return_value=False
        ), patch.object(self.window.workspace_manager, "open") as open_mock:
            self.window.open_project()

            open_mock.assert_not_called()

    def test_open_project_picker_cancelled_never_calls_guard(self):
        with patch(
            "src.ui.main_window.QFileDialog.getExistingDirectory",
            return_value="",
        ), patch.object(self.window.prompts_page, "confirm_context_change") as guard_mock:
            self.window.open_project()

            guard_mock.assert_not_called()

    def test_open_project_guard_runs_before_workspace_manager_open(self):
        order = []

        with patch(
            "src.ui.main_window.QFileDialog.getExistingDirectory",
            return_value=str(self.new_folder),
        ), patch.object(
            self.window.prompts_page, "confirm_context_change",
            side_effect=lambda: order.append("guard") or True,
        ), patch.object(
            self.window.workspace_manager, "open",
            side_effect=lambda *a, **k: order.append("open"),
        ):
            self.window.open_project()

        self.assertEqual(order, ["guard", "open"])

    # ------------------------------------------------------------
    # Mission 158: DatasetsPage.confirm_context_change() — 8th and
    # last guard, appended after training_page's own 7th, same
    # early-return contract as every guard above.
    # ------------------------------------------------------------

    def _make_dirty_dataset_caption(self):
        create_workspace_with_default_character(
            self.window.workspace_manager, self.window.character_manager, self.old_folder
        )
        dataset = self.window.dataset_manager.create("Portraits")
        self.window.dataset_manager.select(dataset.dataset_id)
        image_path = self.old_folder / "first.png"
        QPixmap(4, 4).save(str(image_path))
        self.window.dataset_manager.add_images([str(image_path)])
        image_id = self.window.dataset_manager.active_dataset.images[0].image_id
        for i in range(self.window.datasets_page.images_list.count()):
            item = self.window.datasets_page.images_list.item(i)
            if item.data(Qt.UserRole + 1) == image_id:
                self.window.datasets_page.images_list.setCurrentItem(item)
                break
        self.window.datasets_page.caption_edit.setPlainText("a red fox, not saved")
        self.assertTrue(self.window.datasets_page._caption_dirty)
        return dataset, image_id

    def test_new_project_dirty_dataset_caption_cancel_abandons_new_project_entirely(self):
        dataset, image_id = self._make_dirty_dataset_caption()
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.datasets_page, "_confirm_discard_caption_before_switch",
                    return_value=QMessageBox.Cancel,
                ), patch.object(self.window.workspace_manager, "create") as create_mock:
            self.window.new_project()

            create_mock.assert_not_called()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.old_folder)
        self.assertTrue(self.window.datasets_page._caption_dirty)
        self.assertEqual(
            self.window.datasets_page.caption_edit.toPlainText(), "a red fox, not saved"
        )
        self.assertNotIn(image_id, dataset.entries)

        # Same reason as this class's own prompts/inference Cancel tests
        # above — neutralizes only the teardown close(), registered after
        # setUp()'s so it runs first (LIFO), before window.close() would
        # otherwise show a real, unmocked confirmation dialog.
        self.addCleanup(setattr, self.window.datasets_page, "_caption_dirty", False)

    def test_new_project_dataset_guard_false_never_calls_workspace_manager_create(self):
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.datasets_page, "confirm_context_change", return_value=False
                ), \
                patch.object(self.window.workspace_manager, "create") as create_mock:
            self.window.new_project()

            create_mock.assert_not_called()

    def test_open_project_dataset_guard_false_never_calls_workspace_manager_open(self):
        with patch(
            "src.ui.main_window.QFileDialog.getExistingDirectory",
            return_value=str(self.new_folder),
        ), patch.object(
            self.window.datasets_page, "confirm_context_change", return_value=False
        ), patch.object(self.window.workspace_manager, "open") as open_mock:
            self.window.open_project()

            open_mock.assert_not_called()


class MainWindowInferencePromptGuardTest(unittest.TestCase):
    """
    Mission 083: InferencePage.confirm_context_change(), the 5th guard,
    appended after Settings — same real-Workspace/mocked-modal-dialogs
    idiom as MainWindowConfirmContextChangeTest above, applied to
    InferencePage.prompt instead of PromptsPage.text_edit.
    """

    def setUp(self):
        self.window = MainWindow()
        self.addCleanup(self.window.close)

        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.old_folder = Path(self.tmp_dir) / "OldProject"
        self.new_folder = Path(self.tmp_dir) / "NewProject"

    def _make_dirty_inference_prompt(self):
        create_workspace_with_default_character(
            self.window.workspace_manager, self.window.character_manager, self.old_folder
        )
        character = self.window.character_manager.principal_character
        self.window.inference_page.prompt.setPlainText("a red fox, not saved")
        self.assertTrue(self.window.inference_page._dirty)
        return character

    def _read_old_project_prompts(self, character_id):
        with open(self.old_folder / "project.json", encoding="utf-8") as f:
            on_disk = json.load(f)
        character = next(c for c in on_disk["characters"] if c["character_id"] == character_id)
        return character["prompts"]

    @staticmethod
    def _mock_new_project_dialog(target_path):
        dialog = MagicMock()
        dialog.exec.return_value = QDialog.Accepted
        dialog.target_path = target_path
        return dialog

    # ------------------------------------------------------------
    # new_project()
    # ------------------------------------------------------------

    def test_new_project_dirty_inference_prompt_save_persists_then_switches(self):
        character = self._make_dirty_inference_prompt()
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.inference_page, "_confirm_discard_before_switch",
                    return_value=QMessageBox.Save,
                ), patch(
                    "src.ui.pages.inference_page.QInputDialog.getText",
                    return_value=("From Inference", True),
                ):
            self.window.new_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        prompts = self._read_old_project_prompts(character.character_id)
        self.assertEqual(len(prompts), 1)
        self.assertEqual(prompts[0]["name"], "From Inference")
        self.assertEqual(prompts[0]["text"], "a red fox, not saved")
        # Mission 083: reset_for_context_change() must leave the new
        # Workspace's own InferencePage prompt empty — the old project's
        # text (even once safely saved elsewhere) must never carry over.
        self.assertEqual(self.window.inference_page.prompt.toPlainText(), "")
        self.assertFalse(self.window.inference_page._dirty)

    def test_new_project_dirty_inference_prompt_discard_switches_without_creating(self):
        character = self._make_dirty_inference_prompt()
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.inference_page, "_confirm_discard_before_switch",
                    return_value=QMessageBox.Discard,
                ):
            self.window.new_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        self.assertEqual(self._read_old_project_prompts(character.character_id), [])

    def test_new_project_dirty_inference_prompt_cancel_abandons_new_project_entirely(self):
        self._make_dirty_inference_prompt()
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.inference_page, "_confirm_discard_before_switch",
                    return_value=QMessageBox.Cancel,
                ), patch.object(self.window.workspace_manager, "create") as create_mock:
            self.window.new_project()

            create_mock.assert_not_called()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.old_folder)
        self.assertTrue(self.window.inference_page._dirty)
        self.assertEqual(self.window.inference_page.prompt.toPlainText(), "a red fox, not saved")

        # Same reason as MainWindowConfirmContextChangeTest's own Cancel
        # tests above — neutralizes only the teardown close(), registered
        # after setUp()'s so it runs first (LIFO).
        self.addCleanup(setattr, self.window.inference_page, "_dirty", False)

    def test_new_project_inference_guard_false_never_calls_workspace_manager_create(self):
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.inference_page, "confirm_context_change", return_value=False
                ), \
                patch.object(self.window.workspace_manager, "create") as create_mock:
            self.window.new_project()

            create_mock.assert_not_called()

    def test_new_project_guard_order_includes_inference_fifth(self):
        dialog = self._mock_new_project_dialog(self.new_folder)
        order = []

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.prompts_page, "confirm_context_change",
                    side_effect=lambda: order.append("prompts") or True,
                ), patch.object(
                    self.window.characters_page, "confirm_context_change",
                    side_effect=lambda: order.append("characters") or True,
                ), patch.object(
                    self.window.lora_page, "confirm_context_change",
                    side_effect=lambda: order.append("lora") or True,
                ), patch.object(
                    self.window.settings_page, "confirm_context_change",
                    side_effect=lambda: order.append("settings") or True,
                ), patch.object(
                    self.window.inference_page, "confirm_context_change",
                    side_effect=lambda: order.append("inference") or True,
                ), patch(
                    "src.ui.main_window.create_workspace_with_default_character",
                    side_effect=lambda *a, **k: order.append("create"),
                ):
            self.window.new_project()

        self.assertEqual(order, ["prompts", "characters", "lora", "settings", "inference", "create"])

    # ------------------------------------------------------------
    # open_project()
    # ------------------------------------------------------------

    def _precreate_new_folder_project(self):
        # Same reasoning as MainWindowConfirmContextChangeTest's own
        # helper above: a standalone, unwired WorkspaceManager avoids
        # publishing WORKSPACE_CREATED (which would wipe the dirty draft
        # via reset_for_context_change() before open_project() even
        # runs) — only produces a real project.json for
        # self.window.workspace_manager.open() to load.
        WorkspaceManager().create(self.new_folder)

    def test_open_project_dirty_inference_prompt_save_persists_then_switches(self):
        self._precreate_new_folder_project()
        character = self._make_dirty_inference_prompt()

        with patch(
            "src.ui.main_window.QFileDialog.getExistingDirectory",
            return_value=str(self.new_folder),
        ), patch.object(
            self.window.inference_page, "_confirm_discard_before_switch",
            return_value=QMessageBox.Save,
        ), patch(
            "src.ui.pages.inference_page.QInputDialog.getText",
            return_value=("From Inference", True),
        ):
            self.window.open_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        prompts = self._read_old_project_prompts(character.character_id)
        self.assertEqual(len(prompts), 1)
        self.assertEqual(prompts[0]["text"], "a red fox, not saved")

    def test_open_project_dirty_inference_prompt_discard_switches_without_creating(self):
        self._precreate_new_folder_project()
        character = self._make_dirty_inference_prompt()

        with patch(
            "src.ui.main_window.QFileDialog.getExistingDirectory",
            return_value=str(self.new_folder),
        ), patch.object(
            self.window.inference_page, "_confirm_discard_before_switch",
            return_value=QMessageBox.Discard,
        ):
            self.window.open_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        self.assertEqual(self._read_old_project_prompts(character.character_id), [])

    def test_open_project_dirty_inference_prompt_cancel_abandons_open_project_entirely(self):
        self._precreate_new_folder_project()
        self._make_dirty_inference_prompt()

        with patch(
            "src.ui.main_window.QFileDialog.getExistingDirectory",
            return_value=str(self.new_folder),
        ), patch.object(
            self.window.inference_page, "_confirm_discard_before_switch",
            return_value=QMessageBox.Cancel,
        ), patch.object(self.window.workspace_manager, "open") as open_mock:
            self.window.open_project()

            open_mock.assert_not_called()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.old_folder)
        self.assertTrue(self.window.inference_page._dirty)

        self.addCleanup(setattr, self.window.inference_page, "_dirty", False)


class MainWindowInferencePendingResultGuardTest(unittest.TestCase):
    """
    Mission 084: InferencePage.confirm_pending_result_change(), the 6th
    and last guard, appended after the Inference prompt guard (Mission
    083) — same real-Workspace/mocked-modal-dialog idiom as
    MainWindowInferencePromptGuardTest above, applied to
    self._pending_path (a not-yet-Accept/Reject generation result)
    instead of self.prompt. Deliberately a SEPARATE guard/dialog from
    the prompt one — the two drafts are independent (see
    confirm_pending_result_change()'s own docstring) — so these tests
    never touch self.inference_page.prompt/._dirty at all.
    """

    def setUp(self):
        # Mission 097 crash investigation: MainWindow() constructed
        # BEFORE arming the dialog guard — the guard has no
        # responsibility during construction itself, only during the
        # test body and the real close() below. LIFO cleanup order is
        # preserved exactly: window.close() must still run before
        # stop_dialog_guard() at teardown, so stop_dialog_guard's
        # cleanup is registered first (runs last). See
        # docs/missions/MISSION_097.md for the empirical comparison this
        # ordering is based on — applied only to this class, not
        # generalized to the other guard-arming classes, which show no
        # evidence of the same sensitivity.
        self.window = MainWindow()

        self.dialog_guard = start_dialog_guard()
        self.addCleanup(stop_dialog_guard, self.dialog_guard)
        self.addCleanup(self.window.close)

        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.old_folder = Path(self.tmp_dir) / "OldProject"
        self.new_folder = Path(self.tmp_dir) / "NewProject"

    def _make_pending_result(self):
        self.window.workspace_manager.create(self.old_folder)
        outputs_dir = self.old_folder / "outputs"
        outputs_dir.mkdir(parents=True, exist_ok=True)
        generated_path = outputs_dir / "generated.png"
        generated_path.write_bytes(b"fake-png-bytes")

        self.window.inference_page._generation_workspace_root = str(self.old_folder)
        self.window.inference_page._set_pending(str(generated_path))
        self.assertIsNotNone(self.window.inference_page._pending_path)
        return generated_path

    @staticmethod
    def _mock_new_project_dialog(target_path):
        dialog = MagicMock()
        dialog.exec.return_value = QDialog.Accepted
        dialog.target_path = target_path
        return dialog

    # ------------------------------------------------------------
    # new_project()
    # ------------------------------------------------------------

    def test_new_project_pending_accept_persists_then_switches(self):
        generated_path = self._make_pending_result()
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.inference_page, "_confirm_pending_before_switch",
                    return_value="accept",
                ):
            self.window.new_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        # add_images() saved into the OLD workspace's project.json before
        # the switch — read it directly, current_workspace already points
        # to the new (empty) one.
        with open(self.old_folder / "project.json", encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertEqual([img["file_path"] for img in on_disk["images"]], [str(generated_path)])
        self.assertTrue(generated_path.exists())
        self.assertIsNone(self.window.inference_page._pending_path)

    def test_new_project_pending_reject_switches_without_persisting(self):
        generated_path = self._make_pending_result()
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.inference_page, "_confirm_pending_before_switch",
                    return_value="reject",
                ):
            self.window.new_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        self.assertFalse(generated_path.exists())
        self.assertIsNone(self.window.inference_page._pending_path)

    def test_new_project_pending_cancel_abandons_new_project_entirely(self):
        generated_path = self._make_pending_result()
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.inference_page, "_confirm_pending_before_switch",
                    return_value="cancel",
                ), patch.object(self.window.workspace_manager, "create") as create_mock:
            self.window.new_project()

            create_mock.assert_not_called()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.old_folder)
        self.assertEqual(self.window.inference_page._pending_path, str(generated_path))
        self.assertTrue(generated_path.exists())
        self.assertTrue(self.window.inference_page.accept_button.isEnabled())

        # Mission 094: the assertion above already verified the guard's
        # real behavior (Cancel preserves the pending result) — this
        # test-only cleanup, registered after setUp()'s own
        # addCleanup(self.window.close), runs before it (LIFO) so the
        # real closeEvent() reached by that close() never finds a
        # pending result to protect. See MISSION_094.md.
        self.addCleanup(setattr, self.window.inference_page, "_pending_path", None)

    def test_new_project_pending_accept_persistence_failure_refuses_transition(self):
        generated_path = self._make_pending_result()
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.inference_page, "_confirm_pending_before_switch",
                    return_value="accept",
                ), patch.object(
                    WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")
                ), patch("src.ui.pages.inference_page.QMessageBox.critical") as mock_critical, \
                patch.object(self.window.workspace_manager, "create") as create_mock:
            self.window.new_project()

            create_mock.assert_not_called()

        mock_critical.assert_called_once()
        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.old_folder)
        # Distinguishes a real persistence failure (state preserved,
        # retry possible) from the stale-context/missing-file cases
        # tested below, which authorize the transition instead.
        self.assertEqual(self.window.inference_page._pending_path, str(generated_path))
        self.assertTrue(generated_path.exists())

        # Mission 094: see the identical comment above in
        # test_new_project_pending_cancel_abandons_new_project_entirely.
        self.addCleanup(setattr, self.window.inference_page, "_pending_path", None)

    def test_new_project_pending_accept_stale_context_still_authorizes_transition(self):
        # An extremely rare race, not the persistence-failure path above
        # — _accept_pending_result() already destroys the pending result
        # itself in this branch (nothing left to protect), so the guard
        # must let the transition proceed rather than block it for
        # nothing.
        generated_path = self._make_pending_result()
        self.window.inference_page._generation_workspace_root = str(self.tmp_dir) + "/SomeOtherStaleRoot"
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.inference_page, "_confirm_pending_before_switch",
                    return_value="accept",
                ), patch("src.ui.pages.inference_page.QMessageBox.warning"):
            self.window.new_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        self.assertFalse(generated_path.exists())
        self.assertIsNone(self.window.inference_page._pending_path)

    def test_new_project_pending_accept_missing_file_still_authorizes_transition(self):
        generated_path = self._make_pending_result()
        generated_path.unlink()
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.inference_page, "_confirm_pending_before_switch",
                    return_value="accept",
                ), patch("src.ui.pages.inference_page.QMessageBox.warning"):
            self.window.new_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        self.assertIsNone(self.window.inference_page._pending_path)

    def test_new_project_pending_reject_physical_deletion_failure_still_authorizes_transition(self):
        generated_path = self._make_pending_result()
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.inference_page, "_confirm_pending_before_switch",
                    return_value="reject",
                ), patch(
                    "src.ui.pages.inference_page.Path.unlink", side_effect=OSError("permission denied")
                ), patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.window.new_project()

            mock_warning.assert_called_once()

        # Reject never blocks the transition, even when the best-effort
        # physical cleanup itself fails.
        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        self.assertIsNone(self.window.inference_page._pending_path)

    def test_new_project_pending_guard_false_never_calls_workspace_manager_create(self):
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.inference_page, "confirm_pending_result_change", return_value=False
                ), \
                patch.object(self.window.workspace_manager, "create") as create_mock:
            self.window.new_project()

            create_mock.assert_not_called()

    def test_new_project_guard_order_includes_pending_sixth(self):
        dialog = self._mock_new_project_dialog(self.new_folder)
        order = []

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.prompts_page, "confirm_context_change",
                    side_effect=lambda: order.append("prompts") or True,
                ), patch.object(
                    self.window.characters_page, "confirm_context_change",
                    side_effect=lambda: order.append("characters") or True,
                ), patch.object(
                    self.window.lora_page, "confirm_context_change",
                    side_effect=lambda: order.append("lora") or True,
                ), patch.object(
                    self.window.settings_page, "confirm_context_change",
                    side_effect=lambda: order.append("settings") or True,
                ), patch.object(
                    self.window.inference_page, "confirm_context_change",
                    side_effect=lambda: order.append("inference_prompt") or True,
                ), patch.object(
                    self.window.inference_page, "confirm_pending_result_change",
                    side_effect=lambda: order.append("inference_pending") or True,
                ), patch(
                    "src.ui.main_window.create_workspace_with_default_character",
                    side_effect=lambda *a, **k: order.append("create"),
                ):
            self.window.new_project()

        self.assertEqual(
            order,
            ["prompts", "characters", "lora", "settings", "inference_prompt", "inference_pending", "create"],
        )

    # ------------------------------------------------------------
    # open_project()
    # ------------------------------------------------------------

    def _precreate_new_folder_project(self):
        # Same reasoning as MainWindowInferencePromptGuardTest's own
        # helper above — a standalone, unwired WorkspaceManager avoids
        # publishing WORKSPACE_CREATED (which would invalidate the
        # pending result via reset_for_workspace_change() before
        # open_project() even runs) — only produces a real project.json
        # for self.window.workspace_manager.open() to load.
        WorkspaceManager().create(self.new_folder)

    def test_open_project_pending_accept_persists_then_switches(self):
        self._precreate_new_folder_project()
        generated_path = self._make_pending_result()

        with patch(
            "src.ui.main_window.QFileDialog.getExistingDirectory",
            return_value=str(self.new_folder),
        ), patch.object(
            self.window.inference_page, "_confirm_pending_before_switch",
            return_value="accept",
        ):
            self.window.open_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        with open(self.old_folder / "project.json", encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertEqual([img["file_path"] for img in on_disk["images"]], [str(generated_path)])
        self.assertTrue(generated_path.exists())

    def test_open_project_pending_reject_switches_without_persisting(self):
        self._precreate_new_folder_project()
        generated_path = self._make_pending_result()

        with patch(
            "src.ui.main_window.QFileDialog.getExistingDirectory",
            return_value=str(self.new_folder),
        ), patch.object(
            self.window.inference_page, "_confirm_pending_before_switch",
            return_value="reject",
        ):
            self.window.open_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        self.assertFalse(generated_path.exists())

    def test_open_project_pending_cancel_abandons_open_project_entirely(self):
        self._precreate_new_folder_project()
        generated_path = self._make_pending_result()

        with patch(
            "src.ui.main_window.QFileDialog.getExistingDirectory",
            return_value=str(self.new_folder),
        ), patch.object(
            self.window.inference_page, "_confirm_pending_before_switch",
            return_value="cancel",
        ), patch.object(self.window.workspace_manager, "open") as open_mock:
            self.window.open_project()

            open_mock.assert_not_called()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.old_folder)
        self.assertEqual(self.window.inference_page._pending_path, str(generated_path))
        self.assertTrue(generated_path.exists())

        # Mission 094: see the identical comment above in
        # test_new_project_pending_cancel_abandons_new_project_entirely.
        self.addCleanup(setattr, self.window.inference_page, "_pending_path", None)

    # ------------------------------------------------------------
    # Mission 094: dedicated proof of the lifetime-gap fix itself
    # ------------------------------------------------------------

    def test_pending_cleanup_prevents_real_dialog_reaching_close(self):
        """
        Mission 094: dedicated proof that the addCleanup(setattr, ...,
        "_pending_path", None) fix added to the 3 Cancel/persistence-
        failure tests above genuinely neutralizes the real guard before
        window.close() runs — not merely that those tests happen to
        stay green, which could also occur for an unrelated reason.
        Reproduces the exact failing sequence documented in
        MISSION_093.md/MISSION_094.md: a Cancel scenario leaves
        _pending_path set, the mock's scope exits for real, then the
        real teardown cleanup chain (doCleanups()) runs with
        QMessageBox itself patched, so any real dialog construction
        attempt is directly observable rather than silently swallowed
        or left blocking.
        """
        generated_path = self._make_pending_result()
        dialog = self._mock_new_project_dialog(self.new_folder)

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog), \
                patch.object(
                    self.window.inference_page, "_confirm_pending_before_switch",
                    return_value="cancel",
                ), patch.object(self.window.workspace_manager, "create"):
            self.window.new_project()

        # Functional behavior verified here, exactly like the Cancel
        # test above — the guard genuinely preserved the pending
        # result while still inside the mock's scope.
        self.assertEqual(self.window.inference_page._pending_path, str(generated_path))

        self.addCleanup(setattr, self.window.inference_page, "_pending_path", None)

        # The mock's scope has already exited above. Run the exact
        # cleanup chain unittest will run at teardown right now, with
        # QMessageBox patched so a real dialog construction attempt is
        # directly observable — this proves _confirm_pending_before_
        # switch() (and therefore QMessageBox) is never reached, not
        # just that no visible dialog happened to appear.
        with patch("src.ui.pages.inference_page.QMessageBox") as mock_box:
            self.doCleanups()
            mock_box.assert_not_called()

    def test_dialog_guard_converts_a_genuinely_unexpected_dialog_into_a_clean_failure(self):
        """
        Mission 094: positive proof that the safety net armed on this
        class in setUp() (defense in depth, independent of the
        _pending_path cleanup fix above) is genuinely effective in
        this class's own context — mirrors
        QtDialogSafetyNetTest's own demonstration
        (test_qt_dialog_safety_net.py) but exercises this class's
        actual armed guard instance, proving a real unmocked dialog
        reached here would be converted into a clean, descriptive
        UnexpectedDialogError rather than left blocking for a human
        click.
        """
        def trigger():
            QMessageBox.warning(self.window, "Mission 094 Test Title", "Mission 094 Test Text")
            stop_dialog_guard(self.dialog_guard)

        exception = assert_dialog_guard_intercepts_promptly(self, trigger)
        self.assertIn("Mission 094 Test Title", str(exception))


class MainWindowNewOpenGenerationActiveNonRegressionTest(unittest.TestCase):
    """
    Mission 085: New Project and Open Project deliberately gain NO new
    guard for a genuinely active generation. The mini-audit empirically
    confirmed neither transition touches
    InferencePage._generation_workspace_root, so when the generation
    later finishes, _workspace_context_matches() correctly detects the
    real Workspace change and discards the result silently — exactly
    the intentional, tested Mission 014 contract, structurally
    different from Close/Rename (see MISSION_085.md). These tests
    freeze that already-correct behavior as an explicit non-regression
    baseline for this mission.
    """

    def setUp(self):
        self.dialog_guard = start_dialog_guard()
        self.addCleanup(stop_dialog_guard, self.dialog_guard)

        self.window = MainWindow()
        self.addCleanup(self.window.close)

        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.old_folder = Path(self.tmp_dir) / "OldProject"
        self.new_folder = Path(self.tmp_dir) / "NewProject"
        self.window.workspace_manager.create(self.old_folder)

    def _start_controlled_generation(self, output_filename="controlled.png"):
        outputs_dir = self.old_folder / "outputs"
        outputs_dir.mkdir(parents=True, exist_ok=True)
        output_path = outputs_dir / output_filename
        started = threading.Event()
        release = threading.Event()
        self.window.generation_manager.generate = MagicMock(
            side_effect=_controlled_generate(output_path, started, release)
        )
        # Mission 115: this class is about New/Open Project's pre-
        # existing (lack of) generation guard, not ComfyUI Local's own
        # lifecycle — a fresh MainWindow's real comfyui_lifecycle_manager
        # starts STOPPED with a blank comfyui_path/comfyui_install_path
        # (default ApplicationSettings), which would otherwise make
        # Generate hold a pending Start that immediately fails, never
        # reaching the controlled mock below. Forced RUNNING_OWNED only
        # transiently to get past Generate's own gate, then restored to
        # STOPPED once the worker is genuinely in flight so this class's
        # own New/Open Project calls never hit M114's unrelated
        # RUNNING_OWNED confirm_safe_to_close()-style dialog either
        # (same convention as MainWindowCloseEventRealStateTest's own
        # _start_controlled_generation()).
        from src.ui.comfyui_lifecycle_manager import RUNNING_OWNED, STOPPED
        self.window.comfyui_lifecycle_manager._state = RUNNING_OWNED
        self.window.inference_page.prompt.blockSignals(True)
        self.window.inference_page.prompt.setPlainText("a test prompt")
        self.window.inference_page.prompt.blockSignals(False)
        self.window.inference_page._dirty = False
        self.window.inference_page.generate_button.click()
        self.assertTrue(started.wait(timeout=15.0), "worker never reached the controlled mock")
        self.assertTrue(self.window.inference_page.is_generation_active())
        self.window.comfyui_lifecycle_manager._state = STOPPED
        return output_path, release

    def test_new_project_proceeds_without_blocking_during_active_generation(self):
        output_path, release = self._start_controlled_generation()

        dialog = MagicMock()
        dialog.exec.return_value = QDialog.Accepted
        dialog.target_path = self.new_folder

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog):
            self.window.new_project()

        # Unlike Close/Rename, this must proceed immediately — the
        # active generation keeps running in the background, unaware
        # the Workspace changed underneath it.
        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        self.assertTrue(self.window.inference_page.is_generation_active())

        release.set()
        self.assertTrue(_wait_until(lambda: output_path.exists(), timeout=30.0))
        _wait_until(lambda: self.window.inference_page._pending_path is None, timeout=30.0)
        # Mission 014: the result was born in the old Workspace, which
        # is no longer current — discarded silently, never surfaced as
        # a pending result the user could Accept into the new project.
        self.assertIsNone(self.window.inference_page._pending_path)

        # Mission 091: let the worker's deferred finished/thread.finished
        # signals actually settle before addCleanup's real window.close()
        # runs — otherwise it can still observe is_generation_active()
        # True for a brief window and show the real "generation active"
        # guard dialog on close.
        _wait_until(lambda: self.window.inference_page._thread is None, timeout=30.0)

    def test_open_project_proceeds_without_blocking_during_active_generation(self):
        WorkspaceManager().create(self.new_folder)
        output_path, release = self._start_controlled_generation()

        with patch(
            "src.ui.main_window.QFileDialog.getExistingDirectory",
            return_value=str(self.new_folder),
        ):
            self.window.open_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)
        self.assertTrue(self.window.inference_page.is_generation_active())

        release.set()
        self.assertTrue(_wait_until(lambda: output_path.exists(), timeout=30.0))
        _wait_until(lambda: self.window.inference_page._pending_path is None, timeout=30.0)
        self.assertIsNone(self.window.inference_page._pending_path)

        # Mission 091: see the identical comment in
        # test_new_project_proceeds_without_blocking_during_active_generation.
        _wait_until(lambda: self.window.inference_page._thread is None, timeout=30.0)

    def test_new_project_result_from_old_workspace_never_persisted_anywhere(self):
        output_path, release = self._start_controlled_generation()

        dialog = MagicMock()
        dialog.exec.return_value = QDialog.Accepted
        dialog.target_path = self.new_folder
        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog):
            self.window.new_project()

        release.set()
        self.assertTrue(_wait_until(lambda: output_path.exists(), timeout=30.0))
        _wait_until(lambda: self.window.inference_page._pending_path is None, timeout=30.0)

        # Neither the abandoned old project nor the new one ever
        # references the file — it is a harmless orphan on disk, never
        # a silent data-integrity issue (same accepted shape as any
        # other Reject).
        with open(self.old_folder / "project.json", encoding="utf-8") as f:
            old_on_disk = json.load(f)
        self.assertEqual(old_on_disk["images"], [])
        with open(self.new_folder / "project.json", encoding="utf-8") as f:
            new_on_disk = json.load(f)
        self.assertEqual(new_on_disk["images"], [])

        # Mission 091: see the identical comment in
        # test_new_project_proceeds_without_blocking_during_active_generation.
        _wait_until(lambda: self.window.inference_page._thread is None, timeout=30.0)

    def test_no_crash_when_generation_finishes_well_after_new_project(self):
        # Non-regression: no exception, no crash, regardless of how long
        # after the switch the deferred signal actually lands.
        output_path, release = self._start_controlled_generation()

        dialog = MagicMock()
        dialog.exec.return_value = QDialog.Accepted
        dialog.target_path = self.new_folder
        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog):
            self.window.new_project()

        _wait_until(lambda: False, timeout=0.5)  # let a little real time pass first
        release.set()
        self.assertTrue(_wait_until(lambda: output_path.exists(), timeout=30.0))
        _wait_until(lambda: self.window.inference_page._thread is None, timeout=30.0)
        self.assertIsNone(self.window.inference_page._thread)


class MainWindowTrainingTerminalizationDeferredJobTest(unittest.TestCase):
    """
    Mission 161: proves the real, in-session exit this mission adds —
    on a genuine MainWindow, not just an isolated boolean check — for a
    Training Job whose process has genuinely finished but whose
    terminal persistence failed and was explicitly deferred by the
    user. Mirrors MainWindowNewOpenGenerationActiveNonRegressionTest's
    own real-MainWindow methodology above.
    """

    def setUp(self):
        self.dialog_guard = start_dialog_guard()
        self.addCleanup(stop_dialog_guard, self.dialog_guard)

        self.window = MainWindow()
        self.addCleanup(self.window.close)

        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.old_folder = Path(self.tmp_dir) / "OldProject"
        self.new_folder = Path(self.tmp_dir) / "NewProject"

    def _make_training_with_deferred_job(self, folder, name="Session 1"):
        create_workspace_with_default_character(
            self.window.workspace_manager, self.window.character_manager, folder
        )
        dataset = self.window.dataset_manager.create("Portraits")
        source_dir = Path(self.tmp_dir) / f"Source-{folder.name}"
        source_dir.mkdir(parents=True, exist_ok=True)
        image_path = source_dir / "a.png"
        image_path.write_bytes(b"fake-png-bytes")
        dataset.images = [Image(image_id=str(image_path), file_path=str(image_path))]

        training = self.window.training_manager.create(name, dataset.dataset_id)
        self.window.training_manager.select(training.training_id)
        self.window.training_manager.update(
            base_model_source="models/v1-5-pruned.safetensors",
            architecture=TRAINING_ARCHITECTURE_SD15,
            resolution=512,
        )

        with patch("src.ui.pages.training_page.TrainingJobRunner") as mock_runner_cls:
            self.window.training_page.start_training()
        mock_runner_cls.return_value.start.assert_called_once()
        job = training.jobs[0]

        # Induces the persistence failure, then "Continuer" — simulated
        # via clickedButton() returning None, the empirically-verified
        # real Qt behavior for a QMessageBox closed by X/Escape (see
        # MISSION_161.md) — production code treats it identically to an
        # explicit Continuer click (anything that is not retry_button).
        with patch.object(
            self.window.workspace_manager, "save", side_effect=WorkspaceManagerError("disk full")
        ), patch("src.ui.pages.training_page.QMessageBox") as mock_qmessagebox_cls:
            mock_box = mock_qmessagebox_cls.return_value
            mock_box.addButton.side_effect = [
                MagicMock(name="retry_button"), MagicMock(name="continue_button")
            ]
            mock_box.clickedButton.return_value = None
            self.window.training_page._on_job_finished(
                TRAINING_JOB_STATE_SUCCEEDED, "", job.expected_output_path
            )

        return training, job

    def test_deferred_job_after_continue_lets_new_project_proceed_for_real(self):
        training, job = self._make_training_with_deferred_job(self.old_folder)

        # The Domain was never lied to, and this Page-level exemption
        # already covers all 4 MainWindow guards identically (New/Open/
        # Rename/Close all call this exact same method) — one full,
        # real end-to-end drive-through (New) plus this direct
        # assertion together prove the other 3 without needing to
        # repeat the whole fixture 3 more times.
        self.assertTrue(self.window.training_manager.has_active_job())
        self.assertEqual(self.window.training_page._deferred_job_id, job.job_id)
        self.assertTrue(
            self.window.training_page.confirm_no_active_training("should not block")
        )

        # Mission 161 §11: the deferred Job's own Training still refuses
        # deletion while its Domain state remains active, checked here
        # in the still-current context — this mission only lets the
        # user leave the context, never silently discards the
        # unresolved Job.
        with self.assertRaises(TrainingActiveError):
            self.window.training_manager.delete(training.training_id)

        dialog = MagicMock()
        dialog.exec.return_value = QDialog.Accepted
        dialog.target_path = self.new_folder

        with patch("src.ui.main_window.NewProjectDialog", return_value=dialog):
            self.window.new_project()

        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.new_folder)

    def test_a_genuinely_active_job_still_blocks_new_project_even_with_a_different_deferred_job(self):
        _, deferred_job = self._make_training_with_deferred_job(self.old_folder, name="Deferred Session")

        # A second, real Training whose Job is genuinely left active
        # (no persistence failure at all) — must still block, proving
        # the exemption is scoped strictly to self._deferred_job_id,
        # never a blanket bypass of has_active_job()'s underlying scan.
        active_dataset = self.window.dataset_manager.create("Other Dataset")
        source_dir = Path(self.tmp_dir) / "Source-Active"
        source_dir.mkdir(parents=True, exist_ok=True)
        image_path = source_dir / "b.png"
        image_path.write_bytes(b"fake-png-bytes")
        active_dataset.images = [Image(image_id=str(image_path), file_path=str(image_path))]

        active_training = self.window.training_manager.create("Active Session", active_dataset.dataset_id)
        self.window.training_manager.select(active_training.training_id)
        self.window.training_manager.update(
            base_model_source="models/v1-5-pruned.safetensors",
            architecture=TRAINING_ARCHITECTURE_SD15,
            resolution=512,
        )
        # Created directly via the Manager, not training_page.start_
        # training() — the Page's own start_training() now correctly
        # refuses (self._deferred_job_id is already set from the first
        # Training above), exactly the structural guard Mission 161
        # requires; this active Job represents Domain state that could
        # equally have been left by any other session/path, independent
        # of how it was created.
        self.window.training_manager.prepare_onetrainer_config(active_training.training_id)
        active_job = self.window.training_manager.create_job(active_training.training_id)
        self.window.training_manager.update_job_state(active_job.job_id, TRAINING_JOB_STATE_RUNNING)

        # confirm_no_active_training()'s blocked path shows a real
        # QMessageBox.warning() (src/ui/pages/training_page.py) — patched
        # here, not on main_window, since that is where it actually lives.
        with patch("src.ui.pages.training_page.QMessageBox"):
            self.assertFalse(
                self.window.training_page.confirm_no_active_training("should block")
            )

            dialog = MagicMock()
            dialog.exec.return_value = QDialog.Accepted
            dialog.target_path = self.new_folder

            with patch("src.ui.main_window.NewProjectDialog", return_value=dialog):
                self.window.new_project()

        # Blocked — the Workspace never actually changed.
        self.assertEqual(self.window.workspace_manager.current_workspace.root, self.old_folder)

        # Resolves the genuinely active Job before addCleanup's real
        # window.close() runs — otherwise closeEvent()'s own real,
        # unpatched confirm_no_active_training() guard would show a
        # real, unhandled QMessageBox during teardown (same methodology
        # as MainWindowNewOpenGenerationActiveNonRegressionTest's own
        # settle-before-close comments above). The already-deferred Job
        # from _make_training_with_deferred_job() is left exactly as is
        # — closing is blocked by the real active Job alone until this.
        self.window.training_manager.update_job_state(active_job.job_id, TRAINING_JOB_STATE_SUCCEEDED)


if __name__ == "__main__":
    unittest.main()
