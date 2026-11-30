"""
Real-widget coverage for Mission 013's threading foundation and Mission
014's post-generation validation state machine: InferencePage's Generate
button, the pending-result preview it produces, and Accept/Reject/
Regenerate deciding whether that result ever reaches Workspace.images.
GenerationManager is mocked throughout — these tests exercise the real
Qt widgets, the real QThread/GenerationWorker, and the real
WorkspaceManager/EventBus/ImagesPage wiring, never a real ComfyUI
instance.
"""

import contextlib
import json
import os
import sys
import threading
import time
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import ANY, DEFAULT, MagicMock, patch

from PIL import Image
from PySide6.QtCore import QEvent, Qt, QProcess, QThread, qInstallMessageHandler
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QListWidget, QMessageBox

from src.core.event_bus import EventBus
from src.domain.application_settings import ApplicationSettings
from src.domain.character import Character
from src.domain.generation_metadata import GenerationMetadata
from src.domain.lora import LoRA
from src.engines.comfyui_engine import ComfyUIEngineError
from src.engines.comfyui_launch import ComfyUILaunchConfig
from src.engines.output_size_plan import plan_reference_mode
from src.infrastructure.storage.workspace_storage import WorkspaceStorage, WorkspaceStorageError
from src.managers.generation_manager import (
    REFERENCE_ROLE_POSE_COMPOSITION,
    GenerationError,
    Reference,
)
from src.managers.lora_library_manager import (
    LoRAComfyUIExposureResult,
    LoRALibraryError,
    LoRALibraryManager,
)
from src.managers.workspace_manager import (
    WorkspaceManager,
    WorkspaceManagerError,
    WORKSPACE_CREATED,
    WORKSPACE_OPENED,
    WORKSPACE_SAVED,
    WORKSPACE_CLOSED,
    WORKSPACE_RENAMED,
)
from src.ui import comfyui_lifecycle_manager as lifecycle_module
from src.ui.comfyui_lifecycle_manager import (
    EXTERNAL_ACTIVE,
    RUNNING_OWNED,
    STARTING,
    START_FAILED,
    STOPPED,
    STOPPING,
    ComfyUILifecycleManager,
)
from src.ui.pages.images_page import ImagesPage
from src.ui.pages.inference_page import InferencePage
from src.ui.dialogs.image_preview_dialog import ImagePreviewDialog
from src.ui.dialogs.select_images_dialog import SelectImagesDialog

from tests.integration._qt_dialog_safety_net import start_dialog_guard, stop_dialog_guard

_app = QApplication.instance() or QApplication([])

# Mission 115: the exact deterministic fake process already established
# by Mission 114 (tests/integration/_fake_comfyui_process.py) — reused
# as-is, never a second fixture, for the one real end-to-end
# ComfyUILifecycleManager cycle exercised below.
_FAKE_PROCESS_SCRIPT = str(Path(__file__).resolve().parent / "_fake_comfyui_process.py")


def _pump(seconds: float) -> None:
    """
    Test-only: pumps the main thread's event loop so queued
    worker->InferencePage signal deliveries actually happen. The real
    application never needs this — MainWindow's QApplication.exec()
    already runs continuously.
    """
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)


def _controlled_generate(output_path, started_evt, release_evt, timeout: float = 30.0):
    """
    Mission 085: a GenerationManager.generate() replacement whose start
    and completion are known with certainty (threading.Event), used for
    every genuinely-active-generation scenario below instead of a
    fragile sleep() — matches the mini-audit's own methodology.
    """
    def _generate(prompt_text, output_directory, reference_images=None, reference_strength=None, **kwargs):
        started_evt.set()
        if not release_evt.wait(timeout=timeout):
            raise RuntimeError("release_evt never set - test harness bug")
        _write_png(output_path)
        return str(output_path)
    return _generate


def _write_png(path, width: int = 512, height: int = 512) -> str:
    """
    A real, readable PNG at `path` (512 x 512 by default, the page's own
    default size). Since a received file that cannot be read is reported
    as an error rather than accepted, every generated-file fixture must
    be a genuine image.
    """
    Image.new("RGB", (width, height), (120, 80, 200)).save(str(path), format="PNG")
    return str(path)


def _png_on_demand(generation_manager):
    """
    Makes the mocked generate() behave like a real engine as far as the
    file is concerned: the path it returns always names a real, readable
    image, recreated if a previous cycle deleted it (a rejected or
    regenerated result is deleted from disk). A test that sets its own
    side_effect replaces this, and must write its own files.
    """
    def _side_effect(*args, **kwargs):
        path = generation_manager.generate.return_value
        if isinstance(path, str) and not Path(path).exists():
            _write_png(path)
        return DEFAULT
    generation_manager.generate.side_effect = _side_effect


def _write_png_with_orientation(path, stored_width, stored_height, orientation):
    exif = Image.Exif()
    exif[0x0112] = orientation
    Image.new("RGB", (stored_width, stored_height), (10, 20, 30)).save(
        str(path), format="PNG", exif=exif
    )
    return str(path)


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        QApplication.processEvents()
        time.sleep(0.001)
    return predicate()


class InferencePageTest(unittest.TestCase):

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "InferenceProject"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.outputs_dir = Path(self.folder) / "outputs"
        self.outputs_dir.mkdir(parents=True, exist_ok=True)

        self.generated_path = str(self.outputs_dir / "generated.png")
        _write_png(self.generated_path)

        self.generation_manager = MagicMock()
        self.generation_manager.generate.return_value = self.generated_path
        _png_on_demand(self.generation_manager)

        self.prompt_manager = MagicMock()
        self.prompt_assistant_manager = MagicMock()
        self.character_manager = MagicMock()
        # Mission 102: Central LoRA Library — an empty library by
        # default (list_loras() must return a real empty list, never an
        # un-iterable MagicMock, since refresh_lora_selector() iterates
        # it unconditionally at construction).
        self.lora_library_manager = MagicMock()
        self.lora_library_manager.list_loras.return_value = []
        self.application_settings_manager = MagicMock()
        # Mission 108: two explicit engine dependencies — plain
        # MagicMocks, never a real ComfyUIEngine/ForgeEngine instance;
        # duck-typed and forwarded unexamined by InferencePage.
        self.comfyui_engine = MagicMock()
        self.forge_engine = MagicMock()
        self.character_manager.principal_character = None

        self.images_page = ImagesPage(self.workspace_manager)
        self.comfyui_lifecycle_manager = MagicMock()
        # Mission 115: RUNNING_OWNED by default so every pre-existing
        # Generate-click test (predating this mission) keeps launching a
        # generation immediately, exactly as before — the dedicated
        # pending-handoff tests below construct their own lifecycle
        # manager/state explicitly instead of relying on this default.
        self.comfyui_lifecycle_manager.state = RUNNING_OWNED

        self.page = InferencePage(
            self.generation_manager,
            self.workspace_manager,
            self.prompt_manager,
            self.prompt_assistant_manager,
            self.character_manager,
            self.lora_library_manager,
            self.application_settings_manager,
            self.comfyui_engine,
            self.forge_engine,
            comfyui_lifecycle_manager=self.comfyui_lifecycle_manager,
        )

        for event_name in (WORKSPACE_CREATED, WORKSPACE_OPENED, WORKSPACE_SAVED, WORKSPACE_CLOSED):
            self.event_bus.subscribe(event_name, self.images_page.update_images)

        # Mirrors MainWindow's real wiring (Mission 014 final review,
        # extended by Mission 027 with WORKSPACE_RENAMED): WORKSPACE_SAVED
        # is deliberately excluded — see
        # InferencePage.reset_for_workspace_change's own docstring.
        for event_name in (WORKSPACE_CREATED, WORKSPACE_OPENED, WORKSPACE_CLOSED, WORKSPACE_RENAMED):
            self.event_bus.subscribe(event_name, self.page.reset_for_workspace_change)

    def tearDown(self):
        self.page.shutdown()

    def _generate(self, prompt_text="a red fox"):
        self.page.prompt.setPlainText(prompt_text)
        self.page.generate_button.click()
        _pump(2.0)

    def _images_page_paths(self):
        return [
            self.images_page.list_widget.item(i).data(Qt.UserRole)
            for i in range(self.images_page.list_widget.count())
        ]

    # --- Initial state ---

    def test_initial_state_has_no_pending_and_validation_buttons_disabled(self):
        self.assertIsNone(self.page._pending_path)
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertFalse(self.page.accept_button.isEnabled())
        self.assertFalse(self.page.reject_button.isEnabled())
        self.assertFalse(self.page.regenerate_button.isEnabled())
        self.assertFalse(self.page.preview_enlarge_button.isEnabled())

    def test_empty_prompt_is_refused_without_starting_a_generation(self):
        self.page.prompt.setPlainText("   ")

        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.page.generate_button.click()
            mock_warning.assert_called_once()

        self.generation_manager.generate.assert_not_called()
        self.assertTrue(self.page.generate_button.isEnabled())

    # --- 1. Success -> preview, no persistence ---

    def test_successful_generation_shows_pending_result_without_persisting(self):
        self._generate()

        self.generation_manager.generate.assert_called_once_with(
            "a red fox",
            str(self.outputs_dir),
            reference_images=[],
            reference_strength=0.75,
            width=512,
            height=512,
            steps=20,
            cfg=8,
            sampler_name="euler",
            scheduler="normal",
            seed=ANY,
            negative_prompt="text, watermark",
            lora_name="",
            engine=ANY,
        )
        self.assertEqual(self.page._pending_path, self.generated_path)
        self.assertEqual(self.workspace_manager.current_workspace.images, [])
        self.assertEqual(self._images_page_paths(), [])

        self.assertFalse(self.page.generate_button.isEnabled())
        self.assertTrue(self.page.accept_button.isEnabled())
        self.assertTrue(self.page.reject_button.isEnabled())
        self.assertTrue(self.page.regenerate_button.isEnabled())
        self.assertTrue(self.page.preview_enlarge_button.isEnabled())

    def test_preview_shows_pixmap_for_a_valid_image_file(self):
        valid_path = str(self.outputs_dir / "valid.png")
        pixmap = QPixmap(4, 3)
        pixmap.fill()
        self.assertTrue(pixmap.save(valid_path, "PNG"))

        self.generation_manager.generate.return_value = valid_path
        self._generate()

        self.assertIsNotNone(self.page._pending_pixmap)
        self.assertFalse(self.page.preview_label.pixmap().isNull())

    def test_an_unreadable_received_file_shows_no_preview_and_cannot_be_accepted(self):
        # Before Mission 187 an unreadable file was still offered as a
        # pending result with an empty preview. A received file that
        # cannot be read is now an error: no preview, nothing pending,
        # nothing that Accept could record (the detailed behavior is
        # covered by InferencePageOutputSizeTest).
        Path(self.generated_path).write_bytes(b"not an image")
        self.generation_manager.generate.side_effect = None

        with patch("src.ui.pages.inference_page.QMessageBox.critical") as mock_critical:
            self._generate()
            mock_critical.assert_called_once()

        self.assertIsNone(self.page._pending_pixmap)
        self.assertIsNone(self.page._pending_path)
        self.assertTrue(self.page.preview_label.pixmap() is None or self.page.preview_label.pixmap().isNull())
        self.assertFalse(self.page.accept_button.isEnabled())

    # --- 2. Accept -> add_images exactly once ---

    def test_accept_persists_pending_image_exactly_once(self):
        self._generate()

        # Mission 028 non-regression (MISSION_028.md section 6.3):
        # self.generated_path already sits under <root>/outputs/, so
        # add_images() must recognize it as already-internal and reuse
        # it as-is — never copy it a second time into images/, which
        # would silently duplicate every accepted generation on disk.
        with patch.object(
            self.workspace_manager, "add_images", wraps=self.workspace_manager.add_images
        ) as spy, patch(
            "src.infrastructure.storage.workspace_storage.shutil.copy2"
        ) as copy2_mock:
            self.page.accept_button.click()
            spy.assert_called_once()
            # Mission 123: add_images() is now also called with a
            # generation_metadata_by_path kwarg -- this test's own
            # concern is the positional path argument and the
            # already-internal reuse below, not that kwarg's exact
            # content (covered by InferencePageGenerationMetadataTest).
            self.assertEqual(spy.call_args.args, ([self.generated_path],))
            copy2_mock.assert_not_called()

        image_paths = [image.file_path for image in self.workspace_manager.current_workspace.images]
        self.assertEqual(image_paths, [self.generated_path])
        self.assertTrue(Path(self.generated_path).exists())
        # images/ is pre-created empty by WorkspaceStorage.create_directories()
        # (Mission 011) — must stay empty, never receive a duplicate copy.
        self.assertEqual(
            list((self.workspace_manager.current_workspace.root / "images").iterdir()), []
        )
        self.assertIn(self.generated_path, self._images_page_paths())

        self.assertIsNone(self.page._pending_path)
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertFalse(self.page.accept_button.isEnabled())
        self.assertFalse(self.page.reject_button.isEnabled())
        self.assertFalse(self.page.regenerate_button.isEnabled())

    def test_accept_with_no_pending_result_is_a_no_op(self):
        self.page._on_accept_clicked()

        self.generation_manager.generate.assert_not_called()
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

    # --- 2bis. Mission 067: Accept + save() failure ---

    def test_accept_save_failure_keeps_pending_state_and_shows_error(self):
        self._generate()

        # add_images() now rollbacks Workspace.images before re-raising
        # on a save() failure — generated_path is a passthrough already
        # under outputs/, so no physical copy is ever created for it.
        with patch.object(
            WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")
        ), patch("src.ui.pages.inference_page.QMessageBox.critical") as mock_critical:
            self.page.accept_button.click()

        mock_critical.assert_called_once()
        self.assertEqual(self.workspace_manager.current_workspace.images, [])
        self.assertTrue(Path(self.generated_path).exists())

        # The page stays in exactly the pre-Accept "pending" state —
        # not reverted to "no pending result at all".
        self.assertEqual(self.page._pending_path, self.generated_path)
        self.assertTrue(self.page.accept_button.isEnabled())
        self.assertTrue(self.page.reject_button.isEnabled())
        self.assertTrue(self.page.regenerate_button.isEnabled())
        self.assertFalse(self.page.generate_button.isEnabled())

    def test_retry_accept_after_save_failure_actually_persists(self):
        self._generate()

        with patch.object(
            WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")
        ), patch("src.ui.pages.inference_page.QMessageBox.critical"):
            self.page.accept_button.click()

        # Second click: save() is no longer mocked to fail — a genuine
        # new attempt, not a silent no-op, since add_images() rolled
        # the failed attempt's Domain entry back.
        self.page.accept_button.click()

        image_paths = [image.file_path for image in self.workspace_manager.current_workspace.images]
        self.assertEqual(image_paths, [self.generated_path])
        self.assertIsNone(self.page._pending_path)
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertFalse(self.page.accept_button.isEnabled())

    def test_reject_after_failed_accept_leaves_no_phantom_reference(self):
        self._generate()

        with patch.object(
            WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")
        ), patch("src.ui.pages.inference_page.QMessageBox.critical"):
            self.page.accept_button.click()

        self.page.reject_button.click()

        self.assertFalse(Path(self.generated_path).exists())
        self.assertEqual(self.workspace_manager.current_workspace.images, [])
        self.assertIsNone(self.page._pending_path)

        # A later, unrelated successful save() must never resurrect a
        # phantom reference to the now-deleted pending file — this is
        # the exact scenario the pre-Mission 067 mini-audit demonstrated
        # as a real risk.
        self.workspace_manager.save()
        with open(self.folder / "project.json", encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk["images"], [])

    # --- 3. Reject -> file deleted, no persistence ---

    def test_reject_deletes_pending_file_without_persisting(self):
        self._generate()
        self.assertTrue(Path(self.generated_path).exists())

        self.page.reject_button.click()

        self.assertFalse(Path(self.generated_path).exists())
        self.assertEqual(self.workspace_manager.current_workspace.images, [])
        self.assertIsNone(self.page._pending_path)
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertFalse(self.page.accept_button.isEnabled())
        self.assertEqual(self._images_page_paths(), [])

    # --- 4. Regenerate -> old file deleted, prompt kept, new real cycle ---

    def test_regenerate_deletes_old_pending_keeps_prompt_and_starts_new_cycle(self):
        second_path = str(self.outputs_dir / "generated_2.png")
        prompts_seen = []

        def generate_side_effect(prompt_text, output_directory, reference_images=None, reference_strength=None, **kwargs):
            prompts_seen.append(prompt_text)
            if len(prompts_seen) == 1:
                return self.generated_path
            _write_png(second_path)
            return second_path

        self.generation_manager.generate.side_effect = generate_side_effect

        self._generate(prompt_text="first fox")
        self.assertEqual(self.page._pending_path, self.generated_path)
        self.assertTrue(Path(self.generated_path).exists())

        self.page.regenerate_button.click()
        _pump(2.0)

        self.assertFalse(Path(self.generated_path).exists())
        self.assertEqual(self.page._pending_path, second_path)
        self.assertEqual(prompts_seen, ["first fox", "first fox"])
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

        self.assertFalse(self.page.generate_button.isEnabled())
        self.assertTrue(self.page.accept_button.isEnabled())

    def test_regenerate_with_no_pending_result_is_a_no_op(self):
        self.page._on_regenerate_clicked()
        self.generation_manager.generate.assert_not_called()

    # --- 5. Close with pending -> cleanup without persistence ---

    def test_shutdown_with_pending_result_deletes_file_without_persisting(self):
        self._generate()
        self.assertTrue(Path(self.generated_path).exists())

        self.page.shutdown()

        self.assertFalse(Path(self.generated_path).exists())
        self.assertIsNone(self.page._pending_path)
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

    def test_shutdown_without_pending_result_does_nothing_special(self):
        self.page.shutdown()  # no thread, no pending — must not raise
        self.assertIsNone(self.page._pending_path)

    # --- 6. Pending file already missing -> no crash ---

    def test_reject_when_pending_file_already_missing_does_not_crash(self):
        self._generate()
        Path(self.generated_path).unlink()

        self.page.reject_button.click()

        self.assertIsNone(self.page._pending_path)
        self.assertTrue(self.page.generate_button.isEnabled())

    # --- 7. Deletion error -> controlled behavior ---

    @patch("src.ui.pages.inference_page.Path.unlink", side_effect=OSError("permission denied"))
    def test_deletion_error_is_handled_without_crashing(self, mock_unlink):
        self._generate()

        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.page.reject_button.click()
            mock_warning.assert_called_once()

        mock_unlink.assert_called_once()
        self.assertIsNone(self.page._pending_path)
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertFalse(self.page.accept_button.isEnabled())
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

    @patch("src.ui.pages.inference_page.Path.unlink", side_effect=OSError("permission denied"))
    def test_regenerate_deletion_error_still_starts_a_new_generation(self, mock_unlink):
        # Mission 014 final review policy: unlike Reject, a failed
        # deletion of the OLD pending file must not block Regenerate —
        # no Domain/Workspace consistency is at risk (the old file was
        # never persisted either way) — but the user must still be
        # informed that an orphan file may remain on disk.
        second_path = str(self.outputs_dir / "generated_2.png")
        prompts_seen = []

        def generate_side_effect(prompt_text, output_directory, reference_images=None, reference_strength=None, **kwargs):
            prompts_seen.append(prompt_text)
            if len(prompts_seen) == 1:
                return self.generated_path
            _write_png(second_path)
            return second_path

        self.generation_manager.generate.side_effect = generate_side_effect

        self._generate(prompt_text="first fox")

        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.page.regenerate_button.click()
            _pump(2.0)
            mock_warning.assert_called_once()

        mock_unlink.assert_called_once()
        self.assertEqual(self.page._pending_path, second_path)
        self.assertEqual(prompts_seen, ["first fox", "first fox"])
        self.assertTrue(self.page.accept_button.isEnabled())

    # --- 8. Generation error -> restored initial state ---

    @patch("src.ui.pages.inference_page.QMessageBox.critical")
    def test_generation_error_restores_initial_state_without_pending(self, mock_critical):
        self.generation_manager.generate.side_effect = GenerationError("ComfyUI unreachable")

        self._generate()

        mock_critical.assert_called_once()
        self.assertIsNone(self.page._pending_path)
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertFalse(self.page.accept_button.isEnabled())
        self.assertFalse(self.page.reject_button.isEnabled())
        self.assertFalse(self.page.regenerate_button.isEnabled())
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

    # --- 9. Rapid double action -> no double persistence ---

    def test_double_click_accept_does_not_persist_twice(self):
        # Qt itself refuses click() on an already-disabled QPushButton,
        # so this proves the UI-level guarantee (button state alone
        # already prevents a second Accept).
        self._generate()

        with patch.object(
            self.workspace_manager, "add_images", wraps=self.workspace_manager.add_images
        ) as spy:
            self.page.accept_button.click()
            self.page.accept_button.click()
            spy.assert_called_once()

    def test_direct_double_call_accept_does_not_persist_twice(self):
        # Same guarantee, bypassing the button's enabled state entirely
        # — proves the handler itself is defensive, not just the widget.
        self._generate()

        with patch.object(
            self.workspace_manager, "add_images", wraps=self.workspace_manager.add_images
        ) as spy:
            self.page._on_accept_clicked()
            self.page._on_accept_clicked()
            spy.assert_called_once()

    def test_rapid_regenerate_after_success_is_safe(self):
        # Mission 013's original race was: worker.finished re-enables
        # Generate before thread.finished -> _cleanup_thread runs, so a
        # fast second generation could let a stale cleanup tear down the
        # new cycle. Mission 014 replaces the "click Generate again"
        # trigger with "click Regenerate" (Generate itself stays
        # disabled after success) — this proves the same guarantee holds
        # through that new path, with real QThread objects.
        captured_messages = []
        qInstallMessageHandler(lambda mode, context, message: captured_messages.append(message))
        try:
            second_path = str(self.outputs_dir / "generated_race.png")
            prompts_seen = []

            def generate_side_effect(prompt_text, output_directory, reference_images=None, reference_strength=None, **kwargs):
                prompts_seen.append(prompt_text)
                if len(prompts_seen) == 1:
                    return self.generated_path
                _write_png(second_path)
                return second_path

            self.generation_manager.generate.side_effect = generate_side_effect

            self.page.prompt.setPlainText("first")
            self.page.generate_button.click()

            self.assertTrue(
                _wait_until(lambda: self.page.regenerate_button.isEnabled()),
                "first generation never completed",
            )

            # Immediate re-click, no further pumping first — this is the
            # narrow race window (thread.finished -> _cleanup_thread for
            # cycle 1 may not have run yet).
            self.page.regenerate_button.click()

            _pump(3.0)

            self.assertEqual(prompts_seen, ["first", "first"])
            self.assertEqual(self.page._pending_path, second_path)
            self.assertTrue(self.page.accept_button.isEnabled())
            self.assertEqual(self.workspace_manager.current_workspace.images, [])

            offending = [m for m in captured_messages if "destroyed while" in m.lower()]
            self.assertEqual(offending, [], f"Qt logged: {offending}")
        finally:
            qInstallMessageHandler(None)

    @patch("src.ui.pages.inference_page.QMessageBox.critical")
    def test_rapid_second_click_after_error_is_safe(self, mock_critical):
        captured_messages = []
        qInstallMessageHandler(lambda mode, context, message: captured_messages.append(message))
        try:
            second_path = str(self.outputs_dir / "generated_race_error.png")
            outcomes = [GenerationError("boom"), second_path]

            def generate_side_effect(*args, **kwargs):
                outcome = outcomes.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                # The engine's file must exist and be a real image: a
                # received file that cannot be read is an error.
                _write_png(outcome)
                return outcome

            self.generation_manager.generate.side_effect = generate_side_effect

            self.page.prompt.setPlainText("first")
            self.page.generate_button.click()

            self.assertTrue(
                _wait_until(lambda: self.page.generate_button.isEnabled()),
                "first (failing) generation never completed",
            )

            self.page.prompt.setPlainText("second")
            self.page.generate_button.click()

            _pump(3.0)

            self.assertEqual(self.generation_manager.generate.call_count, 2)
            self.assertEqual(self.page._pending_path, second_path)

            offending = [m for m in captured_messages if "destroyed while" in m.lower()]
            self.assertEqual(offending, [], f"Qt logged: {offending}")
        finally:
            qInstallMessageHandler(None)

    # --- 10. Mission 013 race-condition guard tests, unchanged ---

    def test_cleanup_of_an_old_cycle_never_touches_a_newer_cycles_references(self):
        old_worker = MagicMock()
        old_thread = MagicMock()
        new_worker = MagicMock()
        new_thread = MagicMock()

        self.page._worker = new_worker
        self.page._thread = new_thread

        self.page._cleanup_thread(old_worker, old_thread)

        old_worker.deleteLater.assert_called_once()
        old_thread.deleteLater.assert_called_once()
        new_worker.deleteLater.assert_not_called()
        new_thread.deleteLater.assert_not_called()
        self.assertIs(self.page._worker, new_worker)
        self.assertIs(self.page._thread, new_thread)

    def test_cleanup_resets_references_only_when_they_still_belong_to_this_cycle(self):
        worker = MagicMock()
        thread = MagicMock()
        self.page._worker = worker
        self.page._thread = thread

        self.page._cleanup_thread(worker, thread)

        worker.deleteLater.assert_called_once()
        thread.deleteLater.assert_called_once()
        self.assertIsNone(self.page._worker)
        self.assertIsNone(self.page._thread)

    # --- Sequential full cycles (Generate -> Accept, twice) ---

    def test_second_full_cycle_after_accept_runs_a_fresh_qthread_cycle(self):
        second_path = str(self.outputs_dir / "generated_2.png")
        prompts_seen = []

        def generate_side_effect(prompt_text, output_directory, reference_images=None, reference_strength=None, **kwargs):
            prompts_seen.append(prompt_text)
            if len(prompts_seen) == 1:
                return self.generated_path
            _write_png(second_path)
            return second_path

        self.generation_manager.generate.side_effect = generate_side_effect

        self._generate(prompt_text="first fox")
        self.page.accept_button.click()

        self.assertIsNone(self.page._thread)
        self.assertIsNone(self.page._worker)
        self.assertTrue(self.page.generate_button.isEnabled())

        self._generate(prompt_text="second fox")
        self.page.accept_button.click()

        self.assertIsNone(self.page._thread)
        self.assertIsNone(self.page._worker)
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertEqual(prompts_seen, ["first fox", "second fox"])

        image_paths = [image.file_path for image in self.workspace_manager.current_workspace.images]
        self.assertEqual(image_paths, [self.generated_path, second_path])
        # Default gallery criterion: the reverse of the recorded list.
        self.assertEqual(self._images_page_paths(), [second_path, self.generated_path])

    # --- UI not blocked during generation (Mission 013 guarantee, unchanged) ---

    def test_click_disables_button_immediately_and_ui_is_not_blocked(self):
        def slow_generate(prompt_text, output_directory, reference_images=None, reference_strength=None, **kwargs):
            time.sleep(0.3)
            return self.generated_path

        self.generation_manager.generate.side_effect = slow_generate

        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        # The click handler returns immediately — Generate is already
        # disabled right after click(), well before the (deliberately
        # slow) generation running on the worker thread has had any
        # chance to complete.
        self.assertFalse(self.page.generate_button.isEnabled())
        self.assertFalse(self.page.accept_button.isEnabled())

        _pump(2.0)

        self.assertTrue(self.page.accept_button.isEnabled())
        self.assertFalse(self.page.generate_button.isEnabled())


    # --- Mission 014 final review: pending result <-> Workspace binding ---

    def test_workspace_switch_before_accept_never_persists_into_new_workspace(self):
        self._generate()
        self.assertEqual(self.page._pending_path, self.generated_path)

        folder_b = Path(self.tmp_dir) / "WorkspaceB"
        self.workspace_manager.create(folder_b)  # WORKSPACE_CREATED -> reset_for_workspace_change

        self.assertIsNone(self.page._pending_path)
        self.assertFalse(Path(self.generated_path).exists())
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertFalse(self.page.accept_button.isEnabled())
        self.assertFalse(self.page.preview_enlarge_button.isEnabled())
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

        # Defense in depth: even a stray Accept call after the fact must
        # still be a strict no-op (see InferencePage._on_accept_clicked's
        # own workspace-mismatch guard).
        with patch.object(
            self.workspace_manager, "add_images", wraps=self.workspace_manager.add_images
        ) as spy:
            self.page._on_accept_clicked()
            spy.assert_not_called()

    def test_workspace_open_invalidates_pending_and_resets_ui(self):
        self._generate()

        other_folder = Path(self.tmp_dir) / "OtherProject"
        WorkspaceManager(event_bus=EventBus()).create(other_folder)
        self.workspace_manager.open(other_folder)  # WORKSPACE_OPENED

        self.assertIsNone(self.page._pending_path)
        self.assertFalse(Path(self.generated_path).exists())
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertFalse(self.page.accept_button.isEnabled())
        self.assertFalse(self.page.reject_button.isEnabled())
        self.assertFalse(self.page.regenerate_button.isEnabled())
        self.assertFalse(self.page.preview_enlarge_button.isEnabled())

    def test_workspace_close_invalidates_pending(self):
        self._generate()

        self.workspace_manager.close()  # WORKSPACE_CLOSED

        self.assertIsNone(self.page._pending_path)
        self.assertFalse(Path(self.generated_path).exists())
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertFalse(self.page.preview_enlarge_button.isEnabled())

    def test_workspace_rename_invalidates_pending_and_resets_ui(self):
        """
        Mission 027: a real rename() physically moves the workspace
        folder (and the pending file inside it) — the old path string
        captured before the rename must no longer resolve to anything,
        exactly like a workspace switch/close already invalidates a
        pending result computed for the previous root.
        """
        self._generate()

        self.workspace_manager.rename("RenamedInferenceProject")  # WORKSPACE_RENAMED

        self.assertIsNone(self.page._pending_path)
        self.assertFalse(Path(self.generated_path).exists())
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertFalse(self.page.accept_button.isEnabled())
        self.assertFalse(self.page.reject_button.isEnabled())
        self.assertFalse(self.page.regenerate_button.isEnabled())
        self.assertFalse(self.page.preview_enlarge_button.isEnabled())

    def test_workspace_switch_during_in_flight_generation_is_never_persisted(self):
        def slow_generate(prompt_text, output_directory, reference_images=None, reference_strength=None, **kwargs):
            time.sleep(0.3)
            return self.generated_path

        self.generation_manager.generate.side_effect = slow_generate

        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        # Thread already running against Workspace A's output_directory
        # (fixed at _start_generation() time). Switch the active
        # workspace before the worker completes.
        folder_b = Path(self.tmp_dir) / "WorkspaceB"
        self.workspace_manager.create(folder_b)

        _pump(2.0)

        # The file was still written correctly under A/outputs (and is
        # then discarded) — it must never surface as pending, and must
        # never reach Workspace B's images.
        self.assertIsNone(self.page._pending_path)
        self.assertFalse(Path(self.generated_path).exists())
        self.assertEqual(self.workspace_manager.current_workspace.images, [])
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertFalse(self.page.accept_button.isEnabled())
        self.assertFalse(self.page.preview_enlarge_button.isEnabled())

    def test_accept_with_pending_file_missing_persists_nothing(self):
        self._generate()
        Path(self.generated_path).unlink()

        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.page.accept_button.click()
            mock_warning.assert_called_once()

        self.assertEqual(self.workspace_manager.current_workspace.images, [])
        self.assertIsNone(self.page._pending_path)
        self.assertTrue(self.page.generate_button.isEnabled())

    def test_generation_in_new_workspace_after_switch_works_normally(self):
        self._generate()

        folder_b = Path(self.tmp_dir) / "WorkspaceB"
        self.workspace_manager.create(folder_b)  # invalidates A's pending

        outputs_b = str(Path(folder_b) / "outputs")
        path_b = str(Path(outputs_b) / "generated_b.png")
        _write_png(path_b)
        self.generation_manager.generate.side_effect = None
        self.generation_manager.generate.return_value = path_b

        self.page.prompt.setPlainText("a blue sphere")
        self.page.generate_button.click()
        _pump(2.0)

        self.generation_manager.generate.assert_called_with(
            "a blue sphere",
            outputs_b,
            reference_images=[],
            reference_strength=0.75,
            width=512,
            height=512,
            steps=20,
            cfg=8,
            sampler_name="euler",
            scheduler="normal",
            seed=ANY,
            negative_prompt="text, watermark",
            lora_name="",
            engine=ANY,
        )
        self.assertEqual(self.page._pending_path, path_b)

        self.page.accept_button.click()

        image_paths = [image.file_path for image in self.workspace_manager.current_workspace.images]
        self.assertEqual(image_paths, [path_b])


    # --- Mission 015: enlarged preview button ---

    def test_preview_enlarge_button_disabled_outside_pending(self):
        self.assertFalse(self.page.preview_enlarge_button.isEnabled())

        with patch("src.ui.pages.inference_page.QMessageBox.critical"):
            self.generation_manager.generate.side_effect = GenerationError("boom")
            self._generate()

        self.assertFalse(self.page.preview_enlarge_button.isEnabled())

    def test_preview_enlarge_button_enabled_only_while_pending(self):
        self._generate()
        self.assertTrue(self.page.preview_enlarge_button.isEnabled())

        self.page.accept_button.click()
        self.assertFalse(self.page.preview_enlarge_button.isEnabled())

    def test_preview_enlarge_button_with_no_pending_result_is_a_no_op(self):
        with patch("src.ui.pages.inference_page.ImagePreviewDialog") as mock_dialog_cls:
            self.page._on_enlarge_clicked()

        mock_dialog_cls.assert_not_called()

    def test_preview_enlarge_button_opens_dialog_with_pending_path(self):
        self._generate()

        with patch("src.ui.pages.inference_page.ImagePreviewDialog") as mock_dialog_cls:
            self.page.preview_enlarge_button.click()

        mock_dialog_cls.assert_called_once_with(self.generated_path, parent=self.page)
        mock_dialog_cls.return_value.exec.assert_called_once()

    def test_opening_enlarged_preview_leaves_pending_state_strictly_unchanged(self):
        self._generate()

        pending_path_before = self.page._pending_path
        pending_pixmap_before = self.page._pending_pixmap
        workspace_root_before = self.page._generation_workspace_root
        accept_enabled_before = self.page.accept_button.isEnabled()
        reject_enabled_before = self.page.reject_button.isEnabled()
        regenerate_enabled_before = self.page.regenerate_button.isEnabled()
        generate_enabled_before = self.page.generate_button.isEnabled()

        with patch("src.ui.pages.inference_page.ImagePreviewDialog") as mock_dialog_cls:
            self.page.preview_enlarge_button.click()

        mock_dialog_cls.return_value.exec.assert_called_once()

        self.assertEqual(self.page._pending_path, pending_path_before)
        self.assertIs(self.page._pending_pixmap, pending_pixmap_before)
        self.assertEqual(self.page._generation_workspace_root, workspace_root_before)
        self.assertEqual(self.page.accept_button.isEnabled(), accept_enabled_before)
        self.assertEqual(self.page.reject_button.isEnabled(), reject_enabled_before)
        self.assertEqual(self.page.regenerate_button.isEnabled(), regenerate_enabled_before)
        self.assertEqual(self.page.generate_button.isEnabled(), generate_enabled_before)
        self.assertTrue(Path(self.generated_path).exists())
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

    def test_preview_enlarge_button_opened_twice_in_a_row_still_reflects_pending(self):
        self._generate()

        with patch("src.ui.pages.inference_page.ImagePreviewDialog") as mock_dialog_cls:
            self.page.preview_enlarge_button.click()
            self.page.preview_enlarge_button.click()

        self.assertEqual(mock_dialog_cls.call_count, 2)
        mock_dialog_cls.assert_called_with(self.generated_path, parent=self.page)
        self.assertEqual(mock_dialog_cls.return_value.exec.call_count, 2)
        self.assertEqual(self.page._pending_path, self.generated_path)
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

    def test_opening_enlarged_preview_never_persists_deletes_or_saves(self):
        self._generate()

        with patch.object(
            self.workspace_manager, "add_images", wraps=self.workspace_manager.add_images
        ) as add_images_spy, patch.object(
            self.workspace_manager, "save", wraps=self.workspace_manager.save
        ) as save_spy, patch("src.ui.pages.inference_page.ImagePreviewDialog"):
            self.page.preview_enlarge_button.click()

            add_images_spy.assert_not_called()
            save_spy.assert_not_called()

        self.assertTrue(Path(self.generated_path).exists())

    # --- Mission 022: reference image selection and propagation ---

    def _select_reference(self, file_path, create=True):
        # A selected reference is read at once (its size after EXIF
        # orientation decides the size choices), so a fixture path must
        # name a real image: it is created as a 512 x 512 PNG when it does
        # not exist yet. create=False keeps a path exactly as given, for
        # the tests about missing or unreadable references.
        if create and not Path(file_path).exists():
            _write_png(file_path)
        with patch(
            "src.ui.pages.inference_page.QFileDialog.getOpenFileName",
            return_value=(file_path, ""),
        ):
            self.page.select_reference_button.click()

    def test_reference_initial_state_is_empty(self):
        self.assertIsNone(self.page._reference_image_path)
        self.assertEqual(self.page.reference_label.text(), "Aucune référence sélectionnée")
        self.assertFalse(self.page.remove_reference_button.isEnabled())

    def test_selecting_a_reference_updates_state_label_and_remove_button(self):
        reference_path = str(Path(self.tmp_dir) / "portrait.png")

        self._select_reference(reference_path)

        self.assertEqual(self.page._reference_image_path, reference_path)
        self.assertEqual(self.page.reference_label.text(), "portrait.png — Pose / composition")
        self.assertTrue(self.page.remove_reference_button.isEnabled())

    def test_selecting_reference_cancelled_leaves_state_unchanged(self):
        self._select_reference("")

        self.assertIsNone(self.page._reference_image_path)
        self.assertEqual(self.page.reference_label.text(), "Aucune référence sélectionnée")
        self.assertFalse(self.page.remove_reference_button.isEnabled())

    def test_selecting_a_new_reference_replaces_the_previous_one(self):
        first_path = str(Path(self.tmp_dir) / "first.png")
        second_path = str(Path(self.tmp_dir) / "second.png")

        self._select_reference(first_path)
        self._select_reference(second_path)

        self.assertEqual(self.page._reference_image_path, second_path)
        self.assertEqual(self.page.reference_label.text(), "second.png — Pose / composition")

    def test_removing_reference_clears_state(self):
        reference_path = str(Path(self.tmp_dir) / "portrait.png")
        self._select_reference(reference_path)

        self.page.remove_reference_button.click()

        self.assertIsNone(self.page._reference_image_path)
        self.assertEqual(self.page.reference_label.text(), "Aucune référence sélectionnée")
        self.assertFalse(self.page.remove_reference_button.isEnabled())

    def test_generate_without_reference_sends_empty_list(self):
        self._generate()

        self.generation_manager.generate.assert_called_once_with(
            "a red fox",
            str(self.outputs_dir),
            reference_images=[],
            reference_strength=0.75,
            width=512,
            height=512,
            steps=20,
            cfg=8,
            sampler_name="euler",
            scheduler="normal",
            seed=ANY,
            negative_prompt="text, watermark",
            lora_name="",
            engine=ANY,
        )

    def test_generate_with_reference_sends_it_as_a_single_element_list(self):
        reference_path = str(Path(self.tmp_dir) / "portrait.png")
        self._select_reference(reference_path)

        self._generate()

        self.generation_manager.generate.assert_called_once_with(
            "a red fox",
            str(self.outputs_dir),
            reference_images=[Reference(reference_path, REFERENCE_ROLE_POSE_COMPOSITION)],
            reference_strength=0.75,
            width=512,
            height=512,
            steps=20,
            cfg=8,
            sampler_name="euler",
            scheduler="normal",
            seed=ANY,
            negative_prompt="text, watermark",
            lora_name="",
            engine=ANY,
            size_plan=plan_reference_mode(512, 512),
        )

    def test_changing_selection_after_launch_does_not_affect_the_in_flight_snapshot(self):
        # The property explicitly required by the architect: a
        # selection change made after Generate was clicked (while the
        # worker/thread are already running) must never be able to
        # alter the job that was already launched, since
        # GenerationWorker only ever holds a snapshot copied before
        # thread.start().
        first_reference = str(Path(self.tmp_dir) / "first.png")
        self._select_reference(first_reference)

        # Slow down generate() just enough to change the selection
        # while the worker thread is still running.
        def slow_generate(prompt_text, output_directory, reference_images=None, reference_strength=None, **kwargs):
            time.sleep(0.2)
            return self.generated_path

        self.generation_manager.generate.side_effect = slow_generate

        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        # Mutate the UI selection while the generation above is still
        # in flight on its own thread.
        second_reference = str(Path(self.tmp_dir) / "second.png")
        self._select_reference(second_reference)

        _pump(2.0)

        self.generation_manager.generate.assert_called_once_with(
            "a red fox",
            str(self.outputs_dir),
            reference_images=[Reference(first_reference, REFERENCE_ROLE_POSE_COMPOSITION)],
            reference_strength=0.75,
            width=512,
            height=512,
            steps=20,
            cfg=8,
            sampler_name="euler",
            scheduler="normal",
            seed=ANY,
            negative_prompt="text, watermark",
            lora_name="",
            engine=ANY,
            size_plan=plan_reference_mode(512, 512),
        )

    def test_reference_reset_on_workspace_switch(self):
        reference_path = str(Path(self.tmp_dir) / "portrait.png")
        self._select_reference(reference_path)

        folder_b = Path(self.tmp_dir) / "WorkspaceB"
        self.workspace_manager.create(folder_b)  # publishes WORKSPACE_CREATED

        self.assertIsNone(self.page._reference_image_path)
        self.assertEqual(self.page.reference_label.text(), "Aucune référence sélectionnée")
        self.assertFalse(self.page.remove_reference_button.isEnabled())

    def test_reference_never_persisted_into_workspace_images(self):
        reference_path = str(Path(self.tmp_dir) / "portrait.png")
        self._select_reference(reference_path)

        self._generate()
        self.page.accept_button.click()

        image_paths = [image.file_path for image in self.workspace_manager.current_workspace.images]
        self.assertEqual(image_paths, [self.generated_path])
        self.assertNotIn(reference_path, image_paths)

    def test_reference_controls_disabled_during_generation_and_still_disabled_while_pending(self):
        # Reference controls follow generate_button's own enabled state
        # exactly: both stay disabled for the entire pending window
        # (Accept/Reject/Regenerate is the only way forward from
        # there), and both only re-enable together once that decision
        # is made.
        reference_path = str(Path(self.tmp_dir) / "portrait.png")
        self._select_reference(reference_path)

        def slow_generate(prompt_text, output_directory, reference_images=None, reference_strength=None, **kwargs):
            time.sleep(0.2)
            return self.generated_path

        self.generation_manager.generate.side_effect = slow_generate

        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        self.assertFalse(self.page.select_reference_button.isEnabled())
        self.assertFalse(self.page.remove_reference_button.isEnabled())

        _pump(2.0)

        self.assertFalse(self.page.generate_button.isEnabled())
        self.assertFalse(self.page.select_reference_button.isEnabled())
        self.assertFalse(self.page.remove_reference_button.isEnabled())

        self.page.reject_button.click()

        self.assertTrue(self.page.select_reference_button.isEnabled())
        # The reference selection itself is untouched by Reject — only
        # WORKSPACE_CREATED/OPENED/CLOSED clears it (Mission 022 spec,
        # section 6) — so remove_reference_button reflects that a
        # reference is still selected.
        self.assertTrue(self.page.remove_reference_button.isEnabled())
        self.assertEqual(self.page._reference_image_path, reference_path)

    # --- Mission 086: reference image selection from the Workspace gallery ---

    def _add_gallery_image(self, name="gallery.png"):
        source = Path(self.tmp_dir) / name
        pixmap = QPixmap(4, 4)
        pixmap.fill()
        self.assertTrue(pixmap.save(str(source), "PNG"))
        self.workspace_manager.add_images([str(source)])
        return self.workspace_manager.current_workspace.images[-1].file_path

    def _select_reference_from_gallery(self, selected_path, accepted=True):
        with patch("src.ui.pages.inference_page.SelectImagesDialog") as mock_dialog_cls:
            mock_dialog_cls.return_value.exec.return_value = (
                QDialog.Accepted if accepted else QDialog.Rejected
            )
            mock_dialog_cls.return_value.selected_paths.return_value = (
                [selected_path] if selected_path else []
            )
            self.page.select_reference_from_gallery_button.click()
        return mock_dialog_cls

    def test_gallery_reference_button_without_workspace_shows_warning_and_no_dialog(self):
        self.workspace_manager.close()

        with patch("src.ui.pages.inference_page.QMessageBox") as mock_box, patch(
            "src.ui.pages.inference_page.SelectImagesDialog"
        ) as mock_dialog_cls:
            self.page.select_reference_from_gallery_button.click()

            mock_box.warning.assert_called_once()
            mock_dialog_cls.assert_not_called()

        self.assertIsNone(self.page._reference_image_path)

    def test_gallery_reference_button_with_empty_gallery_shows_information_and_no_dialog(self):
        with patch("src.ui.pages.inference_page.QMessageBox") as mock_box, patch(
            "src.ui.pages.inference_page.SelectImagesDialog"
        ) as mock_dialog_cls:
            self.page.select_reference_from_gallery_button.click()

            mock_box.information.assert_called_once()
            mock_dialog_cls.assert_not_called()

        self.assertIsNone(self.page._reference_image_path)

    def test_gallery_reference_dialog_is_populated_with_workspace_images_in_single_selection_mode(self):
        gallery_path = self._add_gallery_image()

        with patch("src.ui.pages.inference_page.SelectImagesDialog") as mock_dialog_cls:
            mock_dialog_cls.return_value.exec.return_value = QDialog.Rejected
            self.page.select_reference_from_gallery_button.click()

            args, kwargs = mock_dialog_cls.call_args
            self.assertEqual(args[0], [gallery_path])
            self.assertEqual(kwargs["selection_mode"], QListWidget.SingleSelection)

    def test_gallery_reference_cancelled_dialog_leaves_state_unchanged(self):
        self._add_gallery_image()

        self._select_reference_from_gallery(None, accepted=False)

        self.assertIsNone(self.page._reference_image_path)
        self.assertEqual(self.page.reference_label.text(), "Aucune référence sélectionnée")

    def test_gallery_reference_no_selection_leaves_state_unchanged(self):
        self._add_gallery_image()

        self._select_reference_from_gallery(None, accepted=True)

        self.assertIsNone(self.page._reference_image_path)

    def test_selecting_a_gallery_reference_updates_state_exactly_like_the_disk_picker(self):
        gallery_path = self._add_gallery_image()

        self._select_reference_from_gallery(gallery_path)

        self.assertEqual(self.page._reference_image_path, gallery_path)
        self.assertEqual(
            self.page.reference_label.text(),
            f"{Path(gallery_path).name} — Pose / composition",
        )
        self.assertTrue(self.page.remove_reference_button.isEnabled())
        self.assertTrue(self.page.reference_strength_slider.isEnabled())

    def test_disk_reference_replaced_by_gallery_reference(self):
        disk_path = str(Path(self.tmp_dir) / "disk.png")
        self._select_reference(disk_path)

        gallery_path = self._add_gallery_image()
        self._select_reference_from_gallery(gallery_path)

        self.assertEqual(self.page._reference_image_path, gallery_path)

    def test_gallery_reference_replaced_by_disk_reference(self):
        gallery_path = self._add_gallery_image()
        self._select_reference_from_gallery(gallery_path)

        disk_path = str(Path(self.tmp_dir) / "disk.png")
        self._select_reference(disk_path)

        self.assertEqual(self.page._reference_image_path, disk_path)

    def test_selecting_the_same_gallery_image_again_is_harmless(self):
        gallery_path = self._add_gallery_image()

        self._select_reference_from_gallery(gallery_path)
        self._select_reference_from_gallery(gallery_path)

        self.assertEqual(self.page._reference_image_path, gallery_path)

    # --- Mission 182: the reference picker shows the recorded list reversed ---

    def _open_the_real_gallery_picker(self, chosen_path=None, accept=True):
        # The page builds the REAL SelectImagesDialog; only exec() is
        # replaced (a real modal wait is not acceptable in a test): the
        # replacement reads the rows as presented, selects the row of
        # `chosen_path` if any, and answers like the user would.
        seen = {}

        def fake_exec(dialog):
            seen["rows"] = [
                dialog.list_widget.item(i).data(Qt.UserRole)
                for i in range(dialog.list_widget.count())
            ]
            seen["selection_mode"] = dialog.list_widget.selectionMode()
            if not accept:
                return QDialog.Rejected
            for i in range(dialog.list_widget.count()):
                item = dialog.list_widget.item(i)
                if item.data(Qt.UserRole) == chosen_path:
                    item.setSelected(True)
            return QDialog.Accepted

        with patch.object(SelectImagesDialog, "exec", new=fake_exec):
            self.page.select_reference_from_gallery_button.click()
        return seen

    def _recorded_gallery(self):
        return [image.file_path for image in self.workspace_manager.current_workspace.images]

    def test_gallery_reference_dialog_is_given_the_recorded_list_and_asked_to_show_it_reversed(self):
        gallery = [
            self._add_gallery_image("ref_first.png"),
            self._add_gallery_image("ref_second.png"),
            self._add_gallery_image("ref_third.png"),
        ]

        with patch("src.ui.pages.inference_page.SelectImagesDialog") as mock_dialog_cls:
            mock_dialog_cls.return_value.exec.return_value = QDialog.Rejected
            self.page.select_reference_from_gallery_button.click()

        args, kwargs = mock_dialog_cls.call_args
        self.assertEqual(args[0], gallery)
        self.assertIs(kwargs["reversed_display"], True)
        self.assertEqual(kwargs["selection_mode"], QListWidget.SingleSelection)
        self.assertEqual(kwargs["parent"], self.page)
        self.assertEqual(self._recorded_gallery(), gallery)

    def test_real_gallery_picker_shows_the_recorded_gallery_newest_first_in_single_selection(self):
        gallery = [
            self._add_gallery_image("pick_first.png"),
            self._add_gallery_image("pick_second.png"),
            self._add_gallery_image("pick_third.png"),
        ]

        seen = self._open_the_real_gallery_picker(accept=False)

        self.assertEqual(seen["rows"], list(reversed(gallery)))
        self.assertEqual(seen["selection_mode"], QListWidget.SingleSelection)
        self.assertEqual(self._recorded_gallery(), gallery)

    def test_real_gallery_picker_applies_the_chosen_image_whatever_its_row(self):
        gallery = [
            self._add_gallery_image("row_first.png"),
            self._add_gallery_image("row_second.png"),
            self._add_gallery_image("row_third.png"),
        ]

        for chosen in (gallery[0], gallery[2], gallery[1]):
            self._open_the_real_gallery_picker(chosen_path=chosen)

            self.assertEqual(self.page._reference_image_path, chosen)
            self.assertEqual(
                self.page.reference_label.text(),
                f"{Path(chosen).name} — Pose / composition",
            )
        self.assertEqual(self._recorded_gallery(), gallery)

    def test_real_gallery_picker_cancelled_leaves_state_files_and_lists_unchanged(self):
        gallery = [
            self._add_gallery_image("keep_first.png"),
            self._add_gallery_image("keep_second.png"),
        ]
        project_before = (Path(self.folder) / "project.json").read_bytes()

        self._open_the_real_gallery_picker(accept=False)

        self.assertIsNone(self.page._reference_image_path)
        self.assertEqual(self.page.reference_label.text(), "Aucune référence sélectionnée")
        self.assertEqual(self._recorded_gallery(), gallery)
        self.assertEqual((Path(self.folder) / "project.json").read_bytes(), project_before)

    def test_real_gallery_picker_accepted_without_selection_leaves_state_unchanged(self):
        self._add_gallery_image("none_first.png")
        self._add_gallery_image("none_second.png")

        self._open_the_real_gallery_picker(chosen_path=None, accept=True)

        self.assertIsNone(self.page._reference_image_path)
        self.assertEqual(self.page.reference_label.text(), "Aucune référence sélectionnée")

    def test_gallery_reference_never_duplicated_physically_on_disk(self):
        gallery_path = self._add_gallery_image()
        images_dir = Path(self.folder) / "images"
        files_before = set(images_dir.iterdir())

        self._select_reference_from_gallery(gallery_path)

        files_after = set(images_dir.iterdir())
        self.assertEqual(files_after, files_before)

    def test_gallery_reference_button_disabled_during_generation_and_still_disabled_while_pending(self):
        gallery_path = self._add_gallery_image()
        self._select_reference_from_gallery(gallery_path)

        def slow_generate(prompt_text, output_directory, reference_images=None, reference_strength=None, **kwargs):
            time.sleep(0.2)
            return self.generated_path

        self.generation_manager.generate.side_effect = slow_generate

        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        self.assertFalse(self.page.select_reference_from_gallery_button.isEnabled())

        _pump(2.0)

        self.assertFalse(self.page.generate_button.isEnabled())
        self.assertFalse(self.page.select_reference_from_gallery_button.isEnabled())

        self.page.reject_button.click()

        self.assertTrue(self.page.select_reference_from_gallery_button.isEnabled())

    def test_gallery_reference_reset_on_workspace_switch(self):
        gallery_path = self._add_gallery_image()
        self._select_reference_from_gallery(gallery_path)

        folder_b = Path(self.tmp_dir) / "WorkspaceGalleryRefB"
        self.workspace_manager.create(folder_b)  # publishes WORKSPACE_CREATED

        self.assertIsNone(self.page._reference_image_path)
        self.assertEqual(self.page.reference_label.text(), "Aucune référence sélectionnée")
        self.assertFalse(self.page.remove_reference_button.isEnabled())

    # --- Mission 024: reference strength slider ---

    def test_reference_strength_label_text(self):
        self.assertEqual(self.page.reference_strength_label.text(), "Force de transformation :")

    def test_reference_strength_slider_initial_state(self):
        self.assertEqual(self.page.reference_strength_slider.minimum(), 0)
        self.assertEqual(self.page.reference_strength_slider.maximum(), 100)
        self.assertEqual(self.page.reference_strength_slider.value(), 75)
        self.assertFalse(self.page.reference_strength_slider.isEnabled())
        self.assertEqual(self.page.reference_strength_value_label.text(), "0.75")

    def test_reference_strength_slider_enabled_when_reference_selected(self):
        reference_path = str(Path(self.tmp_dir) / "portrait.png")
        self._select_reference(reference_path)

        self.assertTrue(self.page.reference_strength_slider.isEnabled())

    def test_reference_strength_value_label_updates_immediately_on_slider_change(self):
        self.page.reference_strength_slider.setValue(10)
        self.assertEqual(self.page.reference_strength_value_label.text(), "0.10")

        self.page.reference_strength_slider.setValue(95)
        self.assertEqual(self.page.reference_strength_value_label.text(), "0.95")

    def test_generate_without_reference_forwards_default_reference_strength(self):
        # Sans référence, la valeur est tout de même transmise (0.75 par
        # défaut) mais GenerationManager ne l'utilise jamais — le chemin
        # txt2img reste inchangé (voir GenerationManagerReferenceStrengthTest).
        self._generate()

        _, kwargs = self.generation_manager.generate.call_args
        self.assertEqual(kwargs["reference_strength"], 0.75)
        self.assertEqual(kwargs["reference_images"], [])

    def test_generate_with_default_strength_forwards_0_75(self):
        reference_path = str(Path(self.tmp_dir) / "portrait.png")
        self._select_reference(reference_path)

        self._generate()

        self.generation_manager.generate.assert_called_once_with(
            "a red fox",
            str(self.outputs_dir),
            reference_images=[Reference(reference_path, REFERENCE_ROLE_POSE_COMPOSITION)],
            reference_strength=0.75,
            width=512,
            height=512,
            steps=20,
            cfg=8,
            sampler_name="euler",
            scheduler="normal",
            seed=ANY,
            negative_prompt="text, watermark",
            lora_name="",
            engine=ANY,
            size_plan=plan_reference_mode(512, 512),
        )

    def test_generate_with_custom_strength_forwards_converted_value(self):
        reference_path = str(Path(self.tmp_dir) / "portrait.png")
        self._select_reference(reference_path)
        self.page.reference_strength_slider.setValue(30)

        self._generate()

        self.generation_manager.generate.assert_called_once_with(
            "a red fox",
            str(self.outputs_dir),
            reference_images=[Reference(reference_path, REFERENCE_ROLE_POSE_COMPOSITION)],
            reference_strength=0.3,
            width=512,
            height=512,
            steps=20,
            cfg=8,
            sampler_name="euler",
            scheduler="normal",
            seed=ANY,
            negative_prompt="text, watermark",
            lora_name="",
            engine=ANY,
            size_plan=plan_reference_mode(512, 512),
        )

    def test_reference_strength_reset_after_removing_reference(self):
        reference_path = str(Path(self.tmp_dir) / "portrait.png")
        self._select_reference(reference_path)
        self.page.reference_strength_slider.setValue(20)

        self.page.remove_reference_button.click()

        self.assertEqual(self.page.reference_strength_slider.value(), 75)
        self.assertFalse(self.page.reference_strength_slider.isEnabled())
        self.assertEqual(self.page.reference_strength_value_label.text(), "0.75")

    def test_reference_strength_reset_after_workspace_switch(self):
        reference_path = str(Path(self.tmp_dir) / "portrait.png")
        self._select_reference(reference_path)
        self.page.reference_strength_slider.setValue(20)

        folder_b = Path(self.tmp_dir) / "WorkspaceB"
        self.workspace_manager.create(folder_b)  # publishes WORKSPACE_CREATED

        self.assertEqual(self.page.reference_strength_slider.value(), 75)
        self.assertFalse(self.page.reference_strength_slider.isEnabled())
        self.assertEqual(self.page.reference_strength_value_label.text(), "0.75")

    def test_reference_strength_slider_disabled_during_generation_and_reenabled_only_if_reference_kept(self):
        reference_path = str(Path(self.tmp_dir) / "portrait.png")
        self._select_reference(reference_path)

        def slow_generate(prompt_text, output_directory, reference_images=None, reference_strength=None, **kwargs):
            time.sleep(0.2)
            return self.generated_path

        self.generation_manager.generate.side_effect = slow_generate

        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        self.assertFalse(self.page.reference_strength_slider.isEnabled())

        _pump(2.0)
        self.page.reject_button.click()

        self.assertTrue(self.page.reference_strength_slider.isEnabled())

    def test_inference_page_module_never_references_the_comfyui_denoise_term(self):
        # Mission 024 architectural constraint: InferencePage manipulates
        # a generic "reference strength" concept only — the ComfyUI-
        # native name for this concept must stay confined to
        # ComfyUIEngine/comfyui_workflows.
        import inspect

        from src.ui.pages import inference_page

        source = Path(inspect.getfile(inference_page)).read_text(encoding="utf-8").lower()
        self.assertNotIn("denoise", source)

    def test_inference_page_and_prompts_page_never_import_ollamaengine_or_urllib(self):
        # Mission 031 architectural constraint: no UI page ever talks to
        # OllamaEngine/urllib directly — only PromptAssistantManager
        # (UI -> Manager -> AIBackend -> provider). Covers PromptsPage
        # too, its second real consumer since Mission 032, sharing the
        # same Manager instance unchanged.
        import inspect

        from src.ui.pages import inference_page, prompts_page

        for module in (inference_page, prompts_page):
            source = Path(inspect.getfile(module)).read_text(encoding="utf-8")
            self.assertNotIn("OllamaEngine", source)
            self.assertNotIn("urllib", source)


class InferencePagePromptAssistantTest(unittest.TestCase):
    """
    Mission 031: "Assistant IA" and "Enregistrer dans Prompts". A
    lightweight setUp — unlike InferencePageTest above, none of these
    tests exercise the generation cycle itself, so no real
    WorkspaceManager/tempdir is needed, only mocked Managers and the
    real InferencePage widgets.
    """

    def setUp(self):
        self.generation_manager = MagicMock()
        self.workspace_manager = MagicMock()
        self.workspace_manager.opened = True
        self.prompt_manager = MagicMock()
        self.prompt_assistant_manager = MagicMock()
        # Mission 034: no identity by default in this lightweight suite
        # — individual tests below opt into a real Character where the
        # CharacterContext resolution itself is under test.
        self.character_manager = MagicMock()
        # Mission 102: Central LoRA Library — an empty library by
        # default (list_loras() must return a real empty list, never an
        # un-iterable MagicMock, since refresh_lora_selector() iterates
        # it unconditionally at construction).
        self.lora_library_manager = MagicMock()
        self.lora_library_manager.list_loras.return_value = []
        self.application_settings_manager = MagicMock()
        # Mission 108: two explicit engine dependencies — plain
        # MagicMocks, never a real ComfyUIEngine/ForgeEngine instance;
        # duck-typed and forwarded unexamined by InferencePage.
        self.comfyui_engine = MagicMock()
        self.forge_engine = MagicMock()
        self.character_manager.principal_character = None

        self.comfyui_lifecycle_manager = MagicMock()
        # Mission 115: RUNNING_OWNED by default so every pre-existing
        # Generate-click test (predating this mission) keeps launching a
        # generation immediately, exactly as before — the dedicated
        # pending-handoff tests below construct their own lifecycle
        # manager/state explicitly instead of relying on this default.
        self.comfyui_lifecycle_manager.state = RUNNING_OWNED

        self.page = InferencePage(
            self.generation_manager,
            self.workspace_manager,
            self.prompt_manager,
            self.prompt_assistant_manager,
            self.character_manager,
            self.lora_library_manager,
            self.application_settings_manager,
            self.comfyui_engine,
            self.forge_engine,
            comfyui_lifecycle_manager=self.comfyui_lifecycle_manager,
        )
        self.addCleanup(self.page.shutdown)

    def test_save_prompt_button_disabled_when_prompt_is_empty(self):
        self.page.prompt.setPlainText("")
        self.assertFalse(self.page.save_prompt_button.isEnabled())

    def test_save_prompt_button_enabled_once_prompt_has_text(self):
        self.page.prompt.setPlainText("a red fox")
        self.assertTrue(self.page.save_prompt_button.isEnabled())

    def test_save_prompt_button_disabled_again_when_text_cleared(self):
        self.page.prompt.setPlainText("a red fox")
        self.page.prompt.setPlainText("")
        self.assertFalse(self.page.save_prompt_button.isEnabled())

    @patch("src.ui.pages.inference_page.QInputDialog.getText")
    def test_save_prompt_creates_via_prompt_manager_with_current_text_and_never_selects(self, mock_get_text):
        mock_get_text.return_value = ("My Prompt", True)
        self.prompt_manager.create.return_value = MagicMock(prompt_id="new-id")

        self.page.prompt.setPlainText("a red fox, cinematic")
        self.page.save_prompt_button.click()

        self.prompt_manager.create.assert_called_once_with("My Prompt", text="a red fox, cinematic")
        # Mission 031 verification 2: select()/update_text() must never
        # be called from here — active_prompt_id/PromptsPage's current
        # selection must never be silently changed.
        self.prompt_manager.select.assert_not_called()
        self.prompt_manager.update_text.assert_not_called()

    @patch("src.ui.pages.inference_page.QInputDialog.getText")
    def test_save_prompt_cancelled_dialog_does_not_create(self, mock_get_text):
        mock_get_text.return_value = ("", False)

        self.page.prompt.setPlainText("a red fox")
        self.page.save_prompt_button.click()

        self.prompt_manager.create.assert_not_called()

    @patch("src.ui.pages.inference_page.QInputDialog.getText")
    def test_save_prompt_blank_name_does_not_create(self, mock_get_text):
        mock_get_text.return_value = ("   ", True)

        self.page.prompt.setPlainText("a red fox")
        self.page.save_prompt_button.click()

        self.prompt_manager.create.assert_not_called()

    @patch("src.ui.pages.inference_page.QMessageBox.warning")
    @patch("src.ui.pages.inference_page.QInputDialog.getText")
    def test_save_prompt_no_principal_character_shows_warning(self, mock_get_text, mock_warning):
        # Mission 036: Workspace open (self.workspace_manager.opened is
        # True by default in setUp), zero Character — must show "Aucun
        # personnage", not "Aucun projet ouvert" (see the sibling test
        # below for the other cause of the same None).
        mock_get_text.return_value = ("My Prompt", True)
        self.prompt_manager.create.return_value = None

        self.page.prompt.setPlainText("a red fox")
        self.page.save_prompt_button.click()

        mock_warning.assert_called_once_with(
            self.page,
            "Aucun personnage",
            "Ce projet ne possède aucun personnage — créez-en un depuis Characters avant d'enregistrer un prompt."
        )

    @patch("src.ui.pages.inference_page.QMessageBox.warning")
    @patch("src.ui.pages.inference_page.QInputDialog.getText")
    def test_save_prompt_no_open_workspace_shows_no_project_warning(self, mock_get_text, mock_warning):
        # Mission 036: distinguishes "no Workspace open at all" from the
        # sibling test above ("Workspace open, zero Character") — both
        # make PromptManager.create() return None. InferencePage already
        # holds workspace_manager (Mission 013) — no new dependency.
        mock_get_text.return_value = ("My Prompt", True)
        self.prompt_manager.create.return_value = None
        self.workspace_manager.opened = False

        self.page.prompt.setPlainText("a red fox")
        self.page.save_prompt_button.click()

        mock_warning.assert_called_once_with(
            self.page,
            "Aucun projet ouvert",
            "Ouvrez ou créez un projet avant d'enregistrer un prompt."
        )

    @patch("src.ui.pages.inference_page.QMessageBox.critical")
    @patch("src.ui.pages.inference_page.QInputDialog.getText")
    def test_save_prompt_persistence_failure_shows_error_and_does_not_select_or_update(
        self, mock_get_text, mock_critical
    ):
        # Mission 072: PromptManager.create() now raises
        # WorkspaceManagerError on a save() failure instead of silently
        # leaving a phantom Prompt in memory — _on_save_prompt_clicked()
        # must catch it and show an error, same contract as every other
        # create() call site.
        mock_get_text.return_value = ("My Prompt", True)
        self.prompt_manager.create.side_effect = WorkspaceManagerError("disk full")

        self.page.prompt.setPlainText("a red fox")
        self.page.save_prompt_button.click()

        self.assertTrue(mock_critical.called)
        self.prompt_manager.select.assert_not_called()
        self.prompt_manager.update_text.assert_not_called()

    @patch("src.ui.pages.inference_page.PromptAssistantDialog")
    def test_assistant_dialog_receives_current_prompt_text(self, mock_dialog_class):
        mock_dialog = MagicMock()
        mock_dialog.exec.return_value = QDialog.Rejected
        mock_dialog_class.return_value = mock_dialog

        self.page.prompt.setPlainText("a red fox")
        self.page.assistant_button.click()

        _, kwargs = mock_dialog_class.call_args
        self.assertEqual(mock_dialog_class.call_args[0][0], self.prompt_assistant_manager)
        self.assertEqual(kwargs["existing_prompt"], "a red fox")

    @patch("src.ui.pages.inference_page.PromptAssistantDialog")
    def test_no_character_dialog_receives_none_context(self, mock_dialog_class):
        mock_dialog = MagicMock()
        mock_dialog.exec.return_value = QDialog.Rejected
        mock_dialog_class.return_value = mock_dialog

        self.character_manager.principal_character = None
        self.page.assistant_button.click()

        _, kwargs = mock_dialog_class.call_args
        self.assertIsNone(kwargs["character_context"])

    @patch("src.ui.pages.inference_page.PromptAssistantDialog")
    def test_character_with_identity_dialog_receives_the_resolved_context(self, mock_dialog_class):
        mock_dialog = MagicMock()
        mock_dialog.exec.return_value = QDialog.Rejected
        mock_dialog_class.return_value = mock_dialog

        self.character_manager.principal_character = Character(trigger_token="sks_amy")
        self.page.assistant_button.click()

        _, kwargs = mock_dialog_class.call_args
        self.assertEqual(kwargs["character_context"].trigger_token, "sks_amy")

    @patch("src.ui.pages.inference_page.PromptAssistantDialog")
    def test_character_with_no_usable_identity_dialog_receives_none_context(self, mock_dialog_class):
        mock_dialog = MagicMock()
        mock_dialog.exec.return_value = QDialog.Rejected
        mock_dialog_class.return_value = mock_dialog

        self.character_manager.principal_character = Character()
        self.page.assistant_button.click()

        _, kwargs = mock_dialog_class.call_args
        self.assertIsNone(kwargs["character_context"])

    @patch("src.ui.pages.inference_page.PromptAssistantDialog")
    def test_assistant_dialog_accepted_result_replaces_prompt_text(self, mock_dialog_class):
        mock_dialog = MagicMock()
        mock_dialog.exec.return_value = QDialog.Accepted
        mock_dialog.result_text = "a red fox, golden hour, cinematic"
        mock_dialog_class.return_value = mock_dialog

        self.page.prompt.setPlainText("a red fox")
        self.page.assistant_button.click()

        self.assertEqual(self.page.prompt.toPlainText(), "a red fox, golden hour, cinematic")

    @patch("src.ui.pages.inference_page.PromptAssistantDialog")
    def test_assistant_dialog_rejected_leaves_prompt_text_unchanged(self, mock_dialog_class):
        mock_dialog = MagicMock()
        mock_dialog.exec.return_value = QDialog.Rejected
        mock_dialog.result_text = None
        mock_dialog_class.return_value = mock_dialog

        self.page.prompt.setPlainText("a red fox")
        self.page.assistant_button.click()

        self.assertEqual(self.page.prompt.toPlainText(), "a red fox")

    def test_prompt_text_returns_exact_editor_content(self):
        self.page.prompt.setPlainText("a red fox,  cinematic\nnight")
        self.assertEqual(self.page.prompt_text(), "a red fox,  cinematic\nnight")

    def test_set_prompt_text_replaces_editor_content(self):
        self.page.prompt.setPlainText("old content")
        self.page.set_prompt_text("a red fox, golden hour")

        self.assertEqual(self.page.prompt.toPlainText(), "a red fox, golden hour")

    def test_set_prompt_text_does_not_trigger_prompt_manager(self):
        # Mission 033: this is purely a widget write — never a save/
        # persistence side effect (see MISSION_033.md section 9).
        self.page.set_prompt_text("a red fox")

        self.prompt_manager.update_text.assert_not_called()
        self.prompt_manager.create.assert_not_called()


class InferencePagePromptDirtyStateTest(unittest.TestCase):
    """
    Mission 083: InferencePage.prompt's own dirty-draft protection,
    mirroring PromptsPage/CharactersPage/LoRAPage/SettingsPage's
    contract (Missions 038/078) — confirm_context_change(), a local
    _dirty flag, and a dedicated reset_for_context_change() strictly
    separate from reset_for_workspace_change()'s own unrelated
    _pending_path/reference responsibility. Same lightweight
    mocked-Manager setUp as InferencePagePromptAssistantTest above —
    none of these tests exercise the generation cycle itself.
    """

    def setUp(self):
        self.generation_manager = MagicMock()
        self.workspace_manager = MagicMock()
        self.workspace_manager.opened = True
        self.prompt_manager = MagicMock()
        self.prompt_assistant_manager = MagicMock()
        self.character_manager = MagicMock()
        # Mission 102: Central LoRA Library — an empty library by
        # default (list_loras() must return a real empty list, never an
        # un-iterable MagicMock, since refresh_lora_selector() iterates
        # it unconditionally at construction).
        self.lora_library_manager = MagicMock()
        self.lora_library_manager.list_loras.return_value = []
        self.application_settings_manager = MagicMock()
        # Mission 108: two explicit engine dependencies — plain
        # MagicMocks, never a real ComfyUIEngine/ForgeEngine instance;
        # duck-typed and forwarded unexamined by InferencePage.
        self.comfyui_engine = MagicMock()
        self.forge_engine = MagicMock()
        self.character_manager.principal_character = MagicMock()

        self.comfyui_lifecycle_manager = MagicMock()
        # Mission 115: RUNNING_OWNED by default so every pre-existing
        # Generate-click test (predating this mission) keeps launching a
        # generation immediately, exactly as before — the dedicated
        # pending-handoff tests below construct their own lifecycle
        # manager/state explicitly instead of relying on this default.
        self.comfyui_lifecycle_manager.state = RUNNING_OWNED

        self.page = InferencePage(
            self.generation_manager,
            self.workspace_manager,
            self.prompt_manager,
            self.prompt_assistant_manager,
            self.character_manager,
            self.lora_library_manager,
            self.application_settings_manager,
            self.comfyui_engine,
            self.forge_engine,
            comfyui_lifecycle_manager=self.comfyui_lifecycle_manager,
        )
        self.addCleanup(self.page.shutdown)

    def test_manual_typing_marks_dirty(self):
        self.assertFalse(self.page._dirty)

        self.page.prompt.setPlainText("a red fox")

        self.assertTrue(self.page._dirty)

    @patch("src.ui.pages.inference_page.PromptAssistantDialog")
    def test_prompt_assistant_result_marks_dirty(self, mock_dialog_class):
        mock_dialog = MagicMock()
        mock_dialog.exec.return_value = QDialog.Accepted
        mock_dialog.result_text = "a red fox, cinematic"
        mock_dialog_class.return_value = mock_dialog

        self.page.assistant_button.click()

        self.assertEqual(self.page.prompt.toPlainText(), "a red fox, cinematic")
        self.assertTrue(self.page._dirty)

    def test_set_prompt_text_is_not_dirty_initially(self):
        self.page.set_prompt_text("from prompts page")

        self.assertEqual(self.page.prompt.toPlainText(), "from prompts page")
        self.assertFalse(self.page._dirty)
        self.assertTrue(self.page.save_prompt_button.isEnabled())

    def test_editing_after_set_prompt_text_marks_dirty(self):
        self.page.set_prompt_text("from prompts page")

        self.page.prompt.setPlainText("from prompts page, edited")

        self.assertTrue(self.page._dirty)

    def test_reset_for_context_change_clears_prompt_and_dirty(self):
        self.page.prompt.setPlainText("a red fox")
        self.assertTrue(self.page._dirty)

        self.page.reset_for_context_change()

        self.assertEqual(self.page.prompt.toPlainText(), "")
        self.assertFalse(self.page._dirty)
        self.assertFalse(self.page.save_prompt_button.isEnabled())

    def test_workspace_rename_preserves_prompt_and_dirty_state(self):
        # Mission 083 mini-audit finding: reset_for_workspace_change()
        # (WORKSPACE_RENAMED included, for _pending_path's own reason)
        # must never clear the prompt — only reset_for_context_change()
        # (CREATED/OPENED/CLOSED only) does that.
        self.page.prompt.setPlainText("a red fox")
        self.assertTrue(self.page._dirty)

        self.page.reset_for_workspace_change()

        self.assertEqual(self.page.prompt.toPlainText(), "a red fox")
        self.assertTrue(self.page._dirty)

    def test_confirm_context_change_returns_true_immediately_when_not_dirty(self):
        self.assertFalse(self.page._dirty)

        with patch.object(self.page, "_confirm_discard_before_switch") as mock_confirm:
            self.assertTrue(self.page.confirm_context_change())

        mock_confirm.assert_not_called()

    def test_confirm_context_change_blank_dirty_text_returns_true_without_dialog(self):
        self.page.prompt.setPlainText("a red fox")
        self.page.prompt.setPlainText("")
        self.assertTrue(self.page._dirty)

        with patch.object(self.page, "_confirm_discard_before_switch") as mock_confirm:
            self.assertTrue(self.page.confirm_context_change())

        mock_confirm.assert_not_called()
        self.assertFalse(self.page._dirty)

    def test_confirm_context_change_cancel_refuses_transition_and_keeps_draft(self):
        self.page.prompt.setPlainText("a red fox")

        with patch.object(self.page, "_confirm_discard_before_switch", return_value=QMessageBox.Cancel):
            self.assertFalse(self.page.confirm_context_change())

        self.assertTrue(self.page._dirty)
        self.assertEqual(self.page.prompt.toPlainText(), "a red fox")
        self.prompt_manager.create.assert_not_called()

    def test_confirm_context_change_discard_authorizes_transition_without_creating(self):
        self.page.prompt.setPlainText("a red fox")

        with patch.object(self.page, "_confirm_discard_before_switch", return_value=QMessageBox.Discard):
            self.assertTrue(self.page.confirm_context_change())

        self.prompt_manager.create.assert_not_called()

    @patch("src.ui.pages.inference_page.QInputDialog.getText")
    def test_confirm_context_change_save_creates_prompt_and_authorizes_transition(self, mock_get_text):
        mock_get_text.return_value = ("My Prompt", True)
        self.prompt_manager.create.return_value = MagicMock(prompt_id="new-id")
        self.page.prompt.setPlainText("a red fox")

        with patch.object(self.page, "_confirm_discard_before_switch", return_value=QMessageBox.Save):
            self.assertTrue(self.page.confirm_context_change())

        self.prompt_manager.create.assert_called_once_with("My Prompt", text="a red fox")
        self.assertFalse(self.page._dirty)

    @patch("src.ui.pages.inference_page.QInputDialog.getText")
    def test_confirm_context_change_save_name_cancelled_refuses_transition(self, mock_get_text):
        mock_get_text.return_value = ("", False)
        self.page.prompt.setPlainText("a red fox")

        with patch.object(self.page, "_confirm_discard_before_switch", return_value=QMessageBox.Save):
            self.assertFalse(self.page.confirm_context_change())

        self.prompt_manager.create.assert_not_called()
        self.assertTrue(self.page._dirty)
        self.assertEqual(self.page.prompt.toPlainText(), "a red fox")

    @patch("src.ui.pages.inference_page.QInputDialog.getText")
    def test_confirm_context_change_save_blank_name_refuses_transition(self, mock_get_text):
        mock_get_text.return_value = ("   ", True)
        self.page.prompt.setPlainText("a red fox")

        with patch.object(self.page, "_confirm_discard_before_switch", return_value=QMessageBox.Save):
            self.assertFalse(self.page.confirm_context_change())

        self.prompt_manager.create.assert_not_called()
        self.assertTrue(self.page._dirty)

    @patch("src.ui.pages.inference_page.QMessageBox.warning")
    @patch("src.ui.pages.inference_page.QInputDialog.getText")
    def test_confirm_context_change_save_no_character_refuses_transition(self, mock_get_text, mock_warning):
        mock_get_text.return_value = ("My Prompt", True)
        self.prompt_manager.create.return_value = None
        self.page.prompt.setPlainText("a red fox")

        with patch.object(self.page, "_confirm_discard_before_switch", return_value=QMessageBox.Save):
            self.assertFalse(self.page.confirm_context_change())

        self.assertTrue(mock_warning.called)
        self.assertTrue(self.page._dirty)
        self.assertEqual(self.page.prompt.toPlainText(), "a red fox")

    @patch("src.ui.pages.inference_page.QMessageBox.critical")
    @patch("src.ui.pages.inference_page.QInputDialog.getText")
    def test_confirm_context_change_save_persistence_failure_refuses_transition(self, mock_get_text, mock_critical):
        mock_get_text.return_value = ("My Prompt", True)
        self.prompt_manager.create.side_effect = WorkspaceManagerError("disk full")
        self.page.prompt.setPlainText("a red fox")

        with patch.object(self.page, "_confirm_discard_before_switch", return_value=QMessageBox.Save):
            self.assertFalse(self.page.confirm_context_change())

        self.assertTrue(mock_critical.called)
        self.assertTrue(self.page._dirty)
        self.assertEqual(self.page.prompt.toPlainText(), "a red fox")

    @patch("src.ui.pages.inference_page.QInputDialog.getText")
    def test_save_prompt_button_click_clears_dirty_on_success(self, mock_get_text):
        mock_get_text.return_value = ("My Prompt", True)
        self.prompt_manager.create.return_value = MagicMock(prompt_id="new-id")
        self.page.prompt.setPlainText("a red fox")
        self.assertTrue(self.page._dirty)

        self.page.save_prompt_button.click()

        self.assertFalse(self.page._dirty)


class InferencePagePendingResultGuardTest(unittest.TestCase):
    """
    Mission 084: InferencePage.confirm_pending_result_change() — the 6th
    MainWindow guard, protecting self._pending_path (a not-yet-Accept/
    Reject generation result) with an explicit Accept/Reject/Cancel
    choice. Deliberately independent from
    InferencePagePromptDirtyStateTest above: this guard/dialog never
    touches self.prompt/self._dirty at all, and vice versa. Real
    WorkspaceManager/EventBus/outputs-folder setup, same idiom as
    InferencePageTest above (mocked GenerationManager, real file
    operations) — _accept_pending_result()/_reject_pending_result() are
    exercised through real add_images()/WorkspaceStorage.save() calls,
    not mocks, since the whole point of this guard is real persistence
    and real physical file state.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "InferenceProject"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.outputs_dir = Path(self.folder) / "outputs"
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.generated_path = str(self.outputs_dir / "generated.png")
        _write_png(self.generated_path)

        self.generation_manager = MagicMock()
        self.prompt_manager = MagicMock()
        self.prompt_assistant_manager = MagicMock()
        self.character_manager = MagicMock()
        # Mission 102: Central LoRA Library — an empty library by
        # default (list_loras() must return a real empty list, never an
        # un-iterable MagicMock, since refresh_lora_selector() iterates
        # it unconditionally at construction).
        self.lora_library_manager = MagicMock()
        self.lora_library_manager.list_loras.return_value = []
        self.application_settings_manager = MagicMock()
        # Mission 108: two explicit engine dependencies — plain
        # MagicMocks, never a real ComfyUIEngine/ForgeEngine instance;
        # duck-typed and forwarded unexamined by InferencePage.
        self.comfyui_engine = MagicMock()
        self.forge_engine = MagicMock()
        self.character_manager.principal_character = None

        self.comfyui_lifecycle_manager = MagicMock()
        # Mission 115: RUNNING_OWNED by default so every pre-existing
        # Generate-click test (predating this mission) keeps launching a
        # generation immediately, exactly as before — the dedicated
        # pending-handoff tests below construct their own lifecycle
        # manager/state explicitly instead of relying on this default.
        self.comfyui_lifecycle_manager.state = RUNNING_OWNED

        self.page = InferencePage(
            self.generation_manager,
            self.workspace_manager,
            self.prompt_manager,
            self.prompt_assistant_manager,
            self.character_manager,
            self.lora_library_manager,
            self.application_settings_manager,
            self.comfyui_engine,
            self.forge_engine,
            comfyui_lifecycle_manager=self.comfyui_lifecycle_manager,
        )
        self.addCleanup(self.page.shutdown)

        self.page._generation_workspace_root = str(self.folder)
        self.page._set_pending(self.generated_path)

    # --- No pending -> no dialog at all ---

    def test_no_pending_returns_true_without_any_dialog(self):
        self.page._pending_path = None

        with patch.object(self.page, "_confirm_pending_before_switch") as mock_dialog:
            self.assertTrue(self.page.confirm_pending_result_change())
            mock_dialog.assert_not_called()

    # --- Cancel -> refuse, pending fully intact ---

    def test_cancel_refuses_and_keeps_pending_intact(self):
        with patch.object(self.page, "_confirm_pending_before_switch", return_value="cancel"):
            self.assertFalse(self.page.confirm_pending_result_change())

        self.assertEqual(self.page._pending_path, self.generated_path)
        self.assertTrue(Path(self.generated_path).exists())
        self.assertTrue(self.page.accept_button.isEnabled())

    # --- Accept success -> real persistence, authorizes transition ---

    def test_accept_persists_and_authorizes_transition(self):
        with patch.object(self.page, "_confirm_pending_before_switch", return_value="accept"):
            self.assertTrue(self.page.confirm_pending_result_change())

        image_paths = [image.file_path for image in self.workspace_manager.current_workspace.images]
        self.assertEqual(image_paths, [self.generated_path])
        self.assertTrue(Path(self.generated_path).exists())
        self.assertIsNone(self.page._pending_path)
        self.assertFalse(self.page.accept_button.isEnabled())

    # --- Reject -> real deletion, authorizes transition ---

    def test_reject_deletes_and_authorizes_transition(self):
        with patch.object(self.page, "_confirm_pending_before_switch", return_value="reject"):
            self.assertTrue(self.page.confirm_pending_result_change())

        self.assertFalse(Path(self.generated_path).exists())
        self.assertEqual(self.workspace_manager.current_workspace.images, [])
        self.assertIsNone(self.page._pending_path)

    def test_reject_physical_deletion_failure_still_authorizes_transition(self):
        with patch.object(self.page, "_confirm_pending_before_switch", return_value="reject"), \
                patch("src.ui.pages.inference_page.Path.unlink", side_effect=OSError("permission denied")), \
                patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.assertTrue(self.page.confirm_pending_result_change())
            mock_warning.assert_called_once()

        # Reject never blocks the transition, even when the best-effort
        # physical cleanup itself fails — matches the existing button's
        # own contract, never widened by the guard.
        self.assertIsNone(self.page._pending_path)

    # --- Accept failure: real persistence failure vs. already-cleared
    # edge cases must be distinguished, exactly as validated ---

    def test_accept_workspace_manager_error_refuses_and_preserves_pending(self):
        with patch.object(self.page, "_confirm_pending_before_switch", return_value="accept"), \
                patch.object(
                    WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")
                ), patch("src.ui.pages.inference_page.QMessageBox.critical") as mock_critical:
            self.assertFalse(self.page.confirm_pending_result_change())
            mock_critical.assert_called_once()

        self.assertEqual(self.workspace_manager.current_workspace.images, [])
        self.assertEqual(self.page._pending_path, self.generated_path)
        self.assertTrue(Path(self.generated_path).exists())
        self.assertTrue(self.page.accept_button.isEnabled())

    def test_accept_stale_workspace_context_still_authorizes_transition(self):
        # Distinguishes this from the real persistence failure above:
        # _accept_pending_result() already destroys the pending result
        # itself in this branch — nothing recoverable is left to
        # protect, so the guard must let the transition proceed.
        self.page._generation_workspace_root = str(self.tmp_dir) + "/SomeOtherWorkspace"

        with patch.object(self.page, "_confirm_pending_before_switch", return_value="accept"), \
                patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.assertTrue(self.page.confirm_pending_result_change())
            mock_warning.assert_called_once()

        self.assertFalse(Path(self.generated_path).exists())
        self.assertIsNone(self.page._pending_path)
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

    def test_accept_missing_file_still_authorizes_transition(self):
        Path(self.generated_path).unlink()

        with patch.object(self.page, "_confirm_pending_before_switch", return_value="accept"), \
                patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.assertTrue(self.page.confirm_pending_result_change())
            mock_warning.assert_called_once()

        self.assertIsNone(self.page._pending_path)
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

    def test_retry_accept_after_persistence_failure_succeeds(self):
        with patch.object(self.page, "_confirm_pending_before_switch", return_value="accept"), \
                patch.object(
                    WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")
                ), patch("src.ui.pages.inference_page.QMessageBox.critical"):
            self.assertFalse(self.page.confirm_pending_result_change())

        # save() is no longer mocked to fail — a genuine new attempt,
        # not a silent no-op, since add_images() rolled the failed
        # attempt's Domain entry back (Mission 067 contract, untouched).
        with patch.object(self.page, "_confirm_pending_before_switch", return_value="accept"):
            self.assertTrue(self.page.confirm_pending_result_change())

        image_paths = [image.file_path for image in self.workspace_manager.current_workspace.images]
        self.assertEqual(image_paths, [self.generated_path])
        self.assertIsNone(self.page._pending_path)

    # --- No double deletion: Reject clears state before any later
    # reset_for_workspace_change() safety-net firing ---

    def test_reject_then_later_workspace_event_does_not_double_delete(self):
        with patch.object(self.page, "_confirm_pending_before_switch", return_value="reject"):
            self.assertTrue(self.page.confirm_pending_result_change())

        self.assertIsNone(self.page._pending_path)

        # Mirrors what MainWindow's real wiring does immediately after a
        # guard passes (create()/open()/rename() publish one of these
        # events) — reset_for_workspace_change() must find nothing left
        # to clean up and never attempt a second _delete_pending_file()
        # call on an already-gone path.
        with patch(
            "src.ui.pages.inference_page.InferencePage._delete_pending_file"
        ) as mock_delete:
            self.page.reset_for_workspace_change()
            mock_delete.assert_not_called()

    def test_accept_then_later_workspace_event_does_not_double_delete(self):
        with patch.object(self.page, "_confirm_pending_before_switch", return_value="accept"):
            self.assertTrue(self.page.confirm_pending_result_change())

        self.assertIsNone(self.page._pending_path)

        with patch(
            "src.ui.pages.inference_page.InferencePage._delete_pending_file"
        ) as mock_delete:
            self.page.reset_for_workspace_change()
            mock_delete.assert_not_called()

        # The just-accepted image must never be swept up by the
        # unrelated safety net either.
        self.assertEqual(len(self.workspace_manager.current_workspace.images), 1)


class InferencePageGenerationActiveGuardTest(unittest.TestCase):
    """
    Mission 085: InferencePage.is_generation_active()/
    confirm_no_active_generation() — the reliable "a generation is
    genuinely still producing work" signal and the guard built on it.
    Real WorkspaceManager/QThread/GenerationWorker throughout (mocked
    GenerationManager.generate(), controlled by threading.Event rather
    than a fragile sleep()), same idiom as InferencePageTest above.
    """

    def setUp(self):
        self.dialog_guard = start_dialog_guard()

        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "InferenceProject"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.outputs_dir = Path(self.folder) / "outputs"
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.output_path = self.outputs_dir / "controlled.png"

        self.generation_manager = MagicMock()
        self.prompt_manager = MagicMock()
        self.prompt_assistant_manager = MagicMock()
        self.character_manager = MagicMock()
        # Mission 102: Central LoRA Library — an empty library by
        # default (list_loras() must return a real empty list, never an
        # un-iterable MagicMock, since refresh_lora_selector() iterates
        # it unconditionally at construction).
        self.lora_library_manager = MagicMock()
        self.lora_library_manager.list_loras.return_value = []
        self.application_settings_manager = MagicMock()
        # Mission 108: two explicit engine dependencies — plain
        # MagicMocks, never a real ComfyUIEngine/ForgeEngine instance;
        # duck-typed and forwarded unexamined by InferencePage.
        self.comfyui_engine = MagicMock()
        self.forge_engine = MagicMock()
        self.character_manager.principal_character = None

        self.comfyui_lifecycle_manager = MagicMock()
        # Mission 115: RUNNING_OWNED by default so every pre-existing
        # Generate-click test (predating this mission) keeps launching a
        # generation immediately, exactly as before — the dedicated
        # pending-handoff tests below construct their own lifecycle
        # manager/state explicitly instead of relying on this default.
        self.comfyui_lifecycle_manager.state = RUNNING_OWNED

        self.page = InferencePage(
            self.generation_manager,
            self.workspace_manager,
            self.prompt_manager,
            self.prompt_assistant_manager,
            self.character_manager,
            self.lora_library_manager,
            self.application_settings_manager,
            self.comfyui_engine,
            self.forge_engine,
            comfyui_lifecycle_manager=self.comfyui_lifecycle_manager,
        )

        self.started = threading.Event()
        self.release = threading.Event()

    def tearDown(self):
        try:
            # Always release any controlled generation still blocked before
            # shutdown() tries to wait() for it. A bare QThread.wait() can
            # itself depend on the calling thread's event loop having been
            # pumped at least once to deliver the queued
            # worker.finished -> thread.quit() invocation (observed during
            # this mission's own test development) — pumping first here
            # makes teardown deterministic regardless of that Qt-internals
            # detail, which is irrelevant to the real application (always
            # running inside QApplication.exec()).
            self.release.set()
            _pump(0.5)
            self.page.shutdown()
        finally:
            stop_dialog_guard(self.dialog_guard)

    def _start_controlled_generation(self, prompt_text="a test prompt"):
        self.generation_manager.generate.side_effect = _controlled_generate(
            self.output_path, self.started, self.release
        )
        self.page.prompt.setPlainText(prompt_text)
        self.page.generate_button.click()
        self.assertTrue(self.started.wait(timeout=15.0), "worker never reached the controlled mock")

    # --- No generation at all ---

    def test_no_generation_is_not_active(self):
        self.assertFalse(self.page.is_generation_active())

    def test_no_generation_confirm_returns_true_without_dialog(self):
        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.assertTrue(self.page.confirm_no_active_generation("blocked"))
            mock_warning.assert_not_called()

    # --- Genuinely active generation ---

    def test_genuinely_active_generation_is_active(self):
        self._start_controlled_generation()
        self.assertTrue(self.page.is_generation_active())

    def test_confirm_refuses_and_shows_message_while_genuinely_active(self):
        self._start_controlled_generation()

        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.assertFalse(self.page.confirm_no_active_generation("please wait"))
            mock_warning.assert_called_once()
            self.assertEqual(mock_warning.call_args.args[2], "please wait")

    def test_confirm_does_not_touch_thread_or_pending_when_refusing(self):
        self._start_controlled_generation()

        with patch("src.ui.pages.inference_page.QMessageBox.warning"):
            self.page.confirm_no_active_generation("blocked")

        # Must never itself wait for the worker or clear any state —
        # it only observes and refuses.
        self.assertIsNotNone(self.page._thread)
        self.assertIsNone(self.page._pending_path)

    # --- The exact residual window the mini-audit identified ---

    def test_thread_finished_but_not_yet_cleaned_up_is_not_active(self):
        # Constructs the exact window the mini-audit identified — a real
        # QThread that has genuinely finished (isRunning() False,
        # confirmed via a direct, non-queued quit()/wait(), so this does
        # not depend on cross-thread queued-signal delivery timing) but
        # still assigned to self.page._thread, with self._pending_path
        # still None — mirroring the gap between QThread.wait()
        # returning inside shutdown() and the deferred worker.finished/
        # thread.finished signals actually being delivered.
        thread = QThread()
        thread.start()
        thread.quit()
        self.assertTrue(thread.wait(5000), "bare QThread never actually finished")
        self.assertFalse(thread.isRunning())

        self.page._thread = thread
        self.page._pending_path = None

        # The guard must not falsely block on this already-finished
        # thread — this is precisely the window that produced the
        # Mission 085 bug when shutdown() acted on it prematurely.
        self.assertFalse(self.page.is_generation_active())
        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.assertTrue(self.page.confirm_no_active_generation("blocked"))
            mock_warning.assert_not_called()

        self.page._thread = None

    # --- Generation continues normally after a refused transition ---

    def test_generation_continues_and_becomes_pending_after_refusal(self):
        self._start_controlled_generation()

        with patch("src.ui.pages.inference_page.QMessageBox.warning"):
            self.assertFalse(self.page.confirm_no_active_generation("blocked"))

        self.release.set()
        _pump(2.0)

        self.assertEqual(self.page._pending_path, str(self.output_path))
        self.assertTrue(self.output_path.exists())
        self.assertTrue(self.page.accept_button.isEnabled())


class InferencePageGenerationParametersTest(unittest.TestCase):
    """
    Mission 096: real generation parameters (width/height/steps/cfg/
    sampler/scheduler/seed/negative_prompt) — replacing Mission 012's
    fixed demonstration workflow. Same real-widget/mocked-
    GenerationManager idiom as InferencePageTest above (a separate
    class, not merged into it, matching this file's existing
    convention of one focused class per concern).
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "InferenceProject"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.outputs_dir = Path(self.folder) / "outputs"
        self.outputs_dir.mkdir(parents=True, exist_ok=True)

        self.generated_path = str(self.outputs_dir / "generated.png")
        _write_png(self.generated_path)

        self.generation_manager = MagicMock()
        self.generation_manager.generate.return_value = self.generated_path
        _png_on_demand(self.generation_manager)

        self.prompt_manager = MagicMock()
        self.prompt_assistant_manager = MagicMock()
        self.character_manager = MagicMock()
        # Mission 102: Central LoRA Library — an empty library by
        # default (list_loras() must return a real empty list, never an
        # un-iterable MagicMock, since refresh_lora_selector() iterates
        # it unconditionally at construction).
        self.lora_library_manager = MagicMock()
        self.lora_library_manager.list_loras.return_value = []
        self.application_settings_manager = MagicMock()
        # Mission 108: two explicit engine dependencies — plain
        # MagicMocks, never a real ComfyUIEngine/ForgeEngine instance;
        # duck-typed and forwarded unexamined by InferencePage.
        self.comfyui_engine = MagicMock()
        self.forge_engine = MagicMock()
        self.character_manager.principal_character = None

        self.comfyui_lifecycle_manager = MagicMock()
        # Mission 115: RUNNING_OWNED by default so every pre-existing
        # Generate-click test (predating this mission) keeps launching a
        # generation immediately, exactly as before — the dedicated
        # pending-handoff tests below construct their own lifecycle
        # manager/state explicitly instead of relying on this default.
        self.comfyui_lifecycle_manager.state = RUNNING_OWNED

        self.page = InferencePage(
            self.generation_manager,
            self.workspace_manager,
            self.prompt_manager,
            self.prompt_assistant_manager,
            self.character_manager,
            self.lora_library_manager,
            self.application_settings_manager,
            self.comfyui_engine,
            self.forge_engine,
            comfyui_lifecycle_manager=self.comfyui_lifecycle_manager,
        )

    def tearDown(self):
        self.page.shutdown()

    def _generate(self, prompt_text="a red fox"):
        self.page.prompt.setPlainText(prompt_text)
        self.page.generate_button.click()
        _pump(2.0)

    def _select_reference(self, file_path, create=True):
        # A selected reference is read at once (its size after EXIF
        # orientation decides the size choices), so a fixture path must
        # name a real image: it is created as a 512 x 512 PNG when it does
        # not exist yet. create=False keeps a path exactly as given, for
        # the tests about missing or unreadable references.
        if create and not Path(file_path).exists():
            _write_png(file_path)
        with patch(
            "src.ui.pages.inference_page.QFileDialog.getOpenFileName",
            return_value=(file_path, ""),
        ):
            self.page.select_reference_button.click()

    def _generate_kwargs(self):
        _, kwargs = self.generation_manager.generate.call_args
        return kwargs

    # --- Default compatibility ---

    def test_default_generation_forwards_the_pre_mission_096_compatibility_values(self):
        self._generate()

        kwargs = self._generate_kwargs()
        self.assertEqual(kwargs["width"], 512)
        self.assertEqual(kwargs["height"], 512)
        self.assertEqual(kwargs["steps"], 20)
        self.assertEqual(kwargs["cfg"], 8)
        self.assertEqual(kwargs["sampler_name"], "euler")
        self.assertEqual(kwargs["scheduler"], "normal")
        self.assertEqual(kwargs["negative_prompt"], "text, watermark")

    def test_negative_prompt_field_initial_value_is_the_compatibility_default(self):
        self.assertEqual(self.page.negative_prompt_edit.text(), "text, watermark")

    # --- Width / height (txt2img only) ---

    def test_custom_width_and_height_are_forwarded(self):
        self.page.width_spinbox.setValue(768)
        self.page.height_spinbox.setValue(1024)

        self._generate()

        kwargs = self._generate_kwargs()
        self.assertEqual(kwargs["width"], 768)
        self.assertEqual(kwargs["height"], 1024)

    def test_resolution_not_a_multiple_of_8_is_rejected_and_never_generates(self):
        self.page.width_spinbox.setValue(500)  # 500 % 8 != 0

        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self._generate()
            mock_warning.assert_called_once()

        self.generation_manager.generate.assert_not_called()

    def test_height_not_a_multiple_of_8_is_rejected_and_never_generates(self):
        self.page.height_spinbox.setValue(501)

        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self._generate()
            mock_warning.assert_called_once()

        self.generation_manager.generate.assert_not_called()

    def test_width_height_disabled_when_a_reference_becomes_active(self):
        reference_path = str(Path(self.tmp_dir) / "portrait.png")

        self.assertTrue(self.page.width_spinbox.isEnabled())
        self.assertTrue(self.page.height_spinbox.isEnabled())

        self._select_reference(reference_path)

        self.assertFalse(self.page.width_spinbox.isEnabled())
        self.assertFalse(self.page.height_spinbox.isEnabled())

    def test_width_height_re_enabled_when_reference_is_removed(self):
        reference_path = str(Path(self.tmp_dir) / "portrait.png")
        self._select_reference(reference_path)

        self.page.remove_reference_button.click()

        self.assertTrue(self.page.width_spinbox.isEnabled())
        self.assertTrue(self.page.height_spinbox.isEnabled())

    def test_width_height_still_forwarded_but_never_reach_img2img_dimensions(self):
        # GenerationManager/ComfyUIEngine own the "never reaches
        # build_img2img_workflow()" guarantee (see
        # test_comfyui_engine.py's ComfyUIEngineGenerateImageParametersTest)
        # — this only confirms InferencePage does not itself withhold
        # them from the call (§10: "ignorés sans erreur quand une
        # référence est active, transmis uniquement sur le chemin
        # txt2img").
        reference_path = str(Path(self.tmp_dir) / "portrait.png")
        self._select_reference(reference_path)

        self._generate()

        kwargs = self._generate_kwargs()
        self.assertEqual(kwargs["width"], 512)
        self.assertEqual(kwargs["height"], 512)

    def test_resolution_validation_is_skipped_when_a_reference_is_active(self):
        # width/height are disabled (unreachable via the UI) once a
        # reference is active, but the widgets themselves still hold
        # whatever value they had before — validating them would only
        # ever produce a confusing rejection for a field this
        # generation does not use.
        self.page.width_spinbox.setValue(500)
        reference_path = str(Path(self.tmp_dir) / "portrait.png")
        self._select_reference(reference_path)

        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self._generate()
            mock_warning.assert_not_called()

        self.generation_manager.generate.assert_called_once()

    # --- Steps / CFG ---

    def test_custom_steps_and_cfg_are_forwarded(self):
        self.page.steps_spinbox.setValue(35)
        self.page.cfg_spinbox.setValue(12.5)

        self._generate()

        kwargs = self._generate_kwargs()
        self.assertEqual(kwargs["steps"], 35)
        self.assertEqual(kwargs["cfg"], 12.5)

    # --- Sampler / scheduler ---

    def test_custom_sampler_and_scheduler_typed_into_the_combo_are_forwarded(self):
        self.page.sampler_combo.setCurrentText("dpmpp_2m")
        self.page.scheduler_combo.setCurrentText("karras")

        self._generate()

        kwargs = self._generate_kwargs()
        self.assertEqual(kwargs["sampler_name"], "dpmpp_2m")
        self.assertEqual(kwargs["scheduler"], "karras")

    def test_refresh_populates_combos_on_successful_discovery(self):
        self.generation_manager.list_samplers.return_value = ["euler", "dpmpp_2m", "ddim"]
        self.generation_manager.list_schedulers.return_value = ["normal", "karras"]

        self.page.refresh_sampler_scheduler_button.click()

        self.assertEqual(
            [self.page.sampler_combo.itemText(i) for i in range(self.page.sampler_combo.count())],
            ["euler", "dpmpp_2m", "ddim"],
        )
        self.assertEqual(
            [self.page.scheduler_combo.itemText(i) for i in range(self.page.scheduler_combo.count())],
            ["normal", "karras"],
        )
        self.assertIn("3 sampler", self.page.sampler_scheduler_status_label.text())

    def test_refresh_uses_a_short_discovery_timeout_not_the_generation_timeout(self):
        self.generation_manager.list_samplers.return_value = ["euler"]
        self.generation_manager.list_schedulers.return_value = ["normal"]

        self.page.refresh_sampler_scheduler_button.click()

        self.generation_manager.list_samplers.assert_called_once()
        self.generation_manager.list_schedulers.assert_called_once()
        _, samplers_kwargs = self.generation_manager.list_samplers.call_args
        _, schedulers_kwargs = self.generation_manager.list_schedulers.call_args
        self.assertLess(samplers_kwargs["timeout"], 60.0)
        self.assertLess(schedulers_kwargs["timeout"], 60.0)

    def test_refresh_falls_back_gracefully_when_comfyui_is_unreachable(self):
        self.generation_manager.list_samplers.side_effect = GenerationError("server unreachable")

        self.page.refresh_sampler_scheduler_button.click()

        self.assertIn("impossible", self.page.sampler_scheduler_status_label.text().lower())
        # The defaults remain usable — never cleared to an empty combo.
        self.assertEqual(self.page.sampler_combo.currentText(), "euler")
        self.assertEqual(self.page.scheduler_combo.currentText(), "normal")

    def test_refresh_falls_back_gracefully_on_a_malformed_or_incomplete_response(self):
        # GenerationManager already normalizes any ComfyUIEngineError
        # (including "unexpected shape") into GenerationError (see
        # test_generation_manager.py) — this confirms InferencePage's
        # own fallback UX reacts identically regardless of which
        # underlying failure produced it.
        self.generation_manager.list_samplers.side_effect = GenerationError(
            "ComfyUI's KSampler info has an unexpected shape: {}"
        )

        self.page.refresh_sampler_scheduler_button.click()

        self.assertIn("impossible", self.page.sampler_scheduler_status_label.text().lower())
        self.assertTrue(self.page.sampler_combo.isEnabled())
        self.assertTrue(self.page.sampler_combo.isEditable())

    def test_manual_typing_in_sampler_combo_remains_available_after_a_failed_refresh(self):
        self.generation_manager.list_samplers.side_effect = GenerationError("unreachable")

        self.page.refresh_sampler_scheduler_button.click()
        self.page.sampler_combo.setCurrentText("my_custom_sampler")

        self._generate()

        kwargs = self._generate_kwargs()
        self.assertEqual(kwargs["sampler_name"], "my_custom_sampler")

    # --- Seed ---

    def test_random_seed_is_checked_by_default(self):
        self.assertTrue(self.page.random_seed_checkbox.isChecked())
        self.assertFalse(self.page.seed_edit.isEnabled())

    def test_two_random_generations_resolve_independent_seeds(self):
        self._generate("first")
        first_seed = self._generate_kwargs()["seed"]

        # Reject the pending result first — generate_button (and the
        # rest of the generation-parameter controls) only re-enable
        # once Accept/Reject/Regenerate resolves the previous cycle
        # (see _set_pending()'s own contract), so a second independent
        # Generate needs that resolved first.
        self.page.reject_button.click()

        self._generate("second")
        second_seed = self._generate_kwargs()["seed"]

        self.assertIsInstance(first_seed, int)
        self.assertIsInstance(second_seed, int)
        self.assertNotEqual(first_seed, second_seed)

    def test_fixed_seed_mode_transmits_exactly_the_requested_value(self):
        self.page.random_seed_checkbox.setChecked(False)
        self.page.seed_edit.setText("123456789")

        self._generate()

        kwargs = self._generate_kwargs()
        self.assertEqual(kwargs["seed"], 123456789)

    def test_fixed_seed_field_is_only_enabled_in_fixed_mode(self):
        self.page.random_seed_checkbox.setChecked(False)
        self.assertTrue(self.page.seed_edit.isEnabled())

        self.page.random_seed_checkbox.setChecked(True)
        self.assertFalse(self.page.seed_edit.isEnabled())

    def test_invalid_fixed_seed_is_rejected_and_never_generates(self):
        self.page.random_seed_checkbox.setChecked(False)
        self.page.seed_edit.setText("not-a-number")

        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self._generate()
            mock_warning.assert_called_once()

        self.generation_manager.generate.assert_not_called()

    def test_out_of_range_fixed_seed_is_rejected_and_never_generates(self):
        self.page.random_seed_checkbox.setChecked(False)
        self.page.seed_edit.setText(str(2**32))  # one past MAX_SEED

        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self._generate()
            mock_warning.assert_called_once()

        self.generation_manager.generate.assert_not_called()

    def test_seed_used_is_visible_in_the_ui_immediately_after_launch(self):
        self.page.random_seed_checkbox.setChecked(False)
        self.page.seed_edit.setText("42")

        # Deliberately not pumping the event loop first — the label
        # must already reflect the resolved seed the instant the
        # generation is launched, per MISSION_096.md section 5 ("le
        # seed réellement résolu est visible dans Inference après
        # lancement").
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        self.assertIn("42", self.page.seed_used_label.text())

        _pump(2.0)

    def test_regenerate_in_random_mode_produces_a_new_seed(self):
        self._generate()
        first_seed = self._generate_kwargs()["seed"]

        self.page.regenerate_button.click()
        _pump(2.0)

        second_seed = self._generate_kwargs()["seed"]
        self.assertNotEqual(first_seed, second_seed)

    def test_regenerate_in_fixed_mode_reuses_the_exact_same_seed(self):
        self.page.random_seed_checkbox.setChecked(False)
        self.page.seed_edit.setText("777")

        self._generate()
        first_seed = self._generate_kwargs()["seed"]

        self.page.regenerate_button.click()
        _pump(2.0)

        second_seed = self._generate_kwargs()["seed"]
        self.assertEqual(first_seed, 777)
        self.assertEqual(second_seed, 777)

    # --- Negative prompt ---

    def test_custom_negative_prompt_is_forwarded(self):
        self.page.negative_prompt_edit.setText("blurry, extra limbs")

        self._generate()

        kwargs = self._generate_kwargs()
        self.assertEqual(kwargs["negative_prompt"], "blurry, extra limbs")

    def test_empty_negative_prompt_is_forwarded_as_is_never_silently_reset(self):
        self.page.negative_prompt_edit.setText("")

        self._generate()

        kwargs = self._generate_kwargs()
        self.assertEqual(kwargs["negative_prompt"], "")

    # --- Generation-in-progress freezes the new controls ---

    def test_generation_parameter_controls_are_disabled_while_a_generation_is_in_flight(self):
        started = threading.Event()
        release = threading.Event()

        def slow_generate(prompt_text, output_directory, reference_images=None, reference_strength=None, **kwargs):
            started.set()
            release.wait(timeout=10.0)
            return self.generated_path

        self.generation_manager.generate.side_effect = slow_generate

        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()
        self.assertTrue(started.wait(timeout=5.0))

        self.assertFalse(self.page.width_spinbox.isEnabled())
        self.assertFalse(self.page.steps_spinbox.isEnabled())
        self.assertFalse(self.page.sampler_combo.isEnabled())
        self.assertFalse(self.page.negative_prompt_edit.isEnabled())
        self.assertFalse(self.page.random_seed_checkbox.isEnabled())

        release.set()
        _pump(2.0)

        # The generation succeeded and is now a pending result awaiting
        # Accept/Reject/Regenerate — these controls stay disabled until
        # that decision resolves, exactly like generate_button/
        # reference controls already do (_set_pending() never
        # re-enables them, see its own contract). Reject first to reach
        # the genuinely idle state this test is really checking.
        self.assertFalse(self.page.width_spinbox.isEnabled())
        self.page.reject_button.click()

        self.assertTrue(self.page.width_spinbox.isEnabled())
        self.assertTrue(self.page.steps_spinbox.isEnabled())
        self.assertTrue(self.page.sampler_combo.isEnabled())
        self.assertTrue(self.page.negative_prompt_edit.isEnabled())
        self.assertTrue(self.page.random_seed_checkbox.isEnabled())


class InferencePageGenerationMetadataTest(unittest.TestCase):
    """
    Mission 123: GenerationMetadata is built once, in
    _launch_generation_worker(), from the exact snapshot used for that
    specific generation cycle -- never rebuilt or re-read from widgets
    at Accept time (see MISSION_123.md section 3.3). Real
    WorkspaceManager/QThread/GenerationWorker throughout, same idiom as
    InferencePageGenerationParametersTest above (mocked
    GenerationManager.generate(), real Accept/Reject persistence).
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "InferenceProject"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.outputs_dir = Path(self.folder) / "outputs"
        self.outputs_dir.mkdir(parents=True, exist_ok=True)

        self._next_output_index = 0

        def _fake_generate(prompt_text, output_directory, reference_images=None, reference_strength=None, **kwargs):
            self._next_output_index += 1
            path = Path(output_directory) / f"generated_{self._next_output_index}.png"
            _write_png(path)
            return str(path)

        self.generation_manager = MagicMock()
        self.generation_manager.generate.side_effect = _fake_generate

        self.prompt_manager = MagicMock()
        self.prompt_assistant_manager = MagicMock()
        self.character_manager = MagicMock()
        # Mission 102: Central LoRA Library — an empty library by
        # default (list_loras() must return a real empty list, never an
        # un-iterable MagicMock, since refresh_lora_selector() iterates
        # it unconditionally at construction).
        self.lora_library_manager = MagicMock()
        self.lora_library_manager.list_loras.return_value = []
        self.application_settings_manager = MagicMock()
        self.comfyui_engine = MagicMock()
        self.forge_engine = MagicMock()
        self.character_manager.principal_character = None

        self.comfyui_lifecycle_manager = MagicMock()
        self.comfyui_lifecycle_manager.state = RUNNING_OWNED

        self.page = InferencePage(
            self.generation_manager,
            self.workspace_manager,
            self.prompt_manager,
            self.prompt_assistant_manager,
            self.character_manager,
            self.lora_library_manager,
            self.application_settings_manager,
            self.comfyui_engine,
            self.forge_engine,
            comfyui_lifecycle_manager=self.comfyui_lifecycle_manager,
        )

    def tearDown(self):
        self.page.shutdown()

    def _generate(self, prompt_text="a red fox"):
        self.page.prompt.setPlainText(prompt_text)
        self.page.generate_button.click()
        _pump(2.0)

    def _set_fixed_seed(self, seed):
        self.page.random_seed_checkbox.setChecked(False)
        self.page.seed_edit.setText(str(seed))

    # --- Built at launch time, from the real snapshot ---

    def test_metadata_is_built_before_the_result_even_arrives(self):
        self._set_fixed_seed(111)
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        # _launch_generation_worker() runs synchronously up to
        # thread.start() -- this does not depend on the result having
        # arrived yet.
        self.assertIsNotNone(self.page._pending_result_metadata)
        self.assertEqual(self.page._pending_result_metadata.prompt, "a red fox")
        self.assertEqual(self.page._pending_result_metadata.seed, 111)

        _pump(2.0)

    def test_accept_persists_metadata_matching_the_launch_snapshot(self):
        self._set_fixed_seed(222)
        self._generate("a blue whale")

        self.page.accept_button.click()

        image = self.workspace_manager.current_workspace.images[0]
        self.assertIsNotNone(image.generation_metadata)
        self.assertEqual(image.generation_metadata.prompt, "a blue whale")
        self.assertEqual(image.generation_metadata.seed, 222)
        self.assertEqual(image.generation_metadata.engine, self.page._active_engine_key())
        self.assertIsNone(self.page._pending_result_metadata)

    def test_reject_persists_nothing_and_clears_metadata(self):
        self._generate("a green lizard")
        self.page.reject_button.click()

        self.assertEqual(self.workspace_manager.current_workspace.images, [])
        self.assertIsNone(self.page._pending_result_metadata)

    @patch("src.ui.pages.inference_page.QMessageBox.critical")
    def test_generation_failure_clears_metadata(self, mock_critical):
        self.generation_manager.generate.side_effect = GenerationError("boom")
        self._generate("a doomed fox")

        mock_critical.assert_called_once()
        self.assertIsNone(self.page._pending_result_metadata)
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

    def test_accept_failure_preserves_metadata_for_retry(self):
        self._set_fixed_seed(333)
        self._generate("a stubborn fox")

        metadata_before_retry = self.page._pending_result_metadata

        with patch.object(
            WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")
        ), patch("src.ui.pages.inference_page.QMessageBox.critical"):
            self.page.accept_button.click()

        # A failed Accept never reconstructs or discards the metadata —
        # the same object survives for the retry (Mission 067 contract).
        self.assertIs(self.page._pending_result_metadata, metadata_before_retry)

        self.page.accept_button.click()

        image = self.workspace_manager.current_workspace.images[0]
        self.assertIs(image.generation_metadata, metadata_before_retry)
        self.assertIsNone(self.page._pending_result_metadata)

    # --- Non-contamination: widgets changed after Generate, before Accept ---

    def test_widget_changes_after_generate_never_contaminate_persisted_metadata(self):
        self._set_fixed_seed(444)
        self._generate("original prompt")

        # Mutate widgets after the result is already pending -- must
        # never reach the persisted metadata (MISSION_123.md section
        # 3.3's anti-contamination proof).
        self.page.prompt.setPlainText("mutated prompt")
        self._set_fixed_seed(999)

        self.page.accept_button.click()

        image = self.workspace_manager.current_workspace.images[0]
        self.assertEqual(image.generation_metadata.prompt, "original prompt")
        self.assertEqual(image.generation_metadata.seed, 444)

    # --- Two independent generations ---

    def test_two_accepted_generations_keep_independent_metadata(self):
        self._set_fixed_seed(1)
        self._generate("first subject")
        self.page.accept_button.click()

        self._set_fixed_seed(2)
        self._generate("second subject")
        self.page.accept_button.click()

        images = self.workspace_manager.current_workspace.images
        self.assertEqual(len(images), 2)
        self.assertEqual(images[0].generation_metadata.prompt, "first subject")
        self.assertEqual(images[0].generation_metadata.seed, 1)
        self.assertEqual(images[1].generation_metadata.prompt, "second subject")
        self.assertEqual(images[1].generation_metadata.seed, 2)
        self.assertIsNot(images[0].generation_metadata, images[1].generation_metadata)

    def test_reload_workspace_preserves_generation_metadata(self):
        self._set_fixed_seed(555)
        self._generate("reload me")
        self.page.accept_button.click()
        self.page.shutdown()

        reopened = WorkspaceManager(event_bus=EventBus())
        reopened.open(self.folder)

        image = reopened.current_workspace.images[0]
        self.assertEqual(image.generation_metadata.prompt, "reload me")
        self.assertEqual(image.generation_metadata.seed, 555)

    def test_workspace_mismatch_on_arrival_discards_metadata(self):
        # Directly exercises _on_generation_finished()'s discard branch
        # (MISSION_123.md section 3.3) rather than racing a real
        # workspace switch mid-flight.
        self.page._pending_result_metadata = GenerationMetadata(prompt="stale")
        self.page._generation_workspace_root = str(Path(self.tmp_dir) / "SomeOtherWorkspace")

        stray_path = self.outputs_dir / "stray.png"
        stray_path.write_bytes(b"stray-bytes")

        self.page._on_generation_finished(str(stray_path))

        self.assertIsNone(self.page._pending_result_metadata)
        self.assertIsNone(self.page._pending_path)


class InferencePageLoraSelectorTest(unittest.TestCase):
    """
    Mission 102: the LoRA selector added to InferencePage — three
    always-visible states (MISSION_102.md section 3.1/3.2): "Utiliser le
    réglage global (Settings)" (state A, itemData None), "Aucun LoRA"
    (state B, itemData ""), and one entry per real Central LoRA Library
    LoRA (state C, itemData lora_id). GenerationManager and
    LoRALibraryManager are both mocked — no real ComfyUI instance, no
    real Library storage, same idiom as InferencePageTest above.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "InferenceProject"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.outputs_dir = Path(self.folder) / "outputs"
        self.outputs_dir.mkdir(parents=True, exist_ok=True)

        self.generated_path = str(self.outputs_dir / "generated.png")
        _write_png(self.generated_path)

        self.generation_manager = MagicMock()
        self.generation_manager.generate.return_value = self.generated_path
        _png_on_demand(self.generation_manager)

        self.prompt_manager = MagicMock()
        self.prompt_assistant_manager = MagicMock()
        self.character_manager = MagicMock()
        self.character_manager.principal_character = None

        self.lora_a = LoRA(lora_id="lora-a", name="Character A")
        self.lora_b = LoRA(lora_id="lora-b", name="Character B")
        # Mission 110: a third fixture with a non-empty trigger_word, not
        # added to list_loras.return_value/get.side_effect by default (so
        # every pre-existing test keeps seeing exactly the same two-LoRA
        # combo) — trigger-specific tests below opt in per-test, the same
        # idiom already used by test_refresh_after_import_adds_the_new_
        # entry_without_changing_selection above for a third entry.
        self.lora_with_trigger = LoRA(
            lora_id="lora-t", name="Triggered LoRA", trigger_word="dmlrwoman"
        )

        self.lora_library_manager = MagicMock()
        self.lora_library_manager.list_loras.return_value = [self.lora_a, self.lora_b]
        self.lora_library_manager.get.side_effect = (
            lambda lora_id: {
                "lora-a": self.lora_a,
                "lora-b": self.lora_b,
                "lora-t": self.lora_with_trigger,
            }.get(lora_id)
        )
        self.lora_library_manager.expose_to_comfyui.side_effect = (
            lambda lora, expose_root: LoRAComfyUIExposureResult(
                alias_name=f"{lora.lora_id}__exposed.safetensors",
                cleanup_failed=False,
                residual_path=None,
            )
        )

        self.application_settings_manager = MagicMock()
        # Mission 108: two explicit engine dependencies — plain
        # MagicMocks, never a real ComfyUIEngine/ForgeEngine instance;
        # duck-typed and forwarded unexamined by InferencePage.
        self.comfyui_engine = MagicMock()
        self.forge_engine = MagicMock()
        self.application_settings_manager.settings.comfyui_lora_expose_path = "C:/fake/expose"

        self.comfyui_lifecycle_manager = MagicMock()
        # Mission 115: RUNNING_OWNED by default so every pre-existing
        # Generate-click test (predating this mission) keeps launching a
        # generation immediately, exactly as before — the dedicated
        # pending-handoff tests below construct their own lifecycle
        # manager/state explicitly instead of relying on this default.
        self.comfyui_lifecycle_manager.state = RUNNING_OWNED

        self.page = InferencePage(
            self.generation_manager,
            self.workspace_manager,
            self.prompt_manager,
            self.prompt_assistant_manager,
            self.character_manager,
            self.lora_library_manager,
            self.application_settings_manager,
            self.comfyui_engine,
            self.forge_engine,
            comfyui_lifecycle_manager=self.comfyui_lifecycle_manager,
        )

    def tearDown(self):
        self.page.shutdown()

    def _generate(self, prompt_text="a red fox"):
        self.page.prompt.setPlainText(prompt_text)
        self.page.generate_button.click()
        _pump(2.0)

    def _select_lora(self, choice):
        index = self.page.lora_combo.findData(choice)
        self.assertGreaterEqual(index, 0, f"choice {choice!r} not found in the combo")
        self.page.lora_combo.setCurrentIndex(index)

    # --- 1. Selector content: two states, always visible (Mission 108) ---

    def test_selector_lists_none_and_real_entries(self):
        # Mission 108: "Utiliser le réglage global (Settings)" is gone
        # from this interactive combo — only "Aucun LoRA" (default) and
        # real Central Library entries remain, identical for both
        # engines.
        labels = [self.page.lora_combo.itemText(i) for i in range(self.page.lora_combo.count())]
        self.assertEqual(
            labels,
            ["Aucun LoRA", "Character A", "Character B"],
        )
        self.assertEqual(self.page.lora_combo.itemData(0), "")
        self.assertEqual(self.page.lora_combo.itemData(1), "lora-a")
        self.assertEqual(self.page.lora_combo.itemData(2), "lora-b")

    # --- 2/3. Selecting, then switching between two real LoRAs ---

    def test_selecting_a_real_lora_generates_with_its_exposed_alias(self):
        self._select_lora("lora-a")

        self._generate()

        self.lora_library_manager.expose_to_comfyui.assert_called_once_with(
            self.lora_a, "C:/fake/expose"
        )
        _, kwargs = self.generation_manager.generate.call_args
        self.assertEqual(kwargs["lora_name"], "lora-a__exposed.safetensors")
        self.assertEqual(kwargs["lora_strength"], 1.0)

    def test_switching_to_a_second_lora_without_restart_uses_the_new_one(self):
        self._select_lora("lora-a")
        self._generate("first")
        # generate_button stays disabled while a result is pending
        # (Mission 014/084) — Reject clears it and is what actually
        # proves "without restart": the application itself is never
        # restarted between these two generations, only the pending
        # result is resolved, exactly as a real user would.
        self.page.reject_button.click()

        self._select_lora("lora-b")
        self._generate("second")

        self.assertEqual(self.generation_manager.generate.call_count, 2)
        _, kwargs = self.generation_manager.generate.call_args
        self.assertEqual(kwargs["lora_name"], "lora-b__exposed.safetensors")

    # --- 4. Switching to explicit "no LoRA" ---

    def test_switching_to_explicit_no_lora_never_reintroduces_settings_global(self):
        self._select_lora("lora-a")
        self._generate("first")
        self.page.reject_button.click()

        self._select_lora("")
        self._generate("second")

        _, kwargs = self.generation_manager.generate.call_args
        self.assertEqual(kwargs["lora_name"], "")
        # Exposure only ever happened for the first (real-LoRA) generation.
        self.lora_library_manager.expose_to_comfyui.assert_called_once()

    # --- 5. Strength ---

    def test_strength_control_value_is_forwarded(self):
        self._select_lora("lora-a")
        self.page.lora_strength_spinbox.setValue(0.4)

        self._generate()

        _, kwargs = self.generation_manager.generate.call_args
        self.assertEqual(kwargs["lora_strength"], 0.4)

    def test_strength_control_disabled_unless_a_real_lora_is_selected(self):
        self.assertFalse(self.page.lora_strength_spinbox.isEnabled())

        self._select_lora("")
        self.assertFalse(self.page.lora_strength_spinbox.isEnabled())

        self._select_lora("lora-a")
        self.assertTrue(self.page.lora_strength_spinbox.isEnabled())

    # --- 6. Exposure failure blocks the generation cleanly ---

    def test_exposure_failure_blocks_generation_and_shows_the_real_message(self):
        self.lora_library_manager.expose_to_comfyui.side_effect = LoRALibraryError(
            "No ComfyUI exposure path is configured"
        )
        self._select_lora("lora-a")

        with patch("src.ui.pages.inference_page.QMessageBox.critical") as mock_critical:
            self.page.prompt.setPlainText("a red fox")
            self.page.generate_button.click()
            _pump(0.5)
            mock_critical.assert_called_once()
            self.assertIn(
                "No ComfyUI exposure path is configured", mock_critical.call_args[0][2]
            )

        self.generation_manager.generate.assert_not_called()
        self.assertTrue(self.page.generate_button.isEnabled())

    # --- 7. Refresh on Library changes: import/rename/delete ---

    def test_refresh_updates_labels_after_rename_keeping_selection(self):
        self._select_lora("lora-a")

        renamed = LoRA(lora_id="lora-a", name="Character A (renamed)")
        self.lora_library_manager.list_loras.return_value = [renamed, self.lora_b]
        self.page.refresh_lora_selector(renamed)

        self.assertEqual(self.page._selected_lora_choice, "lora-a")
        index = self.page.lora_combo.findData("lora-a")
        self.assertEqual(self.page.lora_combo.itemText(index), "Character A (renamed)")

    def test_refresh_falls_back_to_no_lora_when_selected_entry_is_deleted(self):
        self._select_lora("lora-a")

        self.lora_library_manager.list_loras.return_value = [self.lora_b]
        self.page.refresh_lora_selector(self.lora_a)

        self.assertEqual(self.page._selected_lora_choice, "")
        self.assertEqual(self.page.lora_combo.currentText(), "Aucun LoRA")
        self.assertFalse(self.page.lora_strength_spinbox.isEnabled())

    def test_refresh_after_import_adds_the_new_entry_without_changing_selection(self):
        self._select_lora("lora-a")

        lora_c = LoRA(lora_id="lora-c", name="Character C")
        self.lora_library_manager.list_loras.return_value = [self.lora_a, self.lora_b, lora_c]
        self.page.refresh_lora_selector(lora_c)

        self.assertEqual(self.page._selected_lora_choice, "lora-a")
        self.assertGreaterEqual(self.page.lora_combo.findData("lora-c"), 0)

    # --- 8. Generation without ever touching the selector (Mission 108: explicit "no LoRA", never a Settings fallback) ---

    def test_generation_without_touching_selector_sends_explicit_no_lora(self):
        # Mission 108: the combo defaults to "Aucun LoRA" (itemData=""),
        # never the removed "use the Settings global LoRA" state — a
        # generation that never touches this selector must therefore
        # forward lora_name="" explicitly, never omit it (which would
        # let GenerationManager's own constructor-level Settings
        # fallback silently apply instead).
        self._generate()

        _, kwargs = self.generation_manager.generate.call_args
        self.assertEqual(kwargs["lora_name"], "")
        self.assertNotIn("lora_strength", kwargs)

    # --- 9. target_lora_id (Mission 109: Training -> Inference handoff) ---

    def test_target_lora_id_is_selected_over_the_default_no_lora(self):
        self.page.refresh_lora_selector(target_lora_id="lora-b")

        self.assertEqual(self.page._selected_lora_choice, "lora-b")
        self.assertEqual(self.page.lora_combo.currentText(), "Character B")

    def test_target_lora_id_takes_priority_over_previous_choice(self):
        self._select_lora("lora-a")

        self.page.refresh_lora_selector(target_lora_id="lora-b")

        self.assertEqual(self.page._selected_lora_choice, "lora-b")
        self.assertEqual(self.page.lora_combo.currentText(), "Character B")

    def test_target_lora_id_absent_preserves_historical_behavior(self):
        self._select_lora("lora-a")

        # Mission 109: the 3 EventBus subscriptions (LORA_LIBRARY_
        # IMPORTED/DELETED/UPDATED) call this with only their positional
        # payload — target_lora_id stays unset for them, so the pre-
        # Mission-109 previous_choice/"Aucun LoRA" logic must fire
        # exactly as before.
        self.page.refresh_lora_selector(self.lora_a)

        self.assertEqual(self.page._selected_lora_choice, "lora-a")

    def test_unknown_target_lora_id_falls_back_to_previous_choice(self):
        self._select_lora("lora-a")

        self.page.refresh_lora_selector(target_lora_id="does-not-exist")

        self.assertEqual(self.page._selected_lora_choice, "lora-a")

    def test_target_lora_id_none_is_equivalent_to_omitted(self):
        self._select_lora("lora-b")

        self.page.refresh_lora_selector(target_lora_id=None)

        self.assertEqual(self.page._selected_lora_choice, "lora-b")

    # --- 10. Trigger word display and explicit insertion (Mission 110) ---

    def _make_lora_t_selectable(self):
        self.lora_library_manager.list_loras.return_value = [
            self.lora_a, self.lora_b, self.lora_with_trigger
        ]
        self.page.refresh_lora_selector()

    def test_selecting_a_lora_with_a_trigger_displays_it_and_enables_insertion(self):
        self._make_lora_t_selectable()
        self._select_lora("lora-t")

        self.assertEqual(self.page.lora_trigger_label.text(), "dmlrwoman")
        self.assertTrue(self.page.insert_lora_trigger_button.isEnabled())

    def test_switching_selection_updates_the_trigger_display(self):
        self._make_lora_t_selectable()
        self._select_lora("lora-t")

        self._select_lora("lora-a")

        self.assertEqual(self.page.lora_trigger_label.text(), "")
        self.assertFalse(self.page.insert_lora_trigger_button.isEnabled())

    def test_lora_without_a_trigger_leaves_the_display_empty_and_disabled(self):
        self._select_lora("lora-a")

        self.assertEqual(self.page.lora_trigger_label.text(), "")
        self.assertFalse(self.page.insert_lora_trigger_button.isEnabled())

    def test_no_lora_selected_leaves_the_display_empty_and_disabled(self):
        self._make_lora_t_selectable()
        self._select_lora("lora-t")

        self._select_lora("")

        self.assertEqual(self.page.lora_trigger_label.text(), "")
        self.assertFalse(self.page.insert_lora_trigger_button.isEnabled())

    def test_insertion_into_an_empty_prompt(self):
        self._make_lora_t_selectable()
        self._select_lora("lora-t")
        self.page.set_prompt_text("")

        self.page.insert_lora_trigger_button.click()

        self.assertEqual(self.page.prompt_text(), "dmlrwoman")

    def test_insertion_prepends_to_an_existing_prompt_with_a_comma_separator(self):
        self._make_lora_t_selectable()
        self._select_lora("lora-t")
        self.page.set_prompt_text("portrait editorial, studio lighting")

        self.page.insert_lora_trigger_button.click()

        self.assertEqual(
            self.page.prompt_text(),
            "dmlrwoman, portrait editorial, studio lighting",
        )

    def test_insertion_is_a_no_op_when_the_trigger_is_already_an_exact_prompt_element(self):
        self._make_lora_t_selectable()
        self._select_lora("lora-t")
        self.page.set_prompt_text("dmlrwoman, portrait editorial")

        self.page.insert_lora_trigger_button.click()

        self.assertEqual(self.page.prompt_text(), "dmlrwoman, portrait editorial")

    def test_insertion_is_case_sensitive_and_does_not_treat_different_casing_as_a_duplicate(self):
        # Architect-confirmed rule: exact, case-sensitive match against a
        # comma-split, stripped element only — never a case-insensitive
        # comparison.
        self._make_lora_t_selectable()
        self._select_lora("lora-t")
        self.page.set_prompt_text("Dmlrwoman, portrait editorial")

        self.page.insert_lora_trigger_button.click()

        self.assertEqual(
            self.page.prompt_text(),
            "dmlrwoman, Dmlrwoman, portrait editorial",
        )

    def test_clicking_insertion_twice_never_duplicates(self):
        self._make_lora_t_selectable()
        self._select_lora("lora-t")
        self.page.set_prompt_text("")

        self.page.insert_lora_trigger_button.click()
        self.page.insert_lora_trigger_button.click()

        self.assertEqual(self.page.prompt_text(), "dmlrwoman")

    def test_training_to_inference_handoff_preselects_the_lora_and_never_touches_the_prompt(self):
        # Non-regression of the Mission 109 contract: refresh_lora_
        # selector(target_lora_id=...) must update the trigger display
        # (new in Mission 110) without ever writing to the prompt itself.
        self._make_lora_t_selectable()
        self.page.set_prompt_text("unchanged prompt")

        self.page.refresh_lora_selector(target_lora_id="lora-t")

        self.assertEqual(self.page._selected_lora_choice, "lora-t")
        self.assertEqual(self.page.lora_trigger_label.text(), "dmlrwoman")
        self.assertEqual(self.page.prompt_text(), "unchanged prompt")


class InferencePageEngineSelectorTest(unittest.TestCase):
    """
    Mission 108: the ComfyUI/Forge engine selector — default selection,
    guarded switching (reusing the exact Mission 084/085 guards, never
    a new/duplicated mechanism), immediate invalidation of checkpoint/
    sampler/scheduler on a confirmed switch (never a stale ComfyUI
    value left looking like a valid Forge selection, or vice versa),
    and the Forge-checkpoint-required block before any engine call
    (MISSION_108.md section 3.4/6.2). GenerationManager is mocked
    throughout, same convention as InferencePageTest above.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "InferenceProject"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.outputs_dir = Path(self.folder) / "outputs"
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.generated_path = str(self.outputs_dir / "generated.png")
        _write_png(self.generated_path)

        self.generation_manager = MagicMock()
        self.generation_manager.generate.return_value = self.generated_path
        _png_on_demand(self.generation_manager)
        self.generation_manager.list_checkpoints.return_value = ["forge_model.safetensors"]
        self.generation_manager.list_samplers.return_value = ["Euler"]
        self.generation_manager.list_schedulers.return_value = ["Karras"]

        self.prompt_manager = MagicMock()
        self.prompt_assistant_manager = MagicMock()
        self.character_manager = MagicMock()
        self.character_manager.principal_character = None
        self.lora_library_manager = MagicMock()
        self.lora_library_manager.list_loras.return_value = []
        self.application_settings_manager = MagicMock()
        self.comfyui_engine = MagicMock()
        self.forge_engine = MagicMock()

        self.comfyui_lifecycle_manager = MagicMock()
        # Mission 115: RUNNING_OWNED by default so every pre-existing
        # Generate-click test (predating this mission) keeps launching a
        # generation immediately, exactly as before — the dedicated
        # pending-handoff tests below construct their own lifecycle
        # manager/state explicitly instead of relying on this default.
        self.comfyui_lifecycle_manager.state = RUNNING_OWNED

        self.page = InferencePage(
            self.generation_manager,
            self.workspace_manager,
            self.prompt_manager,
            self.prompt_assistant_manager,
            self.character_manager,
            self.lora_library_manager,
            self.application_settings_manager,
            self.comfyui_engine,
            self.forge_engine,
            comfyui_lifecycle_manager=self.comfyui_lifecycle_manager,
        )
        self.addCleanup(self.page.shutdown)

    def _switch_to_forge(self):
        forge_index = self.page.engine_combo.findData("forge")
        self.page.engine_combo.setCurrentIndex(forge_index)

    # --- Default / basic switch ---

    def test_defaults_to_comfyui(self):
        self.assertEqual(self.page.engine_combo.currentData(), "comfyui")
        self.assertIs(self.page._active_engine(), self.comfyui_engine)

    def test_switching_to_forge_updates_active_engine(self):
        self._switch_to_forge()

        self.assertEqual(self.page.engine_combo.currentData(), "forge")
        self.assertIs(self.page._active_engine(), self.forge_engine)

    # --- Invalidation vs conservation of state across a switch ---

    def test_switching_engine_invalidates_checkpoint_sampler_scheduler(self):
        self.page.checkpoint_combo.addItem("v1-5-pruned.safetensors")
        self.page.sampler_combo.addItem("euler")
        self.page.scheduler_combo.addItem("normal")

        self._switch_to_forge()

        self.assertEqual(self.page.checkpoint_combo.count(), 0)
        self.assertEqual(self.page.sampler_combo.count(), 0)
        self.assertEqual(self.page.scheduler_combo.count(), 0)

    def test_switching_engine_preserves_prompt_reference_dimensions_and_seed(self):
        self.page.prompt.setPlainText("a red fox")
        self.page.reference_strength_slider.setValue(40)
        self.page.width_spinbox.setValue(768)
        self.page.steps_spinbox.setValue(30)
        self.page.cfg_spinbox.setValue(7.5)
        self.page.random_seed_checkbox.setChecked(False)
        self.page.seed_edit.setText("12345")

        self._switch_to_forge()

        self.assertEqual(self.page.prompt.toPlainText(), "a red fox")
        self.assertEqual(self.page.reference_strength_slider.value(), 40)
        self.assertEqual(self.page.width_spinbox.value(), 768)
        self.assertEqual(self.page.steps_spinbox.value(), 30)
        self.assertEqual(self.page.cfg_spinbox.value(), 7.5)
        self.assertFalse(self.page.random_seed_checkbox.isChecked())
        self.assertEqual(self.page.seed_edit.text(), "12345")

    def test_switching_engine_preserves_a_real_lora_selection(self):
        lora = LoRA(lora_id="lora-a", name="Character A")
        self.lora_library_manager.list_loras.return_value = [lora]
        self.page.refresh_lora_selector()
        index = self.page.lora_combo.findData("lora-a")
        self.page.lora_combo.setCurrentIndex(index)

        self._switch_to_forge()

        self.assertEqual(self.page._selected_lora_choice, "lora-a")

    # --- Guards reused, never a new mechanism ---

    def test_switching_engine_blocked_while_generation_active(self):
        started = threading.Event()
        release = threading.Event()
        self.generation_manager.generate.side_effect = _controlled_generate(
            self.generated_path, started, release
        )
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()
        self.assertTrue(_wait_until(started.is_set))

        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self._switch_to_forge()
            mock_warning.assert_called_once()

        self.assertEqual(self.page.engine_combo.currentData(), "comfyui")

        release.set()
        _pump(2.0)

    def test_switching_engine_blocked_by_unresolved_pending_result(self):
        self.page._generation_workspace_root = str(self.folder)
        self.page._set_pending(self.generated_path)

        with patch.object(self.page, "_confirm_pending_before_switch", return_value="cancel"):
            self._switch_to_forge()

        self.assertEqual(self.page.engine_combo.currentData(), "comfyui")
        self.assertIsNotNone(self.page._pending_path)

    def test_switching_engine_allowed_after_resolving_pending_result(self):
        self.page._generation_workspace_root = str(self.folder)
        self.page._set_pending(self.generated_path)

        with patch.object(self.page, "_confirm_pending_before_switch", return_value="reject"):
            self._switch_to_forge()

        self.assertEqual(self.page.engine_combo.currentData(), "forge")
        self.assertIsNone(self.page._pending_path)

    # --- Checkpoint: Forge has no cross-engine fallback ---

    def test_generate_with_forge_selected_and_no_checkpoint_blocks_with_explicit_message(self):
        self._switch_to_forge()
        self.page.prompt.setPlainText("a red fox")

        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.page.generate_button.click()
            mock_warning.assert_called_once()

        self.generation_manager.generate.assert_not_called()

    def test_generate_with_forge_selected_and_checkpoint_selected_forwards_engine_and_checkpoint(self):
        self._switch_to_forge()
        self.page.checkpoint_combo.setCurrentText("forge_model.safetensors")
        self.page.prompt.setPlainText("a red fox")

        self.page.generate_button.click()
        _pump(2.0)

        _, kwargs = self.generation_manager.generate.call_args
        self.assertIs(kwargs["engine"], self.forge_engine)
        self.assertEqual(kwargs["checkpoint_name"], "forge_model.safetensors")

    def test_generate_with_comfyui_selected_and_empty_checkpoint_omits_checkpoint_name(self):
        # ComfyUI keeps its historical fallback: an empty checkpoint_combo
        # never blocks generation, and checkpoint_name is simply omitted
        # so GenerationManager falls back to its own constructor-level
        # ApplicationSettings.comfyui_checkpoint_name default.
        self.page.prompt.setPlainText("a red fox")

        self.page.generate_button.click()
        _pump(2.0)

        _, kwargs = self.generation_manager.generate.call_args
        self.assertIs(kwargs["engine"], self.comfyui_engine)
        self.assertNotIn("checkpoint_name", kwargs)

    # --- Capability refresh targets only the active engine ---

    def test_refresh_button_queries_only_the_active_engine(self):
        self._switch_to_forge()

        self.page.refresh_sampler_scheduler_button.click()

        self.generation_manager.list_checkpoints.assert_called_once_with(
            engine=self.forge_engine, timeout=ANY
        )
        self.generation_manager.list_samplers.assert_called_once_with(
            engine=self.forge_engine, timeout=ANY
        )
        self.generation_manager.list_schedulers.assert_called_once_with(
            engine=self.forge_engine, timeout=ANY
        )

    def test_refresh_button_populates_checkpoint_combo(self):
        self._switch_to_forge()

        self.page.refresh_sampler_scheduler_button.click()

        self.assertEqual(
            [self.page.checkpoint_combo.itemText(i) for i in range(self.page.checkpoint_combo.count())],
            ["forge_model.safetensors"],
        )


class InferencePageComfyUILifecycleHandoffTest(unittest.TestCase):
    """
    Mission 115: ComfyUI Local auto-start from Inference — Generate no
    longer necessarily launches a generation immediately for the
    ComfyUI engine; it may first hold the request as a single
    self._pending_generation_request while the exact same
    ComfyUILifecycleManager instance MainWindow also gives SettingsPage
    starts ComfyUI (or attaches to a Start already in flight), and only
    then launches it. GenerationManager stays mocked throughout — this
    suite is about the pending-handoff orchestration itself, not real
    generation content (already covered by InferencePageTest above).
    Forge is proven untouched by this entire mechanism.

    comfyui_lifecycle_manager is a MagicMock for every test here except
    the two that specifically need real resolve_comfyui_launch()
    behavior (blank configuration, shared-instance identity) — the one
    real end-to-end Start cycle (STOPPED -> STARTING -> RUNNING_OWNED)
    against a real QProcess is exercised separately by
    InferencePageComfyUILifecycleRealStartTest below, reusing Mission
    114's own deterministic fake process harness.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "InferenceProject"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.outputs_dir = Path(self.folder) / "outputs"
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.generated_path = str(self.outputs_dir / "generated.png")
        _write_png(self.generated_path)

        self.generation_manager = MagicMock()
        self.generation_manager.generate.return_value = self.generated_path
        _png_on_demand(self.generation_manager)

        self.prompt_manager = MagicMock()
        self.prompt_assistant_manager = MagicMock()
        self.character_manager = MagicMock()
        self.character_manager.principal_character = None
        self.lora_library_manager = MagicMock()
        self.lora_library_manager.list_loras.return_value = []

        # A real ApplicationSettings instance (never a further-nested
        # MagicMock) -- SettingsPage.update_application_settings()
        # reads every field of it in the shared-instance test below, and
        # a real dataclass avoids fabricating a distinct fixture just
        # for this suite's own persisted-configuration assertions.
        self.application_settings_manager = MagicMock()
        self.application_settings_manager.settings = ApplicationSettings(
            comfyui_path="C:/fake/comfyui",
            comfyui_install_path="C:/fake/comfyui-install",
            comfyui_url="http://127.0.0.1:8000",
        )

        self.comfyui_engine = MagicMock()
        self.forge_engine = MagicMock()

        self.comfyui_lifecycle_manager = MagicMock()
        self.comfyui_lifecycle_manager.state = STOPPED
        self.comfyui_lifecycle_manager.last_error_message = ""

        self.page = InferencePage(
            self.generation_manager,
            self.workspace_manager,
            self.prompt_manager,
            self.prompt_assistant_manager,
            self.character_manager,
            self.lora_library_manager,
            self.application_settings_manager,
            self.comfyui_engine,
            self.forge_engine,
            comfyui_lifecycle_manager=self.comfyui_lifecycle_manager,
        )
        self.addCleanup(self.page.shutdown)

    def _generate(self, prompt_text="a red fox"):
        self.page.prompt.setPlainText(prompt_text)
        self.page.generate_button.click()
        _pump(0.3)

    # --- RUNNING_OWNED / EXTERNAL_ACTIVE: immediate generation ---

    def test_running_owned_generates_immediately_without_start_call(self):
        self.comfyui_lifecycle_manager.state = RUNNING_OWNED

        self._generate()

        self.generation_manager.generate.assert_called_once()
        self.comfyui_lifecycle_manager.start.assert_not_called()
        self.assertIsNone(self.page._pending_generation_request)
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.assertFalse(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

    def test_external_active_generates_immediately_without_ownership(self):
        self.comfyui_lifecycle_manager.state = EXTERNAL_ACTIVE

        self._generate()

        self.generation_manager.generate.assert_called_once()
        self.comfyui_lifecycle_manager.start.assert_not_called()
        self.assertIsNone(self.page._pending_generation_request)
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.assertFalse(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

    # --- STOPPED / START_FAILED / STARTING: pending + Start ---

    def test_stopped_holds_pending_and_starts_with_persisted_settings(self):
        self.comfyui_lifecycle_manager.state = STOPPED

        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        self.comfyui_lifecycle_manager.start.assert_called_once_with(
            "C:/fake/comfyui", "C:/fake/comfyui-install", "http://127.0.0.1:8000"
        )
        self.assertIsNotNone(self.page._pending_generation_request)
        self.assertFalse(self.page.generate_button.isEnabled())
        self.generation_manager.generate.assert_not_called()
        self.assertEqual(
            self.page.comfyui_status_label.text(), "Démarrage de ComfyUI en cours…"
        )
        self.assertTrue(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

    def test_start_failed_at_click_behaves_like_stopped(self):
        self.comfyui_lifecycle_manager.state = START_FAILED

        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        self.comfyui_lifecycle_manager.start.assert_called_once()
        self.assertIsNotNone(self.page._pending_generation_request)
        self.assertEqual(
            self.page.comfyui_status_label.text(), "Démarrage de ComfyUI en cours…"
        )
        self.assertTrue(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

    def test_starting_already_active_attaches_without_second_start(self):
        self.comfyui_lifecycle_manager.state = STARTING

        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        self.comfyui_lifecycle_manager.start.assert_not_called()
        self.assertIsNotNone(self.page._pending_generation_request)
        self.assertFalse(self.page.generate_button.isEnabled())
        self.assertEqual(
            self.page.comfyui_status_label.text(),
            "Un démarrage de ComfyUI est déjà en cours…",
        )
        self.assertTrue(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

        # Readiness eventually arrives for the Start already in flight.
        self.page._on_comfyui_lifecycle_state_changed(RUNNING_OWNED)
        _pump(0.3)

        self.generation_manager.generate.assert_called_once()
        self.assertIsNone(self.page._pending_generation_request)
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.assertFalse(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

    # --- STOPPING: immediate refusal, never a pending ---

    def test_stopping_at_click_refuses_immediately_without_pending(self):
        self.comfyui_lifecycle_manager.state = STOPPING

        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.page.prompt.setPlainText("a red fox")
            self.page.generate_button.click()
            mock_warning.assert_called_once()

        self.assertIsNone(self.page._pending_generation_request)
        self.comfyui_lifecycle_manager.start.assert_not_called()
        self.generation_manager.generate.assert_not_called()
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.assertFalse(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

    # --- START_FAILED while waiting: abort, one error, no GenerationManager call ---

    def test_start_failed_while_waiting_aborts_pending_with_last_error_message(self):
        self.comfyui_lifecycle_manager.state = STOPPED
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()
        self.assertIsNotNone(self.page._pending_generation_request)

        self.comfyui_lifecycle_manager.last_error_message = "boom: python.exe not found"

        with patch("src.ui.pages.inference_page.QMessageBox.critical") as mock_critical:
            self.page._on_comfyui_lifecycle_state_changed(START_FAILED)
            mock_critical.assert_called_once()
            self.assertIn("boom: python.exe not found", mock_critical.call_args[0][2])

        self.assertIsNone(self.page._pending_generation_request)
        self.assertTrue(self.page.generate_button.isEnabled())
        self.generation_manager.generate.assert_not_called()
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.assertFalse(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

    # --- Stop requested elsewhere while waiting: abort, no restart, no generation ---

    def test_stop_while_waiting_aborts_pending_without_generating(self):
        self.comfyui_lifecycle_manager.state = STOPPED
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()
        self.assertIsNotNone(self.page._pending_generation_request)

        # STARTING -> STOPPING (still waiting, no action) -> STOPPED.
        self.page._on_comfyui_lifecycle_state_changed(STARTING)
        self.assertIsNotNone(self.page._pending_generation_request)
        self.page._on_comfyui_lifecycle_state_changed(STOPPING)
        self.assertIsNotNone(self.page._pending_generation_request)

        with patch("src.ui.pages.inference_page.QMessageBox.critical") as mock_critical:
            self.page._on_comfyui_lifecycle_state_changed(STOPPED)
            mock_critical.assert_called_once()

        self.assertIsNone(self.page._pending_generation_request)
        self.assertTrue(self.page.generate_button.isEnabled())
        self.generation_manager.generate.assert_not_called()
        self.comfyui_lifecycle_manager.start.assert_called_once()  # never a second Start
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.assertFalse(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

    # --- Anti-double-click ---

    def test_double_click_while_waiting_creates_only_one_pending(self):
        self.comfyui_lifecycle_manager.state = STOPPED
        self.page.prompt.setPlainText("a red fox")

        self.page.generate_button.click()
        first_pending = self.page._pending_generation_request
        self.assertIsNotNone(first_pending)

        # The button is already disabled — a second click is a genuine
        # Qt no-op on a disabled QPushButton (clicked is never re-emitted).
        self.page.generate_button.click()

        self.assertIs(self.page._pending_generation_request, first_pending)
        self.comfyui_lifecycle_manager.start.assert_called_once()

    # --- is_generation_active()/confirm_no_active_generation() ---

    def test_is_generation_active_true_while_pending(self):
        self.comfyui_lifecycle_manager.state = STOPPED
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        self.assertTrue(self.page.is_generation_active())

        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.assertFalse(self.page.confirm_no_active_generation("blocked"))
            mock_warning.assert_called_once()

    # --- Context change before the HTTP generation ever departs ---

    def test_workspace_change_invalidates_pending_and_restores_ui(self):
        self.comfyui_lifecycle_manager.state = STOPPED
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()
        self.assertIsNotNone(self.page._pending_generation_request)
        self.assertFalse(self.page.generate_button.isEnabled())

        self.page.reset_for_workspace_change()

        self.assertIsNone(self.page._pending_generation_request)
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertFalse(self.page.is_generation_active())
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.assertFalse(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

    def test_shutdown_clears_pending_status_label(self):
        self.comfyui_lifecycle_manager.state = STOPPED
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()
        self.assertNotEqual(self.page.comfyui_status_label.text(), "")
        self.assertTrue(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

        self.page.shutdown()

        self.assertIsNone(self.page._pending_generation_request)
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.assertFalse(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

    def test_stale_signal_after_workspace_change_is_ignored(self):
        self.comfyui_lifecycle_manager.state = STOPPED
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        self.page.reset_for_workspace_change()

        # The real Start this page triggered may still resolve later —
        # its late signal must never fire a generation into a context
        # this page has already abandoned.
        self.page._on_comfyui_lifecycle_state_changed(RUNNING_OWNED)
        _pump(0.2)

        self.generation_manager.generate.assert_not_called()

    # --- Mission 117: explicit cancel of a pending generation ---

    def test_cancel_button_cancels_pending_after_new_start(self):
        self.comfyui_lifecycle_manager.state = STOPPED
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()
        self.assertIsNotNone(self.page._pending_generation_request)

        self.page.cancel_comfyui_start_button.click()

        self.assertIsNone(self.page._pending_generation_request)
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.assertFalse(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))
        self.comfyui_lifecycle_manager.stop.assert_not_called()
        self.generation_manager.generate.assert_not_called()

    def test_cancel_button_cancels_pending_while_attaching_to_starting(self):
        self.comfyui_lifecycle_manager.state = STARTING
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()
        self.assertIsNotNone(self.page._pending_generation_request)

        self.page.cancel_comfyui_start_button.click()

        self.assertIsNone(self.page._pending_generation_request)
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.assertFalse(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))
        self.comfyui_lifecycle_manager.start.assert_not_called()  # attach only, never a Start call
        self.comfyui_lifecycle_manager.stop.assert_not_called()
        self.generation_manager.generate.assert_not_called()

    def test_cancel_then_later_running_owned_never_generates(self):
        self.comfyui_lifecycle_manager.state = STOPPED
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        self.page.cancel_comfyui_start_button.click()

        # The Start this page itself triggered before cancelling is left
        # running (never stop()-ed) and may still reach readiness later —
        # its signal must never resurrect the cancelled request.
        self.page._on_comfyui_lifecycle_state_changed(RUNNING_OWNED)
        _pump(0.2)

        self.generation_manager.generate.assert_not_called()
        self.assertIsNone(self.page._pending_generation_request)

    def test_cancel_then_later_start_failed_has_no_parasitic_effect(self):
        self.comfyui_lifecycle_manager.state = STOPPED
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        self.page.cancel_comfyui_start_button.click()

        with patch("src.ui.pages.inference_page.QMessageBox.critical") as mock_critical:
            self.page._on_comfyui_lifecycle_state_changed(START_FAILED)
            mock_critical.assert_not_called()

        self.assertIsNone(self.page._pending_generation_request)
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.generation_manager.generate.assert_not_called()

    def test_cancel_button_click_with_no_pending_is_a_safe_noop(self):
        self.comfyui_lifecycle_manager.state = RUNNING_OWNED
        self.assertIsNone(self.page._pending_generation_request)

        self.page._on_cancel_comfyui_start_clicked()

        self.assertIsNone(self.page._pending_generation_request)
        self.comfyui_lifecycle_manager.stop.assert_not_called()

    def test_workspace_change_after_cancel_is_safe(self):
        self.comfyui_lifecycle_manager.state = STOPPED
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()
        self.page.cancel_comfyui_start_button.click()

        self.page.reset_for_workspace_change()

        self.assertIsNone(self.page._pending_generation_request)
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.assertFalse(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

    def test_shutdown_after_cancel_is_safe(self):
        self.comfyui_lifecycle_manager.state = STOPPED
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()
        self.page.cancel_comfyui_start_button.click()

        self.page.shutdown()

        self.assertIsNone(self.page._pending_generation_request)
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.assertFalse(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

    # --- Configuration source: persisted ApplicationSettings only ---

    def test_settings_persisted_configuration_used_never_unsaved_settings_widgets(self):
        from src.ui.pages.settings_page import SettingsPage

        settings_page = SettingsPage(
            MagicMock(),
            self.application_settings_manager,
            comfyui_lifecycle_manager=self.comfyui_lifecycle_manager,
        )
        self.addCleanup(settings_page.deleteLater)

        # An unsaved, in-progress edit in Settings — "Enregistrer" is
        # never clicked — must have zero effect on Inference.
        settings_page.comfyui_path_edit.setText("D:/unsaved/never-persisted")

        self.comfyui_lifecycle_manager.state = STOPPED
        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()

        self.comfyui_lifecycle_manager.start.assert_called_once_with(
            "C:/fake/comfyui", "C:/fake/comfyui-install", "http://127.0.0.1:8000"
        )

    def test_blank_comfyui_configuration_reaches_start_failed_with_real_message(self):
        # A real, non-mocked ComfyUILifecycleManager — resolve_comfyui_
        # launch() raises ComfyUILaunchError for a blank comfyui_path
        # before touching any real path/network, so no patching is
        # needed to exercise this end-to-end.
        real_manager = ComfyUILifecycleManager()
        self.application_settings_manager.settings.comfyui_path = ""
        self.application_settings_manager.settings.comfyui_install_path = ""

        page = InferencePage(
            self.generation_manager,
            self.workspace_manager,
            self.prompt_manager,
            self.prompt_assistant_manager,
            self.character_manager,
            self.lora_library_manager,
            self.application_settings_manager,
            self.comfyui_engine,
            self.forge_engine,
            comfyui_lifecycle_manager=real_manager,
        )
        self.addCleanup(page.shutdown)

        with patch("src.ui.pages.inference_page.QMessageBox.critical") as mock_critical:
            page.prompt.setPlainText("a red fox")
            page.generate_button.click()
            mock_critical.assert_called_once()
            message = mock_critical.call_args[0][2]
            self.assertTrue(message)

        self.assertIsNone(page._pending_generation_request)
        self.generation_manager.generate.assert_not_called()

    # --- Forge strictly unaffected ---

    def test_forge_selected_never_touches_comfyui_lifecycle(self):
        self.comfyui_lifecycle_manager.state = STOPPED  # worst case for ComfyUI

        self.page.engine_combo.setCurrentIndex(1)  # Forge
        # Mission 108: Forge has no cross-engine checkpoint fallback —
        # _validate_generation_parameters() blocks Generate outright
        # without one, unrelated to this mission's own concern.
        self.page.checkpoint_combo.setCurrentText("forge_model.safetensors")
        self._generate()

        self.generation_manager.generate.assert_called_once()
        self.comfyui_lifecycle_manager.start.assert_not_called()
        self.assertIsNone(self.page._pending_generation_request)
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.assertFalse(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

    # --- Shared instance ---

    def test_shared_lifecycle_instance_between_settings_and_inference(self):
        from src.ui.pages.settings_page import SettingsPage

        shared_manager = ComfyUILifecycleManager()
        settings_page = SettingsPage(
            MagicMock(),
            self.application_settings_manager,
            comfyui_lifecycle_manager=shared_manager,
        )
        self.addCleanup(settings_page.deleteLater)

        inference_page = InferencePage(
            self.generation_manager,
            self.workspace_manager,
            self.prompt_manager,
            self.prompt_assistant_manager,
            self.character_manager,
            self.lora_library_manager,
            self.application_settings_manager,
            self.comfyui_engine,
            self.forge_engine,
            comfyui_lifecycle_manager=shared_manager,
        )
        self.addCleanup(inference_page.shutdown)

        self.assertIs(
            inference_page.comfyui_lifecycle_manager, settings_page.comfyui_lifecycle_manager
        )


class InferencePageComfyUILifecycleRealStartTest(unittest.TestCase):
    """
    Mission 115: one real, non-mocked ComfyUILifecycleManager cycle
    (STOPPED -> STARTING -> RUNNING_OWNED) driven by a real QProcess
    against the exact deterministic fake ComfyUI process Mission 114
    already established (tests/integration/_fake_comfyui_process.py) —
    proving the originally-requested generation really fires once
    readiness is reached, not only that the branching logic in
    isolation looks right (covered by
    InferencePageComfyUILifecycleHandoffTest above). GenerationManager
    itself stays mocked — this is not a real ComfyUI HTTP smoke test.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "InferenceProject"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.outputs_dir = Path(self.folder) / "outputs"
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.generated_path = str(self.outputs_dir / "generated.png")
        _write_png(self.generated_path)

        self.generation_manager = MagicMock()
        self.generation_manager.generate.return_value = self.generated_path
        _png_on_demand(self.generation_manager)

        self.prompt_manager = MagicMock()
        self.prompt_assistant_manager = MagicMock()
        self.character_manager = MagicMock()
        self.character_manager.principal_character = None
        self.lora_library_manager = MagicMock()
        self.lora_library_manager.list_loras.return_value = []

        self.application_settings_manager = MagicMock()
        self.application_settings_manager.settings = ApplicationSettings(
            comfyui_path="fake-comfyui-path",
            comfyui_install_path="fake-install-path",
            comfyui_url="http://127.0.0.1:8000",
        )

        self.comfyui_engine = MagicMock()
        self.forge_engine = MagicMock()

        launch_config = ComfyUILaunchConfig(
            python_executable=sys.executable,
            entry_point=_FAKE_PROCESS_SCRIPT,
            working_directory=self.tmp_dir,
            listen_host="127.0.0.1",
            port=8000,
            user_directory=str(Path(self.tmp_dir) / "user"),
            database_url=f"sqlite:///{(Path(self.tmp_dir) / 'user' / 'comfyui.db').as_posix()}",
        )
        self._resolve_patch = patch.object(
            lifecycle_module, "resolve_comfyui_launch", return_value=launch_config
        )
        self._resolve_patch.start()
        self.addCleanup(self._resolve_patch.stop)

        self._fake_check_engine = MagicMock()
        self._fake_check_engine.check_connection.side_effect = [
            ComfyUIEngineError("not yet"),  # pre-Start check
            ComfyUIEngineError("not yet"),  # readiness attempt 1
            True,                            # readiness attempt 2 -- ready
        ]
        self._engine_patch = patch.object(
            lifecycle_module, "ComfyUIEngine", return_value=self._fake_check_engine
        )
        self._engine_patch.start()
        self.addCleanup(self._engine_patch.stop)

        self._timing_patches = [
            patch.object(lifecycle_module, "READINESS_BUDGET_SECONDS", 2.0),
            patch.object(lifecycle_module, "READINESS_POLL_INTERVAL_SECONDS", 0.05),
            patch.object(lifecycle_module, "READINESS_ATTEMPT_TIMEOUT_SECONDS", 0.05),
            patch.object(lifecycle_module, "TERMINATE_TIMEOUT_SECONDS", 0.2),
        ]
        for p in self._timing_patches:
            p.start()
            self.addCleanup(p.stop)

        import os
        self._env_backup = dict(os.environ)
        os.environ["FAKE_RUN_SECONDS"] = "3600"
        self.addCleanup(self._restore_env)

        self.comfyui_lifecycle_manager = ComfyUILifecycleManager()

        self.page = InferencePage(
            self.generation_manager,
            self.workspace_manager,
            self.prompt_manager,
            self.prompt_assistant_manager,
            self.character_manager,
            self.lora_library_manager,
            self.application_settings_manager,
            self.comfyui_engine,
            self.forge_engine,
            comfyui_lifecycle_manager=self.comfyui_lifecycle_manager,
        )
        self.addCleanup(self.page.shutdown)

    def _restore_env(self):
        import os
        os.environ.clear()
        os.environ.update(self._env_backup)

    def tearDown(self):
        process = self.comfyui_lifecycle_manager._process
        if process is not None and process.state() != QProcess.ProcessState.NotRunning:
            process.kill()
            process.waitForFinished(2000)

    def test_stopped_to_starting_to_running_owned_launches_original_generation(self):
        self.page.prompt.setPlainText("a lighthouse at dawn")
        self.page.generate_button.click()

        self.assertIsNotNone(self.page._pending_generation_request)
        self.assertFalse(self.page.generate_button.isEnabled())
        self.generation_manager.generate.assert_not_called()
        # Mission 116: real, visible progress text during the real
        # STARTING phase — this is the "up to 120s of a disabled button
        # with no explanation" gap M116 closes, exercised here against
        # the actual fake-process Start cycle rather than only asserted
        # against a MagicMock's state in the Handoff suite above.
        self.assertEqual(
            self.page.comfyui_status_label.text(), "Démarrage de ComfyUI en cours…"
        )
        # Mission 117: the real cancel button, visible during this same
        # real STARTING phase.
        self.assertTrue(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

        self.assertTrue(_wait_until(lambda: self.generation_manager.generate.called, timeout=10.0))

        self.assertIsNone(self.page._pending_generation_request)
        self.assertEqual(self.comfyui_lifecycle_manager.state, RUNNING_OWNED)
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.assertFalse(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))
        args, kwargs = self.generation_manager.generate.call_args
        self.assertEqual(args[0], "a lighthouse at dawn")

        # Mission 014: on a successful generation, generate_button stays
        # disabled — Accept/Reject/Regenerate is the only way forward
        # from here, unrelated to and unchanged by this mission. The
        # pending *result* (not to be confused with this mission's own
        # _pending_generation_request) is what confirms the worker
        # actually ran to completion.
        self.assertTrue(_wait_until(lambda: self.page._pending_path is not None, timeout=5.0))
        self.assertFalse(self.page.generate_button.isEnabled())

    def test_cancel_during_real_starting_leaves_start_running_without_generating(self):
        """
        Mission 117: cancelling while the real fake-process Start is
        still in flight must not touch that Start at all (no stop() —
        the real process is left running exactly as
        reset_for_workspace_change() already establishes) and must
        prevent the originally-requested generation from ever firing
        once that same real Start later reaches RUNNING_OWNED.
        """
        self.page.prompt.setPlainText("a lighthouse at dawn")
        self.page.generate_button.click()
        self.assertIsNotNone(self.page._pending_generation_request)

        self.page.cancel_comfyui_start_button.click()

        self.assertIsNone(self.page._pending_generation_request)
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertEqual(self.page.comfyui_status_label.text(), "")
        self.assertFalse(self.page.cancel_comfyui_start_button.isVisibleTo(self.page))

        # The real Start this page itself triggered before cancelling is
        # left running and reaches RUNNING_OWNED on its own -- its
        # signal must never resurrect the cancelled request.
        self.assertTrue(
            _wait_until(
                lambda: self.comfyui_lifecycle_manager.state == RUNNING_OWNED,
                timeout=10.0,
            )
        )
        self.generation_manager.generate.assert_not_called()
        self.assertIsNone(self.page._pending_generation_request)

# ---------------------------------------------------------------------------
# Mission 173 — InferencePage, Generate button: an OSError met by an inspection or by the
# creation of the exposure subfolder (real LoRALibraryManager, real hardlinks on a real temp
# expose root) must block the generation behind the page's existing error dialog instead of
# escaping the slot. Real mouse click, dialog recorder, temporary sys.excepthook (restored by
# the patch). GenerationManager and the engines stay mocks: no engine is ever contacted.
# Errors are simulated on the exact primitive with real delegation elsewhere; no ACL is
# ever changed by a test. The seed label and _generation_workspace_root, which the page
# updates before the exposure is resolved, are deliberately not asserted here.
# ---------------------------------------------------------------------------

_EXPOSURE_REAL_OS_STAT = os.stat
_EXPOSURE_REAL_OS_MKDIR = os.mkdir


def _exposure_is_path_like(value):
    return isinstance(value, (str, bytes, os.PathLike))


def _exposure_failing_stat(target, nth, error, raised):
    key = os.path.normcase(str(target))
    calls = []

    def wrapper(path, *args, **kwargs):
        if _exposure_is_path_like(path) and os.path.normcase(os.fspath(path)) == key:
            calls.append(path)
            if len(calls) == nth:
                raised.append(error)
                raise error
        return _EXPOSURE_REAL_OS_STAT(path, *args, **kwargs)

    return wrapper


def _exposure_failing_mkdir(target, error, raised):
    key = os.path.normcase(str(target))

    def wrapper(path, *args, **kwargs):
        if _exposure_is_path_like(path) and os.path.normcase(os.fspath(path)) == key:
            raised.append(error)
            raise error
        return _EXPOSURE_REAL_OS_MKDIR(path, *args, **kwargs)

    return wrapper


class _InferencePageRealExposureCase(unittest.TestCase):
    """InferencePageLoraSelectorTest's wiring, but with a real LoRALibraryManager and a real expose root."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "InferenceProject"
        self.library_root = Path(self.tmp_dir) / "CentralLibrary"
        self.expose_root = Path(self.tmp_dir) / "ComfyUISharedLoras"
        self.expose_root.mkdir()
        self.subfolder = self.expose_root / "AIStudioToolkit"

        self.critical_calls = []
        self.unexpected_dialogs = []
        self.injections = []
        for name, handler in (
            ("critical", self._on_critical),
            ("warning", self._on_unexpected_dialog),
            ("information", self._on_unexpected_dialog),
            ("question", self._on_unexpected_dialog),
        ):
            dialog_patch = patch.object(QMessageBox, name, side_effect=handler)
            dialog_patch.start()
            self.addCleanup(dialog_patch.stop)

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)
        outputs_dir = Path(self.folder) / "outputs"
        outputs_dir.mkdir(parents=True, exist_ok=True)
        self.generated_path = str(outputs_dir / "generated.png")
        _write_png(self.generated_path)

        self.lora_library_manager = LoRALibraryManager(storage_directory=Path(self.tmp_dir) / "lora_library")
        source_file = Path(self.tmp_dir) / "StyleA_weights.safetensors"
        source_file.write_bytes(b"weights")
        self.entry = self.lora_library_manager.import_lora(
            name="StyleA", file_paths=[str(source_file)], library_root=self.library_root,
        )

        self.generation_manager = MagicMock()
        self.generation_manager.generate.return_value = self.generated_path
        _png_on_demand(self.generation_manager)
        self.application_settings_manager = MagicMock()
        self.application_settings_manager.settings.comfyui_lora_expose_path = str(self.expose_root)
        self.application_settings_manager.settings.forge_lora_expose_path = str(self.expose_root)
        self.comfyui_lifecycle_manager = MagicMock()
        self.comfyui_lifecycle_manager.state = RUNNING_OWNED
        character_manager = MagicMock()
        character_manager.principal_character = None

        self.page = InferencePage(
            self.generation_manager,
            self.workspace_manager,
            MagicMock(),
            MagicMock(),
            character_manager,
            self.lora_library_manager,
            self.application_settings_manager,
            MagicMock(),
            MagicMock(),
            comfyui_lifecycle_manager=self.comfyui_lifecycle_manager,
        )
        index = self.page.lora_combo.findData(self.entry.lora_id)
        self.assertGreaterEqual(index, 0)
        self.page.lora_combo.setCurrentIndex(index)
        self.page.prompt.setPlainText("a red fox")
        self.page.show()
        QApplication.processEvents()
        self.assertTrue(self.page.generate_button.isVisible())
        self.assertTrue(self.page.generate_button.isEnabled())

    def tearDown(self):
        self.page.shutdown()
        self.page.hide()
        self.page.close()
        self.page.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()
        self.assertEqual(self.unexpected_dialogs, [], "an unexpected dialog was opened")

    def _on_critical(self, *args, **kwargs):
        self.critical_calls.append(args)

    def _on_unexpected_dialog(self, *args, **kwargs):
        self.unexpected_dialogs.append(args)
        return QMessageBox.Cancel

    def injected_error(self):
        return PermissionError(13, "Access is denied (injected)")

    def mkdir_fault(self):
        return patch("os.mkdir", _exposure_failing_mkdir(self.subfolder, self.injected_error(), self.injections))

    def root_inspection_fault(self):
        return patch(
            "os.stat", _exposure_failing_stat(self.expose_root, 1, self.injected_error(), self.injections)
        )

    def occupy_subfolder_name(self):
        self.subfolder.write_bytes(b"occupant of the exposure subfolder name")
        return contextlib.nullcontext()

    def click_generate(self, fault, settle=1.0):
        """One real click on Generate; returns the exceptions any slot let escape."""
        captured = []
        with patch("sys.excepthook", lambda exc_type, exc, tb: captured.append(exc)):
            with fault:
                QTest.mouseClick(self.page.generate_button, Qt.LeftButton)
                _pump(settle)
        return captured


class InferencePageExposureFailureRegressionTest(_InferencePageRealExposureCase):
    """Behavioural: before the change the slot raised and the user saw nothing; now one error dialog blocks the generation."""

    def assert_generation_blocked_behind_one_error_dialog(self, captured, expected_text):
        self.assertEqual(captured, [])                         # no exception escaped from the slot
        self.assertEqual(len(self.critical_calls), 1)
        _, title, text = self.critical_calls[0][:3]
        self.assertEqual(title, "Erreur")
        self.assertTrue(text.startswith("Impossible d'exposer ce LoRA à ComfyUI : "))
        self.assertIn(expected_text, text)
        self.generation_manager.generate.assert_not_called()
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertTrue(self.page.prompt.isEnabled())
        self.assertTrue(self.page.lora_combo.isEnabled())
        self.assertIsNone(self.page._thread)
        self.assertIsNone(self.page._worker)
        self.assertIsNone(self.page._pending_generation_request)

    def test_a_failed_subfolder_creation_blocks_the_generation_behind_one_error_dialog(self):
        captured = self.click_generate(self.mkdir_fault())
        self.assertEqual(len(self.injections), 1)
        self.assert_generation_blocked_behind_one_error_dialog(captured, "Could not create the ComfyUI exposure folder")

    def test_a_failed_inspection_of_the_expose_root_blocks_the_generation_behind_one_error_dialog(self):
        captured = self.click_generate(self.root_inspection_fault())
        self.assertEqual(len(self.injections), 1)
        self.assert_generation_blocked_behind_one_error_dialog(
            captured, "Could not inspect the configured ComfyUI exposure path"
        )

    def test_a_subfolder_creation_conflict_blocks_the_generation_behind_one_error_dialog(self):
        captured = self.click_generate(self.occupy_subfolder_name())
        self.assert_generation_blocked_behind_one_error_dialog(captured, "the path already exists")


class InferencePageExposureFailureInvariantTest(_InferencePageRealExposureCase):
    """Already true before the change: with a real manager and a healthy expose root, Generate still exposes and launches."""

    def test_a_real_exposure_still_launches_the_generation_with_the_real_alias(self):
        captured = self.click_generate(contextlib.nullcontext(), settle=2.0)

        self.assertEqual(captured, [])
        self.assertEqual(self.critical_calls, [])
        self.generation_manager.generate.assert_called_once()
        _, kwargs = self.generation_manager.generate.call_args
        alias_name = f"AIStudioToolkit\\StyleA__{self.entry.lora_id}.safetensors"
        self.assertEqual(kwargs["lora_name"], alias_name)
        alias_path = self.expose_root / alias_name.replace("\\", "/")
        self.assertTrue(alias_path.is_file())
        self.assertTrue(os.path.samefile(alias_path, self.entry.files[0]))



class InferencePageOutputSizeTest(unittest.TestCase):
    """
    Mission 187: output size choices for a generation with a reference
    (size of the reference by default, custom size with a proportion
    choice), the "planned size" line, references that cannot be used as
    they are, the size read from the received file, and the choices
    recorded in the metadata. GenerationManager is mocked (a real PNG is
    written wherever an engine would write one); the widgets, the worker
    and the workspace are real.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "InferenceProject"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.workspace_manager.create(self.folder)

        self.outputs_dir = Path(self.folder) / "outputs"
        self.outputs_dir.mkdir(parents=True, exist_ok=True)

        self.reference_dir = Path(self.tmp_dir) / "references"
        self.reference_dir.mkdir()

        self.generated_path = str(self.outputs_dir / "generated.png")
        self.generation_manager = MagicMock()
        self.generation_manager.generate.return_value = self.generated_path
        _png_on_demand(self.generation_manager)

        self.lora_library_manager = MagicMock()
        self.lora_library_manager.list_loras.return_value = []
        self.character_manager = MagicMock()
        self.character_manager.principal_character = None
        self.comfyui_lifecycle_manager = MagicMock()
        self.comfyui_lifecycle_manager.state = RUNNING_OWNED

        self.page = InferencePage(
            self.generation_manager,
            self.workspace_manager,
            MagicMock(),
            MagicMock(),
            self.character_manager,
            self.lora_library_manager,
            MagicMock(),
            MagicMock(),
            MagicMock(),
            comfyui_lifecycle_manager=self.comfyui_lifecycle_manager,
        )

    def tearDown(self):
        self.page.shutdown()

    # --- helpers ---

    def _reference(self, name="ref.png", width=941, height=1672):
        return _write_png(self.reference_dir / name, width, height)

    def _select(self, path):
        with patch(
            "src.ui.pages.inference_page.QFileDialog.getOpenFileName",
            return_value=(path, ""),
        ):
            self.page.select_reference_button.click()

    def _generate(self, prompt_text="a red fox"):
        self.page.prompt.setPlainText(prompt_text)
        self.page.generate_button.click()
        _pump(2.0)

    def _kwargs(self):
        return self.generation_manager.generate.call_args.kwargs

    def _returns_image_of_size(self, width, height, name="result.png"):
        path = str(self.outputs_dir / name)

        def _side_effect(*args, **kwargs):
            _write_png(path, width, height)
            return path

        self.generation_manager.generate.side_effect = _side_effect
        return path

    def _choose_custom(self, width, height, aspect=None):
        self.page.size_mode_custom_radio.click()
        self.page.width_spinbox.setValue(width)
        self.page.height_spinbox.setValue(height)
        if aspect is not None:
            self.page.aspect_combo.setCurrentIndex(self.page.aspect_combo.findData(aspect))

    def _accepted_metadata(self):
        self.page.accept_button.click()
        return self.workspace_manager.current_workspace.images[-1].generation_metadata

    # --- the controls and the planned size ---

    def test_without_a_reference_the_size_controls_are_idle_and_the_fields_are_in_charge(self):
        self.assertFalse(self.page.size_mode_reference_radio.isEnabled())
        self.assertFalse(self.page.size_mode_custom_radio.isEnabled())
        self.assertFalse(self.page.aspect_combo.isEnabled())
        self.assertTrue(self.page.width_spinbox.isEnabled())
        self.assertTrue(self.page.height_spinbox.isEnabled())
        self.assertIn("Taille de sortie prévue : 512 × 512", self.page.output_size_label.text())

    def test_a_reference_selects_the_reference_size_mode_by_default(self):
        self._select(self._reference())

        self.assertTrue(self.page.size_mode_reference_radio.isEnabled())
        self.assertTrue(self.page.size_mode_reference_radio.isChecked())
        self.assertTrue(self.page.size_mode_custom_radio.isEnabled())
        self.assertFalse(self.page.size_mode_custom_radio.isChecked())
        self.assertFalse(self.page.aspect_combo.isEnabled())
        self.assertFalse(self.page.width_spinbox.isEnabled())
        self.assertFalse(self.page.height_spinbox.isEnabled())
        self.assertFalse(self.page.reference_problem_label.isVisibleTo(self.page))

    def test_the_planned_size_line_states_a_crop_not_a_rounding_or_a_resize(self):
        self._select(self._reference(width=941, height=1672))

        text = self.page.output_size_label.text()
        self.assertIn("Taille de sortie prévue : 936 × 1672", text)
        self.assertIn("recadrage au multiple de 8", text)
        self.assertIn("5 px retirés en largeur (2 à gauche, 3 à droite)", text)
        self.assertNotIn("arrondi", text)
        self.assertNotIn("redimensionn", text)

    def test_the_orientation_of_the_reference_is_part_of_its_size(self):
        # Stored 1672 x 941 with orientation 6: shown as 941 x 1672.
        path = _write_png_with_orientation(self.reference_dir / "rotated.png", 1672, 941, 6)

        self._select(path)

        self.assertIn("référence 941 × 1672", self.page.output_size_label.text())
        self.assertIn("936 × 1672", self.page.output_size_label.text())

    def test_custom_mode_enables_the_fields_and_the_proportion_choice(self):
        self._select(self._reference())

        self.page.size_mode_custom_radio.click()

        self.assertTrue(self.page.size_mode_custom_radio.isChecked())
        self.assertTrue(self.page.width_spinbox.isEnabled())
        self.assertTrue(self.page.height_spinbox.isEnabled())
        self.assertTrue(self.page.aspect_combo.isEnabled())

    def test_the_planned_size_line_follows_the_custom_choices(self):
        self._select(self._reference())

        self._choose_custom(832, 1216, "crop")
        crop_text = self.page.output_size_label.text()
        self._choose_custom(832, 1216, "stretch")
        stretch_text = self.page.output_size_label.text()

        self.assertIn("Taille de sortie prévue : 832 × 1216", crop_text)
        self.assertIn("recadrée au centre", crop_text)
        self.assertIn("Taille de sortie prévue : 832 × 1216", stretch_text)
        self.assertIn("étirée", stretch_text)

    def test_going_back_to_the_reference_size_disables_the_fields_again(self):
        self._select(self._reference())
        self.page.size_mode_custom_radio.click()

        self.page.size_mode_reference_radio.click()

        self.assertTrue(self.page.size_mode_reference_radio.isChecked())
        self.assertFalse(self.page.width_spinbox.isEnabled())
        self.assertFalse(self.page.aspect_combo.isEnabled())

    def test_the_size_choices_are_kept_for_the_session_across_references(self):
        self._select(self._reference("first.png"))
        self._choose_custom(832, 1216, "stretch")

        self.page.remove_reference_button.click()
        self.assertTrue(self.page.width_spinbox.isEnabled())
        self._select(self._reference("second.png", 600, 800))

        self.assertTrue(self.page.size_mode_custom_radio.isChecked())
        self.assertEqual(self.page.aspect_combo.currentData(), "stretch")
        self.assertEqual((self.page.width_spinbox.value(), self.page.height_spinbox.value()), (832, 1216))

    def test_the_size_choices_survive_an_engine_switch(self):
        self._select(self._reference())
        self._choose_custom(832, 1216, "stretch")

        self.page.engine_combo.setCurrentIndex(self.page.engine_combo.findData("forge"))

        self.assertTrue(self.page.size_mode_custom_radio.isChecked())
        self.assertEqual(self.page.aspect_combo.currentData(), "stretch")
        self.assertEqual(self.page.width_spinbox.value(), 832)

    def test_the_size_controls_are_frozen_during_a_generation_and_restored_after(self):
        self._select(self._reference())
        self.page.size_mode_custom_radio.click()

        self.page._set_generation_controls_enabled(False)
        for widget in (
            self.page.size_mode_reference_radio, self.page.size_mode_custom_radio,
            self.page.aspect_combo, self.page.width_spinbox, self.page.height_spinbox,
        ):
            self.assertFalse(widget.isEnabled())

        self.page._set_generation_controls_enabled(True)
        self.assertTrue(self.page.size_mode_custom_radio.isEnabled())
        self.assertTrue(self.page.aspect_combo.isEnabled())
        self.assertTrue(self.page.width_spinbox.isEnabled())

    # --- references that cannot be used as they are ---

    def test_a_reference_above_the_interface_limit_forces_the_custom_size_with_a_warning(self):
        self._select(self._reference("big.png", 2049, 500))

        self.assertFalse(self.page.size_mode_reference_radio.isEnabled())
        self.assertTrue(self.page.size_mode_custom_radio.isChecked())
        self.assertTrue(self.page.width_spinbox.isEnabled())
        problem = self.page.reference_problem_label.text()
        self.assertTrue(self.page.reference_problem_label.isVisibleTo(self.page))
        self.assertIn("2049 × 500", problem)
        self.assertIn("limite de l'interface", problem)
        self.assertIn("VRAM", problem)
        self.assertIn("sans aucun redimensionnement silencieux", problem)

    def test_nothing_is_resized_silently_the_planned_line_names_the_adaptation(self):
        self._select(self._reference("big.png", 2049, 500))

        text = self.page.output_size_label.text()
        self.assertIn("référence 2049 × 500", text)
        self.assertIn("Taille de sortie prévue : 512 × 512", text)
        # 2049 x 500 asked as 512 x 512: the sides are cropped around the
        # centre down to 500 x 500, then that square is scaled to 512.
        self.assertIn("recadrée au centre (retrait de 76 % de la largeur)", text)
        self.assertIn("agrandie ×1,02", text)

    def test_a_very_large_reference_planned_line_says_it_is_reduced(self):
        self._select(self._reference("huge.png", 4096, 6144))

        self.page.width_spinbox.setValue(512)
        self.page.height_spinbox.setValue(768)

        text = self.page.output_size_label.text()
        self.assertIn("référence 4096 × 6144", text)
        self.assertIn("réduite ×0,12", text)

    def test_a_large_reference_can_be_generated_with_a_custom_size(self):
        self._select(self._reference("big.png", 2049, 500))
        self._choose_custom(768, 512, "crop")

        self._generate()

        plan = self._kwargs()["size_plan"]
        self.assertEqual((plan.source_width, plan.source_height), (2049, 500))
        self.assertEqual((plan.output_width, plan.output_height), (768, 512))
        self.assertEqual(plan.size_mode, "custom")

    def test_a_small_readable_reference_can_be_used_with_an_explicit_custom_adaptation(self):
        self._select(self._reference("small.png", 48, 640))

        self.assertFalse(self.page.size_mode_reference_radio.isEnabled())
        self.assertIn("inférieur à 64 px", self.page.reference_problem_label.text())

        self._choose_custom(512, 512, "crop")
        self.assertIn("agrandie", self.page.output_size_label.text())
        self._generate()

        plan = self._kwargs()["size_plan"]
        self.assertEqual((plan.source_width, plan.source_height), (48, 640))
        self.assertEqual((plan.output_width, plan.output_height), (512, 512))

    def test_without_reference_a_size_not_multiple_of_8_is_announced_unavailable(self):
        self.page.width_spinbox.setValue(941)
        self.page.height_spinbox.setValue(1672)

        text = self.page.output_size_label.text()
        self.assertEqual(
            text,
            "Taille de sortie prévue : indisponible — La largeur et la hauteur "
            "doivent être des multiples de 8.",
        )
        self.assertNotIn("941 × 1672", text)

        # The refusal rule itself is unchanged: Generate is still refused.
        self.page.prompt.setPlainText("a red fox")
        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.page.generate_button.click()
            mock_warning.assert_called_once()
            self.assertEqual(mock_warning.call_args.args[1], "Résolution invalide")
        self.generation_manager.generate.assert_not_called()

    def test_without_reference_a_multiple_of_8_size_is_announced_unchanged(self):
        self.page.width_spinbox.setValue(944)
        self.page.height_spinbox.setValue(1672)

        self.assertEqual(
            self.page.output_size_label.text(),
            "Taille de sortie prévue : 944 × 1672 — largeur et hauteur saisies.",
        )

    def test_the_forced_custom_mode_does_not_forget_the_users_own_choice(self):
        self._select(self._reference("normal.png", 941, 1672))
        self.assertTrue(self.page.size_mode_reference_radio.isChecked())

        self._select(self._reference("big.png", 2049, 500))
        self.assertTrue(self.page.size_mode_custom_radio.isChecked())

        self._select(self._reference("again.png", 941, 1672))
        self.assertTrue(self.page.size_mode_reference_radio.isChecked())
        self.assertFalse(self.page.reference_problem_label.isVisibleTo(self.page))

    def test_an_unreadable_reference_blocks_the_generation_with_a_clear_error(self):
        broken = self.reference_dir / "broken.png"
        broken.write_bytes(b"this is not an image")
        self._select(str(broken))

        self.assertTrue(self.page.reference_problem_label.isVisibleTo(self.page))
        self.assertIn("Référence illisible", self.page.reference_problem_label.text())
        self.assertIn("n'y change rien", self.page.reference_problem_label.text())
        # The error detail and the next sentence are separated by a period.
        self.assertRegex(
            self.page.reference_problem_label.text(),
            r"\. La génération est impossible",
        )
        self.assertNotRegex(
            self.page.reference_problem_label.text(),
            r"[^.!?] La génération est impossible|\.\. La génération",
        )
        # No size choice can work around it: neither mode is offered.
        self.assertFalse(self.page.size_mode_reference_radio.isEnabled())
        self.assertFalse(self.page.size_mode_custom_radio.isEnabled())
        self.assertFalse(self.page.width_spinbox.isEnabled())

        self.page.prompt.setPlainText("a red fox")
        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.page.generate_button.click()
            mock_warning.assert_called_once()
            self.assertEqual(mock_warning.call_args.args[1], "Référence illisible")

        self.generation_manager.generate.assert_not_called()
        self.assertTrue(self.page.generate_button.isEnabled())

    def test_a_reference_that_disappears_after_selection_blocks_the_generation(self):
        path = self._reference()
        self._select(path)
        Path(path).unlink()

        self.page.prompt.setPlainText("a red fox")
        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.page.generate_button.click()
            mock_warning.assert_called_once()

        self.generation_manager.generate.assert_not_called()
        self.assertFalse(self.page.size_mode_custom_radio.isEnabled())

    def test_a_reference_replaced_by_an_unreadable_file_after_selection_is_caught_at_regenerate(self):
        path = self._reference()
        self._select(path)
        self._generate()
        self.assertIsNotNone(self.page._pending_path)
        Path(path).write_bytes(b"damaged")

        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.page.regenerate_button.click()
            mock_warning.assert_called_once()

        # The pending result was NOT destroyed by the refused regeneration.
        self.assertIsNotNone(self.page._pending_path)
        self.assertTrue(self.page.accept_button.isEnabled())

    def test_an_invalid_custom_size_with_a_reference_is_refused_before_any_engine_call(self):
        self._select(self._reference())
        self._choose_custom(512, 512)
        self.page.width_spinbox.setValue(513)

        self.page.prompt.setPlainText("a red fox")
        with patch("src.ui.pages.inference_page.QMessageBox.warning") as mock_warning:
            self.page.generate_button.click()
            mock_warning.assert_called_once()
            self.assertEqual(mock_warning.call_args.args[1], "Résolution invalide")

        self.generation_manager.generate.assert_not_called()

    def test_the_fields_are_not_validated_in_reference_size_mode(self):
        self._select(self._reference())
        self.page.width_spinbox.setValue(513)

        self._generate()

        self.generation_manager.generate.assert_called_once()

    # --- what is sent ---

    def test_reference_size_mode_sends_a_reference_plan(self):
        self._select(self._reference(width=941, height=1672))

        self._generate()

        plan = self._kwargs()["size_plan"]
        self.assertEqual(plan.size_mode, "reference")
        self.assertEqual(plan.aspect_mode, "")
        self.assertEqual((plan.output_width, plan.output_height), (936, 1672))
        self.assertEqual((plan.crop_left, plan.crop_right), (2, 3))

    def test_custom_choices_are_sent_in_the_plan(self):
        self._select(self._reference())
        self._choose_custom(832, 1216, "stretch")

        self._generate()

        plan = self._kwargs()["size_plan"]
        self.assertEqual(plan.size_mode, "custom")
        self.assertEqual(plan.aspect_mode, "stretch")
        self.assertEqual((plan.output_width, plan.output_height), (832, 1216))

    def test_without_a_reference_no_plan_is_sent(self):
        self._generate()

        self.assertNotIn("size_plan", self._kwargs())

    def test_the_plan_is_decided_at_the_click_not_re_read_from_the_widgets_later(self):
        self._select(self._reference(width=941, height=1672))
        started, release = threading.Event(), threading.Event()
        self.generation_manager.generate.side_effect = _controlled_generate(
            self.generated_path, started, release
        )

        self.page.prompt.setPlainText("a red fox")
        self.page.generate_button.click()
        self.assertTrue(_wait_until(started.is_set))
        sent_plan = self._kwargs()["size_plan"]
        self.page.width_spinbox.setValue(1024)
        self.page.aspect_combo.setCurrentIndex(1)

        release.set()
        _pump(1.0)

        self.assertEqual((sent_plan.output_width, sent_plan.output_height), (936, 1672))
        self.assertEqual(self.page._pending_result_metadata.requested_width, 936)

    def test_the_original_reference_file_is_never_modified_by_a_generation(self):
        path = self._reference()
        before = (Path(path).read_bytes(), Path(path).stat().st_mtime_ns)
        self._select(path)

        self._generate()
        self.page.accept_button.click()

        self.assertEqual((Path(path).read_bytes(), Path(path).stat().st_mtime_ns), before)
        self.assertEqual([p.name for p in self.reference_dir.iterdir()], ["ref.png"])

    # --- what is recorded: the file received, never the request ---

    def test_recorded_width_and_height_are_those_of_the_received_file(self):
        self._select(self._reference(width=941, height=1672))
        self._returns_image_of_size(936, 1672)

        self._generate()
        metadata = self._accepted_metadata()

        self.assertEqual((metadata.width, metadata.height), (936, 1672))
        self.assertEqual((metadata.requested_width, metadata.requested_height), (936, 1672))

    def test_a_received_size_different_from_the_request_is_recorded_as_received_and_shown(self):
        self._select(self._reference(width=941, height=1672))
        self._returns_image_of_size(941, 1672)

        self._generate()

        label = self.page.result_size_label.text()
        self.assertIn("Attention", label)
        self.assertIn("941 × 1672", label)
        self.assertIn("936 × 1672", label)
        metadata = self._accepted_metadata()
        self.assertEqual((metadata.width, metadata.height), (941, 1672))
        # The gap stays traceable: what was asked is recorded too.
        self.assertEqual((metadata.requested_width, metadata.requested_height), (936, 1672))
        self.assertEqual(self.page.result_size_label.text(), "")

    def test_a_received_size_equal_to_the_request_shows_no_warning(self):
        self._select(self._reference(width=941, height=1672))
        self._returns_image_of_size(936, 1672)

        self._generate()

        self.assertEqual(self.page.result_size_label.text(), "Taille obtenue : 936 × 1672 px.")

    def test_without_a_reference_the_received_size_is_recorded_too(self):
        self._returns_image_of_size(520, 512)

        self._generate()

        self.assertIn("Attention", self.page.result_size_label.text())
        metadata = self._accepted_metadata()
        self.assertEqual((metadata.width, metadata.height), (520, 512))
        self.assertEqual((metadata.requested_width, metadata.requested_height), (512, 512))
        self.assertEqual((metadata.size_mode, metadata.aspect_mode), ("", ""))

    def test_the_modes_are_recorded_for_the_reference_size_mode(self):
        self._select(self._reference())
        self._returns_image_of_size(936, 1672)

        self._generate()
        metadata = self._accepted_metadata()

        self.assertEqual((metadata.size_mode, metadata.aspect_mode), ("reference", ""))

    def test_the_modes_are_recorded_for_each_custom_proportion_choice(self):
        for aspect in ("crop", "stretch"):
            with self.subTest(aspect=aspect):
                self._select(self._reference(f"ref_{aspect}.png"))
                self._choose_custom(832, 1216, aspect)
                self._returns_image_of_size(832, 1216, name=f"result_{aspect}.png")

                self._generate()
                metadata = self._accepted_metadata()

                self.assertEqual((metadata.size_mode, metadata.aspect_mode), ("custom", aspect))
                self.assertEqual((metadata.width, metadata.height), (832, 1216))
                self.assertEqual((metadata.requested_width, metadata.requested_height), (832, 1216))

    def test_the_recorded_choices_survive_a_project_reload(self):
        self._select(self._reference())
        self._choose_custom(832, 1216, "stretch")
        self._returns_image_of_size(832, 1216)
        self._generate()
        self.page.accept_button.click()
        self.page.shutdown()

        reopened = WorkspaceManager(event_bus=EventBus())
        reopened.open(self.folder)
        metadata = reopened.current_workspace.images[0].generation_metadata

        self.assertEqual((metadata.size_mode, metadata.aspect_mode), ("custom", "stretch"))
        self.assertEqual((metadata.requested_width, metadata.requested_height), (832, 1216))
        self.assertEqual((metadata.width, metadata.height), (832, 1216))

    def test_the_result_size_line_is_cleared_on_reject(self):
        self._returns_image_of_size(512, 512)
        self._generate()
        self.assertNotEqual(self.page.result_size_label.text(), "")

        self.page.reject_button.click()

        self.assertEqual(self.page.result_size_label.text(), "")

    # --- a received file that cannot be read is not a successful generation ---

    def test_an_unreadable_received_file_is_an_error_never_a_pending_result(self):
        broken = self.outputs_dir / "broken_result.png"
        broken.write_bytes(b"not an image at all")
        self.generation_manager.generate.side_effect = None
        self.generation_manager.generate.return_value = str(broken)

        with patch("src.ui.pages.inference_page.QMessageBox.critical") as mock_critical:
            self._generate()
            mock_critical.assert_called_once()
            message = mock_critical.call_args.args[2]

        self.assertIn("illisible", message)
        self.assertIn(str(broken), message)
        self.assertIsNone(self.page._pending_path)
        self.assertIsNone(self.page._pending_result_metadata)
        self.assertFalse(self.page.accept_button.isEnabled())
        self.assertFalse(self.page.regenerate_button.isEnabled())
        self.assertTrue(self.page.generate_button.isEnabled())
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

    def test_an_unreadable_received_file_is_kept_untouched_for_diagnosis(self):
        broken = self.outputs_dir / "broken_result.png"
        broken.write_bytes(b"not an image at all")
        before = (broken.read_bytes(), broken.stat().st_mtime_ns)
        self.generation_manager.generate.side_effect = None
        self.generation_manager.generate.return_value = str(broken)

        with patch("src.ui.pages.inference_page.QMessageBox.critical"):
            self._generate()

        self.assertTrue(broken.exists())
        self.assertEqual((broken.read_bytes(), broken.stat().st_mtime_ns), before)
        self.assertEqual(sorted(p.name for p in self.outputs_dir.iterdir()), ["broken_result.png"])

    def test_after_an_unreadable_received_file_the_page_can_generate_again(self):
        broken = self.outputs_dir / "broken_result.png"
        broken.write_bytes(b"not an image at all")
        self.generation_manager.generate.side_effect = None
        self.generation_manager.generate.return_value = str(broken)
        with patch("src.ui.pages.inference_page.QMessageBox.critical"):
            self._generate()

        self._returns_image_of_size(512, 512)
        self._generate()

        self.assertIsNotNone(self.page._pending_path)
        self.assertTrue(self.page.accept_button.isEnabled())

    def test_an_unreadable_received_file_never_records_zero_by_zero(self):
        broken = self.outputs_dir / "broken_result.png"
        broken.write_bytes(b"not an image at all")
        self.generation_manager.generate.side_effect = None
        self.generation_manager.generate.return_value = str(broken)

        with patch("src.ui.pages.inference_page.QMessageBox.critical"):
            self._generate()
        self.page.accept_button.click()

        self.assertEqual(self.workspace_manager.current_workspace.images, [])


if __name__ == "__main__":
    unittest.main()
