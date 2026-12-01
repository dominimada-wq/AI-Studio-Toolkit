"""
Real-widget coverage for ImagesPage: the existing "Importer des
images" flow (Workspace.images, unchanged) plus Mission 015's enlarged
preview wiring (double-click and the "Voir en grand" button, both
opening the same ImagePreviewDialog). ImagePreviewDialog.exec() is
patched throughout — a real modal exec() would block the test process
(same lesson as Mission 014's QMessageBox hang) — these tests validate
the wiring, not the dialog itself (see test_image_preview_dialog.py
for that).

Mission 019 extends this file with the icon-mode gallery: thumbnails,
short filename label, full-path tooltip, and Qt.UserRole as the sole
source of truth for file_path (item.text() is presentation only, never
read by _on_item_double_clicked/_on_enlarge_clicked anymore).

Mission 028: WorkspaceManager.add_images() now physically copies each
source into <workspace_root>/images/ instead of merely referencing it
— every fixture below distinguishes the external source it hands to
add_images() from the internal copy path the app actually renders
(read back from Workspace.images after the call), since the two are
no longer the same string. Tests that specifically exercise a
file the widget cannot load (missing/invalid content) now write a
real-but-unloadable file rather than a genuinely non-existent path —
add_images() itself now requires the source to exist (Mission 028
copies it), so a source that was never on disk can no longer become a
persisted Image at all; a real file with unparsable bytes exercises
the exact same QPixmap-load-failure/fallback-icon path.
"""

import contextlib
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import ANY, MagicMock, patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication, QDialog, QListWidget

from src.core.event_bus import EventBus
from src.domain.generation_metadata import GenerationMetadata
from src.domain.image import Image
from src.infrastructure.external_open import ExternalOpenError
from src.infrastructure.storage.workspace_storage import WorkspaceStorage, WorkspaceStorageError
from src.managers.character_manager import CharacterManager
from src.managers.dataset_manager import DatasetManager
from src.managers.lora_manager import LoRAManager
from src.managers.workspace_lifecycle import create_workspace_with_default_character
from src.managers.workspace_manager import WorkspaceManager, WORKSPACE_CREATED, WORKSPACE_SAVED
from src.ui.pages.images_page import ImagesPage
from tests.integration._qt_dialog_safety_net import start_dialog_guard, stop_dialog_guard

_app = QApplication.instance() or QApplication([])


def _make_png(path: str, width: int = 4, height: int = 4) -> None:
    pixmap = QPixmap(width, height)
    pixmap.fill()
    assert pixmap.save(path, "PNG")


class ImagesPageTest(unittest.TestCase):

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "ImagesProject"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.page = ImagesPage(self.workspace_manager)

        for event_name in (WORKSPACE_CREATED, WORKSPACE_SAVED):
            self.event_bus.subscribe(event_name, self.page.update_images)

        # self.image_path is the external source handed to add_images();
        # self.internal_image_path is the internal copy the app actually
        # renders afterward (Mission 028) — the two are deliberately
        # different paths on disk.
        self.image_path = str(Path(self.tmp_dir) / "existing.png")
        Path(self.image_path).write_bytes(b"fake-png-bytes")
        self.workspace_manager.add_images([self.image_path])
        self.internal_image_path = self.workspace_manager.current_workspace.images[0].file_path

    def _row_for_path(self, file_path):
        """Row of the gallery item whose Qt.UserRole is `file_path` (None if absent): items are located by identity, never by position."""
        for i in range(self.page.list_widget.count()):
            if self.page.list_widget.item(i).data(Qt.UserRole) == file_path:
                return i
        return None

    def _item_for_path(self, file_path):
        row = self._row_for_path(file_path)
        return self.page.list_widget.item(row) if row is not None else None

    # --- Selection -> button state ---

    def test_enlarge_button_disabled_without_selection(self):
        self.assertIsNone(self.page.list_widget.currentItem())
        self.assertFalse(self.page.enlarge_button.isEnabled())

    def test_enlarge_button_enabled_once_an_item_is_selected(self):
        self.page.list_widget.setCurrentRow(0)

        self.assertTrue(self.page.enlarge_button.isEnabled())

    # --- Button / double-click both open the same dialog ---

    @patch("src.ui.pages.images_page.ImagePreviewDialog")
    def test_enlarge_button_opens_the_selected_file_path(self, mock_dialog_cls):
        self.page.list_widget.setCurrentRow(0)

        self.page.enlarge_button.click()

        mock_dialog_cls.assert_called_once_with(self.internal_image_path, parent=self.page, generation_parameters=ANY)
        mock_dialog_cls.return_value.exec.assert_called_once()

    @patch("src.ui.pages.images_page.ImagePreviewDialog")
    def test_double_click_opens_the_same_file_path(self, mock_dialog_cls):
        item = self.page.list_widget.item(0)

        self.page._on_item_double_clicked(item)

        mock_dialog_cls.assert_called_once_with(self.internal_image_path, parent=self.page, generation_parameters=ANY)
        mock_dialog_cls.return_value.exec.assert_called_once()

    @patch("src.ui.pages.images_page.ImagePreviewDialog")
    def test_enlarge_button_with_no_selection_is_a_no_op(self, mock_dialog_cls):
        self.page.enlarge_button.click()

        mock_dialog_cls.assert_not_called()

    # --- Missing file: dialog is still opened, no Domain mutation ---

    @patch("src.ui.pages.images_page.ImagePreviewDialog")
    def test_missing_file_opens_dialog_without_mutating_domain(self, mock_dialog_cls):
        # Deletes the internal copy (the file the app actually
        # references after import) — deleting self.image_path (the
        # external source) would no longer be relevant post-Mission-028,
        # since the app never depends on it again once copied.
        Path(self.internal_image_path).unlink()
        self.page.list_widget.setCurrentRow(0)

        self.page.enlarge_button.click()

        mock_dialog_cls.assert_called_once_with(self.internal_image_path, parent=self.page, generation_parameters=ANY)
        self.assertEqual(len(self.workspace_manager.current_workspace.images), 1)
        self.assertEqual(
            self.workspace_manager.current_workspace.images[0].file_path,
            self.internal_image_path,
        )

    # --- Consultation is read-only ---

    # --- Refresh (WORKSPACE_SAVED) preserves a still-valid selection (Mission 082) ---

    def test_refresh_after_adding_another_image_preserves_previous_selection(self):
        # Mission 082: a WORKSPACE_SAVED rebuild (here, another import)
        # must preserve a selection whose underlying item still exists —
        # this used to be silently wiped by every rebuild, even one
        # unrelated to the selected item itself. Superseded the previous
        # (opposite) assertion this test made pre-Mission-082.
        self.page.list_widget.setCurrentRow(0)
        self.assertTrue(self.page.enlarge_button.isEnabled())

        second_path = str(Path(self.tmp_dir) / "second.png")
        Path(second_path).write_bytes(b"fake-png-bytes-2")
        self.workspace_manager.add_images([second_path])

        self.assertIsNotNone(self.page.list_widget.currentItem())
        self.assertEqual(self.page.list_widget.currentItem().data(Qt.UserRole), self.internal_image_path)
        self.assertTrue(self.page.enlarge_button.isEnabled())
        # The newly added image must never be selected artificially.
        self.assertEqual(len(self.page.list_widget.selectedItems()), 1)

    def test_refresh_with_no_prior_selection_leaves_button_disabled(self):
        self.assertFalse(self.page.enlarge_button.isEnabled())

        second_path = str(Path(self.tmp_dir) / "second_b.png")
        Path(second_path).write_bytes(b"fake-png-bytes-2")
        self.workspace_manager.add_images([second_path])

        self.assertIsNone(self.page.list_widget.currentItem())
        self.assertFalse(self.page.enlarge_button.isEnabled())

    # Mission 082: test_selecting_again_after_refresh_re_enables_the_button
    # removed — it exercised re-selecting after a refresh-induced wipe
    # that no longer happens; superseded by
    # test_refresh_after_adding_another_image_preserves_previous_selection
    # above and by ImagesPageSelectionPreservationTest below.

    # --- Repeated consultation ---

    @patch("src.ui.pages.images_page.ImagePreviewDialog")
    def test_enlarge_button_opened_twice_in_a_row_opens_dialog_each_time(self, mock_dialog_cls):
        self.page.list_widget.setCurrentRow(0)

        self.page.enlarge_button.click()
        self.page.enlarge_button.click()

        self.assertEqual(mock_dialog_cls.call_count, 2)
        mock_dialog_cls.assert_called_with(self.internal_image_path, parent=self.page, generation_parameters=ANY)
        self.assertEqual(mock_dialog_cls.return_value.exec.call_count, 2)
        self.assertEqual(len(self.workspace_manager.current_workspace.images), 1)

    @patch("src.ui.pages.images_page.ImagePreviewDialog")
    def test_consultation_never_calls_add_images_or_save(self, mock_dialog_cls):
        with patch.object(
            self.workspace_manager, "add_images", wraps=self.workspace_manager.add_images
        ) as add_images_spy, patch.object(
            self.workspace_manager, "save", wraps=self.workspace_manager.save
        ) as save_spy:
            self.page.list_widget.setCurrentRow(0)
            self.page.enlarge_button.click()

            item = self.page.list_widget.item(0)
            self.page._on_item_double_clicked(item)

            add_images_spy.assert_not_called()
            save_spy.assert_not_called()

        self.assertEqual(len(self.workspace_manager.current_workspace.images), 1)

    # --- Mission 019: icon-mode gallery ---

    def test_list_widget_uses_icon_mode(self):
        self.assertEqual(self.page.list_widget.viewMode(), QListWidget.IconMode)

    def test_valid_image_item_has_icon_short_label_tooltip_and_user_role(self):
        real_image_path = str(Path(self.tmp_dir) / "real.png")
        _make_png(real_image_path)

        self.workspace_manager.add_images([real_image_path])
        internal_real_path = self.workspace_manager.current_workspace.images[-1].file_path

        # Located by identity: with the default criterion (most recent
        # addition first) the position of this item is not what the test is about.
        item = self._item_for_path(internal_real_path)

        self.assertFalse(item.icon().isNull())
        self.assertEqual(item.text(), "real.png")
        self.assertEqual(item.toolTip(), internal_real_path)
        self.assertEqual(item.data(Qt.UserRole), internal_real_path)

    def test_missing_file_item_still_created_with_fallback_icon_and_user_role(self):
        # Mission 028: add_images() now requires the source to exist on
        # disk (it is physically copied) — a genuinely non-existent
        # source can no longer become a persisted Image at all. A real
        # file with unparsable content exercises the exact same
        # QPixmap-load-failure/fallback-icon path a missing file used
        # to, without contradicting the new copy contract.
        broken_source = str(Path(self.tmp_dir) / "does_not_exist.png")
        Path(broken_source).write_bytes(b"not a real png")

        self.workspace_manager.add_images([broken_source])
        internal_path = self.workspace_manager.current_workspace.images[-1].file_path

        # Mission 048: the gallery is now sorted by filename, so the
        # just-added item is no longer guaranteed to land at the last
        # position ("does_not_exist.png" sorts before "existing.png") —
        # located by identity (Qt.UserRole) instead, same pattern as
        # test_delete_confirmed_for_external_image_removes_reference_but_keeps_file
        # below.
        item = next(
            self.page.list_widget.item(i)
            for i in range(self.page.list_widget.count())
            if self.page.list_widget.item(i).data(Qt.UserRole) == internal_path
        )

        self.assertIsNotNone(item)
        self.assertFalse(item.icon().isNull())
        self.assertEqual(item.text(), "does_not_exist.png")
        self.assertEqual(item.toolTip(), internal_path)
        self.assertEqual(item.data(Qt.UserRole), internal_path)

    def test_invalid_non_image_file_item_still_created_with_fallback_icon(self):
        invalid_path = str(Path(self.tmp_dir) / "invalid.png")
        Path(invalid_path).write_bytes(b"this is definitely not a png")

        self.workspace_manager.add_images([invalid_path])
        internal_path = self.workspace_manager.current_workspace.images[-1].file_path

        # Located by identity, not by position (see the previous test).
        item = self._item_for_path(internal_path)

        self.assertIsNotNone(item)
        self.assertFalse(item.icon().isNull())
        self.assertEqual(item.data(Qt.UserRole), internal_path)

    def test_missing_file_gallery_item_still_opens_preview_and_supports_selection(self):
        broken_source = str(Path(self.tmp_dir) / "gone.png")
        Path(broken_source).write_bytes(b"not a real png either")

        self.workspace_manager.add_images([broken_source])
        internal_path = self.workspace_manager.current_workspace.images[-1].file_path

        # Row located by identity, not by position (see the previous tests).
        row = self._row_for_path(internal_path)
        self.assertIsNotNone(row)
        self.page.list_widget.setCurrentRow(row)

        self.assertTrue(self.page.enlarge_button.isEnabled())

        with patch("src.ui.pages.images_page.ImagePreviewDialog") as mock_dialog_cls:
            self.page.enlarge_button.click()
            mock_dialog_cls.assert_called_once_with(internal_path, parent=self.page, generation_parameters=ANY)

    def test_multiple_images_each_item_has_its_own_user_role(self):
        second_path = str(Path(self.tmp_dir) / "multi_second.png")
        third_path = str(Path(self.tmp_dir) / "multi_third.png")
        _make_png(second_path)
        _make_png(third_path)

        self.workspace_manager.add_images([second_path, third_path])
        internal_paths = {
            image.file_path for image in self.workspace_manager.current_workspace.images
        }

        roles = {
            self.page.list_widget.item(i).data(Qt.UserRole)
            for i in range(self.page.list_widget.count())
        }

        self.assertEqual(roles, internal_paths)

    # --- Mission 046: "Supprimer" ---

    def _confirm_delete(self, accept: bool):
        """
        Patches QMessageBox so that delete_selected_images()'s
        confirmation dialog is answered programmatically — accept=True
        clicks the labeled accept button, accept=False clicks
        "Annuler" — without ever showing a real modal.
        """
        patcher = patch("src.ui.pages.images_page.QMessageBox")
        mock_cls = patcher.start()
        self.addCleanup(patcher.stop)

        accept_sentinel = object()
        cancel_sentinel = object()
        box_instance = mock_cls.return_value
        box_instance.addButton.side_effect = [accept_sentinel, cancel_sentinel]
        box_instance.clickedButton.return_value = (
            accept_sentinel if accept else cancel_sentinel
        )

        return mock_cls

    def test_list_widget_uses_extended_selection(self):
        self.assertEqual(self.page.list_widget.selectionMode(), QListWidget.ExtendedSelection)

    def test_delete_button_disabled_without_selection(self):
        self.assertFalse(self.page.delete_button.isEnabled())

    def test_delete_button_enabled_with_single_selection(self):
        self.page.list_widget.item(0).setSelected(True)

        self.assertTrue(self.page.delete_button.isEnabled())

    def test_delete_button_enabled_with_multiple_selection(self):
        second_path = str(Path(self.tmp_dir) / "second.png")
        _make_png(second_path)
        self.workspace_manager.add_images([second_path])

        self.page.list_widget.item(0).setSelected(True)
        self.page.list_widget.item(1).setSelected(True)

        self.assertTrue(self.page.delete_button.isEnabled())

    def test_delete_with_no_selection_is_a_no_op(self):
        mock_cls = self._confirm_delete(accept=True)

        self.page.delete_selected_images()

        mock_cls.assert_not_called()

    def test_delete_confirmed_for_internal_image_deletes_file_and_removes_reference(self):
        self._confirm_delete(accept=True)
        self.page.list_widget.item(0).setSelected(True)

        self.page.delete_selected_images()

        self.assertFalse(Path(self.internal_image_path).exists())
        self.assertEqual(self.workspace_manager.current_workspace.images, [])
        # Refreshed solely via the pre-existing WORKSPACE_SAVED wiring —
        # no manual update_images() call anywhere in this test.
        self.assertEqual(self.page.list_widget.count(), 0)

    def test_delete_cancelled_leaves_everything_unchanged(self):
        self._confirm_delete(accept=False)
        self.page.list_widget.item(0).setSelected(True)

        self.page.delete_selected_images()

        self.assertTrue(Path(self.internal_image_path).exists())
        self.assertEqual(len(self.workspace_manager.current_workspace.images), 1)
        self.assertEqual(self.page.list_widget.count(), 1)

    def test_delete_confirmed_for_external_image_removes_reference_but_keeps_file(self):
        external_path = str(Path(self.tmp_dir) / "outside.png")
        Path(external_path).write_bytes(b"external-bytes")
        self.workspace_manager.current_workspace.images.append(
            Image(image_id="ext-1", file_path=external_path)
        )
        self.workspace_manager.save()
        self.page.update_images(self.workspace_manager.current_workspace.to_dict())

        self._confirm_delete(accept=True)
        item = next(
            self.page.list_widget.item(i)
            for i in range(self.page.list_widget.count())
            if self.page.list_widget.item(i).data(Qt.UserRole) == external_path
        )
        item.setSelected(True)

        self.page.delete_selected_images()

        self.assertTrue(Path(external_path).exists())
        internal_paths = {
            image.file_path for image in self.workspace_manager.current_workspace.images
        }
        self.assertNotIn(external_path, internal_paths)

    def test_delete_mixed_selection_deletes_internal_and_only_removes_external_reference(self):
        external_path = str(Path(self.tmp_dir) / "outside_mixed.png")
        Path(external_path).write_bytes(b"external-bytes")
        self.workspace_manager.current_workspace.images.append(
            Image(image_id="ext-2", file_path=external_path)
        )
        self.workspace_manager.save()
        self.page.update_images(self.workspace_manager.current_workspace.to_dict())

        self._confirm_delete(accept=True)
        for i in range(self.page.list_widget.count()):
            self.page.list_widget.item(i).setSelected(True)

        self.page.delete_selected_images()

        self.assertFalse(Path(self.internal_image_path).exists())
        self.assertTrue(Path(external_path).exists())
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

    def test_delete_blocked_when_image_is_referenced_by_a_dataset(self):
        # CharacterManager only auto-creates the principal Character in
        # response to WORKSPACE_CREATED — already published by setUp()
        # before this Manager existed, so the Character is created
        # explicitly here instead of relying on that auto-creation.
        character_manager = CharacterManager(self.workspace_manager, event_bus=self.event_bus)
        character = character_manager.create("Aria")
        character_manager.select(character.character_id)
        dataset_manager = DatasetManager(
            character_manager, self.workspace_manager, event_bus=self.event_bus
        )
        dataset = dataset_manager.create("Portraits")
        dataset_manager.select(dataset.dataset_id)
        dataset_manager.add_images([self.internal_image_path])

        mock_cls = self._confirm_delete(accept=True)
        self.page.list_widget.item(0).setSelected(True)

        self.page.delete_selected_images()

        mock_cls.warning.assert_called_once()
        mock_cls.return_value.exec.assert_not_called()
        self.assertTrue(Path(self.internal_image_path).exists())
        self.assertEqual(len(self.workspace_manager.current_workspace.images), 1)
        self.assertEqual(len(dataset_manager.active_dataset.images), 1)

    # --- Mission 066: persistence-first remove_images() failure modes ---

    def test_delete_confirmed_but_save_fails_shows_error_and_deletes_nothing(self):
        mock_cls = self._confirm_delete(accept=True)
        self.page.list_widget.item(0).setSelected(True)

        with patch.object(WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")):
            self.page.delete_selected_images()

        mock_cls.critical.assert_called_once()
        mock_cls.warning.assert_not_called()
        self.assertTrue(Path(self.internal_image_path).exists())
        self.assertEqual(len(self.workspace_manager.current_workspace.images), 1)
        # No WORKSPACE_SAVED was published — the list was never rebuilt.
        self.assertEqual(self.page.list_widget.count(), 1)

    def test_delete_confirmed_but_unlink_fails_shows_warning_and_still_persists_removal(self):
        mock_cls = self._confirm_delete(accept=True)
        self.page.list_widget.item(0).setSelected(True)

        real_unlink = Path.unlink

        def flaky_unlink(self_path, *args, **kwargs):
            if self_path == Path(self.internal_image_path):
                raise PermissionError("simulated: locked by another process")
            return real_unlink(self_path, *args, **kwargs)

        with patch.object(Path, "unlink", flaky_unlink):
            self.page.delete_selected_images()

        mock_cls.warning.assert_called_once()
        mock_cls.critical.assert_not_called()
        # unlink() failed -> the file is orphaned, still physically present...
        self.assertTrue(Path(self.internal_image_path).exists())
        # ...but the project no longer references it, and the gallery
        # reflects that persisted removal via the existing WORKSPACE_SAVED
        # wiring, exactly as a fully successful deletion would.
        self.assertEqual(self.workspace_manager.current_workspace.images, [])
        self.assertEqual(self.page.list_widget.count(), 0)


class ImagesPageCollisionDialogTest(unittest.TestCase):
    """
    Mission 028 second smoke test: import_images() no longer lets a
    naming collision resolve silently — it must show
    ImportCollisionDialog exactly once per import operation (never
    once per colliding file) whenever
    WorkspaceManager.preview_collisions() finds anything, and never at
    all otherwise. ImportCollisionDialog.exec() is patched throughout
    — a real modal exec() would block the test process (same lesson as
    every other dialog in this project).
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "ImagesProject"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.page = ImagesPage(self.workspace_manager)
        for event_name in (WORKSPACE_CREATED, WORKSPACE_SAVED):
            self.event_bus.subscribe(event_name, self.page.update_images)

        self.external_dir = Path(self.tmp_dir) / "External"
        self.external_dir.mkdir()

    def _external(self, name, content=b"fake-bytes"):
        path = self.external_dir / name
        path.write_bytes(content)
        return str(path)

    def _select(self, files):
        return patch(
            "src.ui.pages.images_page.QFileDialog.getOpenFileNames",
            return_value=(files, ""),
        )

    def test_no_dialog_shown_when_nothing_collides(self):
        with self._select([self._external("photo.png")]), \
                patch("src.ui.pages.images_page.ImportCollisionDialog") as dialog_cls, \
                patch("src.ui.pages.images_page.QMessageBox.information"):
            self.page.import_images()

            dialog_cls.assert_not_called()

        self.assertEqual(len(self.workspace_manager.current_workspace.images), 1)

    def test_dialog_shown_exactly_once_for_multiple_collisions(self):
        # Two independent collisions in the same batch must still
        # produce a single dialog, not one per colliding file.
        self.workspace_manager.add_images([self._external("a.png"), self._external("b.png")])
        colliding_a = self._external("a.png", b"different-a")
        colliding_b = self._external("b.png", b"different-b")

        dialog = MagicMock()
        dialog.exec.return_value = QDialog.Rejected
        with self._select([colliding_a, colliding_b]), \
                patch(
                    "src.ui.pages.images_page.ImportCollisionDialog", return_value=dialog
                ) as dialog_cls:
            self.page.import_images()

            dialog_cls.assert_called_once()

    def test_cancelling_the_dialog_aborts_the_whole_import(self):
        self.workspace_manager.add_images([self._external("photo.png")])
        colliding_source = self._external("photo.png", b"different")

        dialog = MagicMock()
        dialog.exec.return_value = QDialog.Rejected
        with self._select([colliding_source]), \
                patch("src.ui.pages.images_page.ImportCollisionDialog", return_value=dialog):
            self.page.import_images()

        self.assertEqual(len(self.workspace_manager.current_workspace.images), 1)

    def test_rename_decision_is_applied_verbatim(self):
        self.workspace_manager.add_images([self._external("photo.png")])
        colliding_source = self._external("photo.png", b"different")

        dialog = MagicMock()
        dialog.exec.return_value = QDialog.Accepted
        dialog.decisions.return_value = {colliding_source: "my_custom_name.png"}
        with self._select([colliding_source]), \
                patch("src.ui.pages.images_page.ImportCollisionDialog", return_value=dialog), \
                patch("src.ui.pages.images_page.QMessageBox.information"):
            self.page.import_images()

        images = self.workspace_manager.current_workspace.images
        self.assertEqual(len(images), 2)
        self.assertEqual(
            images[-1].file_path, str(self.folder / "images" / "my_custom_name.png")
        )

    def test_skip_decision_never_imports_that_file(self):
        self.workspace_manager.add_images([self._external("photo.png")])
        colliding_source = self._external("photo.png", b"different")

        dialog = MagicMock()
        dialog.exec.return_value = QDialog.Accepted
        dialog.decisions.return_value = {colliding_source: None}
        with self._select([colliding_source]), \
                patch("src.ui.pages.images_page.ImportCollisionDialog", return_value=dialog), \
                patch("src.ui.pages.images_page.QMessageBox.information") as info_mock:
            self.page.import_images()

        self.assertEqual(len(self.workspace_manager.current_workspace.images), 1)
        info_mock.assert_called_once()
        message = info_mock.call_args.args[2]
        self.assertIn("Aucune nouvelle image importée", message)

    def test_bypassing_the_ui_still_falls_back_to_the_silent_non_destructive_auto_suffix(self):
        # A caller that bypasses the UI entirely (tests, programmatic
        # use) still gets the original silent auto-suffix from
        # WorkspaceStorage.copy_into_workspace() itself — the
        # architect's explicit instruction was to keep this primitive,
        # only the UI-driven import flow now asks first.
        self.workspace_manager.add_images([self._external("photo.png")])
        self.workspace_manager.add_images([self._external("photo.png", b"other")])

        self.assertTrue((self.folder / "images" / "photo_1.png").exists())


class ImagesPageImportPersistenceFailureTest(unittest.TestCase):
    """
    Mission 067: add_images() now rollbacks Workspace.images and
    compensates any newly created copy on a save() failure — this
    class covers import_images() intercepting that WorkspaceManagerError
    instead of letting it propagate unhandled.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "ImagesProject"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.page = ImagesPage(self.workspace_manager)
        for event_name in (WORKSPACE_CREATED, WORKSPACE_SAVED):
            self.event_bus.subscribe(event_name, self.page.update_images)

        self.external_dir = Path(self.tmp_dir) / "External"
        self.external_dir.mkdir()
        self.source = str(self.external_dir / "photo.png")
        Path(self.source).write_bytes(b"fake-bytes")

    def _select(self):
        return patch(
            "src.ui.pages.images_page.QFileDialog.getOpenFileNames",
            return_value=([self.source], ""),
        )

    def test_save_failure_shows_error_and_imports_nothing(self):
        with self._select(), \
                patch("src.ui.pages.images_page.QMessageBox") as mock_cls, \
                patch.object(WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")):
            self.page.import_images()

        mock_cls.critical.assert_called_once()
        self.assertEqual(self.workspace_manager.current_workspace.images, [])
        self.assertFalse((self.folder / "images" / "photo.png").exists())
        self.assertTrue(Path(self.source).exists())
        self.assertEqual(self.page.list_widget.count(), 0)

    def test_retry_after_save_failure_actually_imports(self):
        with self._select(), \
                patch("src.ui.pages.images_page.QMessageBox"), \
                patch.object(WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")):
            self.page.import_images()

        with self._select(), patch("src.ui.pages.images_page.QMessageBox.information"):
            self.page.import_images()

        self.assertEqual(len(self.workspace_manager.current_workspace.images), 1)
        self.assertEqual(self.page.list_widget.count(), 1)


class ImagesPageGallerySortTest(unittest.TestCase):
    """
    Mission 048: the gallery is now sorted by Path(file_path).name,
    case-insensitively, always on — purely a Presentation-layer display
    order, Workspace.images itself is never reordered. Since Mission 180
    the default criterion is the order of addition (most recent first):
    the tests of the name order select "Nom" explicitly.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "ImagesProject"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.page = ImagesPage(self.workspace_manager)

        for event_name in (WORKSPACE_CREATED, WORKSPACE_SAVED):
            self.event_bus.subscribe(event_name, self.page.update_images)

        self.workspace_manager.current_workspace.images.clear()

    def _select_name_sort(self):
        self.page.sort_combo.setCurrentIndex(self.page.sort_combo.findData("name"))

    def _add(self, name: str, content: bytes = b"fake-png-bytes") -> str:
        path = str(Path(self.tmp_dir) / name)
        Path(path).write_bytes(content)
        self.workspace_manager.add_images([path])
        return self.workspace_manager.current_workspace.images[-1].file_path

    def test_gallery_sorted_alphabetically_by_filename(self):
        self._select_name_sort()
        self._add("zebra.png")
        self._add("apple.png")
        self._add("mango.png")

        texts = [self.page.list_widget.item(i).text() for i in range(self.page.list_widget.count())]

        self.assertEqual(texts, ["apple.png", "mango.png", "zebra.png"])

    def test_sort_is_case_insensitive(self):
        self._select_name_sort()
        self._add("Banana.png")
        self._add("apple.png")
        self._add("Cherry.png")

        texts = [self.page.list_widget.item(i).text() for i in range(self.page.list_widget.count())]

        self.assertEqual(texts, ["apple.png", "Banana.png", "Cherry.png"])

    def test_sort_is_stable_for_equal_keys_after_case_normalization(self):
        # Two files sharing the exact same displayed name (case included),
        # living under different source folders — the same sort key after
        # normalization must never reorder them relative to each other.
        self._select_name_sort()
        first = str(Path(self.tmp_dir) / "dirA" / "shot.png")
        second = str(Path(self.tmp_dir) / "dirB" / "shot.png")
        Path(first).parent.mkdir(parents=True, exist_ok=True)
        Path(second).parent.mkdir(parents=True, exist_ok=True)
        Path(first).write_bytes(b"first")
        Path(second).write_bytes(b"second")

        self.workspace_manager.add_images([first])
        internal_first = self.workspace_manager.current_workspace.images[-1].file_path
        self.workspace_manager.add_images([second])
        internal_second = self.workspace_manager.current_workspace.images[-1].file_path

        roles = [self.page.list_widget.item(i).data(Qt.UserRole) for i in range(self.page.list_widget.count())]

        self.assertEqual(roles, [internal_first, internal_second])

    def test_domain_order_unchanged_after_display_sort(self):
        self._select_name_sort()
        self._add("zebra.png")
        self._add("apple.png")

        # Workspace.images (Domain) must keep insertion order regardless
        # of the sorted display order in list_widget.
        domain_names = [
            Path(image.file_path).name
            for image in self.workspace_manager.current_workspace.images
        ]
        self.assertEqual(domain_names, ["zebra.png", "apple.png"])

        displayed_names = [self.page.list_widget.item(i).text() for i in range(self.page.list_widget.count())]
        self.assertEqual(displayed_names, ["apple.png", "zebra.png"])

    def test_gallery_resorts_after_workspace_saved_refresh(self):
        self._select_name_sort()
        self._add("zebra.png")

        texts_before = [self.page.list_widget.item(i).text() for i in range(self.page.list_widget.count())]
        self.assertEqual(texts_before, ["zebra.png"])

        # A later WORKSPACE_SAVED (triggered here by add_images()) must
        # re-sort the whole gallery, not just append the new item.
        self._add("apple.png")

        texts_after = [self.page.list_widget.item(i).text() for i in range(self.page.list_widget.count())]
        self.assertEqual(texts_after, ["apple.png", "zebra.png"])

    def test_selection_and_preview_still_work_after_reordering(self):
        self._add("existing.png")
        internal_first_alpha = self._add("aardvark.png")

        # Default criterion (most recent addition first): "aardvark.png" was
        # added last, so its display position (0) differs from its
        # insertion position (1).
        texts = [self.page.list_widget.item(i).text() for i in range(self.page.list_widget.count())]
        self.assertEqual(texts, ["aardvark.png", "existing.png"])

        self.page.list_widget.setCurrentRow(0)
        with patch("src.ui.pages.images_page.ImagePreviewDialog") as mock_dialog_cls:
            self.page.enlarge_button.click()

        mock_dialog_cls.assert_called_once_with(internal_first_alpha, parent=self.page, generation_parameters=ANY)

    # --- Mission 049: "Date du fichier (plus récent d'abord)" ---

    def _set_mtime(self, path: str, timestamp: float) -> None:
        os.utime(path, (timestamp, timestamp))

    def test_date_sort_orders_by_mtime_descending(self):
        old_path = self._add("old.png")
        self._set_mtime(old_path, 1000)
        new_path = self._add("new.png")
        self._set_mtime(new_path, 2000)

        self.page.sort_combo.setCurrentIndex(1)

        texts = [self.page.list_widget.item(i).text() for i in range(self.page.list_widget.count())]
        self.assertEqual(texts, ["new.png", "old.png"])

    def test_date_sort_works_for_external_file(self):
        internal_path = self._add("internal.png")
        self._set_mtime(internal_path, 1000)

        external_path = str(Path(self.tmp_dir) / "external.png")
        _make_png(external_path)
        self._set_mtime(external_path, 2000)
        self.workspace_manager.current_workspace.images.append(
            Image(image_id="ext-1", file_path=external_path)
        )
        self.workspace_manager.save()

        self.page.sort_combo.setCurrentIndex(1)

        texts = [self.page.list_widget.item(i).text() for i in range(self.page.list_widget.count())]
        self.assertEqual(texts, ["external.png", "internal.png"])

    def test_missing_file_sorts_last_in_date_mode(self):
        present_path = self._add("present.png")
        self._set_mtime(present_path, 1000)

        missing_path = str(Path(self.tmp_dir) / "missing.png")
        self.workspace_manager.current_workspace.images.append(
            Image(image_id="missing-1", file_path=missing_path)
        )
        self.workspace_manager.save()

        self.page.sort_combo.setCurrentIndex(1)

        texts = [self.page.list_widget.item(i).text() for i in range(self.page.list_widget.count())]
        self.assertEqual(texts, ["present.png", "missing.png"])

    def test_multiple_missing_files_preserve_relative_order_in_date_mode(self):
        missing_a = str(Path(self.tmp_dir) / "missing_a.png")
        missing_b = str(Path(self.tmp_dir) / "missing_b.png")
        self.workspace_manager.current_workspace.images.append(
            Image(image_id="ma", file_path=missing_a)
        )
        self.workspace_manager.current_workspace.images.append(
            Image(image_id="mb", file_path=missing_b)
        )
        self.workspace_manager.save()

        self.page.sort_combo.setCurrentIndex(1)

        texts = [self.page.list_widget.item(i).text() for i in range(self.page.list_widget.count())]
        self.assertEqual(texts, ["missing_a.png", "missing_b.png"])

    def test_equal_mtime_files_preserve_relative_order_in_date_mode(self):
        first = self._add("first.png")
        second = self._add("second.png")
        self._set_mtime(first, 5000)
        self._set_mtime(second, 5000)

        self.page.sort_combo.setCurrentIndex(1)

        texts = [self.page.list_widget.item(i).text() for i in range(self.page.list_widget.count())]
        self.assertEqual(texts, ["first.png", "second.png"])

    def test_switching_criterion_back_to_name_restores_name_order(self):
        self._add("zebra.png")
        self._add("apple.png")

        self.page.sort_combo.setCurrentIndex(1)
        self.page.sort_combo.setCurrentIndex(0)

        texts = [self.page.list_widget.item(i).text() for i in range(self.page.list_widget.count())]
        self.assertEqual(texts, ["apple.png", "zebra.png"])

    def test_sort_criterion_survives_workspace_saved_refresh(self):
        old_path = self._add("old.png")
        self._set_mtime(old_path, 1000)

        self.page.sort_combo.setCurrentIndex(1)

        new_path = self._add("new.png")
        self._set_mtime(new_path, 2000)

        # add_images() triggers WORKSPACE_SAVED -> update_images() again;
        # the combo must still read "date", never silently reset.
        self.assertEqual(self.page.sort_combo.currentData(), "date")
        texts = [self.page.list_widget.item(i).text() for i in range(self.page.list_widget.count())]
        self.assertEqual(texts, ["new.png", "old.png"])

    def test_domain_order_unchanged_in_date_mode(self):
        self._add("zebra.png")
        self._add("apple.png")

        self.page.sort_combo.setCurrentIndex(1)

        domain_names = [
            Path(image.file_path).name
            for image in self.workspace_manager.current_workspace.images
        ]
        self.assertEqual(domain_names, ["zebra.png", "apple.png"])


class ImagesPageSelectionPreservationTest(unittest.TestCase):
    """
    Mission 082: list_widget.selectedItems()/currentItem() must survive
    a rebuild (update_images(), subscribed to WORKSPACE_CREATED/OPENED/
    SAVED/CLOSED/RENAMED) whenever the underlying item is still present
    — identity is Qt.UserRole (the internal file_path). No cross-
    Workspace guard is needed here (each Workspace copies its images
    under its own root, see images_page.py's own comment) — unlike
    DatasetsPage.images_list/LoRAPage.files_list, both covered
    separately in their own test files.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "ImagesProject"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.page = ImagesPage(self.workspace_manager)

        for event_name in (WORKSPACE_CREATED, WORKSPACE_SAVED):
            self.event_bus.subscribe(event_name, self.page.update_images)

        self.paths = []
        for name in ("a.png", "b.png", "c.png"):
            path = str(Path(self.tmp_dir) / name)
            Path(path).write_bytes(b"fake-png-bytes")
            self.workspace_manager.add_images([path])
            self.paths.append(self.workspace_manager.current_workspace.images[-1].file_path)

    def _select(self, *paths, current=None):
        # The current item is set first (setCurrentItem() replaces the
        # selection) and the others are added afterwards: the resulting
        # selection no longer depends on the display order of the items.
        if current is not None:
            for i in range(self.page.list_widget.count()):
                item = self.page.list_widget.item(i)
                if item.data(Qt.UserRole) == current:
                    self.page.list_widget.setCurrentItem(item)
        for i in range(self.page.list_widget.count()):
            item = self.page.list_widget.item(i)
            if item.data(Qt.UserRole) in paths:
                item.setSelected(True)

    def _selected_paths(self):
        return {item.data(Qt.UserRole) for item in self.page.list_widget.selectedItems()}

    def test_refresh_without_content_change_preserves_full_selection(self):
        self._select(self.paths[0], self.paths[1], current=self.paths[0])

        self.workspace_manager.save()  # unrelated refresh — no content change

        self.assertEqual(self._selected_paths(), {self.paths[0], self.paths[1]})

    def test_restoring_current_item_does_not_disturb_the_restored_selection(self):
        # Mission 082: the exact regression QItemSelectionModel.NoUpdate
        # is meant to prevent — a plain setCurrentItem() call would
        # otherwise collapse the just-restored multi-selection.
        self._select(self.paths[0], self.paths[1], self.paths[2], current=self.paths[0])

        self.workspace_manager.save()

        self.assertEqual(self._selected_paths(), {self.paths[0], self.paths[1], self.paths[2]})
        self.assertIsNotNone(self.page.list_widget.currentItem())
        self.assertEqual(self.page.list_widget.currentItem().data(Qt.UserRole), self.paths[0])

    def test_current_item_restored_when_it_still_exists(self):
        self._select(self.paths[0], current=self.paths[0])

        self.workspace_manager.save()

        self.assertIsNotNone(self.page.list_widget.currentItem())
        self.assertEqual(self.page.list_widget.currentItem().data(Qt.UserRole), self.paths[0])
        self.assertTrue(self.page.enlarge_button.isEnabled())

    def test_adding_a_new_image_preserves_previous_selection_without_selecting_the_new_one(self):
        self._select(self.paths[0], self.paths[1])

        new_path = str(Path(self.tmp_dir) / "d.png")
        Path(new_path).write_bytes(b"fake-png-bytes")
        self.workspace_manager.add_images([new_path])
        internal_new_path = self.workspace_manager.current_workspace.images[-1].file_path

        self.assertEqual(self._selected_paths(), {self.paths[0], self.paths[1]})
        self.assertNotIn(internal_new_path, self._selected_paths())

    def test_removing_one_selected_item_keeps_the_surviving_selection(self):
        self._select(self.paths[0], self.paths[1], self.paths[2], current=self.paths[0])

        self.workspace_manager.remove_images([self.paths[0]])

        self.assertEqual(self._selected_paths(), {self.paths[1], self.paths[2]})

    def test_removing_the_current_item_leaves_current_item_none_without_arbitrary_replacement(self):
        self._select(self.paths[0], current=self.paths[0])

        self.workspace_manager.remove_images([self.paths[0]])

        self.assertIsNone(self.page.list_widget.currentItem())
        self.assertFalse(self.page.enlarge_button.isEnabled())

    def test_removing_all_selected_items_empties_selection_and_disables_buttons(self):
        self._select(self.paths[0], self.paths[1], self.paths[2], current=self.paths[0])

        self.workspace_manager.remove_images(list(self.paths))

        self.assertEqual(self._selected_paths(), set())
        self.assertIsNone(self.page.list_widget.currentItem())
        self.assertFalse(self.page.delete_button.isEnabled())
        self.assertFalse(self.page.enlarge_button.isEnabled())


class _ImagesPageLoRAFixture:
    """
    Mission 169 shared fixture (not a TestCase): a real ImagesPage over a
    real Workspace with the real Managers. Only QMessageBox is replaced
    (as the existing delete tests do); the files, the Domain and
    project.json are always the real ones and are what the assertions read.

    Hygiene: the dialog safety net is armed first, hence stopped last (an
    unexpected real dialog becomes a clean error, never a human-click wait);
    the page is closed — and that closure verified — before the temporary
    Workspace is removed, even when an assertion failed earlier.
    """

    HISTORICAL_DATASET_TEXT = (
        "Une ou plusieurs images sélectionnées sont encore utilisées par un ou "
        "plusieurs Datasets ({names}). Retirez-les d'abord de ces "
        "Datasets avant de les supprimer de la galerie Images."
    )

    def setUp(self):
        self.dialog_guard = start_dialog_guard()
        self.addCleanup(stop_dialog_guard, self.dialog_guard)

        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "ImagesLoRAProject"
        self.external_dir = Path(self.tmp_dir) / "External"
        self.external_dir.mkdir()

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.character_manager = CharacterManager(self.workspace_manager, event_bus=self.event_bus)
        self.dataset_manager = DatasetManager(
            self.character_manager, self.workspace_manager, event_bus=self.event_bus
        )
        self.lora_manager = LoRAManager(
            self.character_manager, self.workspace_manager, event_bus=self.event_bus
        )

        self.page = ImagesPage(self.workspace_manager)
        self.addCleanup(self._close_page_and_verify)
        for event_name in (WORKSPACE_CREATED, WORKSPACE_SAVED):
            self.event_bus.subscribe(event_name, self.page.update_images)

        create_workspace_with_default_character(self.workspace_manager, self.character_manager, self.folder)
        self.character = self.character_manager.principal_character

    def _close_page_and_verify(self):
        self.page.close()
        self.assertFalse(self.page.isVisible(), "the page must be closed before the project is removed")

    # --- fixtures ------------------------------------------------------

    def _gallery_image(self, name="portrait.png"):
        source = self.external_dir / name
        _make_png(str(source))
        self.workspace_manager.add_images([str(source)])
        return self.workspace_manager.current_workspace.images[-1].file_path

    def _external_gallery_reference(self, name="outside.png"):
        path = str(self.external_dir / name)
        _make_png(path)
        self.workspace_manager.current_workspace.images.append(Image(image_id=f"ext-{name}", file_path=path))
        self.workspace_manager.save()
        return path

    def _new_lora(self, name, thumbnail_source=None):
        lora = self.lora_manager.create(name)
        self.lora_manager.select(lora.lora_id)
        if thumbnail_source is not None:
            self.assertIsNotNone(self.lora_manager.set_thumbnail(lora.lora_id, thumbnail_source))
        return lora

    def _second_character(self, name="Second"):
        second = self.character_manager.create(name)
        self.character_manager.select(second.character_id)
        return second

    def _select(self, *paths):
        self.page.update_images(self.workspace_manager.current_workspace.to_dict())
        for i in range(self.page.list_widget.count()):
            item = self.page.list_widget.item(i)
            if item.data(Qt.UserRole) in paths:
                item.setSelected(True)
        self.assertEqual(len(self.page.list_widget.selectedItems()), len(paths))

    def _patch_message_box(self, accept=True, on_exec=None):
        patcher = patch("src.ui.pages.images_page.QMessageBox")
        mock_cls = patcher.start()
        self.addCleanup(patcher.stop)
        accept_sentinel, cancel_sentinel = object(), object()
        instance = mock_cls.return_value
        instance.addButton.side_effect = [accept_sentinel, cancel_sentinel]
        instance.clickedButton.return_value = accept_sentinel if accept else cancel_sentinel
        if on_exec is not None:
            instance.exec.side_effect = on_exec
        return mock_cls

    @contextlib.contextmanager
    def _poisoned_resolve(self, *suffixes):
        real_resolve = Path.resolve
        poisoned_calls = []

        def resolve(path_self, *args, **kwargs):
            if any(str(path_self).endswith(suffix) for suffix in suffixes):
                poisoned_calls.append(str(path_self))
                raise OSError(5, "simulated: access denied")
            return real_resolve(path_self, *args, **kwargs)

        with patch.object(Path, "resolve", resolve):
            yield poisoned_calls

    # --- observation ---------------------------------------------------

    def _persisted(self):
        reopened = WorkspaceManager(event_bus=EventBus())
        reopened.open(self.workspace_manager.current_workspace.root)
        workspace = reopened.current_workspace
        return {
            "images": [image.file_path for image in workspace.images],
            "thumbnails": {
                lora.lora_id: lora.thumbnail
                for character in workspace.characters for lora in character.loras
            },
        }

    def _snapshot(self, *files):
        workspace = self.workspace_manager.current_workspace
        return {
            "images": list(workspace.images),
            "thumbnails": {
                lora.lora_id: lora.thumbnail
                for character in workspace.characters for lora in character.loras
            },
            "persisted": self._persisted(),
            "exists": {file_path: Path(file_path).exists() for file_path in files},
        }

    def _assert_refused_and_untouched(self, mock_cls, before):
        mock_cls.warning.assert_called_once()
        mock_cls.critical.assert_not_called()
        mock_cls.return_value.exec.assert_not_called()
        self.assertEqual(self._snapshot(*before["exists"]), before)
        for file_path in before["exists"]:
            self.assertTrue(Path(file_path).exists(), f"{file_path} must still be on disk")

    @staticmethod
    def _warning_text(mock_cls):
        return mock_cls.warning.call_args[0][2]


class ImagesPageLoRAThumbnailBehaviorTest(_ImagesPageLoRAFixture, unittest.TestCase):
    """
    Mission 169 — page behaviour through the pre-existing APIs only
    (QMessageBox.warning()/exec() call counts, file system, Domain,
    project.json): nothing new is read, so these regressions also run
    against the previous production. They prove that the page no longer
    deletes a gallery image a LoRA still uses as its thumbnail, whether the
    reference existed at pre-check time or appeared while the confirmation
    dialog's own event loop was running.
    """

    def test_a_thumbnail_referenced_image_is_refused_without_any_confirmation(self):
        gallery_path = self._gallery_image()
        self._new_lora("StyleA", gallery_path)
        self._select(gallery_path)
        before = self._snapshot(gallery_path)
        mock_cls = self._patch_message_box(accept=True)

        self.page.delete_selected_images()

        self._assert_refused_and_untouched(mock_cls, before)

    def test_a_mixed_selection_is_refused_as_a_whole(self):
        used_path = self._gallery_image("used.png")
        free_path = self._gallery_image("free.png")
        self._new_lora("StyleA", used_path)
        self._select(used_path, free_path)
        before = self._snapshot(used_path, free_path)
        mock_cls = self._patch_message_box(accept=True)

        self.page.delete_selected_images()

        self._assert_refused_and_untouched(mock_cls, before)

    def test_a_reference_added_during_the_confirmation_dialog_is_caught_by_the_manager(self):
        gallery_path = self._gallery_image()
        lora = self._new_lora("StyleA")           # no thumbnail yet: the pre-check passes
        self._select(gallery_path)
        before = self._snapshot(gallery_path)

        def add_the_reference_while_the_dialog_runs():
            self.assertIsNotNone(self.lora_manager.set_thumbnail(lora.lora_id, gallery_path))

        mock_cls = self._patch_message_box(accept=True, on_exec=add_the_reference_while_the_dialog_runs)

        self.page.delete_selected_images()

        mock_cls.return_value.exec.assert_called_once()      # the confirmation really was shown
        mock_cls.warning.assert_called_once()                 # the final warning
        mock_cls.critical.assert_not_called()
        self.assertTrue(Path(gallery_path).exists())
        after = self._snapshot(gallery_path)
        self.assertEqual(after["images"], before["images"])
        self.assertEqual(after["persisted"]["images"], before["persisted"]["images"])
        self.assertEqual(Path(lora.thumbnail), Path(gallery_path))

    def test_a_dataset_reference_added_during_the_confirmation_dialog_is_reported_too(self):
        gallery_path = self._gallery_image()
        dataset = self.dataset_manager.create("Portraits")
        self.dataset_manager.select(dataset.dataset_id)
        self._select(gallery_path)

        def add_the_dataset_reference_while_the_dialog_runs():
            self.dataset_manager.add_images([gallery_path])

        mock_cls = self._patch_message_box(accept=True, on_exec=add_the_dataset_reference_while_the_dialog_runs)

        self.page.delete_selected_images()

        mock_cls.return_value.exec.assert_called_once()
        mock_cls.warning.assert_called_once()
        mock_cls.critical.assert_not_called()
        self.assertTrue(Path(gallery_path).exists())
        self.assertEqual(self._persisted()["images"], [gallery_path])


class ImagesPageLoRAThumbnailInvariantTest(_ImagesPageLoRAFixture, unittest.TestCase):
    """
    Mission 169 — page behaviour that was already true on the previous
    production and must stay true (pre-existing APIs only, so this class
    also runs against it): the Dataset-only refusal and its exact text, the
    deletion of an unreferenced image, the by-reference removal of an
    external file even when a LoRA thumbnail names it, a cancelled
    confirmation and the save-failure wording.
    """

    def test_dataset_only_refusal_keeps_its_historical_text_and_never_asks_for_confirmation(self):
        gallery_path = self._gallery_image()
        dataset = self.dataset_manager.create("Portraits")
        self.dataset_manager.select(dataset.dataset_id)
        self.dataset_manager.add_images([gallery_path])
        self._select(gallery_path)
        before = self._snapshot(gallery_path)
        mock_cls = self._patch_message_box(accept=True)

        self.page.delete_selected_images()

        self._assert_refused_and_untouched(mock_cls, before)
        self.assertEqual(mock_cls.warning.call_args[0][1], "Suppression impossible")
        self.assertEqual(self._warning_text(mock_cls), self.HISTORICAL_DATASET_TEXT.format(names="Portraits"))

    def test_an_unreferenced_image_is_deleted_after_confirmation(self):
        used_path = self._gallery_image("used.png")
        free_path = self._gallery_image("free.png")
        lora = self._new_lora("StyleA", used_path)
        self._select(free_path)
        mock_cls = self._patch_message_box(accept=True)

        self.page.delete_selected_images()

        mock_cls.return_value.exec.assert_called_once()
        mock_cls.warning.assert_not_called()
        self.assertFalse(Path(free_path).exists())
        self.assertTrue(Path(used_path).exists())
        self.assertEqual(lora.thumbnail, used_path)
        self.assertEqual(self._persisted()["images"], [used_path])

    def test_an_external_reference_named_by_a_thumbnail_is_removed_by_reference_only(self):
        external_path = self._external_gallery_reference()
        lora = self._new_lora("ExternalThumb")
        lora.thumbnail = external_path
        self.workspace_manager.save()
        self._select(external_path)
        mock_cls = self._patch_message_box(accept=True)

        self.page.delete_selected_images()

        mock_cls.return_value.exec.assert_called_once()
        mock_cls.warning.assert_not_called()
        self.assertTrue(Path(external_path).exists())
        self.assertEqual(self._persisted()["images"], [])
        self.assertEqual(lora.thumbnail, external_path)

    def test_a_cancelled_confirmation_changes_nothing(self):
        gallery_path = self._gallery_image()
        self._new_lora("Other")
        self._select(gallery_path)
        before = self._snapshot(gallery_path)
        mock_cls = self._patch_message_box(accept=False)

        self.page.delete_selected_images()

        mock_cls.return_value.exec.assert_called_once()
        mock_cls.warning.assert_not_called()
        mock_cls.critical.assert_not_called()
        self.assertEqual(self._snapshot(gallery_path), before)

    def test_a_save_failure_keeps_its_own_wording_and_deletes_nothing(self):
        gallery_path = self._gallery_image()
        self._new_lora("Other")
        self._select(gallery_path)
        before = self._snapshot(gallery_path)
        mock_cls = self._patch_message_box(accept=True)

        with patch.object(WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")):
            self.page.delete_selected_images()

        mock_cls.critical.assert_called_once()
        self.assertIn("Impossible d'enregistrer la suppression dans le projet", mock_cls.critical.call_args[0][2])
        mock_cls.warning.assert_not_called()
        self.assertEqual(self._snapshot(gallery_path), before)


class ImagesPageLoRAThumbnailMessageTest(_ImagesPageLoRAFixture, unittest.TestCase):
    """
    Mission 169 — what is new in the page: the LoRA blocking message (exact
    count, one line per reference, reading id only for repeated labels,
    truncation at five lines), the single warning of a combined blocking,
    the distinct wording of an inspection failure, and the final warning of
    the defensive handling. These tests read message texts and the new
    error behaviour: they validate the new contract and are not evidence of
    the defect (the behaviour class above is).
    """

    # --- LoRA message -------------------------------------------------------

    def test_the_message_names_the_lora_and_its_character_with_an_exact_count(self):
        gallery_path = self._gallery_image()
        self._new_lora("StyleA", gallery_path)
        self._select(gallery_path)
        mock_cls = self._patch_message_box()

        self.page.delete_selected_images()

        mock_cls.warning.assert_called_once()
        self.assertEqual(mock_cls.warning.call_args[0][1], "Suppression impossible")
        text = self._warning_text(mock_cls)
        self.assertIn("miniature de LoRA (1 au total) :", text)
        self.assertIn(f"• « StyleA » (personnage « {self.character.name} »)", text)
        self.assertNotIn("[id ", text)
        self.assertNotIn("Datasets", text)
        self.assertIn("Choisissez d'abord une autre miniature", text)

    def test_two_loras_with_identical_labels_are_both_listed_with_distinct_reading_ids(self):
        gallery_path = self._gallery_image()
        first = self._new_lora("Style", gallery_path)
        second = self._new_lora("Style", gallery_path)
        self._select(gallery_path)
        mock_cls = self._patch_message_box()

        self.page.delete_selected_images()

        text = self._warning_text(mock_cls)
        self.assertIn("(2 au total)", text)
        line = f"• « Style » (personnage « {self.character.name} »)"
        self.assertEqual(text.count(line), 2)
        self.assertIn(f"{line} [id {first.lora_id[:8]}]", text)
        self.assertIn(f"{line} [id {second.lora_id[:8]}]", text)

    def test_the_same_lora_name_in_two_characters_needs_no_reading_id(self):
        gallery_path = self._gallery_image()
        self._new_lora("Style", gallery_path)
        other = self._second_character("Second")
        self._new_lora("Style", gallery_path)
        self._select(gallery_path)
        mock_cls = self._patch_message_box()

        self.page.delete_selected_images()

        text = self._warning_text(mock_cls)
        self.assertIn("(2 au total)", text)
        self.assertIn(f"• « Style » (personnage « {self.character.name} »)", text)
        self.assertIn(f"• « Style » (personnage « {other.name} »)", text)
        self.assertNotIn("[id ", text)

    def test_the_message_lists_at_most_five_references_and_keeps_the_exact_count(self):
        gallery_path = self._gallery_image()
        for index in range(7):
            self._new_lora(f"Style{index}", gallery_path)
        self._select(gallery_path)
        mock_cls = self._patch_message_box()

        self.page.delete_selected_images()

        text = self._warning_text(mock_cls)
        self.assertIn("(7 au total)", text)
        self.assertEqual(sum(1 for line in text.splitlines() if line.startswith("• « Style")), 5)
        self.assertIn("• … et 2 autre(s) LoRA", text)
        self.assertEqual(sum(1 for line in text.splitlines() if line.startswith("• ")), 6)

    def test_empty_names_are_shown_as_unnamed(self):
        gallery_path = self._gallery_image()
        self._new_lora("", gallery_path)
        self._select(gallery_path)
        mock_cls = self._patch_message_box()

        self.page.delete_selected_images()

        self.assertIn("• « (sans nom) » (personnage « ", self._warning_text(mock_cls))

    # --- combined blocking ---------------------------------------------------

    def test_a_combined_blocking_shows_one_single_warning_with_both_paragraphs(self):
        gallery_path = self._gallery_image()
        dataset = self.dataset_manager.create("Style")
        self.dataset_manager.select(dataset.dataset_id)
        self.dataset_manager.add_images([gallery_path])
        lora = self._new_lora("Style", gallery_path)
        self._select(gallery_path)
        before = self._snapshot(gallery_path)
        mock_cls = self._patch_message_box()

        self.page.delete_selected_images()

        self._assert_refused_and_untouched(mock_cls, before)
        text = self._warning_text(mock_cls)
        dataset_paragraph = self.HISTORICAL_DATASET_TEXT.format(names="Style")
        self.assertTrue(text.startswith(dataset_paragraph + "\n\n"))
        self.assertIn("miniature de LoRA (1 au total) :", text.split("\n\n", 1)[1])
        self.assertEqual(lora.thumbnail, gallery_path)

    # --- inspection failures ---------------------------------------------------

    def _lora_with_unreadable_thumbnail(self):
        lora = self._new_lora("Poisoned")
        lora.thumbnail = str(self.external_dir / "poison_thumb.png")
        self.workspace_manager.save()
        return lora

    def test_an_inspection_failure_before_the_confirmation_is_reported_distinctly(self):
        gallery_path = self._gallery_image()
        self._lora_with_unreadable_thumbnail()
        self._select(gallery_path)
        before = self._snapshot(gallery_path)
        mock_cls = self._patch_message_box()

        with self._poisoned_resolve("poison_thumb.png") as poisoned:
            self.page.delete_selected_images()

        self.assertTrue(poisoned)
        mock_cls.critical.assert_called_once()
        self.assertEqual(mock_cls.critical.call_args[0][1], "Erreur")
        text = mock_cls.critical.call_args[0][2]
        self.assertIn("Impossible de vérifier les miniatures LoRA avant la suppression", text)
        self.assertIn("Aucune image n'a été supprimée.", text)
        self.assertNotIn("enregistrer", text)          # not worded as a failed save
        mock_cls.warning.assert_not_called()
        mock_cls.return_value.exec.assert_not_called()
        self.assertEqual(self._snapshot(gallery_path), before)

    def test_an_inspection_failure_keeps_the_dataset_refusal_message(self):
        gallery_path = self._gallery_image()
        dataset = self.dataset_manager.create("Portraits")
        self.dataset_manager.select(dataset.dataset_id)
        self.dataset_manager.add_images([gallery_path])
        self._lora_with_unreadable_thumbnail()
        self._select(gallery_path)
        before = self._snapshot(gallery_path)
        mock_cls = self._patch_message_box()

        with self._poisoned_resolve("poison_thumb.png") as poisoned:
            self.page.delete_selected_images()

        self.assertTrue(poisoned)
        self._assert_refused_and_untouched(mock_cls, before)
        self.assertEqual(self._warning_text(mock_cls), self.HISTORICAL_DATASET_TEXT.format(names="Portraits"))

    def test_an_inspection_failure_at_call_time_is_reported_distinctly_and_deletes_nothing(self):
        gallery_path = self._gallery_image()
        self._select(gallery_path)
        before = self._snapshot(gallery_path)

        def a_thumbnail_becomes_unreadable_while_the_dialog_runs():
            self._lora_with_unreadable_thumbnail()

        mock_cls = self._patch_message_box(accept=True, on_exec=a_thumbnail_becomes_unreadable_while_the_dialog_runs)

        with self._poisoned_resolve("poison_thumb.png") as poisoned:
            self.page.delete_selected_images()

        mock_cls.return_value.exec.assert_called_once()
        self.assertTrue(poisoned)
        mock_cls.critical.assert_called_once()
        text = mock_cls.critical.call_args[0][2]
        self.assertIn("Impossible de vérifier les miniatures LoRA avant la suppression", text)
        self.assertNotIn("enregistrer", text)
        mock_cls.warning.assert_not_called()
        self.assertTrue(Path(gallery_path).exists())
        self.assertEqual(self._persisted()["images"], before["persisted"]["images"])
        self.assertEqual(self.workspace_manager.current_workspace.images, before["images"])

    # --- defensive final warning --------------------------------------------------

    def test_the_final_warning_describes_the_lora_added_during_the_dialog(self):
        gallery_path = self._gallery_image()
        lora = self._new_lora("StyleA")
        self._select(gallery_path)

        def add_the_reference_while_the_dialog_runs():
            self.assertIsNotNone(self.lora_manager.set_thumbnail(lora.lora_id, gallery_path))

        mock_cls = self._patch_message_box(accept=True, on_exec=add_the_reference_while_the_dialog_runs)

        self.page.delete_selected_images()

        mock_cls.warning.assert_called_once()
        self.assertEqual(mock_cls.warning.call_args[0][1], "Suppression impossible")
        text = self._warning_text(mock_cls)
        self.assertIn("miniature de LoRA (1 au total) :", text)
        self.assertIn(f"• « StyleA » (personnage « {self.character.name} »)", text)
        self.assertTrue(Path(gallery_path).exists())

    def test_the_final_warning_of_a_combined_blocking_is_a_single_message(self):
        gallery_path = self._gallery_image()
        dataset = self.dataset_manager.create("Portraits")
        self.dataset_manager.select(dataset.dataset_id)
        lora = self._new_lora("StyleA")
        self._select(gallery_path)

        def add_both_references_while_the_dialog_runs():
            self.dataset_manager.add_images([gallery_path])
            self.assertIsNotNone(self.lora_manager.set_thumbnail(lora.lora_id, gallery_path))

        mock_cls = self._patch_message_box(accept=True, on_exec=add_both_references_while_the_dialog_runs)

        self.page.delete_selected_images()

        mock_cls.warning.assert_called_once()
        text = self._warning_text(mock_cls)
        self.assertTrue(text.startswith(self.HISTORICAL_DATASET_TEXT.format(names="Portraits") + "\n\n"))
        self.assertIn("miniature de LoRA (1 au total) :", text)
        self.assertTrue(Path(gallery_path).exists())


class _FakeClipboard:
    def __init__(self):
        self.images = []

    def setImage(self, image):
        self.images.append(QImage(image))


class ImagesPageContextMenuTest(unittest.TestCase):
    """
    Mission 188 (EF-02): right-click menu handing an image to another
    program. Every external effect is replaced by a double -- no "Open
    with" dialog, Explorer window, default application or real clipboard
    write ever happens here. QMenu.exec() is patched: a real modal menu
    would block the test process. File names carry spaces and accented
    letters on purpose.
    """

    LABELS = [
        "Ouvrir avec…",
        "Ouvrir avec l'application par défaut",
        "Copier l'image",
        "Afficher dans l'Explorateur",
    ]

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "Projet d'essai é"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.page = ImagesPage(self.workspace_manager)
        self.page.resize(800, 600)
        for event_name in (WORKSPACE_CREATED, WORKSPACE_SAVED):
            self.event_bus.subscribe(event_name, self.page.update_images)

        self.paths = []
        for name, width in (("Kaëlya Dia Identité (4).png", 6), ("autre image é.png", 4)):
            source = str(Path(self.tmp_dir) / name)
            _make_png(source, width, 3)
            self.workspace_manager.add_images([source])
            self.paths.append(self.workspace_manager.current_workspace.images[-1].file_path)
        self.accented, self.other = self.paths

        self.project_file = self.folder / "project.json"
        self.project_bytes = self.project_file.read_bytes()

    def _item(self, file_path):
        for i in range(self.page.list_widget.count()):
            item = self.page.list_widget.item(i)
            if item.data(Qt.UserRole) == file_path:
                return item
        raise AssertionError(file_path)

    def _menu(self, file_path):
        return self.page._build_context_menu(file_path)

    def _trigger(self, file_path, label):
        for action in self._menu(file_path).actions():
            if action.text() == label:
                action.trigger()
                return
        raise AssertionError(label)

    def _assert_project_untouched(self):
        self.assertEqual(self.project_file.read_bytes(), self.project_bytes)

    def test_the_menu_offers_the_four_actions_directly(self):
        with patch("src.ui.pages.images_page.external_open.is_supported", return_value=True):
            menu = self._menu(self.accented)

        self.assertEqual([action.text() for action in menu.actions()], self.LABELS)
        self.assertTrue(all(action.menu() is None for action in menu.actions()))

    def test_without_windows_only_the_portable_actions_are_offered(self):
        with patch("src.ui.pages.images_page.external_open.is_supported", return_value=False):
            menu = self._menu(self.accented)

        self.assertEqual(
            [action.text() for action in menu.actions()],
            ["Ouvrir avec l'application par défaut", "Copier l'image"],
        )

    def test_the_menu_acts_on_the_image_under_the_cursor_not_on_the_selection(self):
        self._item(self.other).setSelected(True)
        self.page.list_widget.setCurrentItem(self._item(self.other))
        target = self._item(self.accented)
        pos = self.page.list_widget.visualItemRect(target).center()

        # Patching QMenu.exec on the class does not reach PySide6's own
        # method: the menu itself is replaced, so no real modal menu opens.
        fake_menu = MagicMock()
        with patch.object(self.page, "_build_context_menu", return_value=fake_menu) as build:
            self.page._on_context_menu_requested(pos)

        build.assert_called_once_with(self.accented)
        fake_menu.exec.assert_called_once()
        self.assertEqual(
            [item.data(Qt.UserRole) for item in self.page.list_widget.selectedItems()],
            [self.other],
        )

    def test_no_menu_outside_the_images(self):
        pos = self.page.list_widget.viewport().rect().bottomRight()
        self.assertIsNone(self.page.list_widget.itemAt(pos))

        with patch.object(self.page, "_build_context_menu") as build:
            self.page._on_context_menu_requested(pos)

        build.assert_not_called()

    def test_the_list_asks_for_a_custom_context_menu(self):
        self.assertEqual(self.page.list_widget.contextMenuPolicy(), Qt.CustomContextMenu)

    def test_open_with_hands_the_exact_path_to_windows(self):
        with patch("src.ui.pages.images_page.external_open.is_supported", return_value=True), \
                patch("src.ui.pages.images_page.external_open.show_open_with_dialog") as dialog:
            self._trigger(self.accented, "Ouvrir avec…")

        dialog.assert_called_once()
        self.assertEqual(dialog.call_args.args[0], self.accented)
        self.assertIsInstance(dialog.call_args.args[1], int)
        self._assert_project_untouched()

    def test_open_with_reports_a_windows_failure(self):
        error = ExternalOpenError("Windows n'a pas pu afficher la fenêtre")
        with patch("src.ui.pages.images_page.external_open.is_supported", return_value=True), \
                patch("src.ui.pages.images_page.external_open.show_open_with_dialog",
                      side_effect=error), \
                patch("src.ui.pages.images_page.QMessageBox.warning") as warning:
            self._trigger(self.accented, "Ouvrir avec…")

        warning.assert_called_once()
        self.assertIn("Windows n'a pas pu", warning.call_args.args[2])

    def test_default_application_receives_a_local_file_url_of_the_exact_path(self):
        with patch("src.ui.pages.images_page.QDesktopServices.openUrl", return_value=True) as open_url:
            self._trigger(self.accented, "Ouvrir avec l'application par défaut")

        url = open_url.call_args.args[0]
        self.assertTrue(url.isLocalFile())
        self.assertEqual(Path(url.toLocalFile()), Path(self.accented))
        self._assert_project_untouched()

    def test_default_application_failure_is_reported(self):
        with patch("src.ui.pages.images_page.QDesktopServices.openUrl", return_value=False), \
                patch("src.ui.pages.images_page.QMessageBox.warning") as warning:
            self._trigger(self.accented, "Ouvrir avec l'application par défaut")

        warning.assert_called_once()
        self.assertIn(self.accented, warning.call_args.args[2])

    def test_copy_puts_the_image_content_itself_on_the_clipboard(self):
        clipboard = _FakeClipboard()
        with patch("src.ui.pages.images_page.QApplication.clipboard", return_value=clipboard):
            self._trigger(self.accented, "Copier l'image")

        self.assertEqual(len(clipboard.images), 1)
        copied = clipboard.images[0]
        original = QImage(self.accented)
        self.assertFalse(copied.isNull())
        self.assertEqual((copied.width(), copied.height()), (6, 3))
        self.assertEqual(copied.convertToFormat(QImage.Format_ARGB32),
                         original.convertToFormat(QImage.Format_ARGB32))
        self._assert_project_untouched()

    def test_an_unreadable_image_is_not_copied(self):
        Path(self.accented).write_bytes(b"not an image")
        clipboard = _FakeClipboard()
        with patch("src.ui.pages.images_page.QApplication.clipboard", return_value=clipboard), \
                patch("src.ui.pages.images_page.QMessageBox.warning") as warning:
            self._trigger(self.accented, "Copier l'image")

        self.assertEqual(clipboard.images, [])
        warning.assert_called_once()
        self.assertIn("rien n'a été copié", warning.call_args.args[2])

    def test_explorer_receives_the_exact_path(self):
        with patch("src.ui.pages.images_page.external_open.is_supported", return_value=True), \
                patch("src.ui.pages.images_page.external_open.reveal_in_explorer") as reveal:
            self._trigger(self.accented, "Afficher dans l'Explorateur")

        reveal.assert_called_once_with(self.accented)
        self._assert_project_untouched()

    def test_a_missing_file_is_reported_and_nothing_is_launched(self):
        os.remove(self.accented)
        clipboard = _FakeClipboard()
        with patch("src.ui.pages.images_page.external_open.is_supported", return_value=True), \
                patch("src.ui.pages.images_page.external_open.show_open_with_dialog") as dialog, \
                patch("src.ui.pages.images_page.external_open.reveal_in_explorer") as reveal, \
                patch("src.ui.pages.images_page.QDesktopServices.openUrl") as open_url, \
                patch("src.ui.pages.images_page.QApplication.clipboard", return_value=clipboard), \
                patch("src.ui.pages.images_page.QMessageBox.warning") as warning:
            for label in self.LABELS:
                self._trigger(self.accented, label)

        dialog.assert_not_called()
        reveal.assert_not_called()
        open_url.assert_not_called()
        self.assertEqual(clipboard.images, [])
        self.assertEqual(warning.call_count, 4)
        for call in warning.call_args_list:
            self.assertEqual(call.args[1], "Image introuvable")
            self.assertIn("Kaëlya Dia Identité (4).png", call.args[2])
        self._assert_project_untouched()


class ImagesPageGenerationParametersTest(unittest.TestCase):
    """
    Mission 189 (EF-03): the preview opened from the Images page receives
    the image's readable generation parameters. ImagePreviewDialog is
    replaced by a double: only what the page hands to it is checked here
    (the panel itself is covered in test_image_preview_dialog.py).
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "Projet d'essai é"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)
        self.page = ImagesPage(self.workspace_manager)

        self.paths = []
        for name, size in (("générée é (1).png", (12, 20)), ("importée é.png", (7, 5))):
            source = str(Path(self.tmp_dir) / name)
            _make_png(source, *size)
            self.workspace_manager.add_images([source])
            self.paths.append(self.workspace_manager.current_workspace.images[-1].file_path)
        self.generated, self.imported = self.paths

        # Shape of an image recorded before Mission 187: the recorded size
        # differs from the file's.
        self.workspace_manager.current_workspace.images[0].generation_metadata = (
            GenerationMetadata(engine="comfyui", prompt="un renard", seed=42, width=8, height=8)
        )
        self.project_bytes = (self.folder / "project.json").read_bytes()

    def _view_for(self, file_path):
        with patch("src.ui.pages.images_page.ImagePreviewDialog") as mock_dialog_cls:
            self.page._open_preview(file_path)
        mock_dialog_cls.assert_called_once()
        mock_dialog_cls.return_value.exec.assert_called_once()
        self.assertEqual(mock_dialog_cls.call_args.args[0], file_path)
        return mock_dialog_cls.call_args.kwargs["generation_parameters"]

    def test_a_generated_image_gets_its_parameters_and_its_real_file_size(self):
        view = self._view_for(self.generated)
        values = dict(view.rows)

        self.assertTrue(view.has_parameters)
        self.assertEqual(view.file_name, "générée é (1).png")
        self.assertEqual(values["Dimensions du fichier"], "12 × 20 px")
        self.assertEqual(
            values["Dimensions enregistrées dans les paramètres"],
            "8 × 8 px — différentes des dimensions du fichier",
        )
        self.assertEqual(values["Moteur"], "ComfyUI")
        self.assertEqual(values["Prompt"], "un renard")
        self.assertEqual(values["Checkpoint"], "non renseigné")

    def test_an_imported_image_shows_its_real_file_size_without_parameters(self):
        view = self._view_for(self.imported)

        self.assertFalse(view.has_parameters)
        self.assertEqual(dict(view.rows)["Dimensions du fichier"], "7 × 5 px")
        self.assertIn("Aucune information de génération", view.notice)

    def test_a_missing_file_has_unavailable_dimensions_never_the_recorded_ones(self):
        os.remove(self.generated)

        values = dict(self._view_for(self.generated).rows)

        self.assertEqual(values["Dimensions du fichier"], "indisponibles (fichier introuvable ou illisible)")
        self.assertEqual(values["Dimensions enregistrées dans les paramètres"], "8 × 8 px")

    def test_an_unreadable_file_has_unavailable_dimensions(self):
        Path(self.imported).write_bytes(b"not an image")

        values = dict(self._view_for(self.imported).rows)

        self.assertEqual(values["Dimensions du fichier"], "indisponibles (fichier introuvable ou illisible)")

    def test_opening_the_preview_writes_nothing_and_corrects_nothing(self):
        metadata = self.workspace_manager.current_workspace.images[0].generation_metadata
        before = metadata.to_dict()

        self._view_for(self.generated)
        self._view_for(self.imported)

        self.assertEqual(metadata.to_dict(), before)
        self.assertEqual((self.folder / "project.json").read_bytes(), self.project_bytes)


if __name__ == "__main__":
    unittest.main()
