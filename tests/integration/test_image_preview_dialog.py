"""
Real-widget coverage for Mission 015's ImagePreviewDialog: a strictly
passive image viewer shared between ImagesPage and InferencePage's
pending preview. exec() is never called here (it would block the test
process, same lesson learned with real QMessageBox modals in Mission
014) — show()/processEvents()/close() is enough to validate the
component itself in isolation.
"""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPlainTextEdit, QPushButton

from src.domain.generation_metadata import GenerationMetadata, GenerationReference
from src.ui.dialogs.image_preview_dialog import ImagePreviewDialog, UNAVAILABLE_MESSAGE
from src.ui.generation_parameters_text import build_generation_parameters

_app = QApplication.instance() or QApplication([])


def _make_png(path: str, width: int, height: int) -> None:
    pixmap = QPixmap(width, height)
    pixmap.fill()
    assert pixmap.save(path, "PNG")


def _fake_screen(available_width, available_height, geometry_width, geometry_height):
    # geometry() is deliberately different from availableGeometry() in
    # every helper call below, so a test that accidentally bounded the
    # dialog to geometry() instead of availableGeometry() would fail.
    screen = MagicMock()
    screen.availableGeometry.return_value = QRect(0, 0, available_width, available_height)
    screen.geometry.return_value = QRect(0, 0, geometry_width, geometry_height)
    return screen


class ImagePreviewDialogInitialSizeTest(unittest.TestCase):
    """
    Mission 061: same availableGeometry()-bounded contract as
    MainWindow (Mission 060), applied to ImagePreviewDialog's
    1000x750 default — see test_main_window_initial_size.py for the
    original pattern this mirrors. The file path does not need to
    exist for these tests: only the initial size is under test.
    """

    def test_smaller_available_screen_bounds_width_and_height_to_available_geometry(self):
        screen = _fake_screen(
            available_width=640, available_height=480,
            geometry_width=640, geometry_height=600,
        )
        with patch.object(QDialog, "screen", return_value=screen):
            dialog = ImagePreviewDialog("missing.png")
            self.addCleanup(dialog.close)

        self.assertEqual(dialog.width(), 640)
        self.assertEqual(dialog.height(), 480)

    def test_larger_available_screen_keeps_the_historical_default_size(self):
        screen = _fake_screen(
            available_width=1920, available_height=1080,
            geometry_width=1920, geometry_height=1200,
        )
        with patch.object(QDialog, "screen", return_value=screen):
            dialog = ImagePreviewDialog("missing.png")
            self.addCleanup(dialog.close)

        self.assertEqual(dialog.width(), 1000)
        self.assertEqual(dialog.height(), 750)

    def test_falls_back_to_primary_screen_when_screen_is_none(self):
        screen = _fake_screen(
            available_width=1366, available_height=768,
            geometry_width=1366, geometry_height=850,
        )
        with patch.object(QDialog, "screen", return_value=None), \
                patch.object(QApplication, "primaryScreen", return_value=screen):
            dialog = ImagePreviewDialog("missing.png")
            self.addCleanup(dialog.close)

        self.assertEqual(dialog.width(), 1000)
        self.assertEqual(dialog.height(), 750)

    def test_falls_back_to_historical_default_when_no_screen_is_available_at_all(self):
        with patch.object(QDialog, "screen", return_value=None), \
                patch.object(QApplication, "primaryScreen", return_value=None):
            # Must not raise despite neither screen() nor
            # primaryScreen() ever returning a usable QScreen.
            dialog = ImagePreviewDialog("missing.png")
            self.addCleanup(dialog.close)

        self.assertEqual(dialog.width(), 1000)
        self.assertEqual(dialog.height(), 750)

    def test_dialog_stays_freely_resizable_after_the_bounded_initial_size(self):
        screen = _fake_screen(
            available_width=640, available_height=480,
            geometry_width=640, geometry_height=600,
        )
        with patch.object(QDialog, "screen", return_value=screen):
            dialog = ImagePreviewDialog("missing.png")
            self.addCleanup(dialog.close)

        dialog.resize(300, 300)

        self.assertEqual(dialog.width(), 300)
        self.assertEqual(dialog.height(), 300)


class ImagePreviewDialogTest(unittest.TestCase):

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

    def _show_and_pump(self, dialog):
        dialog.show()
        QApplication.processEvents()

    def test_valid_image_is_loaded_and_displayed(self):
        path = str(Path(self.tmp_dir) / "valid.png")
        _make_png(path, 400, 200)

        dialog = ImagePreviewDialog(path)
        try:
            self._show_and_pump(dialog)

            self.assertIsNotNone(dialog._source_pixmap)
            self.assertFalse(dialog.image_label.pixmap().isNull())
            self.assertEqual(dialog.image_label.text(), "")
        finally:
            dialog.close()

    def test_missing_file_shows_clear_message_without_crashing(self):
        missing_path = str(Path(self.tmp_dir) / "does_not_exist.png")

        dialog = ImagePreviewDialog(missing_path)
        try:
            self._show_and_pump(dialog)

            self.assertIsNone(dialog._source_pixmap)
            self.assertEqual(dialog.image_label.text(), UNAVAILABLE_MESSAGE)
            self.assertTrue(
                dialog.image_label.pixmap() is None or dialog.image_label.pixmap().isNull()
            )
        finally:
            dialog.close()

    def test_invalid_unreadable_file_shows_clear_message_without_crashing(self):
        invalid_path = str(Path(self.tmp_dir) / "not_an_image.png")
        Path(invalid_path).write_bytes(b"this is definitely not a png")

        dialog = ImagePreviewDialog(invalid_path)
        try:
            self._show_and_pump(dialog)

            self.assertIsNone(dialog._source_pixmap)
            self.assertEqual(dialog.image_label.text(), UNAVAILABLE_MESSAGE)
        finally:
            dialog.close()

    def test_resize_rescales_pixmap_preserving_aspect_ratio(self):
        path = str(Path(self.tmp_dir) / "wide.png")
        _make_png(path, 400, 200)  # 2:1 ratio

        dialog = ImagePreviewDialog(path)
        try:
            self._show_and_pump(dialog)

            dialog.resize(900, 700)
            QApplication.processEvents()

            scaled = dialog.image_label.pixmap()
            self.assertFalse(scaled.isNull())

            observed_ratio = scaled.width() / scaled.height()
            self.assertAlmostEqual(observed_ratio, 2.0, delta=0.1)

            # Never larger than the label it's displayed in.
            self.assertLessEqual(scaled.width(), dialog.image_label.width())
            self.assertLessEqual(scaled.height(), dialog.image_label.height())
        finally:
            dialog.close()

    def test_portrait_image_preserves_aspect_ratio(self):
        path = str(Path(self.tmp_dir) / "tall.png")
        _make_png(path, 200, 400)  # 1:2 ratio

        dialog = ImagePreviewDialog(path)
        try:
            self._show_and_pump(dialog)

            dialog.resize(900, 700)
            QApplication.processEvents()

            scaled = dialog.image_label.pixmap()
            self.assertFalse(scaled.isNull())

            observed_ratio = scaled.width() / scaled.height()
            self.assertAlmostEqual(observed_ratio, 0.5, delta=0.05)
            self.assertLessEqual(scaled.width(), dialog.image_label.width())
            self.assertLessEqual(scaled.height(), dialog.image_label.height())
        finally:
            dialog.close()

    def test_window_can_shrink_back_after_displaying_a_large_scaled_image(self):
        # Regression test: QLabel.minimumSizeHint() locks onto the last
        # pixmap it was given via setPixmap() unless an explicit
        # minimum size decouples it — without that, the dialog would
        # get stuck unable to shrink below whatever size it last
        # rendered the image at.
        path = str(Path(self.tmp_dir) / "shrink.png")
        _make_png(path, 400, 200)

        dialog = ImagePreviewDialog(path)
        try:
            self._show_and_pump(dialog)  # renders at the large default size first
            self.assertGreater(dialog.width(), 500)

            dialog.resize(150, 150)
            QApplication.processEvents()

            self.assertLessEqual(dialog.width(), 250)
            self.assertLessEqual(dialog.height(), 250)
        finally:
            dialog.close()

    def test_very_small_window_does_not_crash(self):
        path = str(Path(self.tmp_dir) / "tiny_window.png")
        _make_png(path, 400, 200)

        dialog = ImagePreviewDialog(path)
        try:
            self._show_and_pump(dialog)

            dialog.resize(1, 1)
            QApplication.processEvents()  # must not raise
        finally:
            dialog.close()

    def test_dialog_can_be_opened_and_closed_multiple_times_without_residual_state(self):
        path = str(Path(self.tmp_dir) / "repeat.png")
        _make_png(path, 120, 90)

        for _ in range(3):
            dialog = ImagePreviewDialog(path)
            self._show_and_pump(dialog)
            self.assertFalse(dialog.image_label.pixmap().isNull())
            dialog.close()
            self.assertFalse(dialog.isVisible())

    def test_f11_key_toggles_fullscreen_twice_and_returns_to_normal(self):
        path = str(Path(self.tmp_dir) / "f11.png")
        _make_png(path, 80, 80)

        dialog = ImagePreviewDialog(path)
        try:
            self._show_and_pump(dialog)
            dialog.activateWindow()
            QApplication.processEvents()
            self.assertFalse(dialog.isFullScreen())

            QTest.keyClick(dialog, Qt.Key_F11)
            QApplication.processEvents()
            self.assertTrue(dialog.isFullScreen())

            QTest.keyClick(dialog, Qt.Key_F11)
            QApplication.processEvents()
            self.assertFalse(dialog.isFullScreen())
        finally:
            dialog.close()

    def test_button_and_f11_invoke_the_same_toggle_method(self):
        # Both the button and the F11 shortcut are wired to the exact
        # same bound method — not two independently maintained code
        # paths that could diverge in behavior.
        path = str(Path(self.tmp_dir) / "same_mechanism.png")
        _make_png(path, 80, 80)

        dialog = ImagePreviewDialog(path)
        try:
            self._show_and_pump(dialog)

            with patch.object(dialog, "_toggle_fullscreen") as mock_toggle:
                dialog.fullscreen_button.click()
                self.assertEqual(mock_toggle.call_count, 1)

                dialog._fullscreen_shortcut.activated.emit()
                self.assertEqual(mock_toggle.call_count, 2)
        finally:
            dialog.close()

    def test_closing_while_fullscreen_requires_no_special_restoration(self):
        path = str(Path(self.tmp_dir) / "fullscreen_close.png")
        _make_png(path, 80, 80)

        dialog = ImagePreviewDialog(path)
        try:
            self._show_and_pump(dialog)
            dialog.showFullScreen()
            QApplication.processEvents()
            self.assertTrue(dialog.isFullScreen())

            dialog.close()  # must not raise, no showNormal() needed first

            self.assertFalse(dialog.isVisible())
        finally:
            if dialog.isVisible():
                dialog.close()

    def test_fullscreen_toggle_uses_show_fullscreen_and_show_normal(self):
        path = str(Path(self.tmp_dir) / "valid2.png")
        _make_png(path, 100, 100)

        dialog = ImagePreviewDialog(path)
        try:
            self._show_and_pump(dialog)
            self.assertFalse(dialog.isFullScreen())

            dialog.fullscreen_button.click()
            QApplication.processEvents()
            self.assertTrue(dialog.isFullScreen())

            dialog.fullscreen_button.click()
            QApplication.processEvents()
            self.assertFalse(dialog.isFullScreen())
        finally:
            dialog.close()

    def test_dialog_closes_cleanly(self):
        path = str(Path(self.tmp_dir) / "valid3.png")
        _make_png(path, 50, 50)

        dialog = ImagePreviewDialog(path)
        self._show_and_pump(dialog)

        dialog.close()

        self.assertFalse(dialog.isVisible())


class _FakeClipboard:
    def __init__(self):
        self.texts = []

    def setText(self, text):
        self.texts.append(text)


class ImagePreviewDialogGenerationParametersTest(unittest.TestCase):
    """
    Mission 189 (EF-03): optional "Paramètres de génération" panel. The
    dialog stays shared: without the new argument (DatasetsPage and
    InferencePage) nothing changes. The clipboard is a double.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.image_path = str(Path(self.tmp_dir) / "Kaëlya Dia Identité (4).png")
        _make_png(self.image_path, 94, 167)

    def _metadata(self, prompt="un renard", reference_path="ref.png"):
        return GenerationMetadata(
            engine="comfyui", prompt=prompt, seed=7, width=512, height=512,
            references=[GenerationReference(path=reference_path, role="pose")],
            reference_strength=0.75,
        )

    def _dialog(self, view):
        dialog = ImagePreviewDialog(self.image_path, generation_parameters=view)
        self.addCleanup(dialog.close)
        return dialog

    def test_without_the_argument_the_dialog_has_no_panel_and_no_copy_button(self):
        dialog = ImagePreviewDialog(self.image_path)
        self.addCleanup(dialog.close)

        self.assertIsNone(dialog.parameters_panel)
        self.assertIsNone(dialog.copy_parameters_button)
        self.assertEqual(
            [button.text() for button in dialog.findChildren(QPushButton)],
            ["Plein écran (F11)"],
        )
        self.assertEqual(dialog.findChildren(QPlainTextEdit), [])
        self.assertEqual(dialog.image_label.parent(), dialog)

    def test_the_panel_shows_every_row_including_the_size_warning(self):
        view = build_generation_parameters("Kaëlya Dia Identité (4).png", (94, 167), self._metadata())
        dialog = self._dialog(view)

        text = dialog.parameters_text.toPlainText()
        self.assertTrue(dialog.parameters_text.isReadOnly())
        self.assertIn("Dimensions du fichier : 94 × 167 px", text)
        self.assertIn(
            "Dimensions enregistrées dans les paramètres : 512 × 512 px — différentes des dimensions du fichier",
            text,
        )
        self.assertIn("Checkpoint : non renseigné", text)
        self.assertTrue(dialog.copy_parameters_button.isEnabled())

    def test_copy_puts_the_full_text_with_warnings_and_not_recorded_mentions(self):
        view = build_generation_parameters("Kaëlya Dia Identité (4).png", (94, 167), self._metadata())
        dialog = self._dialog(view)
        clipboard = _FakeClipboard()

        with patch("src.ui.dialogs.image_preview_dialog.QApplication.clipboard", return_value=clipboard):
            dialog.copy_parameters_button.click()

        self.assertEqual(clipboard.texts, [view.as_text()])
        copied = clipboard.texts[0]
        self.assertTrue(copied.startswith("Paramètres de génération — Kaëlya Dia Identité (4).png"))
        self.assertIn("différentes des dimensions du fichier", copied)
        self.assertIn("Taille demandée au moteur : non renseigné", copied)
        self.assertEqual(dialog.copy_status_label.text(), "Réglages copiés dans le presse-papiers.")

    def test_an_image_without_parameters_shows_its_size_and_cannot_be_copied(self):
        view = build_generation_parameters("importée.png", (94, 167), None)
        dialog = self._dialog(view)

        text = dialog.parameters_text.toPlainText()
        self.assertIn("Dimensions du fichier : 94 × 167 px", text)
        self.assertIn("Aucune information de génération enregistrée pour cette image.", text)
        self.assertFalse(dialog.copy_parameters_button.isEnabled())

    def test_long_prompts_and_paths_scroll_without_hiding_the_commands(self):
        long_prompt = "Kaëlya woman, close-up portrait, " * 300
        long_path = "J:\\" + "\\dossier très long é" * 40 + "\\référence.png"
        view = build_generation_parameters(
            "Kaëlya Dia Identité (4).png", (94, 167),
            self._metadata(prompt=long_prompt, reference_path=long_path),
        )
        dialog = self._dialog(view)
        dialog.resize(1000, 750)
        dialog.show()
        QApplication.processEvents()

        self.assertGreater(dialog.parameters_text.verticalScrollBar().maximum(), 0)
        dialog_rect = dialog.rect()
        for widget in (dialog.fullscreen_button, dialog.copy_parameters_button):
            self.assertTrue(widget.isVisible())
            top_left = widget.mapTo(dialog, widget.rect().topLeft())
            bottom_right = widget.mapTo(dialog, widget.rect().bottomRight())
            self.assertTrue(dialog_rect.contains(top_left) and dialog_rect.contains(bottom_right))
        self.assertLessEqual(dialog.parameters_panel.width(), 380)
        self.assertGreater(dialog.image_label.width(), 0)
        self.assertIsNotNone(dialog.image_label.pixmap())


if __name__ == "__main__":
    unittest.main()
