"""
First dedicated Qt coverage for SettingsPage (Mission 025). Focused on
the checkpoint discovery/selection feature: the editable QComboBox
replacing the former free-text checkpoint field, the "Rafraîchir les
checkpoints" button querying a real ComfyUIEngine.list_checkpoints()
(entirely mocked here — no network access, no real ComfyUI instance),
and the manual-entry fallback that must always remain available. The
rest of SettingsPage's lifecycle (Workspace section, other Application
fields) is already covered by test_settings_roundtrip.py/
test_application_settings_roundtrip.py and is only touched here to
confirm refresh_checkpoints() never disturbs it.
"""

import json
import shutil
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QPushButton, QScrollArea

from src.core.event_bus import EventBus
from src.engines.ai_backend import AIBackendError, AIModelInfo
from src.engines.comfyui_engine import ComfyUIEngineError
from src.engines.forge_engine import ForgeEngineError
from src.infrastructure.storage.application_settings_storage import (
    ApplicationSettingsStorage,
    ApplicationSettingsStorageError,
)
from src.infrastructure.storage.workspace_storage import (
    WorkspaceStorage,
    WorkspaceStorageError,
)
from src.managers.application_settings_manager import ApplicationSettingsManager
from src.managers.lora_library_manager import LoRAExposureRootInspectionError
from src.managers.settings_manager import SettingsManager
from src.managers.workspace_manager import (
    WorkspaceManager,
    WORKSPACE_CREATED,
    WORKSPACE_OPENED,
    WORKSPACE_SAVED,
    WORKSPACE_CLOSED,
)
from src.ui.pages.settings_page import (
    CHECKPOINT_DISCOVERY_TIMEOUT,
    CONNECTION_TEST_TIMEOUT,
    LORA_DISCOVERY_TIMEOUT,
    OLLAMA_DISCOVERY_TIMEOUT,
    SettingsPage,
)

_app = QApplication.instance() or QApplication([])


class SettingsPageCheckpointDiscoveryTest(unittest.TestCase):

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

        event_bus = EventBus()
        workspace_manager = WorkspaceManager(event_bus=event_bus)
        self.settings_manager = SettingsManager(workspace_manager)
        self.application_settings_manager = ApplicationSettingsManager(
            storage_directory=Path(self.tmp_dir) / "AppSettings", event_bus=event_bus
        )
        self.page = SettingsPage(self.settings_manager, self.application_settings_manager)

    def _combo_items(self):
        combo = self.page.comfyui_checkpoint_name_edit
        return [combo.itemText(index) for index in range(combo.count())]

    def test_checkpoint_field_is_an_editable_combo_box(self):
        combo = self.page.comfyui_checkpoint_name_edit
        self.assertIsInstance(combo, QComboBox)
        self.assertTrue(combo.isEditable())

    def test_persisted_checkpoint_value_restored_on_load(self):
        # ApplicationSettings' own literal default (Mission 018),
        # displayed without requiring any discovery.
        self.assertEqual(
            self.page.comfyui_checkpoint_name_edit.currentText(),
            "v1-5-pruned-emaonly-fp16.safetensors",
        )

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_refresh_populates_combo_box_with_discovered_checkpoints(self, mock_engine_class):
        mock_engine_class.return_value.list_checkpoints.return_value = [
            "Juggernaut-XL_v9.safetensors",
            "v1-5-pruned-emaonly-fp16.safetensors",
        ]

        self.page.refresh_checkpoints_button.click()

        self.assertEqual(
            self._combo_items(),
            ["Juggernaut-XL_v9.safetensors", "v1-5-pruned-emaonly-fp16.safetensors"],
        )

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_refresh_preserves_currently_displayed_value_even_if_absent_from_discovered_list(
        self, mock_engine_class
    ):
        mock_engine_class.return_value.list_checkpoints.return_value = ["other.safetensors"]

        # A value the user already typed/kept, not present on the server.
        self.page.comfyui_checkpoint_name_edit.setCurrentText("my_custom_checkpoint.safetensors")

        self.page.refresh_checkpoints_button.click()

        self.assertEqual(self._combo_items(), ["other.safetensors"])
        self.assertEqual(
            self.page.comfyui_checkpoint_name_edit.currentText(), "my_custom_checkpoint.safetensors"
        )

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_selecting_a_discovered_checkpoint_then_save_persists_it(self, mock_engine_class):
        mock_engine_class.return_value.list_checkpoints.return_value = [
            "a.safetensors",
            "b.safetensors",
        ]
        self.page.refresh_checkpoints_button.click()

        self.page.comfyui_checkpoint_name_edit.setCurrentIndex(1)
        self.page.save_application_settings()

        self.assertEqual(
            self.application_settings_manager.settings.comfyui_checkpoint_name, "b.safetensors"
        )

    def test_manual_entry_then_save_persists_it(self):
        # No discovery attempted at all — pure free-text fallback, the
        # only option available for a remote/cloud ComfyUI instance.
        self.page.comfyui_checkpoint_name_edit.setCurrentText("manually_typed.safetensors")

        self.page.save_application_settings()

        self.assertEqual(
            self.application_settings_manager.settings.comfyui_checkpoint_name,
            "manually_typed.safetensors",
        )

    def test_reload_after_save_restores_persisted_value(self):
        self.page.comfyui_checkpoint_name_edit.setCurrentText("restored.safetensors")
        self.page.save_application_settings()

        self.page.update_application_settings()

        self.assertEqual(
            self.page.comfyui_checkpoint_name_edit.currentText(), "restored.safetensors"
        )

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_refresh_uses_the_currently_typed_url_not_necessarily_saved(self, mock_engine_class):
        mock_engine_class.return_value.list_checkpoints.return_value = []

        # Testing an address before ever saving it (Mission 025, section 7).
        self.page.comfyui_url_edit.setText("http://192.168.1.99:8188")

        self.page.refresh_checkpoints_button.click()

        mock_engine_class.assert_called_once_with(
            base_url="http://192.168.1.99:8188", timeout=CHECKPOINT_DISCOVERY_TIMEOUT
        )

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_refresh_uses_a_short_dedicated_timeout_not_the_generation_timeout(self, mock_engine_class):
        mock_engine_class.return_value.list_checkpoints.return_value = []

        self.page.refresh_checkpoints_button.click()

        used_timeout = mock_engine_class.call_args.kwargs["timeout"]
        self.assertEqual(used_timeout, CHECKPOINT_DISCOVERY_TIMEOUT)
        self.assertLess(used_timeout, 120.0)

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_refresh_with_unreachable_server_does_not_raise_and_settings_stays_usable(
        self, mock_engine_class
    ):
        mock_engine_class.return_value.list_checkpoints.side_effect = ComfyUIEngineError(
            "ComfyUI server unreachable"
        )

        # Must not raise/crash SettingsPage.
        self.page.refresh_checkpoints_button.click()

        self.assertIn("impossible", self.page.checkpoint_discovery_status_label.text().lower())

        # Manual entry and save remain fully available afterward.
        self.page.comfyui_checkpoint_name_edit.setCurrentText("fallback.safetensors")
        self.page.save_application_settings()
        self.assertEqual(
            self.application_settings_manager.settings.comfyui_checkpoint_name, "fallback.safetensors"
        )

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_refresh_with_zero_checkpoints_reports_status_without_error(self, mock_engine_class):
        mock_engine_class.return_value.list_checkpoints.return_value = []

        self.page.refresh_checkpoints_button.click()

        self.assertEqual(self._combo_items(), [])
        self.assertIn("aucun", self.page.checkpoint_discovery_status_label.text().lower())

    def test_refresh_checkpoints_button_exists(self):
        self.assertTrue(hasattr(self.page, "refresh_checkpoints_button"))
        self.assertEqual(self.page.refresh_checkpoints_button.text(), "Rafraîchir les checkpoints")

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_refresh_does_not_change_other_application_fields(self, mock_engine_class):
        mock_engine_class.return_value.list_checkpoints.return_value = ["a.safetensors"]

        self.page.python_path_edit.setText("C:/Python/python.exe")
        self.page.comfyui_path_edit.setText("C:/ComfyUI")
        self.page.onetrainer_path_edit.setText("C:/OneTrainer")
        url_before = self.page.comfyui_url_edit.text()

        self.page.refresh_checkpoints_button.click()

        self.assertEqual(self.page.python_path_edit.text(), "C:/Python/python.exe")
        self.assertEqual(self.page.comfyui_path_edit.text(), "C:/ComfyUI")
        self.assertEqual(self.page.onetrainer_path_edit.text(), "C:/OneTrainer")
        self.assertEqual(self.page.comfyui_url_edit.text(), url_before)

    def test_no_discovery_attempted_automatically_on_load(self):
        # Section 7 of MISSION_025.md: discovery only happens on an
        # explicit "Rafraîchir" click, never at SettingsPage construction.
        with patch("src.ui.pages.settings_page.ComfyUIEngine") as mock_engine_class:
            SettingsPage(self.settings_manager, self.application_settings_manager)
            mock_engine_class.assert_not_called()


class SettingsPageConnectionDiagnosticsTest(unittest.TestCase):
    """
    Mission 112: explicit "Tester la connexion" button + status label,
    one pair per engine (ComfyUI/Forge), entirely distinct from
    refresh_checkpoints()/refresh_loras() above (which only prove
    reachability as a side effect of checkpoint/LoRA discovery, and
    only exist for ComfyUI). Never touches a checkpoint/LoRA combo,
    never calls save_application_settings().
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

        event_bus = EventBus()
        workspace_manager = WorkspaceManager(event_bus=event_bus)
        self.settings_manager = SettingsManager(workspace_manager)
        self.application_settings_manager = ApplicationSettingsManager(
            storage_directory=Path(self.tmp_dir) / "AppSettings", event_bus=event_bus
        )
        self.page = SettingsPage(self.settings_manager, self.application_settings_manager)

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_comfyui_test_uses_the_currently_typed_url_not_necessarily_saved(
        self, mock_engine_class
    ):
        mock_engine_class.return_value.check_connection.return_value = True

        self.page.comfyui_url_edit.setText("http://192.168.1.99:8188")
        self.page.comfyui_test_connection_button.click()

        mock_engine_class.assert_called_once_with(
            base_url="http://192.168.1.99:8188", timeout=CONNECTION_TEST_TIMEOUT
        )

    @patch("src.ui.pages.settings_page.ForgeEngine")
    def test_forge_test_uses_the_currently_typed_url_not_necessarily_saved(
        self, mock_engine_class
    ):
        mock_engine_class.return_value.check_connection.return_value = True

        self.page.forge_url_edit.setText("http://192.168.1.99:7860")
        self.page.forge_test_connection_button.click()

        mock_engine_class.assert_called_once_with(
            base_url="http://192.168.1.99:7860", timeout=CONNECTION_TEST_TIMEOUT
        )

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_comfyui_success_shows_a_positive_status(self, mock_engine_class):
        mock_engine_class.return_value.check_connection.return_value = True

        self.page.comfyui_test_connection_button.click()

        self.assertIn(
            "disponible", self.page.comfyui_connection_status_label.text().lower()
        )

    @patch("src.ui.pages.settings_page.ForgeEngine")
    def test_forge_success_shows_a_positive_status(self, mock_engine_class):
        mock_engine_class.return_value.check_connection.return_value = True

        self.page.forge_test_connection_button.click()

        self.assertIn(
            "disponible", self.page.forge_connection_status_label.text().lower()
        )

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_comfyui_failure_shows_an_explicit_status_without_crashing(self, mock_engine_class):
        mock_engine_class.return_value.check_connection.side_effect = ComfyUIEngineError(
            "ComfyUI server unreachable at http://127.0.0.1:8188: Connection refused"
        )

        self.page.comfyui_test_connection_button.click()

        self.assertIn(
            "unreachable", self.page.comfyui_connection_status_label.text().lower()
        )

    def test_comfyui_expired_delay_is_shown_as_a_delay_not_as_an_unreachable_server(self):
        # The real ComfyUIEngine is used (only urlopen is replaced): the label
        # shows the engine's own message, so this proves what the user reads.
        self.page.comfyui_url_edit.setText("http://127.0.0.1:8188")

        with patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            self.page.comfyui_test_connection_button.click()

        text = self.page.comfyui_connection_status_label.text()
        self.assertIn("did not respond within 5 s for /object_info/CheckpointLoaderSimple", text)
        self.assertNotIn("unreachable", text)

    def test_comfyui_refused_connection_is_still_shown_as_unreachable(self):
        self.page.comfyui_url_edit.setText("http://127.0.0.1:8188")

        with patch(
            "urllib.request.urlopen",
            side_effect=urllib.error.URLError(ConnectionRefusedError(10061, "refused")),
        ):
            self.page.comfyui_test_connection_button.click()

        text = self.page.comfyui_connection_status_label.text()
        self.assertIn("ComfyUI server unreachable at http://127.0.0.1:8188", text)
        self.assertNotIn("did not respond", text)

    @patch("src.ui.pages.settings_page.ForgeEngine")
    def test_forge_failure_shows_an_explicit_status_without_crashing(self, mock_engine_class):
        mock_engine_class.return_value.check_connection.side_effect = ForgeEngineError(
            "Forge server unreachable at http://127.0.0.1:7860: Connection refused"
        )

        self.page.forge_test_connection_button.click()

        self.assertIn(
            "unreachable", self.page.forge_connection_status_label.text().lower()
        )

    def test_forge_structurally_invalid_url_shows_a_status_without_crashing(self):
        # Mission 156: unlike every other test in this class, ForgeEngine
        # is NOT mocked here — the real class, exercised end-to-end down
        # to the real _request_json(), is the only way to prove the fix
        # actually closes the gap a fully-mocked ForgeEngine could never
        # detect. An empty forge_url_edit makes urllib.request.Request()
        # itself raise ValueError before any socket is ever touched
        # (confirmed during this mission's own design audit) — no
        # mock_urlopen/network boundary is needed or used.
        self.page.forge_url_edit.setText("")

        self.page.forge_test_connection_button.click()

        status_text = self.page.forge_connection_status_label.text()
        self.assertIn("invalid", status_text.lower())

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_comfyui_test_never_saves_application_settings(self, mock_engine_class):
        mock_engine_class.return_value.check_connection.return_value = True
        original_url = self.application_settings_manager.settings.comfyui_url

        self.page.comfyui_url_edit.setText("http://not-yet-saved:8188")
        self.page.comfyui_test_connection_button.click()

        self.assertEqual(self.application_settings_manager.settings.comfyui_url, original_url)

    @patch("src.ui.pages.settings_page.ForgeEngine")
    def test_forge_test_never_saves_application_settings(self, mock_engine_class):
        mock_engine_class.return_value.check_connection.return_value = True
        original_url = self.application_settings_manager.settings.forge_url

        self.page.forge_url_edit.setText("http://not-yet-saved:7860")
        self.page.forge_test_connection_button.click()

        self.assertEqual(self.application_settings_manager.settings.forge_url, original_url)

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_editing_comfyui_url_invalidates_only_its_own_status(self, mock_engine_class):
        mock_engine_class.return_value.check_connection.return_value = True
        self.page.comfyui_test_connection_button.click()
        self.page.forge_connection_status_label.setText("Forge disponible.")

        # setText() (programmatic) never fires textEdited — only a real
        # keystroke does, simulated here the same way Qt itself would
        # dispatch it.
        self.page.comfyui_url_edit.textEdited.emit("http://changed:8188")

        self.assertEqual(
            self.page.comfyui_connection_status_label.text(), "Connexion non testée."
        )
        self.assertEqual(self.page.forge_connection_status_label.text(), "Forge disponible.")

    @patch("src.ui.pages.settings_page.ForgeEngine")
    def test_editing_forge_url_invalidates_only_its_own_status(self, mock_engine_class):
        mock_engine_class.return_value.check_connection.return_value = True
        self.page.forge_test_connection_button.click()
        self.page.comfyui_connection_status_label.setText("ComfyUI disponible.")

        self.page.forge_url_edit.textEdited.emit("http://changed:7860")

        self.assertEqual(
            self.page.forge_connection_status_label.text(), "Connexion non testée."
        )
        self.assertEqual(
            self.page.comfyui_connection_status_label.text(), "ComfyUI disponible."
        )

    def test_reloading_settings_via_setText_does_not_invalidate_status(self):
        # update_application_settings() (called at SettingsPage
        # construction and on every reload) sets comfyui_url_edit/
        # forge_url_edit via plain setText() — must never fire the
        # textEdited-driven invalidation, unlike a real user keystroke.
        self.page.comfyui_connection_status_label.setText("ComfyUI disponible.")
        self.page.forge_connection_status_label.setText("Forge disponible.")

        self.page.update_application_settings()

        self.assertEqual(
            self.page.comfyui_connection_status_label.text(), "ComfyUI disponible."
        )
        self.assertEqual(self.page.forge_connection_status_label.text(), "Forge disponible.")

    @patch("src.ui.pages.settings_page.ForgeEngine")
    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_testing_one_engine_never_touches_the_other_engines_status(
        self, mock_comfyui_class, mock_forge_class
    ):
        mock_comfyui_class.return_value.check_connection.return_value = True

        self.page.comfyui_test_connection_button.click()

        self.assertEqual(self.page.forge_connection_status_label.text(), "Connexion non testée.")
        mock_forge_class.assert_not_called()

    def test_connection_status_labels_start_neutral(self):
        self.assertEqual(
            self.page.comfyui_connection_status_label.text(), "Connexion non testée."
        )
        self.assertEqual(self.page.forge_connection_status_label.text(), "Connexion non testée.")


class _FakeUrlopenResponse:
    """Minimal stand-in for the object urllib.request.urlopen() returns."""

    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def read(self):
        return self._body


class SettingsPageConnectionDiagnosticsRealEngineSmokeTest(unittest.TestCase):
    """
    Mission 112 smoke: unlike SettingsPageConnectionDiagnosticsTest above
    (which mocks the whole ComfyUIEngine/ForgeEngine class to prove
    SettingsPage's own wiring), this exercises the real
    ComfyUIEngine/ForgeEngine classes end-to-end from a real button
    click on a real SettingsPage widget, mocking only the actual network
    boundary (urllib.request.urlopen) — the same boundary
    test_comfyui_engine.py/test_forge_engine.py mock for the Engines'
    own tests. Proves the real check_connection() implementation and
    SettingsPage's real message-building work together, not just that a
    mock was called with the right arguments.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

        event_bus = EventBus()
        workspace_manager = WorkspaceManager(event_bus=event_bus)
        self.settings_manager = SettingsManager(workspace_manager)
        self.application_settings_manager = ApplicationSettingsManager(
            storage_directory=Path(self.tmp_dir) / "AppSettings", event_bus=event_bus
        )
        self.page = SettingsPage(self.settings_manager, self.application_settings_manager)

    @patch("urllib.request.urlopen")
    def test_real_comfyui_engine_reports_available_on_a_genuine_object_info_response(
        self, mock_urlopen
    ):
        mock_urlopen.return_value = _FakeUrlopenResponse(
            json.dumps(
                {
                    "CheckpointLoaderSimple": {
                        "input": {"required": {"ckpt_name": [[], {}]}},
                    }
                }
            ).encode("utf-8")
        )

        self.page.comfyui_url_edit.setText("http://127.0.0.1:8188")
        self.page.comfyui_test_connection_button.click()

        self.assertEqual(self.page.comfyui_connection_status_label.text(), "ComfyUI disponible.")
        sent_request = mock_urlopen.call_args[0][0]
        self.assertTrue(sent_request.full_url.endswith("/object_info/CheckpointLoaderSimple"))

    @patch("urllib.request.urlopen")
    def test_real_comfyui_engine_reports_the_real_error_when_unreachable(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")

        self.page.comfyui_url_edit.setText("http://127.0.0.1:9999")
        self.page.comfyui_test_connection_button.click()

        status_text = self.page.comfyui_connection_status_label.text()
        self.assertIn("unreachable", status_text.lower())
        self.assertIn("127.0.0.1:9999", status_text)

    @patch("urllib.request.urlopen")
    def test_real_forge_engine_reports_available_on_a_genuine_sd_models_response(
        self, mock_urlopen
    ):
        mock_urlopen.return_value = _FakeUrlopenResponse(json.dumps([]).encode("utf-8"))

        self.page.forge_url_edit.setText("http://127.0.0.1:7860")
        self.page.forge_test_connection_button.click()

        self.assertEqual(self.page.forge_connection_status_label.text(), "Forge disponible.")
        sent_request = mock_urlopen.call_args[0][0]
        self.assertTrue(sent_request.full_url.endswith("/sdapi/v1/sd-models"))

    @patch("urllib.request.urlopen")
    def test_real_forge_engine_reports_the_real_error_when_unreachable(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")

        self.page.forge_url_edit.setText("http://127.0.0.1:9998")
        self.page.forge_test_connection_button.click()

        status_text = self.page.forge_connection_status_label.text()
        self.assertIn("unreachable", status_text.lower())
        self.assertIn("127.0.0.1:9998", status_text)


class SettingsPageLoraDiscoveryTest(unittest.TestCase):
    """
    Mission 059: same discovery/selection pattern as
    SettingsPageCheckpointDiscoveryTest above, reproduced for the LoRA
    field — the editable QComboBox, the "Rafraîchir les LoRA" button
    querying a mocked ComfyUIEngine.list_loras(), and the manual-entry
    fallback that must always remain available. A configured value that
    becomes absent from a fresh discovery is never silently replaced —
    the whole point of this discovery mechanism (see
    test_refresh_preserves_currently_displayed_value_even_if_absent_
    from_discovered_list below).
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

        event_bus = EventBus()
        workspace_manager = WorkspaceManager(event_bus=event_bus)
        self.settings_manager = SettingsManager(workspace_manager)
        self.application_settings_manager = ApplicationSettingsManager(
            storage_directory=Path(self.tmp_dir) / "AppSettings", event_bus=event_bus
        )
        self.page = SettingsPage(self.settings_manager, self.application_settings_manager)

    def _combo_items(self):
        combo = self.page.comfyui_lora_name_edit
        return [combo.itemText(index) for index in range(combo.count())]

    def test_lora_field_is_an_editable_combo_box(self):
        combo = self.page.comfyui_lora_name_edit
        self.assertIsInstance(combo, QComboBox)
        self.assertTrue(combo.isEditable())

    def test_persisted_lora_value_restored_on_load(self):
        # ApplicationSettings' own literal default (Mission 059) — ""
        # honestly means "no LoRA configured", unlike the checkpoint's
        # own non-empty default.
        self.assertEqual(self.page.comfyui_lora_name_edit.currentText(), "")
        self.assertEqual(self.page.comfyui_lora_strength_edit.value(), 1.0)

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_refresh_populates_combo_box_with_discovered_loras(self, mock_engine_class):
        mock_engine_class.return_value.list_loras.return_value = [
            "style_a.safetensors",
            "style_b.safetensors",
        ]

        self.page.refresh_loras_button.click()

        self.assertEqual(self._combo_items(), ["style_a.safetensors", "style_b.safetensors"])

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_refresh_preserves_currently_displayed_value_even_if_absent_from_discovered_list(
        self, mock_engine_class
    ):
        mock_engine_class.return_value.list_loras.return_value = ["other.safetensors"]

        # A value the user already configured/saved, no longer present
        # on the server (deleted/moved/renamed) — must never be silently
        # replaced by whatever the fresh discovery returns.
        self.page.comfyui_lora_name_edit.setCurrentText("my_missing_lora.safetensors")

        self.page.refresh_loras_button.click()

        self.assertEqual(self._combo_items(), ["other.safetensors"])
        self.assertEqual(
            self.page.comfyui_lora_name_edit.currentText(), "my_missing_lora.safetensors"
        )

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_selecting_a_discovered_lora_then_save_persists_it(self, mock_engine_class):
        mock_engine_class.return_value.list_loras.return_value = ["a.safetensors", "b.safetensors"]
        self.page.refresh_loras_button.click()

        self.page.comfyui_lora_name_edit.setCurrentIndex(1)
        self.page.comfyui_lora_strength_edit.setValue(0.5)
        self.page.save_application_settings()

        self.assertEqual(
            self.application_settings_manager.settings.comfyui_lora_name, "b.safetensors"
        )
        self.assertEqual(self.application_settings_manager.settings.comfyui_lora_strength, 0.5)

    def test_manual_entry_then_save_persists_it(self):
        self.page.comfyui_lora_name_edit.setCurrentText("manually_typed.safetensors")

        self.page.save_application_settings()

        self.assertEqual(
            self.application_settings_manager.settings.comfyui_lora_name,
            "manually_typed.safetensors",
        )

    def test_reload_after_save_restores_persisted_value(self):
        self.page.comfyui_lora_name_edit.setCurrentText("restored.safetensors")
        self.page.comfyui_lora_strength_edit.setValue(0.8)
        self.page.save_application_settings()

        self.page.update_application_settings()

        self.assertEqual(
            self.page.comfyui_lora_name_edit.currentText(), "restored.safetensors"
        )
        self.assertEqual(self.page.comfyui_lora_strength_edit.value(), 0.8)

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_refresh_uses_the_currently_typed_url_not_necessarily_saved(self, mock_engine_class):
        mock_engine_class.return_value.list_loras.return_value = []

        self.page.comfyui_url_edit.setText("http://192.168.1.99:8188")

        self.page.refresh_loras_button.click()

        mock_engine_class.assert_called_once_with(
            base_url="http://192.168.1.99:8188", timeout=LORA_DISCOVERY_TIMEOUT
        )

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_refresh_uses_a_short_dedicated_timeout_not_the_generation_timeout(self, mock_engine_class):
        mock_engine_class.return_value.list_loras.return_value = []

        self.page.refresh_loras_button.click()

        used_timeout = mock_engine_class.call_args.kwargs["timeout"]
        self.assertEqual(used_timeout, LORA_DISCOVERY_TIMEOUT)
        self.assertLess(used_timeout, 120.0)

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_refresh_with_unreachable_server_does_not_raise_and_settings_stays_usable(
        self, mock_engine_class
    ):
        mock_engine_class.return_value.list_loras.side_effect = ComfyUIEngineError(
            "ComfyUI server unreachable"
        )

        # Must not raise/crash SettingsPage.
        self.page.refresh_loras_button.click()

        self.assertIn("impossible", self.page.lora_discovery_status_label.text().lower())

        # Manual entry and save remain fully available afterward — the
        # previously configured value is never silently swapped for
        # anything else.
        self.page.comfyui_lora_name_edit.setCurrentText("fallback.safetensors")
        self.page.save_application_settings()
        self.assertEqual(
            self.application_settings_manager.settings.comfyui_lora_name, "fallback.safetensors"
        )

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_refresh_with_zero_loras_reports_status_without_error(self, mock_engine_class):
        mock_engine_class.return_value.list_loras.return_value = []

        self.page.refresh_loras_button.click()

        self.assertEqual(self._combo_items(), [])
        self.assertIn("aucun", self.page.lora_discovery_status_label.text().lower())

    def test_refresh_loras_button_exists(self):
        self.assertTrue(hasattr(self.page, "refresh_loras_button"))
        self.assertEqual(self.page.refresh_loras_button.text(), "Rafraîchir les LoRA")

    @patch("src.ui.pages.settings_page.ComfyUIEngine")
    def test_refresh_does_not_change_other_application_fields(self, mock_engine_class):
        mock_engine_class.return_value.list_loras.return_value = ["a.safetensors"]

        self.page.python_path_edit.setText("C:/Python/python.exe")
        self.page.comfyui_checkpoint_name_edit.setCurrentText("some_checkpoint.safetensors")
        checkpoint_before = self.page.comfyui_checkpoint_name_edit.currentText()

        self.page.refresh_loras_button.click()

        self.assertEqual(self.page.python_path_edit.text(), "C:/Python/python.exe")
        self.assertEqual(
            self.page.comfyui_checkpoint_name_edit.currentText(), checkpoint_before
        )

    def test_no_discovery_attempted_automatically_on_load(self):
        # Same discipline as checkpoint/Ollama discovery: only an
        # explicit "Rafraîchir" click ever constructs an engine.
        with patch("src.ui.pages.settings_page.ComfyUIEngine") as mock_engine_class:
            SettingsPage(self.settings_manager, self.application_settings_manager)
            mock_engine_class.assert_not_called()


class SettingsPageOllamaDiscoveryTest(unittest.TestCase):
    """
    Mission 030: same discovery/selection pattern as
    SettingsPageCheckpointDiscoveryTest above, reproduced for the
    Ollama model field — the editable QComboBox, the "Rafraîchir les
    modèles" button querying a mocked OllamaEngine.list_models(), and
    the manual-entry fallback that must always remain available.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

        event_bus = EventBus()
        workspace_manager = WorkspaceManager(event_bus=event_bus)
        self.settings_manager = SettingsManager(workspace_manager)
        self.application_settings_manager = ApplicationSettingsManager(
            storage_directory=Path(self.tmp_dir) / "AppSettings", event_bus=event_bus
        )
        self.page = SettingsPage(self.settings_manager, self.application_settings_manager)

    def _combo_items(self):
        combo = self.page.ollama_model_name_edit
        return [combo.itemText(index) for index in range(combo.count())]

    def test_ollama_model_field_is_an_editable_combo_box(self):
        combo = self.page.ollama_model_name_edit
        self.assertIsInstance(combo, QComboBox)
        self.assertTrue(combo.isEditable())

    def test_persisted_ollama_fields_restored_on_load(self):
        # ApplicationSettings' own literal default (Mission 030),
        # displayed without requiring any discovery.
        self.assertEqual(self.page.ollama_url_edit.text(), "http://127.0.0.1:11434")
        self.assertEqual(self.page.ollama_path_edit.text(), "")
        self.assertEqual(self.page.ollama_model_name_edit.currentText(), "")

    @patch("src.ui.pages.settings_page.OllamaEngine")
    def test_refresh_populates_combo_box_with_discovered_models(self, mock_engine_class):
        mock_engine_class.return_value.list_models.return_value = [
            AIModelInfo(name="llama3.2:latest"),
            AIModelInfo(name="mistral:latest"),
        ]

        self.page.refresh_ollama_models_button.click()

        self.assertEqual(self._combo_items(), ["llama3.2:latest", "mistral:latest"])

    @patch("src.ui.pages.settings_page.OllamaEngine")
    def test_refresh_preserves_currently_displayed_value_even_if_absent_from_discovered_list(
        self, mock_engine_class
    ):
        mock_engine_class.return_value.list_models.return_value = [AIModelInfo(name="other:latest")]

        # A value the user already typed/kept, not present on the server.
        self.page.ollama_model_name_edit.setCurrentText("my_custom_model:latest")

        self.page.refresh_ollama_models_button.click()

        self.assertEqual(self._combo_items(), ["other:latest"])
        self.assertEqual(
            self.page.ollama_model_name_edit.currentText(), "my_custom_model:latest"
        )

    @patch("src.ui.pages.settings_page.OllamaEngine")
    def test_selecting_a_discovered_model_then_save_persists_it(self, mock_engine_class):
        mock_engine_class.return_value.list_models.return_value = [
            AIModelInfo(name="a:latest"),
            AIModelInfo(name="b:latest"),
        ]
        self.page.refresh_ollama_models_button.click()

        self.page.ollama_model_name_edit.setCurrentIndex(1)
        self.page.save_application_settings()

        self.assertEqual(
            self.application_settings_manager.settings.ollama_model_name, "b:latest"
        )

    def test_manual_entry_then_save_persists_it(self):
        # No discovery attempted at all — pure free-text fallback, the
        # only option available for a remote/network Ollama instance.
        self.page.ollama_model_name_edit.setCurrentText("manually_typed:latest")

        self.page.save_application_settings()

        self.assertEqual(
            self.application_settings_manager.settings.ollama_model_name,
            "manually_typed:latest",
        )

    def test_reload_after_save_restores_persisted_value(self):
        self.page.ollama_url_edit.setText("http://192.168.1.50:11434")
        self.page.ollama_path_edit.setText("C:/Ollama")
        self.page.ollama_model_name_edit.setCurrentText("restored:latest")
        self.page.save_application_settings()

        self.page.update_application_settings()

        self.assertEqual(self.page.ollama_url_edit.text(), "http://192.168.1.50:11434")
        self.assertEqual(self.page.ollama_path_edit.text(), "C:/Ollama")
        self.assertEqual(self.page.ollama_model_name_edit.currentText(), "restored:latest")

    @patch("src.ui.pages.settings_page.OllamaEngine")
    def test_refresh_uses_the_currently_typed_url_not_necessarily_saved(self, mock_engine_class):
        mock_engine_class.return_value.list_models.return_value = []

        # Testing an address before ever saving it (mirrors Mission 025).
        self.page.ollama_url_edit.setText("http://192.168.1.99:11434")

        self.page.refresh_ollama_models_button.click()

        mock_engine_class.assert_called_once_with(
            base_url="http://192.168.1.99:11434", timeout=OLLAMA_DISCOVERY_TIMEOUT
        )

    @patch("src.ui.pages.settings_page.OllamaEngine")
    def test_refresh_uses_a_short_dedicated_timeout_not_the_generation_timeout(self, mock_engine_class):
        mock_engine_class.return_value.list_models.return_value = []

        self.page.refresh_ollama_models_button.click()

        used_timeout = mock_engine_class.call_args.kwargs["timeout"]
        self.assertEqual(used_timeout, OLLAMA_DISCOVERY_TIMEOUT)
        self.assertLess(used_timeout, 120.0)

    @patch("src.ui.pages.settings_page.OllamaEngine")
    def test_refresh_with_unreachable_server_does_not_raise_and_settings_stays_usable(
        self, mock_engine_class
    ):
        mock_engine_class.return_value.list_models.side_effect = AIBackendError(
            "Ollama server unreachable"
        )

        # Must not raise/crash SettingsPage.
        self.page.refresh_ollama_models_button.click()

        self.assertIn("impossible", self.page.ollama_discovery_status_label.text().lower())

        # Manual entry and save remain fully available afterward.
        self.page.ollama_model_name_edit.setCurrentText("fallback:latest")
        self.page.save_application_settings()
        self.assertEqual(
            self.application_settings_manager.settings.ollama_model_name, "fallback:latest"
        )

    @patch("src.ui.pages.settings_page.OllamaEngine")
    def test_refresh_with_zero_models_reports_status_without_error(self, mock_engine_class):
        mock_engine_class.return_value.list_models.return_value = []

        self.page.refresh_ollama_models_button.click()

        self.assertEqual(self._combo_items(), [])
        self.assertIn("aucun", self.page.ollama_discovery_status_label.text().lower())

    def test_refresh_ollama_models_button_exists(self):
        self.assertTrue(hasattr(self.page, "refresh_ollama_models_button"))
        self.assertEqual(self.page.refresh_ollama_models_button.text(), "Rafraîchir les modèles")

    @patch("src.ui.pages.settings_page.OllamaEngine")
    def test_refresh_does_not_change_other_application_fields(self, mock_engine_class):
        mock_engine_class.return_value.list_models.return_value = [AIModelInfo(name="a:latest")]

        self.page.python_path_edit.setText("C:/Python/python.exe")
        self.page.comfyui_path_edit.setText("C:/ComfyUI")
        self.page.comfyui_url_edit.setText("http://127.0.0.1:8000")
        ollama_url_before = self.page.ollama_url_edit.text()
        ollama_path_before = self.page.ollama_path_edit.text()

        self.page.refresh_ollama_models_button.click()

        self.assertEqual(self.page.python_path_edit.text(), "C:/Python/python.exe")
        self.assertEqual(self.page.comfyui_path_edit.text(), "C:/ComfyUI")
        self.assertEqual(self.page.comfyui_url_edit.text(), "http://127.0.0.1:8000")
        self.assertEqual(self.page.ollama_url_edit.text(), ollama_url_before)
        self.assertEqual(self.page.ollama_path_edit.text(), ollama_path_before)

    def test_no_discovery_attempted_automatically_on_load(self):
        # Same discipline as ComfyUI checkpoint discovery: only an
        # explicit "Rafraîchir" click ever constructs an engine.
        with patch("src.ui.pages.settings_page.OllamaEngine") as mock_engine_class:
            SettingsPage(self.settings_manager, self.application_settings_manager)
            mock_engine_class.assert_not_called()


class SettingsPageSizeHintRegressionTest(unittest.TestCase):
    """
    Mission 059: SettingsPage.sizeHint() must never balloon past a
    normal desktop screen width — QStackedWidget aggregates the max
    sizeHint()/minimumSizeHint() across every page (visible or not),
    so an oversized SettingsPage silently inflates MainWindow's own
    minimumSizeHint() even while Dashboard is the page actually shown
    at launch. Measured regression before the fix: SettingsPage's
    unwrapped application_hint QLabel grew from 974px to 1982px wide
    once M059 appended its LoRA-compatibility sentence, taking
    SettingsPage.sizeHint() from (996, 596) to (2004, 704) and
    MainWindow.minimumSizeHint() from (2225, 769) to a size exceeding
    even a 1920px-wide screen. Fixed by application_hint.setWordWrap(True).
    900px is a generous bound — comfortably above the pre-M059 width
    (996 total page width, ~974 of it the label) and comfortably below
    any common screen width, so this only fails on a real regression,
    not on ordinary UI growth.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

        event_bus = EventBus()
        workspace_manager = WorkspaceManager(event_bus=event_bus)
        settings_manager = SettingsManager(workspace_manager)
        application_settings_manager = ApplicationSettingsManager(
            storage_directory=Path(self.tmp_dir) / "AppSettings", event_bus=event_bus
        )
        self.page = SettingsPage(settings_manager, application_settings_manager)

    def test_settings_page_size_hint_width_stays_within_a_normal_screen(self):
        self.assertLess(self.page.sizeHint().width(), 900)
        self.assertLess(self.page.minimumSizeHint().width(), 900)


class SettingsPageScrollableContentTest(unittest.TestCase):
    """
    Mini-correctif hors périmètre Mission 115 : le contenu réel de
    SettingsPage (accumulé sur de nombreuses missions) dépasse désormais
    la hauteur d'une fenêtre normale — sans QScrollArea, des contrôles
    ajoutés en fin de page (dont application_save_button lui-même,
    ajouté après « Rafraîchir les modèles ») deviennent physiquement
    inatteignables, empêchant toute sauvegarde de la section Application.
    Ce comportement a été observé réellement par l'architecte (capture
    d'écran) avant ce correctif.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

        event_bus = EventBus()
        workspace_manager = WorkspaceManager(event_bus=event_bus)
        settings_manager = SettingsManager(workspace_manager)
        application_settings_manager = ApplicationSettingsManager(
            storage_directory=Path(self.tmp_dir) / "AppSettings", event_bus=event_bus
        )
        self.page = SettingsPage(settings_manager, application_settings_manager)

    def test_page_content_is_wrapped_in_a_resizable_scroll_area(self):
        scroll_areas = self.page.findChildren(QScrollArea)
        self.assertEqual(len(scroll_areas), 1)
        self.assertTrue(scroll_areas[0].widgetResizable())

    def test_application_save_button_is_reachable_inside_the_scroll_area(self):
        scroll_area = self.page.findChildren(QScrollArea)[0]
        scrolled_widget = scroll_area.widget()
        self.assertIsNotNone(scrolled_widget)
        # application_save_button must be a real descendant of the
        # scrolled content, not of SettingsPage's own top-level (fixed,
        # non-scrolling) layout — otherwise it would still be clipped.
        self.assertIn(self.page.application_save_button, scrolled_widget.findChildren(QPushButton))

    def test_saving_application_settings_through_the_scroll_area_still_works(self):
        # Mission 115 regression guard: this mini-correctif must never
        # change save_application_settings()'s own behavior — only make
        # the button (and everything else) reachable.
        self.page.comfyui_install_path_edit.setText("C:/fake/comfyui-install")
        self.page.application_save_button.click()

        self.assertEqual(
            self.page.application_settings_manager.settings.comfyui_install_path,
            "C:/fake/comfyui-install",
        )


class SettingsPageSaveErrorTest(unittest.TestCase):
    """
    Mission 055: a real write failure (permissions, disk full) must
    surface as a graceful QMessageBox.critical(...), never as an
    unhandled exception reaching the Qt event loop — mirroring the
    WorkspaceManagerError handling already used four times in
    main_window.py. Both save paths (Workspace Settings via
    SettingsManager -> WorkspaceManager.save(), Application Settings
    via ApplicationSettingsManager.update()) are covered.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.settings_manager = SettingsManager(self.workspace_manager)
        self.application_settings_manager = ApplicationSettingsManager(
            storage_directory=Path(self.tmp_dir) / "AppSettings", event_bus=self.event_bus
        )
        self.page = SettingsPage(self.settings_manager, self.application_settings_manager)

        # Mission 078: update_settings() only carries WORKSPACE_SAVED (and
        # WORKSPACE_RENAMED) — WORKSPACE_CREATED/OPENED/CLOSED are a
        # genuine context change, handled exclusively by
        # reset_for_context_change(), which enables/disables the fields.
        self.event_bus.subscribe(WORKSPACE_SAVED, self.page.update_settings)
        for event_name in (WORKSPACE_CREATED, WORKSPACE_OPENED, WORKSPACE_CLOSED):
            self.event_bus.subscribe(event_name, self.page.reset_for_context_change)

        self.workspace_manager.create(Path(self.tmp_dir) / "Project")

    @patch("src.ui.pages.settings_page.QMessageBox")
    @patch.object(ApplicationSettingsStorage, "save", side_effect=ApplicationSettingsStorageError("disk full"))
    def test_application_settings_save_failure_shows_error_and_does_not_raise(
        self, mock_save, mock_message_box
    ):
        self.page.comfyui_path_edit.setText("C:/ComfyUI")

        # Must not raise — the exception is caught inside the method.
        self.page.save_application_settings()

        mock_message_box.critical.assert_called_once_with(
            self.page, "Erreur", "disk full"
        )

    @patch("src.ui.pages.settings_page.QMessageBox")
    @patch.object(ApplicationSettingsStorage, "save", side_effect=ApplicationSettingsStorageError("disk full"))
    def test_application_settings_save_failure_leaves_settings_unchanged(
        self, mock_save, mock_message_box
    ):
        before = self.application_settings_manager.settings.comfyui_path

        self.page.comfyui_path_edit.setText("C:/NewComfyUI")
        self.page.save_application_settings()

        # ApplicationSettingsManager.update() only reassigns self._settings
        # after a successful save() — a failed save leaves it untouched.
        self.assertEqual(self.application_settings_manager.settings.comfyui_path, before)

    def test_application_settings_widgets_resync_to_manager_after_storage_failure(self):
        # Mission 154: a genuine prior value must already be persisted —
        # reverting to "" would be indistinguishable from the widget
        # simply never having been touched, so this proves a real resync.
        self.page.comfyui_path_edit.setText("C:/RealComfyUI")
        self.page.save_application_settings()
        self.assertEqual(
            self.application_settings_manager.settings.comfyui_path, "C:/RealComfyUI"
        )

        with patch("src.ui.pages.settings_page.QMessageBox") as mock_message_box, patch.object(
            ApplicationSettingsStorage, "save", side_effect=ApplicationSettingsStorageError("disk full")
        ):
            self.page.comfyui_path_edit.setText("C:/Rejected")
            self.page.save_application_settings()
            mock_message_box.critical.assert_called_once_with(
                self.page, "Erreur", "disk full"
            )

        # The Manager stayed on the real persisted value ...
        self.assertEqual(
            self.application_settings_manager.settings.comfyui_path, "C:/RealComfyUI"
        )
        # ... and Mission 154: the widget is now resynced to match it,
        # not left displaying the rejected, never-persisted input.
        self.assertEqual(self.page.comfyui_path_edit.text(), "C:/RealComfyUI")

    def test_application_settings_widgets_resync_after_a_real_low_level_storage_failure(self):
        # Mission 162: proves the fix end-to-end through the real
        # ApplicationSettingsStorage.save() (rather than mocking
        # Storage.save() itself, as the test above already does) — a
        # genuine OSError from tempfile.mkstemp() must now be translated
        # into ApplicationSettingsStorageError, letting SettingsPage's
        # pre-existing Mission 154 resync handler (never modified by
        # this mission) run exactly as it already does for the
        # wrapped-exception case, with no raw OSError ever reaching the
        # Qt slot.
        self.page.comfyui_path_edit.setText("C:/RealComfyUI")
        self.page.save_application_settings()

        with patch("src.ui.pages.settings_page.QMessageBox") as mock_message_box, patch(
            "tempfile.mkstemp", side_effect=OSError("too many open files")
        ):
            self.page.comfyui_path_edit.setText("C:/Rejected")
            self.page.save_application_settings()
            mock_message_box.critical.assert_called_once()

        self.assertEqual(
            self.application_settings_manager.settings.comfyui_path, "C:/RealComfyUI"
        )
        self.assertEqual(self.page.comfyui_path_edit.text(), "C:/RealComfyUI")

    def test_application_settings_page_reusable_for_real_save_after_failure(self):
        with patch("src.ui.pages.settings_page.QMessageBox"), patch.object(
            ApplicationSettingsStorage, "save", side_effect=ApplicationSettingsStorageError("disk full")
        ):
            self.page.comfyui_path_edit.setText("C:/Failed")
            self.page.save_application_settings()

        # The mocked failure is gone — a real save now succeeds, proving
        # the button/fields stayed fully usable after the earlier error.
        self.page.comfyui_path_edit.setText("C:/Real")
        self.page.save_application_settings()

        self.assertEqual(self.application_settings_manager.settings.comfyui_path, "C:/Real")

    # --- Mission 152: LoRAExposureRootInspectionError ---
    #
    # ApplicationSettingsManager.update() itself is mocked to raise
    # directly (same approach as ApplicationSettingsStorageError above)
    # rather than reproducing a real LoRALibraryManager/hardlink/
    # os.scandir failure chain here — LoRALibraryManager's own inspection
    # contract is exercised by LoRALibraryManagerHasAnyExposureTest/
    # ApplicationSettingsExposureRootLockTest (test_lora_library_
    # roundtrip.py); this class covers only SettingsPage's own
    # responsibility (catch, dialog, resync, no extra persistence).

    @patch("src.ui.pages.settings_page.QMessageBox")
    @patch.object(
        ApplicationSettingsManager,
        "update",
        side_effect=LoRAExposureRootInspectionError(
            "Impossible de vérifier de manière fiable si le chemin d'exposition "
            "existant contient encore une exposition."
        ),
    )
    def test_exposure_inspection_error_shows_error_and_does_not_raise(
        self, mock_update, mock_message_box
    ):
        self.page.comfyui_lora_expose_path_edit.setText("C:/NewExposeRoot")

        # Must not raise — the exception is caught inside the method.
        self.page.save_application_settings()

        mock_message_box.critical.assert_called_once_with(
            self.page,
            "Erreur",
            "Impossible de vérifier de manière fiable si le chemin d'exposition "
            "existant contient encore une exposition.",
        )

    @patch("src.ui.pages.settings_page.QMessageBox")
    @patch.object(
        ApplicationSettingsManager,
        "update",
        side_effect=LoRAExposureRootInspectionError("inspection impossible"),
    )
    def test_exposure_inspection_error_resynchronizes_the_field(
        self, mock_update, mock_message_box
    ):
        before = self.application_settings_manager.settings.comfyui_lora_expose_path
        self.page.comfyui_lora_expose_path_edit.setText("C:/RejectedRoot")

        self.page.save_application_settings()

        # Mirrors the resync already proven for LoRALibraryPathLockedError/
        # LoRAExposureRootLockedError: the field must never keep showing
        # the rejected value after a refused save.
        self.assertEqual(self.page.comfyui_lora_expose_path_edit.text(), before)

    @patch("src.ui.pages.settings_page.QMessageBox")
    @patch.object(
        ApplicationSettingsManager,
        "update",
        side_effect=LoRAExposureRootInspectionError("inspection impossible"),
    )
    def test_exposure_inspection_error_does_not_persist_the_new_value(
        self, mock_update, mock_message_box
    ):
        before = self.application_settings_manager.settings.comfyui_lora_expose_path
        self.page.comfyui_lora_expose_path_edit.setText("C:/RejectedRoot")

        self.page.save_application_settings()

        self.assertEqual(
            self.application_settings_manager.settings.comfyui_lora_expose_path, before
        )

    def test_exposure_inspection_error_page_reusable_for_real_save_after_failure(self):
        with patch("src.ui.pages.settings_page.QMessageBox"), patch.object(
            ApplicationSettingsManager,
            "update",
            side_effect=LoRAExposureRootInspectionError("inspection impossible"),
        ):
            self.page.comfyui_lora_expose_path_edit.setText("C:/Rejected")
            self.page.save_application_settings()

        # The mocked failure is gone — a real save now succeeds, proving
        # the button/fields stayed fully usable after the earlier error.
        self.page.comfyui_lora_expose_path_edit.setText("C:/RealExposeRoot")
        self.page.save_application_settings()

        self.assertEqual(
            self.application_settings_manager.settings.comfyui_lora_expose_path,
            "C:/RealExposeRoot",
        )

    @patch("src.ui.pages.settings_page.QMessageBox")
    @patch.object(WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full"))
    def test_workspace_settings_save_failure_shows_error_and_does_not_raise(
        self, mock_save, mock_message_box
    ):
        self.page.theme_edit.setText("dark")

        # Must not raise — WorkspaceManager.save() wraps WorkspaceStorageError
        # into WorkspaceManagerError, caught inside save_settings().
        self.page.save_settings()

        self.assertEqual(mock_message_box.critical.call_count, 1)
        args = mock_message_box.critical.call_args.args
        self.assertEqual(args[0], self.page)
        self.assertEqual(args[1], "Erreur")
        self.assertIn("disk full", args[2])

    def test_workspace_settings_page_reusable_for_real_save_after_failure(self):
        with patch("src.ui.pages.settings_page.QMessageBox"), patch.object(
            WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")
        ):
            self.page.theme_edit.setText("dark")
            self.page.save_settings()

        # UI stays enabled/reachable after the error (no incoherent state).
        self.assertTrue(self.page.theme_edit.isEnabled())
        self.assertTrue(self.page.save_button.isEnabled())

        # The mocked failure is gone — a real save now succeeds, proving
        # the button/fields stayed fully usable after the earlier error.
        self.page.theme_edit.setText("light")
        self.page.save_settings()

        self.assertEqual(self.settings_manager.settings.theme, "light")


class SettingsPageComfyUILifecycleTest(unittest.TestCase):
    """
    Mission 114: Start/Stop delegate entirely to comfyui_lifecycle_manager
    (injected here as a MagicMock -- the real ComfyUILifecycleManager's
    own state machine is already covered by
    test_comfyui_lifecycle_manager.py; this class only proves SettingsPage
    wires its buttons/label to it correctly), using whatever is currently
    typed in comfyui_path_edit/comfyui_install_path_edit/comfyui_url_edit
    -- never necessarily the already-saved values, same convention as
    check_comfyui_install()/test_comfyui_connection(). The lifecycle
    label/buttons are kept visually and mechanically distinct from
    comfyui_install_status_label (M113) and
    comfyui_connection_status_label (M112).
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

        event_bus = EventBus()
        workspace_manager = WorkspaceManager(event_bus=event_bus)
        self.settings_manager = SettingsManager(workspace_manager)
        self.application_settings_manager = ApplicationSettingsManager(
            storage_directory=Path(self.tmp_dir) / "AppSettings", event_bus=event_bus
        )
        self.lifecycle_manager = MagicMock()
        self.lifecycle_manager.last_error_message = ""
        self.page = SettingsPage(
            self.settings_manager, self.application_settings_manager,
            comfyui_lifecycle_manager=self.lifecycle_manager,
        )

    def test_start_button_exists_and_delegates_currently_typed_values(self):
        self.page.comfyui_path_edit.setText("J:/Programmes/ComfyUI")
        self.page.comfyui_install_path_edit.setText("C:/Programs/ComfyUI")
        self.page.comfyui_url_edit.setText("http://127.0.0.1:8123")

        self.page.comfyui_start_button.click()

        self.lifecycle_manager.start.assert_called_once_with(
            "J:/Programmes/ComfyUI", "C:/Programs/ComfyUI", "http://127.0.0.1:8123"
        )

    def test_stop_button_delegates_to_manager(self):
        # Force-enabled here to isolate the click -> delegate wiring
        # itself -- the enabled-state-per-state contract is covered
        # separately by test_state_changed_updates_label_and_button_enabled_state.
        self.page.comfyui_stop_button.setEnabled(True)
        self.page.comfyui_stop_button.click()
        self.lifecycle_manager.stop.assert_called_once()

    def test_state_changed_updates_label_and_button_enabled_state(self):
        from src.ui.comfyui_lifecycle_manager import (
            EXTERNAL_ACTIVE, RUNNING_OWNED, STARTING, START_FAILED, STOPPED, STOPPING,
        )

        cases = {
            STOPPED: (True, False),
            EXTERNAL_ACTIVE: (True, False),
            STARTING: (False, False),
            RUNNING_OWNED: (False, True),
            STOPPING: (False, False),
            START_FAILED: (True, False),
        }
        for state, (start_enabled, stop_enabled) in cases.items():
            with self.subTest(state=state):
                self.page._on_comfyui_lifecycle_state_changed(state)
                self.assertEqual(self.page.comfyui_start_button.isEnabled(), start_enabled)
                self.assertEqual(self.page.comfyui_stop_button.isEnabled(), stop_enabled)
                self.assertTrue(self.page.comfyui_lifecycle_status_label.text())

    def test_start_failed_shows_the_manager_actionable_message(self):
        from src.ui.comfyui_lifecycle_manager import START_FAILED

        self.lifecycle_manager.last_error_message = "ComfyUI's Python environment was not found"
        self.page._on_comfyui_lifecycle_state_changed(START_FAILED)

        self.assertIn(
            "Python environment was not found", self.page.comfyui_lifecycle_status_label.text()
        )

    def test_lifecycle_label_independent_from_install_and_connection_labels(self):
        from src.ui.comfyui_lifecycle_manager import RUNNING_OWNED

        self.page.comfyui_install_status_label.setText("Installation ComfyUI reconnue.")
        self.page.comfyui_connection_status_label.setText("ComfyUI disponible.")

        self.page._on_comfyui_lifecycle_state_changed(RUNNING_OWNED)

        self.assertEqual(self.page.comfyui_install_status_label.text(), "Installation ComfyUI reconnue.")
        self.assertEqual(self.page.comfyui_connection_status_label.text(), "ComfyUI disponible.")


class SettingsPageComfyUILifecycleRealManagerSmokeTest(unittest.TestCase):
    """
    Real ComfyUILifecycleManager wired to a real SettingsPage -- no mock
    anywhere in this class -- but only exercising the pure-resolution
    failure path (blank comfyui_path), so no QProcess/QThread/network is
    ever actually touched. A real click on a real widget confirms the
    full stack (button -> start_comfyui() -> ComfyUILifecycleManager.start()
    -> resolve_comfyui_launch()) is wired correctly end to end.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

        event_bus = EventBus()
        workspace_manager = WorkspaceManager(event_bus=event_bus)
        self.settings_manager = SettingsManager(workspace_manager)
        self.application_settings_manager = ApplicationSettingsManager(
            storage_directory=Path(self.tmp_dir) / "AppSettings", event_bus=event_bus
        )
        self.page = SettingsPage(self.settings_manager, self.application_settings_manager)

    def test_real_click_with_blank_paths_reaches_start_failed(self):
        self.page.comfyui_path_edit.setText("")
        self.page.comfyui_install_path_edit.setText("")
        self.page.comfyui_url_edit.setText("http://127.0.0.1:8000")

        self.page.comfyui_start_button.click()

        self.assertIn(
            "not configured", self.page.comfyui_lifecycle_status_label.text()
        )
        self.assertFalse(self.page.comfyui_stop_button.isEnabled())


class SettingsPageNavigationTest(unittest.TestCase):
    """
    Mission 118: dedicated coverage for the new category navigation
    (General / Training > OneTrainer / Local Image Generation >
    ComfyUI Local, Stable Diffusion Forge / AI Assistants) — a real
    QListWidget driving a real QStackedWidget, reusing the Sidebar/
    stack idiom already established for MainWindow's own page
    navigation (CLAUDE.md). Every other test class in this file already
    proves individual widgets/behaviors survive this reorganization
    untouched; this class proves the navigation mechanism itself works.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

        event_bus = EventBus()
        workspace_manager = WorkspaceManager(event_bus=event_bus)
        settings_manager = SettingsManager(workspace_manager)
        application_settings_manager = ApplicationSettingsManager(
            storage_directory=Path(self.tmp_dir) / "AppSettings", event_bus=event_bus
        )
        self.page = SettingsPage(settings_manager, application_settings_manager)

    def _row_of(self, label):
        for row in range(self.page.settings_nav_list.count()):
            if self.page.settings_nav_list.item(row).text() == label:
                return row
        self.fail(f"No nav row labeled {label!r}")

    def test_general_is_selected_by_default(self):
        self.assertEqual(self.page.settings_nav_list.currentRow(), 0)
        self.assertIn(
            self.page.theme_edit,
            self.page.settings_stack.currentWidget().findChildren(QLineEdit),
        )

    def test_selecting_onetrainer_shows_its_own_fields(self):
        self.page.settings_nav_list.setCurrentRow(self._row_of("  OneTrainer"))

        current = self.page.settings_stack.currentWidget()
        self.assertIn(self.page.python_path_edit, current.findChildren(QLineEdit))
        self.assertIn(self.page.onetrainer_path_edit, current.findChildren(QLineEdit))

    def test_selecting_comfyui_local_shows_its_own_fields(self):
        self.page.settings_nav_list.setCurrentRow(self._row_of("  ComfyUI Local"))

        current = self.page.settings_stack.currentWidget()
        self.assertIn(self.page.comfyui_url_edit, current.findChildren(QLineEdit))
        self.assertIn(
            self.page.refresh_checkpoints_button, current.findChildren(QPushButton)
        )

    def test_selecting_forge_shows_its_own_fields(self):
        self.page.settings_nav_list.setCurrentRow(self._row_of("  Stable Diffusion Forge"))

        current = self.page.settings_stack.currentWidget()
        self.assertIn(self.page.forge_url_edit, current.findChildren(QLineEdit))

    def test_selecting_ai_assistants_shows_its_own_fields(self):
        self.page.settings_nav_list.setCurrentRow(self._row_of("AI Assistants"))

        current = self.page.settings_stack.currentWidget()
        self.assertIn(self.page.ollama_url_edit, current.findChildren(QLineEdit))

    def test_header_rows_are_not_selectable(self):
        for label in ("Training", "Local Image Generation"):
            item = self.page.settings_nav_list.item(self._row_of(label))
            self.assertFalse(item.flags() & Qt.ItemIsSelectable)
            self.assertFalse(item.flags() & Qt.ItemIsEnabled)

    def test_setting_a_header_row_as_current_never_changes_the_stack(self):
        self.page.settings_nav_list.setCurrentRow(self._row_of("  ComfyUI Local"))
        before = self.page.settings_stack.currentIndex()

        # A disabled/unselectable item cannot become current through the
        # public API either -- documented here rather than silently
        # relied upon, since _on_settings_nav_row_changed's own guard
        # would also protect against it if Qt ever did report one as
        # current.
        self.page.settings_nav_list.setCurrentRow(self._row_of("Local Image Generation"))

        self.assertEqual(self.page.settings_stack.currentIndex(), before)

    def test_application_save_button_and_hint_stay_outside_the_stack(self):
        # Mission 118: both persistent actions must remain reachable
        # regardless of which category is currently selected -- never a
        # descendant of whichever page settings_stack currently shows.
        self.page.settings_nav_list.setCurrentRow(self._row_of("AI Assistants"))

        self.assertNotIn(
            self.page.application_save_button,
            self.page.settings_stack.currentWidget().findChildren(QPushButton),
        )

    def test_switching_categories_never_loses_a_typed_but_unsaved_value(self):
        self.page.comfyui_url_edit.setText("http://switch-test:8188")

        self.page.settings_nav_list.setCurrentRow(self._row_of("AI Assistants"))
        self.page.settings_nav_list.setCurrentRow(self._row_of("  ComfyUI Local"))

        self.assertEqual(self.page.comfyui_url_edit.text(), "http://switch-test:8188")


class SettingsPageDiskSpaceSectionTest(unittest.TestCase):
    """
    Mission 191: the "Espace disque" category only opens the read-only
    training artifacts window through the callable its owner provides;
    without it the page is built exactly as before.
    """

    def _page(self, **kwargs):
        tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        event_bus = EventBus()
        workspace_manager = WorkspaceManager(event_bus=event_bus)
        return SettingsPage(
            SettingsManager(workspace_manager),
            ApplicationSettingsManager(storage_directory=Path(tmp_dir) / "AppSettings", event_bus=event_bus),
            **kwargs,
        )

    @staticmethod
    def _labels(page):
        return [page.settings_nav_list.item(row).text() for row in range(page.settings_nav_list.count())]

    def test_without_the_callable_nothing_is_added(self):
        page = self._page()

        self.assertNotIn("Espace disque", self._labels(page))
        self.assertIsNone(page.disk_space_button)

    def test_with_the_callable_the_section_opens_the_window(self):
        calls = []
        page = self._page(open_training_artifacts_analysis=lambda: calls.append(1))
        labels = self._labels(page)

        self.assertEqual(labels[-1], "Espace disque")
        without = self._page()
        self.assertEqual(labels[:-1], self._labels(without))
        self.assertEqual(page.settings_stack.count(), without.settings_stack.count() + 1)
        page.settings_nav_list.setCurrentRow(len(labels) - 1)
        self.assertIn(page.disk_space_button, page.settings_stack.currentWidget().findChildren(QPushButton))
        self.assertEqual(page.disk_space_button.text(), "Analyser l'espace des entraînements…")
        self.assertEqual(calls, [])

        page.disk_space_button.click()

        self.assertEqual(calls, [1])


class SettingsPageForgeLifecycleTest(unittest.TestCase):
    """
    Mission 119: Start/Stop delegate entirely to forge_lifecycle_manager
    (injected here as a MagicMock -- the real ForgeLifecycleManager's own
    state machine is already covered by test_forge_lifecycle_manager.py;
    this class only proves SettingsPage wires its buttons/label to it
    correctly), using whatever is currently typed in forge_path_edit/
    forge_url_edit -- never necessarily the already-saved values, same
    convention as check_forge_install()/test_forge_connection(). The
    lifecycle label/buttons are kept visually and mechanically distinct
    from forge_install_status_label (M113) and forge_connection_status_
    label (M112) -- same shape as SettingsPageComfyUILifecycleTest above.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

        event_bus = EventBus()
        workspace_manager = WorkspaceManager(event_bus=event_bus)
        self.settings_manager = SettingsManager(workspace_manager)
        self.application_settings_manager = ApplicationSettingsManager(
            storage_directory=Path(self.tmp_dir) / "AppSettings", event_bus=event_bus
        )
        self.lifecycle_manager = MagicMock()
        self.lifecycle_manager.last_error_message = ""
        self.page = SettingsPage(
            self.settings_manager, self.application_settings_manager,
            forge_lifecycle_manager=self.lifecycle_manager,
        )

    def test_start_button_exists_and_delegates_currently_typed_values(self):
        self.page.forge_path_edit.setText("J:/Programmes/WebUI Forge CU121")
        self.page.forge_url_edit.setText("http://127.0.0.1:7860")

        self.page.forge_start_button.click()

        self.lifecycle_manager.start.assert_called_once_with(
            "J:/Programmes/WebUI Forge CU121", "http://127.0.0.1:7860"
        )

    def test_stop_button_delegates_to_manager(self):
        # Force-enabled here to isolate the click -> delegate wiring
        # itself -- the enabled-state-per-state contract is covered
        # separately by test_state_changed_updates_label_and_button_enabled_state.
        self.page.forge_stop_button.setEnabled(True)
        self.page.forge_stop_button.click()
        self.lifecycle_manager.stop.assert_called_once()

    def test_state_changed_updates_label_and_button_enabled_state(self):
        from src.ui.forge_lifecycle_manager import (
            EXTERNAL_ACTIVE, RUNNING_OWNED, STARTING, START_FAILED, STOPPED, STOPPING,
        )

        cases = {
            STOPPED: (True, False),
            EXTERNAL_ACTIVE: (True, False),
            STARTING: (False, False),
            RUNNING_OWNED: (False, True),
            STOPPING: (False, False),
            START_FAILED: (True, False),
        }
        for state, (start_enabled, stop_enabled) in cases.items():
            with self.subTest(state=state):
                self.page._on_forge_lifecycle_state_changed(state)
                self.assertEqual(self.page.forge_start_button.isEnabled(), start_enabled)
                self.assertEqual(self.page.forge_stop_button.isEnabled(), stop_enabled)
                self.assertTrue(self.page.forge_lifecycle_status_label.text())

    def test_start_failed_shows_the_manager_actionable_message(self):
        from src.ui.forge_lifecycle_manager import START_FAILED

        self.lifecycle_manager.last_error_message = "Forge's entry point was not found"
        self.page._on_forge_lifecycle_state_changed(START_FAILED)

        self.assertIn(
            "entry point was not found", self.page.forge_lifecycle_status_label.text()
        )

    def test_lifecycle_label_independent_from_install_and_connection_labels(self):
        from src.ui.forge_lifecycle_manager import RUNNING_OWNED

        self.page.forge_install_status_label.setText("Installation Forge reconnue.")
        self.page.forge_connection_status_label.setText("Forge disponible.")

        self.page._on_forge_lifecycle_state_changed(RUNNING_OWNED)

        self.assertEqual(self.page.forge_install_status_label.text(), "Installation Forge reconnue.")
        self.assertEqual(self.page.forge_connection_status_label.text(), "Forge disponible.")

    def test_comfyui_lifecycle_independent_from_forge_lifecycle(self):
        # Mission 119: the two lifecycles must never cross-update each
        # other's label/buttons -- each manager only ever emits its own
        # state_changed, but this proves SettingsPage's own two handlers
        # are wired to the correct label/buttons each.
        from src.ui.forge_lifecycle_manager import RUNNING_OWNED as FORGE_RUNNING_OWNED

        self.page._on_forge_lifecycle_state_changed(FORGE_RUNNING_OWNED)

        self.assertEqual(
            self.page.comfyui_lifecycle_status_label.text(), "ComfyUI non démarré par Toolkit."
        )
        self.assertFalse(self.page.comfyui_stop_button.isEnabled())


class SettingsPageForgeLifecycleRealManagerSmokeTest(unittest.TestCase):
    """
    Real ForgeLifecycleManager wired to a real SettingsPage -- no mock
    anywhere in this class -- but only exercising the pure-resolution
    failure path (blank forge_path), so no QProcess/QThread/network is
    ever actually touched. A real click on a real widget confirms the
    full stack (button -> start_forge() -> ForgeLifecycleManager.start()
    -> resolve_forge_launch()) is wired correctly end to end, mirroring
    SettingsPageComfyUILifecycleRealManagerSmokeTest above.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

        event_bus = EventBus()
        workspace_manager = WorkspaceManager(event_bus=event_bus)
        self.settings_manager = SettingsManager(workspace_manager)
        self.application_settings_manager = ApplicationSettingsManager(
            storage_directory=Path(self.tmp_dir) / "AppSettings", event_bus=event_bus
        )
        self.page = SettingsPage(self.settings_manager, self.application_settings_manager)

    def test_real_click_with_blank_forge_path_reaches_start_failed(self):
        self.page.forge_path_edit.setText("")
        self.page.forge_url_edit.setText("http://127.0.0.1:7860")

        self.page.forge_start_button.click()

        self.assertIn(
            "not configured", self.page.forge_lifecycle_status_label.text()
        )
        self.assertFalse(self.page.forge_stop_button.isEnabled())


if __name__ == "__main__":
    unittest.main()
