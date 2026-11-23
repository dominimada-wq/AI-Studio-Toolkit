"""
Integration coverage for the Workspace create/open/save/close cycle,
exercising WorkspaceManager, WorkspaceStorage and EventBus together
with the real DashboardPage/ImagesPage widgets — the same wiring
MainWindow uses (see src/ui/main_window.py).
"""

import contextlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from src.core.event_bus import EventBus
from src.domain.character import Character
from src.domain.dataset import Dataset
from src.domain.generation_metadata import GenerationMetadata
from src.domain.image import Image
from src.domain.lora import LoRA
from src.domain.model import Model
from src.domain.training import Training
from src.domain.training_job import TrainingJob
from src.domain.workflow import Workflow
from src.domain.workspace import Workspace
from src.infrastructure.storage.workspace_storage import (
    WorkspaceStorage,
    WorkspaceStorageError,
    WorkspaceRenamePermissionError as StorageRenamePermissionError,
)
from src.managers.character_manager import CharacterManager
from src.managers.dataset_manager import DatasetManager
from src.managers.lora_manager import LoRAManager
from src.managers.workspace_lifecycle import create_workspace_with_default_character
from src.managers.workspace_manager import (
    WorkspaceManager,
    WorkspaceManagerError,
    WorkspaceRenamePermissionError,
    WORKSPACE_CREATED,
    WORKSPACE_OPENED,
    WORKSPACE_SAVED,
    WORKSPACE_CLOSED,
    WORKSPACE_RENAMED,
)
from src.ui.pages.dashboard_page import DashboardPage
from src.ui.pages.images_page import ImagesPage

WORKSPACE_EVENTS = (
    WORKSPACE_CREATED,
    WORKSPACE_OPENED,
    WORKSPACE_SAVED,
    WORKSPACE_CLOSED,
)

# A QApplication instance is required before any QWidget can be created.
_app = QApplication.instance() or QApplication([])


class WorkspaceRoundTripTest(unittest.TestCase):

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "RoundTripProject"

    def _wire(self, event_bus, workspace_manager):
        dashboard = DashboardPage()
        images = ImagesPage(workspace_manager)

        for event_name in WORKSPACE_EVENTS:
            event_bus.subscribe(event_name, dashboard.update_project)
            event_bus.subscribe(event_name, images.update_images)

        return dashboard, images

    def test_full_create_import_save_close_reopen_cycle(self):

        event_bus = EventBus()
        manager = WorkspaceManager(event_bus=event_bus)
        dashboard, images = self._wire(event_bus, manager)

        # 1. Create
        manager.create(self.folder)
        self.assertEqual(dashboard.projectCard.value.text(), self.folder.name)
        self.assertEqual(dashboard.imagesCard.value.text(), "0")

        # 2. Import images — Mission 028: add_images() physically
        # copies each external source into <root>/images/, so real
        # source files (outside the workspace) are required here.
        ref1_source = Path(self.tmp_dir) / "ref1.png"
        ref2_source = Path(self.tmp_dir) / "ref2.png"
        ref1_source.write_bytes(b"fake-png-bytes-1")
        ref2_source.write_bytes(b"fake-png-bytes-2")

        result = manager.add_images([str(ref1_source), str(ref2_source)])
        self.assertEqual(result.added, 2)
        self.assertEqual(result.failed, [])

        expected_internal = [
            str(self.folder / "images" / "ref1.png"),
            str(self.folder / "images" / "ref2.png"),
        ]
        # The page is left on its default display criterion (most recent
        # addition first): the list shows the reverse of the recorded list.
        # The recorded list itself (Domain, project.json) keeps the order of
        # insertion, asserted below.
        self.assertEqual(images.sort_combo.currentData(), "added")
        self.assertEqual(
            [images.list_widget.item(i).text() for i in range(images.list_widget.count())],
            ["ref2.png", "ref1.png"],
        )
        self.assertEqual(
            [image.file_path for image in manager.current_workspace.images],
            expected_internal,
        )
        self.assertEqual(dashboard.imagesCard.value.text(), "2")

        # External sources are never touched by the copy.
        self.assertTrue(ref1_source.exists())
        self.assertTrue(ref2_source.exists())

        # 3. Save
        manager.save()

        with open(self.folder / "project.json", encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertEqual(
            [image["file_path"] for image in on_disk["images"]],
            expected_internal,
        )
        self.assertTrue(all(image["image_id"] for image in on_disk["images"]))

        # 4. Close
        manager.close()
        self.assertIsNone(manager.current_workspace)
        self.assertEqual(dashboard.projectCard.value.text(), "Aucun")
        self.assertEqual(images.list_widget.count(), 0)

        # 5. Reopen — fresh manager/event_bus/pages, simulating a real
        # application restart rather than reusing in-memory state.
        event_bus_2 = EventBus()
        manager_2 = WorkspaceManager(event_bus=event_bus_2)
        dashboard_2, images_2 = self._wire(event_bus_2, manager_2)

        workspace = manager_2.open(self.folder)
        self.assertIsNotNone(workspace)
        self.assertEqual(
            [image.file_path for image in workspace.images],
            expected_internal,
        )

        # 6. Dashboard and ImagesPage reflect the restored data
        self.assertEqual(dashboard_2.projectCard.value.text(), self.folder.name)
        self.assertEqual(dashboard_2.imagesCard.value.text(), "2")
        # The reopened page also starts on the default display criterion: the
        # restored recorded list (asserted above) is shown reversed.
        self.assertEqual(images_2.sort_combo.currentData(), "added")
        self.assertEqual(
            [images_2.list_widget.item(i).text() for i in range(images_2.list_widget.count())],
            ["ref2.png", "ref1.png"],
        )

    def test_failed_open_does_not_close_current_workspace(self):
        """
        Business rule: attempting to open an invalid folder must never
        close the workspace that is currently open. Regression test for
        a bug found during manual testing of Commit 6 and fixed in
        Commit 8 (WorkspaceManager.open() used to unconditionally reset
        current_workspace to None whenever the target folder had no
        project.json, even with a valid workspace already open).
        """

        event_bus = EventBus()
        manager = WorkspaceManager(event_bus=event_bus)
        manager.create(self.folder)

        invalid_folder = Path(self.tmp_dir) / "NoProjectJsonHere"
        invalid_folder.mkdir()

        result = manager.open(invalid_folder)

        self.assertIsNone(result)
        self.assertIsNotNone(manager.current_workspace)
        self.assertEqual(manager.current_workspace.name, self.folder.name)


class WorkspaceRenameTest(unittest.TestCase):
    """
    Mission 027: WorkspaceManager.rename() — physical folder rename,
    Workspace.root/name update, internal-path remapping, external-path
    preservation, and the rollback-on-save-failure strategy (see
    MISSION_027.md section 7/8 for the full transactional design this
    class verifies).
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "OldName"
        self.external_dir = Path(self.tmp_dir) / "ExternalAssets"
        self.external_dir.mkdir()

        self.event_bus = EventBus()
        self.manager = WorkspaceManager(event_bus=self.event_bus)
        self.manager.create(self.folder)

    def _new_root(self, name="NewName"):
        return self.folder.parent / name

    # --- Simple rename ---

    def test_simple_rename_updates_root_and_name_and_moves_folder(self):
        old_root = self.folder

        result = self.manager.rename("NewName")

        self.assertTrue(result)
        self.assertEqual(self.manager.current_workspace.name, "NewName")
        self.assertEqual(self.manager.current_workspace.root, self._new_root())
        self.assertFalse(old_root.exists())
        self.assertTrue(self._new_root().exists())

    def test_idempotent_no_op_when_name_and_folder_already_match(self):
        published = []
        self.event_bus.subscribe(WORKSPACE_RENAMED, lambda payload: published.append(payload))

        with patch.object(WorkspaceStorage, "save") as save_mock:
            result = self.manager.rename("OldName")

        self.assertFalse(result)
        save_mock.assert_not_called()
        self.assertEqual(published, [])

    def test_repairs_desynced_workspace_name_without_physical_rename(self):
        # Simulates a Workspace.name left stale by a past manual Explorer
        # rename (audit finding) — the folder's real name is already
        # "OldName", only Workspace.name is out of sync.
        self.manager.current_workspace.name = "StaleName"

        result = self.manager.rename("OldName")

        self.assertTrue(result)
        self.assertEqual(self.manager.current_workspace.name, "OldName")
        self.assertEqual(self.manager.current_workspace.root, self.folder)
        self.assertTrue(self.folder.exists())

    # --- Character.name untouched ---

    def test_character_name_is_never_touched(self):
        character = Character(character_id="c1", name="Aria")
        self.manager.current_workspace.characters.append(character)
        self.manager.save()

        self.manager.rename("NewName")

        restored = self.manager.current_workspace.characters[0]
        self.assertEqual(restored.name, "Aria")

    # --- Internal paths remapped ---

    def test_outputs_image_is_remapped_and_survives_physical_move(self):
        outputs_dir = self.folder / "outputs"
        outputs_dir.mkdir(parents=True, exist_ok=True)
        image_path = outputs_dir / "generated.png"
        image_path.write_bytes(b"fake-png-bytes")

        self.manager.current_workspace.images.append(
            Image(image_id="img1", file_path=str(image_path))
        )
        self.manager.save()

        self.manager.rename("NewName")

        expected = str(self._new_root() / "outputs" / "generated.png")
        restored = self.manager.current_workspace.images[0]
        self.assertEqual(restored.file_path, expected)
        self.assertTrue(Path(expected).exists())

    def test_image_imported_via_add_images_is_remapped_on_rename(self):
        # Mission 028 synergy check (MISSION_028.md section 15): an
        # image copied into <root>/images/ by add_images() is, by
        # construction, a path under Workspace.root — proves the
        # existing Mission 027 remap already covers it without any
        # change to rename()/_remap_path().
        source = self.external_dir / "photo.png"
        source.write_bytes(b"fake-photo-bytes")

        self.manager.add_images([str(source)])
        internal_path = self.manager.current_workspace.images[0].file_path
        self.assertTrue(Path(internal_path).exists())

        self.manager.rename("NewName")

        expected = str(self._new_root() / "images" / "photo.png")
        restored = self.manager.current_workspace.images[0]
        self.assertEqual(restored.file_path, expected)
        self.assertTrue(Path(expected).exists())
        # External source untouched by either the import or the rename.
        self.assertTrue(source.exists())

    def test_character_dataset_image_is_remapped(self):
        image_path = self.folder / "captions" / "img.png"
        image_path.parent.mkdir(parents=True, exist_ok=True)
        image_path.write_bytes(b"data")

        character = Character(character_id="c1", name="Aria")
        dataset = Dataset(dataset_id="d1", name="Main")
        dataset.images.append(Image(image_id="img1", file_path=str(image_path)))
        character.datasets.append(dataset)
        self.manager.current_workspace.characters.append(character)
        self.manager.save()

        self.manager.rename("NewName")

        expected = str(self._new_root() / "captions" / "img.png")
        restored = self.manager.current_workspace.characters[0]
        self.assertEqual(restored.datasets[0].images[0].file_path, expected)

    def test_model_workflow_lora_internal_paths_are_remapped(self):
        model_path = self.folder / "models" / "checkpoints" / "model.safetensors"
        workflow_path = self.folder / "workflow.json"
        lora_file_path = self.folder / "models" / "loras" / "lora.safetensors"
        thumbnail_path = self.folder / "models" / "loras" / "lora_thumb.png"
        for path in (model_path, workflow_path, lora_file_path, thumbnail_path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"data")

        self.manager.current_workspace.models.append(
            Model(model_id="m1", name="M", file_path=str(model_path))
        )
        self.manager.current_workspace.workflows.append(
            Workflow(workflow_id="w1", name="W", file_path=str(workflow_path))
        )
        character = Character(character_id="c1", name="Aria")
        character.loras.append(
            LoRA(
                lora_id="l1",
                name="L",
                files=[str(lora_file_path)],
                thumbnail=str(thumbnail_path),
            )
        )
        self.manager.current_workspace.characters.append(character)
        self.manager.save()

        self.manager.rename("NewName")

        new_root = self._new_root()
        workspace = self.manager.current_workspace
        self.assertEqual(
            workspace.models[0].file_path,
            str(new_root / "models" / "checkpoints" / "model.safetensors"),
        )
        self.assertEqual(
            workspace.workflows[0].file_path, str(new_root / "workflow.json")
        )
        restored_lora = workspace.characters[0].loras[0]
        self.assertEqual(
            restored_lora.files[0],
            str(new_root / "models" / "loras" / "lora.safetensors"),
        )
        self.assertEqual(
            restored_lora.thumbnail,
            str(new_root / "models" / "loras" / "lora_thumb.png"),
        )

    def test_empty_model_and_workflow_file_path_preserved(self):
        self.manager.current_workspace.models.append(
            Model(model_id="m1", name="M", file_path="")
        )
        self.manager.current_workspace.workflows.append(
            Workflow(workflow_id="w1", name="W", file_path="")
        )
        self.manager.save()

        self.manager.rename("NewName")

        workspace = self.manager.current_workspace
        self.assertEqual(workspace.models[0].file_path, "")
        self.assertEqual(workspace.workflows[0].file_path, "")

    # --- External paths untouched ---

    def test_external_paths_are_strictly_unchanged(self):
        external_image = self.external_dir / "ref.png"
        external_image.write_bytes(b"data")
        external_model = self.external_dir / "checkpoint.safetensors"
        external_model.write_bytes(b"data")

        self.manager.current_workspace.images.append(
            Image(image_id="i1", file_path=str(external_image))
        )
        self.manager.current_workspace.models.append(
            Model(model_id="m1", name="M", file_path=str(external_model))
        )
        self.manager.save()

        self.manager.rename("NewName")

        workspace = self.manager.current_workspace
        self.assertEqual(workspace.images[0].file_path, str(external_image))
        self.assertEqual(workspace.models[0].file_path, str(external_model))

    # --- Persistence across close/reopen ---

    def test_persistence_after_close_and_reopen(self):
        outputs_dir = self.folder / "outputs"
        outputs_dir.mkdir(parents=True, exist_ok=True)
        image_path = outputs_dir / "generated.png"
        image_path.write_bytes(b"data")
        self.manager.current_workspace.images.append(
            Image(image_id="i1", file_path=str(image_path))
        )
        self.manager.save()

        self.manager.rename("NewName")
        new_root = self._new_root()

        self.manager.close()

        reopened_manager = WorkspaceManager(event_bus=EventBus())
        workspace = reopened_manager.open(new_root)

        self.assertEqual(workspace.name, "NewName")
        self.assertEqual(
            workspace.images[0].file_path, str(new_root / "outputs" / "generated.png")
        )

    # --- Active selection preserved (no reset on rename) ---

    def test_active_character_and_dataset_selection_preserved_after_rename(self):
        character_manager = CharacterManager(self.manager, event_bus=self.event_bus)
        dataset_manager = DatasetManager(
            character_manager, self.manager, event_bus=self.event_bus
        )

        character = character_manager.create("Aria")
        character_manager.select(character.character_id)
        dataset = dataset_manager.create("Main")
        dataset_manager.select(dataset.dataset_id)

        self.manager.rename("NewName")

        self.assertEqual(character_manager.active_character_id, character.character_id)
        self.assertEqual(dataset_manager.active_dataset_id, dataset.dataset_id)
        self.assertEqual(character_manager.active_character.name, "Aria")

    # --- Failure scenarios ---

    def test_target_folder_already_existing_raises_and_leaves_source_untouched(self):
        colliding = self._new_root()
        colliding.mkdir()

        with self.assertRaises(WorkspaceManagerError):
            self.manager.rename("NewName")

        self.assertTrue(self.folder.exists())
        self.assertEqual(self.manager.current_workspace.root, self.folder)
        self.assertEqual(self.manager.current_workspace.name, "OldName")

    def test_filesystem_rename_failure_leaves_domain_state_untouched(self):
        original_workspace = self.manager.current_workspace

        with patch.object(
            WorkspaceStorage, "rename_folder", side_effect=WorkspaceStorageError("boom")
        ):
            with self.assertRaises(WorkspaceManagerError):
                self.manager.rename("NewName")

        self.assertIs(self.manager.current_workspace, original_workspace)
        self.assertEqual(self.manager.current_workspace.root, self.folder)
        self.assertEqual(self.manager.current_workspace.name, "OldName")
        self.assertTrue(self.folder.exists())

    def test_save_failure_after_successful_rename_rolls_back_filesystem_and_domain(self):
        original_workspace = self.manager.current_workspace

        with patch.object(
            WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")
        ):
            with self.assertRaises(WorkspaceManagerError):
                self.manager.rename("NewName")

        # Filesystem rollback: old folder restored, new folder gone.
        self.assertTrue(self.folder.exists())
        self.assertFalse(self._new_root().exists())

        # The restored project.json is exactly what was there before —
        # never touched by the failed save (mocked out entirely here;
        # WorkspaceStorageAtomicSaveTest below proves this holds even
        # for a real mid-write failure, not just a fully-mocked save()).
        with open(self.folder / "project.json", encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk["name"], "OldName")

        # Domain state was never mutated.
        self.assertIs(self.manager.current_workspace, original_workspace)
        self.assertEqual(self.manager.current_workspace.root, self.folder)
        self.assertEqual(self.manager.current_workspace.name, "OldName")

    def test_rollback_failure_raises_explicit_actionable_error_never_a_silent_false(self):
        real_rename_folder = WorkspaceStorage.rename_folder
        call_count = {"n": 0}

        def flaky_rename_folder(old_root, new_root):
            call_count["n"] += 1
            if call_count["n"] == 1:
                # The forward rename (old -> new) is allowed to succeed
                # for real; only the rollback attempt (new -> old) fails.
                return real_rename_folder(old_root, new_root)
            raise WorkspaceStorageError("rollback also failed")

        original_workspace = self.manager.current_workspace

        with patch.object(
            WorkspaceStorage, "rename_folder", side_effect=flaky_rename_folder
        ), patch.object(
            WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")
        ):
            with self.assertRaises(WorkspaceManagerError) as ctx:
                self.manager.rename("NewName")

        message = str(ctx.exception)
        self.assertIn(str(self._new_root()), message)
        self.assertIn("OldName", message)
        self.assertIn(str(self.folder), message)

        # Physically still renamed (the rollback itself failed).
        self.assertTrue(self._new_root().exists())
        self.assertFalse(self.folder.exists())

        # Domain state was never mutated — it still (harmlessly)
        # disagrees with the disk, exactly as documented (MISSION_027.md
        # section 8): this mismatch is why the error message must be
        # actionable rather than a bare failure.
        self.assertIs(self.manager.current_workspace, original_workspace)
        self.assertEqual(self.manager.current_workspace.root, self.folder)

    # --- Permission-denied (WinError 5) UX handling (Mission 027 real
    # smoke test: confirmed via Process Explorer to be explorer.exe
    # holding handles on the project's subfolders, not an application
    # resource leak — see MISSION_027.md section 20) ---

    def test_permission_denied_on_rename_raises_the_specific_permission_error_type(self):
        original_workspace = self.manager.current_workspace

        with patch.object(
            WorkspaceStorage,
            "rename_folder",
            side_effect=StorageRenamePermissionError("[WinError 5] Access is denied"),
        ):
            with self.assertRaises(WorkspaceRenamePermissionError):
                self.manager.rename("NewName")

        # current_workspace strictly untouched — same guarantee as any
        # other failure of the initial rename step.
        self.assertIs(self.manager.current_workspace, original_workspace)
        self.assertEqual(self.manager.current_workspace.root, self.folder)
        self.assertTrue(self.folder.exists())

    def test_other_rename_failures_are_never_misclassified_as_permission_denied(self):
        # A different OSError (not access-denied) must keep raising the
        # plain WorkspaceManagerError — the specific handling must never
        # swallow unrelated failures under the friendly message.
        with patch.object(
            WorkspaceStorage,
            "rename_folder",
            side_effect=WorkspaceStorageError("A folder already exists at ..."),
        ):
            with self.assertRaises(WorkspaceManagerError) as ctx:
                self.manager.rename("NewName")

        self.assertNotIsInstance(ctx.exception, WorkspaceRenamePermissionError)

    def test_no_workspace_renamed_event_published_on_permission_denied(self):
        published = []
        self.event_bus.subscribe(WORKSPACE_RENAMED, lambda payload: published.append(payload))

        with patch.object(
            WorkspaceStorage,
            "rename_folder",
            side_effect=StorageRenamePermissionError("[WinError 5] Access is denied"),
        ):
            with self.assertRaises(WorkspaceRenamePermissionError):
                self.manager.rename("NewName")

        self.assertEqual(published, [])

    def test_rollback_failure_due_to_permission_denied_includes_actionable_hint(self):
        real_rename_folder = WorkspaceStorage.rename_folder
        call_count = {"n": 0}

        def flaky_rename_folder(old_root, new_root):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return real_rename_folder(old_root, new_root)
            raise StorageRenamePermissionError("[WinError 5] Access is denied")

        with patch.object(
            WorkspaceStorage, "rename_folder", side_effect=flaky_rename_folder
        ), patch.object(
            WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")
        ):
            with self.assertRaises(WorkspaceManagerError) as ctx:
                self.manager.rename("NewName")

        # Still the generic (richly detailed) rollback-failure error, not
        # the simple permission type — the manual-recovery details must
        # never be replaced by the friendly message in this more severe
        # combined-failure case, only enriched with an extra hint.
        self.assertNotIsInstance(ctx.exception, WorkspaceRenamePermissionError)
        self.assertIn("access-denied", str(ctx.exception))

    def test_no_workspace_renamed_event_on_any_failure_path(self):
        published = []
        self.event_bus.subscribe(WORKSPACE_RENAMED, lambda payload: published.append(payload))

        # 1. Target folder already exists.
        (self._new_root("Collision")).mkdir()
        with self.assertRaises(WorkspaceManagerError):
            self.manager.rename("Collision")

        # 2. Filesystem rename failure.
        with patch.object(
            WorkspaceStorage, "rename_folder", side_effect=WorkspaceStorageError("boom")
        ):
            with self.assertRaises(WorkspaceManagerError):
                self.manager.rename("AnotherName")

        # 3. Save failure, rollback succeeds.
        with patch.object(
            WorkspaceStorage, "save", side_effect=WorkspaceStorageError("boom")
        ):
            with self.assertRaises(WorkspaceManagerError):
                self.manager.rename("YetAnotherName")

        # 4. Save failure, rollback also fails.
        real_rename_folder = WorkspaceStorage.rename_folder
        call_count = {"n": 0}

        def flaky_rename_folder(old_root, new_root):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return real_rename_folder(old_root, new_root)
            raise WorkspaceStorageError("rollback failed too")

        with patch.object(
            WorkspaceStorage, "rename_folder", side_effect=flaky_rename_folder
        ), patch.object(
            WorkspaceStorage, "save", side_effect=WorkspaceStorageError("boom")
        ):
            with self.assertRaises(WorkspaceManagerError):
                self.manager.rename("FinalName")

        self.assertEqual(published, [])

    def test_workspace_renamed_published_exactly_once_on_success(self):
        received = []
        self.event_bus.subscribe(WORKSPACE_RENAMED, lambda payload: received.append(payload))

        result = self.manager.rename("NewName")

        self.assertTrue(result)
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]["name"], "NewName")

    # --- Two consecutive renames in the same session (Mission 027 smoke
    # test regression: A -> B succeeded, B -> C failed with WinError 5
    # in real Windows usage — see MISSION_027.md section 16 for the full
    # diagnostic; these tests pass in this environment, which does NOT
    # mean the reported bug is resolved, only that it was not reproduced
    # through this application's own code paths in isolation) ---

    def test_two_consecutive_renames_in_the_same_session(self):
        outputs_dir = self.folder / "outputs"
        outputs_dir.mkdir(parents=True, exist_ok=True)
        image_path = outputs_dir / "generated.png"
        image_path.write_bytes(b"fake-png-bytes")
        self.manager.current_workspace.images.append(
            Image(image_id="img1", file_path=str(image_path))
        )
        external_image = self.external_dir / "ref.png"
        external_image.write_bytes(b"data")
        self.manager.current_workspace.images.append(
            Image(image_id="img2", file_path=str(external_image))
        )
        self.manager.save()

        received = []
        self.event_bus.subscribe(WORKSPACE_RENAMED, lambda payload: received.append(payload))

        # A -> B
        result_ab = self.manager.rename("MiddleName")
        root_b = self.folder.parent / "MiddleName"

        self.assertTrue(result_ab)
        self.assertEqual(self.manager.current_workspace.root, root_b)
        self.assertEqual(self.manager.current_workspace.name, "MiddleName")
        self.assertFalse(self.folder.exists())
        self.assertTrue(root_b.exists())

        # B -> C (the second rename that failed with WinError 5 in the
        # architect's real Windows session)
        result_bc = self.manager.rename("FinalName")
        root_c = self.folder.parent / "FinalName"

        self.assertTrue(result_bc)
        self.assertEqual(self.manager.current_workspace.root, root_c)
        self.assertEqual(self.manager.current_workspace.name, "FinalName")
        self.assertFalse(root_b.exists())
        self.assertTrue(root_c.exists())

        # Internal path remapped twice (A -> B -> C), external unchanged.
        workspace = self.manager.current_workspace
        internal_image = next(i for i in workspace.images if i.image_id == "img1")
        external_image_restored = next(i for i in workspace.images if i.image_id == "img2")
        self.assertEqual(
            internal_image.file_path, str(root_c / "outputs" / "generated.png")
        )
        self.assertEqual(external_image_restored.file_path, str(external_image))

        # project.json on disk reflects the final state.
        with open(root_c / "project.json", encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk["name"], "FinalName")

        # WORKSPACE_RENAMED published exactly once per successful rename.
        self.assertEqual(len(received), 2)

    def test_rename_still_works_after_a_close_and_reopen_cycle(self):
        # Mirrors the architect's real sequence: rename, close the
        # project, reopen it, then rename again — closing/reopening
        # must never be a prerequisite for a second rename to work, and
        # must never itself break a subsequent rename.
        first = self.manager.rename("SecondName")
        root_2 = self.folder.parent / "SecondName"
        self.assertTrue(first)

        self.manager.close()
        self.assertIsNone(self.manager.current_workspace)

        reopened_manager = WorkspaceManager(event_bus=EventBus())
        workspace = reopened_manager.open(root_2)
        self.assertIsNotNone(workspace)
        self.assertEqual(workspace.name, "SecondName")

        second = reopened_manager.rename("ThirdName")
        root_3 = self.folder.parent / "ThirdName"

        self.assertTrue(second)
        self.assertEqual(reopened_manager.current_workspace.root, root_3)
        self.assertEqual(reopened_manager.current_workspace.name, "ThirdName")
        self.assertFalse(root_2.exists())
        self.assertTrue(root_3.exists())


class WorkspaceRenameTrainingJobPathsTest(unittest.TestCase):
    """
    Mission 166: WorkspaceManager.rename() must remap every TrainingJob's
    config_snapshot_path/expected_output_path/final_output_path, exactly
    like every other internal path (see WorkspaceRenameTest above), across
    every Character, Training and Job of the serialized Workspace.

    These are Manager-level tests: they build Domain state directly and
    exercise WorkspaceManager.rename() only. Scenarios that build a Job in
    an active state (starting/running) test the Manager's remapping alone;
    they do not claim the UI allows renaming during an active training
    (MainWindow.rename_project() refuses it before the dialog opens).
    """

    JOB_PATH_KEYS = ("config_snapshot_path", "expected_output_path", "final_output_path")

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "OldName"
        self.external_dir = Path(self.tmp_dir) / "ExternalAssets"
        self.external_dir.mkdir()

        self.event_bus = EventBus()
        self.manager = WorkspaceManager(event_bus=self.event_bus)
        self.manager.create(self.folder)

    def _new_root(self, name="NewName"):
        return self.folder.parent / name

    @staticmethod
    def _job_paths_under(base, training_id, job_id):
        job_folder = Path(base) / "training" / training_id / "jobs" / job_id
        return (
            job_folder / "onetrainer_config.json",
            job_folder / "output" / "lora.safetensors",
            job_folder / "output" / "lora.safetensors",
        )

    def _make_job(self, training_id, job_id, state, base=None, with_files=True,
                  with_final=True, **extra):
        """
        A Job whose three paths follow the real layout
        (training/<training_id>/jobs/<job_id>/...) under `base` (the
        Workspace root by default). With `with_files`, the configuration
        snapshot and the output file physically exist; `with_final=False`
        leaves final_output_path empty, like any Job that did not succeed.
        """
        base = self.folder if base is None else Path(base)
        config_path, expected_path, final_path = self._job_paths_under(base, training_id, job_id)
        if with_files:
            expected_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_bytes(b'{"snapshot": true}')
            expected_path.write_bytes(b"fake-lora-bytes")
        return TrainingJob(
            job_id=job_id,
            state=state,
            config_snapshot_path=str(config_path),
            expected_output_path=str(expected_path),
            final_output_path=str(final_path) if with_final else "",
            **extra,
        )

    def _add_character(self, character_id, trainings):
        character = Character(character_id=character_id, name=character_id)
        for training_id, jobs in trainings:
            training = Training(training_id=training_id, name=training_id, dataset_id="d1")
            training.jobs.extend(jobs)
            character.trainings.append(training)
        self.manager.current_workspace.characters.append(character)
        return character

    def _all_jobs(self, workspace=None):
        workspace = workspace or self.manager.current_workspace
        return [
            job
            for character in workspace.characters
            for training in character.trainings
            for job in training.jobs
        ]

    def _persisted_jobs(self, root):
        with open(Path(root) / "project.json", encoding="utf-8") as f:
            data = json.load(f)
        return [
            job
            for character in data["characters"]
            for training in character["trainings"]
            for job in training["jobs"]
        ]

    def test_three_internal_paths_are_remapped_and_the_output_is_reachable(self):
        self._add_character("c1", [("t1", [self._make_job("t1", "j1", "succeeded")])])
        self.manager.save()

        self.manager.rename("NewName")

        new_root = self._new_root()
        job = self._all_jobs()[0]
        config_path, expected_path, final_path = self._job_paths_under(new_root, "t1", "j1")
        self.assertEqual(job.config_snapshot_path, str(config_path))
        self.assertEqual(job.expected_output_path, str(expected_path))
        self.assertEqual(job.final_output_path, str(final_path))
        self.assertEqual(Path(job.config_snapshot_path).read_bytes(), b'{"snapshot": true}')
        self.assertEqual(Path(job.final_output_path).read_bytes(), b"fake-lora-bytes")
        self.assertTrue(Path(job.expected_output_path).is_file())

    def test_expected_output_path_is_remapped_even_when_the_file_does_not_exist_yet(self):
        job = self._make_job("t1", "j1", "running", with_files=False, with_final=False)
        self._add_character("c1", [("t1", [job])])
        self.manager.save()
        old_expected = Path(job.expected_output_path)
        self.assertFalse(old_expected.exists())

        self.manager.rename("NewName")

        restored = self._all_jobs()[0]
        _, expected_path, _ = self._job_paths_under(self._new_root(), "t1", "j1")
        self.assertEqual(restored.expected_output_path, str(expected_path))
        self.assertFalse(Path(restored.expected_output_path).exists())
        self.assertEqual(restored.final_output_path, "")

    def test_empty_and_none_values_are_preserved(self):
        empty_job = TrainingJob(job_id="j-empty", state="failed")
        none_job = self._make_job("t1", "j-none", "failed", with_final=False)
        none_job.final_output_path = None
        self._add_character("c1", [("t1", [empty_job, none_job])])
        self.manager.save()

        self.manager.rename("NewName")

        restored = {job.job_id: job for job in self._all_jobs()}
        for key in self.JOB_PATH_KEYS:
            self.assertEqual(getattr(restored["j-empty"], key), "")
        self.assertIsNone(restored["j-none"].final_output_path)
        config_path, expected_path, _ = self._job_paths_under(self._new_root(), "t1", "j-none")
        self.assertEqual(restored["j-none"].config_snapshot_path, str(config_path))
        self.assertEqual(restored["j-none"].expected_output_path, str(expected_path))

    def test_external_job_paths_are_strictly_unchanged(self):
        job = self._make_job("t1", "j1", "succeeded", base=self.external_dir)
        self._add_character("c1", [("t1", [job])])
        self.manager.save()
        before = {key: getattr(job, key) for key in self.JOB_PATH_KEYS}

        self.manager.rename("NewName")

        restored = self._all_jobs()[0]
        for key in self.JOB_PATH_KEYS:
            self.assertEqual(getattr(restored, key), before[key])
        self.assertTrue(Path(restored.final_output_path).is_file())

    def test_sibling_folder_sharing_only_a_textual_prefix_is_unchanged(self):
        backup_base = self.folder.parent / "OldNameBackup"
        job = self._make_job("t1", "j1", "succeeded", base=backup_base)
        # One field really lives under the renamed Workspace, so the
        # remapping of that field is proven in the very same Job.
        internal_config, _, _ = self._job_paths_under(self.folder, "t1", "j1")
        internal_config.parent.mkdir(parents=True, exist_ok=True)
        internal_config.write_bytes(b"{}")
        job.config_snapshot_path = str(internal_config)
        # A sibling that does not even exist on disk, with the same prefix.
        job.final_output_path = str(self.folder.parent / "OldNameX" / "out" / "lora.safetensors")
        self._add_character("c1", [("t1", [job])])
        self.manager.save()
        untouched_expected = job.expected_output_path
        untouched_final = job.final_output_path

        self.manager.rename("NewName")

        restored = self._all_jobs()[0]
        new_config, _, _ = self._job_paths_under(self._new_root(), "t1", "j1")
        self.assertEqual(restored.config_snapshot_path, str(new_config))
        self.assertEqual(restored.expected_output_path, untouched_expected)
        self.assertEqual(restored.final_output_path, untouched_final)
        self.assertTrue(Path(untouched_expected).is_file())

    def test_every_character_training_and_job_is_remapped_whatever_the_state(self):
        states = ("starting", "running", "succeeded", "failed", "cancelled", "unknown")
        first_jobs = [
            self._make_job(
                "t1", f"j-{state}", state,
                with_final=(state == "succeeded"),
                created_at=100.0 + index, ended_at=200.0 + index,
                error_message=f"error-{state}", imported_lora_id=f"lora-{state}",
            )
            for index, state in enumerate(states)
        ]
        self._add_character("c1", [
            ("t1", first_jobs),
            ("t2", [self._make_job("t2", "j-other-training", "succeeded")]),
        ])
        # A Character that is neither the first nor the principal one.
        self._add_character("c2", [("t3", [self._make_job("t3", "j-other-character", "running", with_final=False)])])
        self.manager.save()
        before_jobs = {job.job_id: job.to_dict() for job in self._all_jobs()}
        before_trainings = [
            {k: v for k, v in training.to_dict().items() if k != "jobs"}
            for character in self.manager.current_workspace.characters
            for training in character.trainings
        ]

        self.manager.rename("NewName")

        new_root = self._new_root()
        workspace = self.manager.current_workspace
        jobs = self._all_jobs()
        self.assertEqual(len(jobs), len(before_jobs))
        training_ids = {
            training.training_id
            for character in workspace.characters
            for training in character.trainings
            for job in training.jobs
        }
        self.assertEqual(training_ids, {"t1", "t2", "t3"})
        for job in jobs:
            owner = next(
                training.training_id
                for character in workspace.characters
                for training in character.trainings
                if job in training.jobs
            )
            expected_paths = self._job_paths_under(new_root, owner, job.job_id)
            self.assertEqual(job.config_snapshot_path, str(expected_paths[0]), job.job_id)
            self.assertEqual(job.expected_output_path, str(expected_paths[1]), job.job_id)
            if before_jobs[job.job_id]["final_output_path"]:
                self.assertEqual(job.final_output_path, str(expected_paths[2]), job.job_id)
            else:
                self.assertEqual(job.final_output_path, "", job.job_id)
            # Every other Job field is left exactly as it was.
            after = job.to_dict()
            for key, value in before_jobs[job.job_id].items():
                if key not in self.JOB_PATH_KEYS:
                    self.assertEqual(after[key], value, f"{job.job_id}.{key}")
        after_trainings = [
            {k: v for k, v in training.to_dict().items() if k != "jobs"}
            for character in workspace.characters
            for training in character.trainings
        ]
        self.assertEqual(after_trainings, before_trainings)

    def test_job_paths_persist_after_close_and_reopen(self):
        self._add_character("c1", [("t1", [self._make_job("t1", "j1", "succeeded")])])
        self.manager.save()

        self.manager.rename("NewName")
        new_root = self._new_root()
        self.manager.close()

        persisted = self._persisted_jobs(new_root)
        _, expected_path, _ = self._job_paths_under(new_root, "t1", "j1")
        self.assertEqual(persisted[0]["expected_output_path"], str(expected_path))

        reopened_manager = WorkspaceManager(event_bus=EventBus())
        workspace = reopened_manager.open(new_root)
        job = self._all_jobs(workspace)[0]
        config_path, expected_path, final_path = self._job_paths_under(new_root, "t1", "j1")
        self.assertEqual(job.config_snapshot_path, str(config_path))
        self.assertEqual(job.expected_output_path, str(expected_path))
        self.assertEqual(job.final_output_path, str(final_path))
        self.assertTrue(Path(job.final_output_path).is_file())

    def test_successive_renames_remap_the_job_paths_each_time(self):
        self._add_character("c1", [("t1", [self._make_job("t1", "j1", "succeeded")])])
        self.manager.save()

        self.manager.rename("MiddleName")
        self.manager.rename("FinalName")

        final_root = self.folder.parent / "FinalName"
        job = self._all_jobs()[0]
        config_path, expected_path, final_path = self._job_paths_under(final_root, "t1", "j1")
        self.assertEqual(job.config_snapshot_path, str(config_path))
        self.assertEqual(job.expected_output_path, str(expected_path))
        self.assertEqual(job.final_output_path, str(final_path))
        self.assertTrue(Path(job.final_output_path).is_file())
        self.assertEqual(
            self._persisted_jobs(final_root)[0]["final_output_path"], str(final_path)
        )

    def test_filesystem_rename_failure_leaves_job_paths_and_project_json_untouched(self):
        self._add_character("c1", [("t1", [self._make_job("t1", "j1", "succeeded")])])
        self.manager.save()
        original_workspace = self.manager.current_workspace
        before = {key: getattr(self._all_jobs()[0], key) for key in self.JOB_PATH_KEYS}
        project_json_before = (self.folder / "project.json").read_bytes()

        with patch.object(
            WorkspaceStorage, "rename_folder", side_effect=WorkspaceStorageError("boom")
        ):
            with self.assertRaises(WorkspaceManagerError):
                self.manager.rename("NewName")

        self.assertIs(self.manager.current_workspace, original_workspace)
        job = self._all_jobs()[0]
        for key in self.JOB_PATH_KEYS:
            self.assertEqual(getattr(job, key), before[key])
        self.assertTrue(Path(job.final_output_path).is_file())
        self.assertFalse(self._new_root().exists())
        self.assertEqual((self.folder / "project.json").read_bytes(), project_json_before)

    def test_save_failure_after_the_move_rolls_back_folder_memory_and_persisted_paths(self):
        self._add_character("c1", [("t1", [self._make_job("t1", "j1", "succeeded")])])
        self.manager.save()
        original_workspace = self.manager.current_workspace
        before = {key: getattr(self._all_jobs()[0], key) for key in self.JOB_PATH_KEYS}
        project_json_before = (self.folder / "project.json").read_bytes()
        published = []
        self.event_bus.subscribe(WORKSPACE_RENAMED, lambda payload: published.append(payload))

        with patch.object(
            WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")
        ):
            with self.assertRaises(WorkspaceManagerError):
                self.manager.rename("NewName")

        # Filesystem: the folder is back, the new one is gone, the output
        # file is reachable at its original location.
        self.assertTrue(self.folder.exists())
        self.assertFalse(self._new_root().exists())
        # Memory: the same Workspace object, Job paths still the old ones.
        self.assertIs(self.manager.current_workspace, original_workspace)
        job = self._all_jobs()[0]
        for key in self.JOB_PATH_KEYS:
            self.assertEqual(getattr(job, key), before[key])
        self.assertTrue(Path(job.final_output_path).is_file())
        # Disk: project.json is byte-for-byte what it was, old paths included.
        self.assertEqual((self.folder / "project.json").read_bytes(), project_json_before)
        persisted = self._persisted_jobs(self.folder)[0]
        for key in self.JOB_PATH_KEYS:
            self.assertEqual(persisted[key], before[key])
        self.assertEqual(published, [])

    def test_previously_remapped_fields_are_still_remapped_alongside_job_paths(self):
        image_path = self.folder / "images" / "img.png"
        model_path = self.folder / "models" / "checkpoints" / "model.safetensors"
        workflow_path = self.folder / "workflow.json"
        lora_file_path = self.folder / "models" / "loras" / "lora.safetensors"
        for path in (image_path, model_path, workflow_path, lora_file_path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"data")
        self.manager.current_workspace.images.append(Image(image_id="i1", file_path=str(image_path)))
        self.manager.current_workspace.models.append(Model(model_id="m1", name="M", file_path=str(model_path)))
        self.manager.current_workspace.workflows.append(Workflow(workflow_id="w1", name="W", file_path=str(workflow_path)))
        character = self._add_character("c1", [("t1", [self._make_job("t1", "j1", "succeeded")])])
        character.loras.append(LoRA(lora_id="l1", name="L", files=[str(lora_file_path)]))
        dataset = Dataset(dataset_id="d1", name="Main")
        dataset.images.append(Image(image_id="i2", file_path=str(image_path)))
        character.datasets.append(dataset)
        self.manager.save()

        self.manager.rename("NewName")

        new_root = self._new_root()
        workspace = self.manager.current_workspace
        self.assertEqual(workspace.images[0].file_path, str(new_root / "images" / "img.png"))
        self.assertEqual(
            workspace.models[0].file_path,
            str(new_root / "models" / "checkpoints" / "model.safetensors"),
        )
        self.assertEqual(workspace.workflows[0].file_path, str(new_root / "workflow.json"))
        restored_character = workspace.characters[0]
        self.assertEqual(
            restored_character.loras[0].files[0],
            str(new_root / "models" / "loras" / "lora.safetensors"),
        )
        self.assertEqual(
            restored_character.datasets[0].images[0].file_path,
            str(new_root / "images" / "img.png"),
        )
        self.assertEqual(
            restored_character.trainings[0].jobs[0].final_output_path,
            str(self._job_paths_under(new_root, "t1", "j1")[2]),
        )


class WorkspaceStorageAtomicSaveTest(unittest.TestCase):
    """
    Mission 027: WorkspaceStorage.save()'s atomic-write hardening
    (temp file + os.replace()) — the dependency the rollback strategy in
    WorkspaceRenameTest relies on. Verifies the pre-existing project.json
    survives a real mid-write failure untouched, with no stray temp file
    left behind, and that a successful save still behaves exactly as
    before.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "AtomicSaveProject"
        self.folder.mkdir()
        WorkspaceStorage.save(self.folder, {"name": "Original", "version": "0.4"})

    def test_failure_before_replace_leaves_existing_project_json_intact(self):
        original_bytes = (self.folder / "project.json").read_bytes()

        with patch(
            "src.infrastructure.storage.workspace_storage.json.dump",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(WorkspaceStorageError):
                WorkspaceStorage.save(self.folder, {"name": "New", "version": "0.4"})

        self.assertEqual((self.folder / "project.json").read_bytes(), original_bytes)

    def test_failure_before_replace_does_not_leave_a_stray_temp_file(self):
        with patch(
            "src.infrastructure.storage.workspace_storage.json.dump",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(WorkspaceStorageError):
                WorkspaceStorage.save(self.folder, {"name": "New", "version": "0.4"})

        leftover = [p for p in self.folder.iterdir() if p.name != "project.json"]
        self.assertEqual(leftover, [])

    def test_successful_save_still_produces_correct_content(self):
        WorkspaceStorage.save(self.folder, {"name": "Renamed", "version": "0.4"})

        with open(self.folder / "project.json", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["name"], "Renamed")

    def test_fsync_receives_the_tempfiles_own_descriptor_before_replace(self):
        """
        Mission 140: proves the exact ordering write -> flush -> fsync ->
        replace, and that the fd passed to os.fsync() is genuinely the
        tempfile's own descriptor (captured independently from
        tempfile.mkstemp()'s own return value) rather than some other fd.
        """
        call_order = []
        captured = {}
        real_mkstemp = tempfile.mkstemp
        real_fsync = os.fsync
        real_replace = os.replace

        def recording_mkstemp(*args, **kwargs):
            fd, path = real_mkstemp(*args, **kwargs)
            captured["fd"] = fd
            return fd, path

        def recording_fsync(fd):
            call_order.append(("fsync", fd))
            return real_fsync(fd)

        def recording_replace(*args, **kwargs):
            call_order.append(("replace", args))
            return real_replace(*args, **kwargs)

        with patch(
            "src.infrastructure.storage.workspace_storage.tempfile.mkstemp",
            side_effect=recording_mkstemp,
        ), patch(
            "src.infrastructure.storage.workspace_storage.os.fsync",
            side_effect=recording_fsync,
        ), patch(
            "src.infrastructure.storage.workspace_storage.os.replace",
            side_effect=recording_replace,
        ):
            WorkspaceStorage.save(self.folder, {"name": "New", "version": "0.4"})

        self.assertEqual([step[0] for step in call_order], ["fsync", "replace"])
        self.assertEqual(call_order[0][1], captured["fd"])

    def test_fsync_failure_leaves_existing_project_json_intact_and_never_calls_replace(self):
        original_bytes = (self.folder / "project.json").read_bytes()
        replace_calls = []
        real_replace = os.replace

        def recording_replace(*args, **kwargs):
            replace_calls.append(args)
            return real_replace(*args, **kwargs)

        with patch(
            "src.infrastructure.storage.workspace_storage.os.fsync",
            side_effect=OSError("disk full during fsync"),
        ), patch(
            "src.infrastructure.storage.workspace_storage.os.replace",
            side_effect=recording_replace,
        ):
            with self.assertRaises(WorkspaceStorageError) as ctx:
                WorkspaceStorage.save(self.folder, {"name": "New", "version": "0.4"})

        self.assertEqual(replace_calls, [])
        self.assertEqual((self.folder / "project.json").read_bytes(), original_bytes)
        self.assertIsInstance(ctx.exception.__cause__, OSError)

    def test_fsync_failure_does_not_leave_a_stray_temp_file(self):
        with patch(
            "src.infrastructure.storage.workspace_storage.os.fsync",
            side_effect=OSError("disk full during fsync"),
        ):
            with self.assertRaises(WorkspaceStorageError):
                WorkspaceStorage.save(self.folder, {"name": "New", "version": "0.4"})

        leftover = [p for p in self.folder.iterdir() if p.name != "project.json"]
        self.assertEqual(leftover, [])


class WorkspaceStorageRenameFolderErrorTest(unittest.TestCase):
    """
    Mission 027 real smoke test follow-up: WorkspaceStorage.rename_folder()
    must raise the distinct WorkspaceRenamePermissionError only for a real
    PermissionError (WinError 5 on Windows) — any other OSError keeps
    raising the plain WorkspaceStorageError, unchanged.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.old_root = Path(self.tmp_dir) / "Source"
        self.old_root.mkdir()
        self.new_root = Path(self.tmp_dir) / "Target"

    def test_permission_error_raises_the_specific_subclass(self):
        with patch.object(Path, "rename", side_effect=PermissionError("Access is denied")):
            with self.assertRaises(StorageRenamePermissionError):
                WorkspaceStorage.rename_folder(self.old_root, self.new_root)

    def test_other_os_error_raises_the_plain_base_class_only(self):
        with patch.object(Path, "rename", side_effect=OSError("some other failure")):
            with self.assertRaises(WorkspaceStorageError) as ctx:
                WorkspaceStorage.rename_folder(self.old_root, self.new_root)

        self.assertNotIsInstance(ctx.exception, StorageRenamePermissionError)

    def test_successful_rename_is_unaffected(self):
        WorkspaceStorage.rename_folder(self.old_root, self.new_root)

        self.assertFalse(self.old_root.exists())
        self.assertTrue(self.new_root.exists())


class WorkspaceStorageCopyIntoWorkspaceTest(unittest.TestCase):
    """
    Mission 028: WorkspaceStorage.is_inside()/copy_into_workspace() —
    the collision-safe copy primitive add_images() is built on, and
    the "already interior" short-circuit that keeps a source already
    under Workspace.root (e.g. an Inference Accept output, or a file
    re-selected directly from images/) from ever being copied onto
    itself. See MISSION_028.md sections 4/6.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.root = Path(self.tmp_dir) / "Workspace"
        self.root.mkdir()
        self.destination = self.root / "images"
        self.external_dir = Path(self.tmp_dir) / "External"
        self.external_dir.mkdir()

    # --- is_inside() ---

    def test_is_inside_true_for_direct_child(self):
        self.assertTrue(WorkspaceStorage.is_inside(self.root / "images" / "a.png", self.root))

    def test_is_inside_true_for_deeply_nested_path(self):
        self.assertTrue(
            WorkspaceStorage.is_inside(
                self.root / "datasets" / "d1" / "a.png", self.root
            )
        )

    def test_is_inside_true_for_root_itself(self):
        self.assertTrue(WorkspaceStorage.is_inside(self.root, self.root))

    def test_is_inside_false_for_a_sibling_folder(self):
        self.assertFalse(WorkspaceStorage.is_inside(self.external_dir / "a.png", self.root))

    def test_is_inside_case_insensitive_on_windows(self):
        upper_root = Path(str(self.root).upper())
        self.assertTrue(WorkspaceStorage.is_inside(self.root / "images" / "a.png", upper_root))

    def test_is_inside_works_for_a_path_that_no_longer_exists(self):
        missing = self.root / "images" / "deleted.png"
        self.assertTrue(WorkspaceStorage.is_inside(missing, self.root))

    # --- copy_into_workspace(): external source ---

    def test_external_source_is_copied_and_source_kept_intact(self):
        source = self.external_dir / "photo.png"
        source.write_bytes(b"fake-bytes")

        result = WorkspaceStorage.copy_into_workspace(source, self.destination, self.root)

        self.assertEqual(result, self.destination / "photo.png")
        self.assertEqual(result.read_bytes(), b"fake-bytes")
        self.assertTrue(source.exists())
        self.assertEqual(source.read_bytes(), b"fake-bytes")

    def test_destination_folder_created_defensively(self):
        source = self.external_dir / "photo.png"
        source.write_bytes(b"fake-bytes")
        nested_destination = self.root / "datasets" / "brand-new-dataset-id"
        self.assertFalse(nested_destination.exists())

        WorkspaceStorage.copy_into_workspace(source, nested_destination, self.root)

        self.assertTrue(nested_destination.exists())

    def test_collision_resolved_with_numeric_suffix_never_overwriting(self):
        (self.destination).mkdir(parents=True)
        (self.destination / "photo.png").write_bytes(b"original-content")

        source = self.external_dir / "photo.png"
        source.write_bytes(b"new-content")

        result = WorkspaceStorage.copy_into_workspace(source, self.destination, self.root)

        self.assertEqual(result, self.destination / "photo_1.png")
        self.assertEqual((self.destination / "photo.png").read_bytes(), b"original-content")
        self.assertEqual(result.read_bytes(), b"new-content")

    def test_second_collision_uses_next_numeric_suffix(self):
        self.destination.mkdir(parents=True)
        (self.destination / "photo.png").write_bytes(b"a")
        (self.destination / "photo_1.png").write_bytes(b"b")

        source = self.external_dir / "photo.png"
        source.write_bytes(b"c")

        result = WorkspaceStorage.copy_into_workspace(source, self.destination, self.root)

        self.assertEqual(result, self.destination / "photo_2.png")

    def test_missing_source_raises_workspace_storage_error(self):
        missing_source = self.external_dir / "does_not_exist.png"

        with self.assertRaises(WorkspaceStorageError):
            WorkspaceStorage.copy_into_workspace(missing_source, self.destination, self.root)

    def test_copy_failure_cleans_up_partial_destination_file(self):
        source = self.external_dir / "photo.png"
        source.write_bytes(b"fake-bytes")

        with patch(
            "src.infrastructure.storage.workspace_storage.shutil.copy2",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(WorkspaceStorageError):
                WorkspaceStorage.copy_into_workspace(source, self.destination, self.root)

        self.assertEqual(list(self.destination.iterdir()), [])

    # --- copy_into_workspace(): already-internal source ---

    def test_source_already_at_destination_is_reused_without_copy(self):
        self.destination.mkdir(parents=True)
        already_there = self.destination / "photo.png"
        already_there.write_bytes(b"already-here")

        with patch(
            "src.infrastructure.storage.workspace_storage.shutil.copy2"
        ) as copy2_mock:
            result = WorkspaceStorage.copy_into_workspace(
                already_there, self.destination, self.root
            )

        copy2_mock.assert_not_called()
        self.assertEqual(result, already_there.resolve())

    def test_source_internal_but_in_a_different_subfolder_is_still_reused_without_copy(self):
        # e.g. a generated image already under <root>/outputs/, being
        # "imported" into images/ — Mission 028 section 6.1's broad
        # "anywhere under root" rule, not just an exact-folder match.
        outputs_dir = self.root / "outputs"
        outputs_dir.mkdir(parents=True)
        generated = outputs_dir / "generated.png"
        generated.write_bytes(b"generated-bytes")

        with patch(
            "src.infrastructure.storage.workspace_storage.shutil.copy2"
        ) as copy2_mock:
            result = WorkspaceStorage.copy_into_workspace(
                generated, self.destination, self.root
            )

        copy2_mock.assert_not_called()
        self.assertEqual(result, generated.resolve())
        # Never moved/duplicated into images/ either.
        self.assertFalse((self.destination / "generated.png").exists())


class WorkspaceManagerAddImagesCopyTest(unittest.TestCase):
    """
    Mission 028: WorkspaceManager.add_images() — real physical copy
    into <workspace_root>/images/, best-effort partial-failure
    handling, the added/failed/skipped ImportResult contract, and the
    "already interior" reuse path. See MISSION_028.md sections 9/10.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "Project"
        self.external_dir = Path(self.tmp_dir) / "External"
        self.external_dir.mkdir()

        self.event_bus = EventBus()
        self.manager = WorkspaceManager(event_bus=self.event_bus)
        self.manager.create(self.folder)

    def _external(self, name, content=b"fake-bytes"):
        path = self.external_dir / name
        path.write_bytes(content)
        return str(path)

    def test_no_current_workspace_returns_empty_result(self):
        manager = WorkspaceManager()
        result = manager.add_images([self._external("a.png")])
        self.assertEqual(result, (0, [], []))

    def test_import_result_reports_added_count_and_persisted_path(self):
        result = self.manager.add_images([self._external("photo.png")])

        self.assertEqual(result.added, 1)
        self.assertEqual(result.failed, [])
        self.assertEqual(result.skipped, [])
        self.assertEqual(
            self.manager.current_workspace.images[0].file_path,
            str(self.folder / "images" / "photo.png"),
        )

    def test_source_stays_intact_after_import(self):
        source = self._external("photo.png")
        self.manager.add_images([source])

        self.assertTrue(Path(source).exists())
        self.assertEqual(Path(source).read_bytes(), b"fake-bytes")

    def test_two_different_sources_same_name_never_overwrite_each_other(self):
        first = self.external_dir / "photo.png"
        first.write_bytes(b"first-content")

        second_dir = Path(self.tmp_dir) / "External2"
        second_dir.mkdir()
        second = second_dir / "photo.png"
        second.write_bytes(b"second-content")

        result = self.manager.add_images([str(first), str(second)])

        self.assertEqual(result.added, 2)
        images = self.manager.current_workspace.images
        self.assertEqual(
            {img.file_path for img in images},
            {
                str(self.folder / "images" / "photo.png"),
                str(self.folder / "images" / "photo_1.png"),
            },
        )
        contents = {Path(img.file_path).read_bytes() for img in images}
        self.assertEqual(contents, {b"first-content", b"second-content"})

    def test_duplicate_source_within_the_same_batch_is_skipped_not_failed(self):
        source = self._external("photo.png")

        result = self.manager.add_images([source, source])

        self.assertEqual(result.added, 1)
        self.assertEqual(result.failed, [])
        self.assertEqual(result.skipped, [source])
        self.assertEqual(len(self.manager.current_workspace.images), 1)

    def test_partial_failure_does_not_block_the_rest_of_the_batch(self):
        good = self._external("good.png")
        missing = str(self.external_dir / "missing.png")

        result = self.manager.add_images([good, missing])

        self.assertEqual(result.added, 1)
        self.assertEqual(result.failed, [missing])
        self.assertEqual(
            self.manager.current_workspace.images[0].file_path,
            str(self.folder / "images" / "good.png"),
        )

    def test_no_image_persisted_for_a_failed_copy(self):
        missing = str(self.external_dir / "missing.png")

        self.manager.add_images([missing])

        self.assertEqual(self.manager.current_workspace.images, [])
        with open(self.folder / "project.json", encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk["images"], [])

    def test_copy_failure_is_wrapped_and_reported_as_failed_not_raised(self):
        source = self._external("photo.png")

        with patch(
            "src.infrastructure.storage.workspace_storage.shutil.copy2",
            side_effect=OSError("disk full"),
        ):
            result = self.manager.add_images([source])

        self.assertEqual(result.added, 0)
        self.assertEqual(result.failed, [source])

    def test_already_internal_source_is_reused_without_a_new_copy(self):
        source = self._external("photo.png")
        self.manager.add_images([source])
        internal_path = self.manager.current_workspace.images[0].file_path

        with patch(
            "src.infrastructure.storage.workspace_storage.shutil.copy2"
        ) as copy2_mock:
            result = self.manager.add_images([internal_path])

        copy2_mock.assert_not_called()
        self.assertEqual(result.added, 0)
        self.assertEqual(result.skipped, [internal_path])
        self.assertEqual(len(self.manager.current_workspace.images), 1)

    # --- Mission 067: rollback + compensation on a save() failure ---

    def test_save_failure_rolls_back_domain_and_deletes_the_new_copy(self):
        source = self._external("photo.png")

        with patch.object(WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")):
            with self.assertRaises(WorkspaceManagerError):
                self.manager.add_images([source])

        self.assertEqual(self.manager.current_workspace.images, [])
        self.assertFalse((self.folder / "images" / "photo.png").exists())
        self.assertTrue(Path(source).exists())
        self.assertEqual(Path(source).read_bytes(), b"fake-bytes")
        with open(self.folder / "project.json", encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk["images"], [])

    def test_save_failure_with_a_passthrough_source_never_deletes_it(self):
        # Mirrors InferencePage's Accept flow: a file already located
        # under workspace_root (e.g. outputs/) but not yet registered
        # in Workspace.images — copy_into_workspace() recognizes it and
        # returns it unchanged, so this call never creates a new copy
        # at all; only the Domain entry may ever be rolled back.
        outputs_dir = self.folder / "outputs"
        outputs_dir.mkdir(exist_ok=True)
        pending = outputs_dir / "generated.png"
        pending.write_bytes(b"generated-bytes")

        with patch.object(WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")):
            with self.assertRaises(WorkspaceManagerError):
                self.manager.add_images([str(pending)])

        self.assertEqual(self.manager.current_workspace.images, [])
        self.assertTrue(pending.exists())
        self.assertEqual(pending.read_bytes(), b"generated-bytes")

    def test_retry_after_save_failure_is_a_genuine_new_attempt(self):
        source = self._external("photo.png")

        with patch.object(WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")):
            with self.assertRaises(WorkspaceManagerError):
                self.manager.add_images([source])

        # The failed copy was cleaned up by the rollback above, so this
        # retry finds no leftover file at the natural name — never a
        # "_1" suffix caused by an orphan from the first attempt.
        result = self.manager.add_images([source])

        self.assertEqual(result.added, 1)
        self.assertEqual(
            self.manager.current_workspace.images[0].file_path,
            str(self.folder / "images" / "photo.png"),
        )
        self.assertFalse((self.folder / "images" / "photo_1.png").exists())

    def test_cleanup_failure_preserves_the_original_persistence_error(self):
        source = self._external("photo.png")

        with patch.object(
            WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")
        ), patch.object(Path, "unlink", side_effect=PermissionError("locked")):
            with self.assertRaises(WorkspaceManagerError) as ctx:
                self.manager.add_images([source])

        message = str(ctx.exception)
        self.assertIn("disk full", message)
        self.assertIn("orphaned", message)
        # The Domain rollback still happens even though the physical
        # cleanup itself failed — the two are independent guarantees.
        self.assertEqual(self.manager.current_workspace.images, [])
        self.assertTrue(Path(source).exists())

    def test_multi_file_save_failure_never_touches_preexisting_images(self):
        existing_source = self._external("existing.png", b"existing-bytes")
        self.manager.add_images([existing_source])
        preexisting_images = list(self.manager.current_workspace.images)

        new_source_1 = self._external("new1.png")
        new_source_2 = self._external("new2.png")

        with patch.object(WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")):
            with self.assertRaises(WorkspaceManagerError):
                self.manager.add_images([new_source_1, new_source_2])

        self.assertEqual(self.manager.current_workspace.images, preexisting_images)
        self.assertIs(self.manager.current_workspace.images[0], preexisting_images[0])
        self.assertFalse((self.folder / "images" / "new1.png").exists())
        self.assertFalse((self.folder / "images" / "new2.png").exists())
        self.assertTrue((self.folder / "images" / "existing.png").exists())

    def test_reopening_after_close_preserves_the_copied_image(self):
        source = self._external("photo.png")
        self.manager.add_images([source])
        expected_path = str(self.folder / "images" / "photo.png")

        self.manager.close()

        reopened = WorkspaceManager(event_bus=EventBus())
        reopened.open(self.folder)

        self.assertEqual(reopened.current_workspace.images[0].file_path, expected_path)
        self.assertTrue(Path(expected_path).exists())

    def test_legacy_project_json_with_external_reference_still_loads_unchanged(self):
        # Mission 028 introduces no retroactive migration — a
        # pre-existing external Image.file_path is read back exactly
        # as stored, no copy attempted at load time.
        legacy_external_path = str(self.external_dir / "legacy.png")
        Path(legacy_external_path).write_bytes(b"legacy-bytes")

        data = self.manager.current_workspace.to_dict()
        data["images"] = [{"image_id": "legacy-1", "file_path": legacy_external_path}]
        WorkspaceStorage.save(self.folder, data)

        reopened = WorkspaceManager(event_bus=EventBus())
        workspace = reopened.open(self.folder)

        self.assertEqual(workspace.images[0].file_path, legacy_external_path)

    # --- Mission 028 second smoke test: preview_collisions()/renames ---

    def test_preview_collisions_empty_when_nothing_collides(self):
        self.assertEqual(self.manager.preview_collisions([self._external("photo.png")]), [])

    def test_preview_collisions_reports_suggested_name_for_a_real_collision(self):
        # Distinct case 1 (architect's smoke test report): the exact
        # same external source re-imported a second time — Mission 028
        # deliberately never dedups this by content, so it is reported
        # as a genuine name collision, not silently skipped.
        source = self._external("photo.png")
        self.manager.add_images([source])

        collisions = self.manager.preview_collisions([source])

        self.assertEqual(len(collisions), 1)
        self.assertEqual(collisions[0].source, source)
        self.assertEqual(collisions[0].suggested_name, "photo_1.png")

    def test_preview_collisions_reports_two_different_files_sharing_a_name(self):
        # Distinct case 2: two genuinely different external files that
        # merely happen to share a filename.
        first = self._external("shared.png", b"first")
        second_dir = Path(self.tmp_dir) / "External2"
        second_dir.mkdir()
        second = second_dir / "shared.png"
        second.write_bytes(b"second")

        self.manager.add_images([first])
        collisions = self.manager.preview_collisions([str(second)])

        self.assertEqual(len(collisions), 1)
        self.assertEqual(collisions[0].source, str(second))
        self.assertEqual(collisions[0].suggested_name, "shared_1.png")

    def test_preview_collisions_empty_for_a_source_already_exactly_in_images(self):
        # Distinct case 3: a source already sitting exactly inside
        # Workspace/images/ is never a naming collision (it is not
        # given a new name at all — see is_inside()/section 6) —
        # confirms it never reaches the collision dialog either.
        source = self._external("photo.png")
        self.manager.add_images([source])
        internal_path = self.manager.current_workspace.images[0].file_path

        self.assertEqual(self.manager.preview_collisions([internal_path]), [])

    def test_preview_collisions_within_a_single_batch_accounts_for_earlier_entries(self):
        # Two brand-new external files sharing a name, submitted in the
        # very same call — neither is on disk yet at preview time, so
        # the second must still be predicted as colliding with the
        # first's own (not-yet-written) claim.
        first = self._external("new.png", b"a")
        second_dir = Path(self.tmp_dir) / "External2"
        second_dir.mkdir()
        second = second_dir / "new.png"
        second.write_bytes(b"b")

        collisions = self.manager.preview_collisions([first, str(second)])

        self.assertEqual(len(collisions), 1)
        self.assertEqual(collisions[0].source, str(second))
        self.assertEqual(collisions[0].suggested_name, "new_1.png")

    def test_preview_collisions_ignores_a_duplicate_source_within_the_batch(self):
        source = self._external("photo.png")
        self.assertEqual(self.manager.preview_collisions([source, source]), [])

    def test_add_images_uses_the_requested_rename_instead_of_auto_suffix(self):
        existing = self._external("photo.png")
        self.manager.add_images([existing])

        new_source = self._external("also_photo.png", b"different")
        result = self.manager.add_images(
            [new_source], renames={new_source: "custom_name.png"}
        )

        self.assertEqual(result.added, 1)
        expected = self.folder / "images" / "custom_name.png"
        self.assertTrue(expected.exists())
        self.assertFalse((self.folder / "images" / "photo_1.png").exists())
        self.assertEqual(
            self.manager.current_workspace.images[-1].file_path, str(expected)
        )

    def test_add_images_requested_name_already_taken_is_reported_as_failed(self):
        self.manager.add_images([self._external("taken.png")])

        new_source = self._external("other.png")
        result = self.manager.add_images(
            [new_source], renames={new_source: "taken.png"}
        )

        self.assertEqual(result.added, 0)
        self.assertEqual(result.failed, [new_source])

    def test_add_images_without_renames_still_falls_back_to_silent_auto_suffix(self):
        # The underlying primitive's default behavior is deliberately
        # preserved (architect's explicit instruction: "ne supprime pas
        # la primitive collision-safe côté Infrastructure") — only the
        # UI-driven import flow now asks first via preview_collisions().
        self.manager.add_images([self._external("photo.png")])
        result = self.manager.add_images([self._external("photo.png", b"other")])

        self.assertEqual(result.added, 1)
        self.assertTrue((self.folder / "images" / "photo_1.png").exists())

    def test_add_images_without_generation_metadata_by_path_is_unchanged(self):
        # Mission 123: ImagesPage's own call site never passes this
        # parameter -- omitting it must remain byte-for-byte identical
        # to add_images()'s behavior before this parameter existed.
        result = self.manager.add_images([self._external("photo.png")])

        self.assertEqual(result.added, 1)
        self.assertIsNone(self.manager.current_workspace.images[0].generation_metadata)

    def test_add_images_attaches_generation_metadata_keyed_by_source_path(self):
        source = self._external("generated.png")
        metadata = GenerationMetadata(engine="comfyui", prompt="a portrait", seed=42)

        result = self.manager.add_images(
            [source], generation_metadata_by_path={source: metadata}
        )

        self.assertEqual(result.added, 1)
        image = self.manager.current_workspace.images[0]
        self.assertIs(image.generation_metadata, metadata)

    def test_output_size_fields_survive_save_close_and_reopen_in_a_temporary_project(self):
        source = self._external("generated.png")
        metadata = GenerationMetadata(
            engine="forge", width=936, height=1672,
            size_mode="custom", aspect_mode="stretch",
            requested_width=936, requested_height=1672,
        )
        self.manager.add_images([source], generation_metadata_by_path={source: metadata})
        self.manager.close()

        reopened = WorkspaceManager(event_bus=EventBus())
        reopened.open(self.folder)
        restored = reopened.current_workspace.images[0].generation_metadata

        self.assertEqual((restored.width, restored.height), (936, 1672))
        self.assertEqual(restored.size_mode, "custom")
        self.assertEqual(restored.aspect_mode, "stretch")
        self.assertEqual((restored.requested_width, restored.requested_height), (936, 1672))

    def test_legacy_project_json_generation_metadata_reads_with_size_defaults_and_is_not_rewritten(self):
        data = self.manager.current_workspace.to_dict()
        data["images"] = [{
            "image_id": "legacy-1",
            "file_path": "legacy.png",
            "generation_metadata": {
                "engine": "comfyui", "width": 512, "height": 512,
                "references": [{"path": "ref.png", "role": "pose_composition"}],
            },
        }]
        WorkspaceStorage.save(self.folder, data)

        reopened = WorkspaceManager(event_bus=EventBus())
        restored = reopened.open(self.folder).images[0].generation_metadata

        # width/height are read back exactly as stored, never corrected.
        self.assertEqual((restored.width, restored.height), (512, 512))
        self.assertEqual(restored.size_mode, "")
        self.assertEqual(restored.aspect_mode, "")
        self.assertEqual((restored.requested_width, restored.requested_height), (0, 0))

    def test_add_images_generation_metadata_by_path_multiple_images_stay_independent(self):
        first_source = self._external("first.png")
        second_source = self._external("second.png")
        first_metadata = GenerationMetadata(engine="comfyui", prompt="first", seed=1)
        second_metadata = GenerationMetadata(engine="forge", prompt="second", seed=2)

        result = self.manager.add_images(
            [first_source, second_source],
            generation_metadata_by_path={
                first_source: first_metadata,
                second_source: second_metadata,
            },
        )

        self.assertEqual(result.added, 2)
        images = self.manager.current_workspace.images
        self.assertIs(images[0].generation_metadata, first_metadata)
        self.assertIs(images[1].generation_metadata, second_metadata)

        # An image not covered by the map stays without metadata --
        # several images in the same call never cross-contaminate.
        third_source = self._external("third.png")
        self.manager.add_images(
            [third_source], generation_metadata_by_path={first_source: first_metadata}
        )
        self.assertIsNone(self.manager.current_workspace.images[-1].generation_metadata)

    def test_add_images_generation_metadata_by_path_keys_by_source_not_effective_path(self):
        # Mission 123: the map must be looked up with the original
        # source path (pre-rename/copy), the same key space renames
        # already uses -- never the final, possibly auto-suffixed
        # effective_path.
        self.manager.add_images([self._external("photo.png")])

        colliding_source = self._external("photo.png", b"different")
        metadata = GenerationMetadata(engine="comfyui", prompt="collides", seed=99)

        result = self.manager.add_images(
            [colliding_source],
            generation_metadata_by_path={colliding_source: metadata},
        )

        self.assertEqual(result.added, 1)
        new_image = self.manager.current_workspace.images[-1]
        self.assertTrue(new_image.file_path.endswith("photo_1.png"))
        self.assertIs(new_image.generation_metadata, metadata)


class WorkspaceManagerRemoveImagesTest(unittest.TestCase):
    """
    Mission 046: WorkspaceManager.images_referenced_by_datasets()/
    preview_image_removal()/remove_images() — real physical deletion
    only for a file both inside workspace_root and still present on
    disk, atomic blocking if any requested path is still referenced by
    a Dataset (any Character — cardinality is technically unconstrained,
    Missions 026/036), and the safety guarantee that a path external to
    the Workspace (or missing) is never unlinked. A path's mere
    presence in Workspace.images is never treated as a guarantee of
    physical ownership — see WorkspaceManagerAddImagesCopyTest's own
    external-path tests above for the pre-existing precedent this
    mission builds on.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "Project"
        self.external_dir = Path(self.tmp_dir) / "External"
        self.external_dir.mkdir()

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.character_manager = CharacterManager(self.workspace_manager, event_bus=self.event_bus)
        self.dataset_manager = DatasetManager(
            self.character_manager, self.workspace_manager, event_bus=self.event_bus
        )
        create_workspace_with_default_character(self.workspace_manager, self.character_manager, self.folder)

    def _internal_image(self, name="photo.png"):
        source = self.external_dir / name
        source.write_bytes(b"fake-bytes")
        self.workspace_manager.add_images([str(source)])
        return self.workspace_manager.current_workspace.images[-1].file_path

    def _external_image(self, name="outside.png"):
        path = str(self.external_dir / name)
        Path(path).write_bytes(b"external-bytes")
        self.workspace_manager.current_workspace.images.append(
            Image(image_id=f"ext-{name}", file_path=path)
        )
        return path

    # --- preview_image_removal() ---

    def test_preview_classifies_internal_present_file_as_deletable(self):
        internal_path = self._internal_image()

        preview = self.workspace_manager.preview_image_removal([internal_path])

        self.assertEqual(preview.deletable, [internal_path])
        self.assertEqual(preview.reference_only, [])

    def test_preview_classifies_external_file_as_reference_only(self):
        external_path = self._external_image()

        preview = self.workspace_manager.preview_image_removal([external_path])

        self.assertEqual(preview.deletable, [])
        self.assertEqual(preview.reference_only, [external_path])

    def test_preview_classifies_missing_internal_path_as_reference_only(self):
        internal_path = self._internal_image()
        Path(internal_path).unlink()

        preview = self.workspace_manager.preview_image_removal([internal_path])

        self.assertEqual(preview.deletable, [])
        self.assertEqual(preview.reference_only, [internal_path])

    # --- images_referenced_by_datasets() ---

    def test_referenced_by_datasets_empty_when_no_dataset_uses_the_path(self):
        internal_path = self._internal_image()

        self.assertEqual(self.workspace_manager.images_referenced_by_datasets([internal_path]), {})

    def test_referenced_by_datasets_detects_a_single_dataset(self):
        internal_path = self._internal_image()
        dataset = self.dataset_manager.create("Portraits")
        self.dataset_manager.select(dataset.dataset_id)
        self.dataset_manager.add_images([internal_path])

        referenced = self.workspace_manager.images_referenced_by_datasets([internal_path])

        self.assertEqual(referenced, {"Portraits": [internal_path]})

    def test_referenced_by_datasets_detects_multiple_datasets_sharing_the_same_file(self):
        internal_path = self._internal_image()
        dataset_a = self.dataset_manager.create("A")
        self.dataset_manager.select(dataset_a.dataset_id)
        self.dataset_manager.add_images([internal_path])
        dataset_b = self.dataset_manager.create("B")
        self.dataset_manager.select(dataset_b.dataset_id)
        self.dataset_manager.add_images([internal_path])

        referenced = self.workspace_manager.images_referenced_by_datasets([internal_path])

        self.assertEqual(set(referenced.keys()), {"A", "B"})

    def test_referenced_by_datasets_detects_reference_from_a_non_principal_character(self):
        # Cardinality is technically unconstrained (Missions 026/036) —
        # a Dataset belonging to a second, non-principal Character must
        # still be detected, not only principal_character's own.
        internal_path = self._internal_image()
        second_character = self.character_manager.create("Second")
        self.character_manager.select(second_character.character_id)
        dataset = self.dataset_manager.create("Other")
        self.dataset_manager.select(dataset.dataset_id)
        self.dataset_manager.add_images([internal_path])

        referenced = self.workspace_manager.images_referenced_by_datasets([internal_path])

        self.assertEqual(referenced, {"Other": [internal_path]})

    # --- remove_images(): real deletion / reference-only / atomic blocking ---

    def test_remove_images_deletes_internal_present_file_and_removes_reference(self):
        internal_path = self._internal_image()

        result = self.workspace_manager.remove_images([internal_path])

        self.assertEqual(result.deleted, [internal_path])
        self.assertEqual(result.reference_only, [])
        self.assertEqual(result.blocked_by, {})
        self.assertEqual(result.deletion_failed, [])
        self.assertFalse(Path(internal_path).exists())
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

    def test_remove_images_never_deletes_an_external_file(self):
        external_path = self._external_image()

        result = self.workspace_manager.remove_images([external_path])

        self.assertEqual(result.deleted, [])
        self.assertEqual(result.reference_only, [external_path])
        self.assertTrue(Path(external_path).exists())
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

    def test_remove_images_removes_reference_for_an_already_missing_internal_file_without_error(self):
        internal_path = self._internal_image()
        Path(internal_path).unlink()

        result = self.workspace_manager.remove_images([internal_path])

        self.assertEqual(result.deleted, [])
        self.assertEqual(result.reference_only, [internal_path])
        # Mission 066: an already-missing file was never a deletion
        # candidate in the first place (classified reference_only
        # before any unlink() is even considered) — never reported as
        # a deletion_failed, which is reserved for a real unlink()
        # attempt that failed.
        self.assertEqual(result.deletion_failed, [])
        self.assertEqual(self.workspace_manager.current_workspace.images, [])

    def test_remove_images_handles_a_mixed_selection_in_one_call(self):
        internal_path = self._internal_image("a.png")
        external_path = self._external_image()

        result = self.workspace_manager.remove_images([internal_path, external_path])

        self.assertEqual(result.deleted, [internal_path])
        self.assertEqual(result.reference_only, [external_path])
        self.assertFalse(Path(internal_path).exists())
        self.assertTrue(Path(external_path).exists())

    def test_remove_images_blocks_atomically_if_any_selected_image_is_referenced(self):
        internal_path = self._internal_image("a.png")
        other_path = self._internal_image("b.png")
        dataset = self.dataset_manager.create("Portraits")
        self.dataset_manager.select(dataset.dataset_id)
        self.dataset_manager.add_images([internal_path])

        result = self.workspace_manager.remove_images([internal_path, other_path])

        self.assertEqual(result.blocked_by, {"Portraits": [internal_path]})
        self.assertEqual(result.deleted, [])
        self.assertEqual(result.reference_only, [])
        self.assertTrue(Path(internal_path).exists())
        self.assertTrue(Path(other_path).exists())
        self.assertEqual(len(self.workspace_manager.current_workspace.images), 2)

    def test_remove_images_saves_only_when_a_mutation_actually_happens(self):
        internal_path = self._internal_image()

        with patch.object(
            self.workspace_manager, "save", wraps=self.workspace_manager.save
        ) as save_spy:
            never_added = str(self.external_dir / "never_added.png")
            result = self.workspace_manager.remove_images([never_added])
            self.assertEqual(result.deleted, [])
            self.assertEqual(result.reference_only, [])
            save_spy.assert_not_called()

            self.workspace_manager.remove_images([internal_path])
            save_spy.assert_called_once()

    def test_remove_images_persists_after_reopen(self):
        internal_path = self._internal_image()
        self.workspace_manager.remove_images([internal_path])

        reopened = WorkspaceManager(event_bus=EventBus())
        reopened.open(self.folder)

        self.assertEqual(reopened.current_workspace.images, [])

    # --- Mission 066: persistence-first order — no file destroyed on a
    # save() failure, batch resilience to an individual unlink() failure
    # after a successful save() ---

    def test_remove_images_when_save_fails_deletes_no_file_and_restores_domain(self):
        internal_path = self._internal_image()
        original_images = list(self.workspace_manager.current_workspace.images)

        with patch.object(WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")):
            with self.assertRaises(WorkspaceManagerError):
                self.workspace_manager.remove_images([internal_path])

        # The file the mini-audit demonstrated could be permanently
        # destroyed by the previous unlink-then-save order is untouched.
        self.assertTrue(Path(internal_path).exists())

        # Domain restored to exactly what it was before the call — same
        # objects, same order — never left dirty/silently persistable by
        # some later, unrelated successful save().
        self.assertEqual(self.workspace_manager.current_workspace.images, original_images)

        with open(self.folder / "project.json", encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertEqual([img["file_path"] for img in on_disk["images"]], [internal_path])

    def test_remove_images_batch_survives_one_unlink_failure_and_reports_it(self):
        path_a = self._internal_image("a.png")
        path_b = self._internal_image("b.png")
        path_c = self._internal_image("c.png")

        real_unlink = Path.unlink

        def flaky_unlink(self_path, *args, **kwargs):
            if self_path == Path(path_b):
                raise PermissionError("simulated: locked by another process")
            return real_unlink(self_path, *args, **kwargs)

        with patch.object(Path, "unlink", flaky_unlink):
            result = self.workspace_manager.remove_images([path_a, path_b, path_c])

        self.assertEqual(sorted(result.deleted), sorted([path_a, path_c]))
        self.assertEqual(result.deletion_failed, [path_b])
        self.assertEqual(result.reference_only, [])
        self.assertEqual(result.blocked_by, {})

        # A's and C's failure to unlink one another never happened —
        # each file's outcome is independent.
        self.assertFalse(Path(path_a).exists())
        self.assertTrue(Path(path_b).exists())
        self.assertFalse(Path(path_c).exists())

        # Persistence already succeeded before any unlink() was
        # attempted — the logical removal is unconditional and durable
        # regardless of B's physical deletion failure.
        self.assertEqual(self.workspace_manager.current_workspace.images, [])
        with open(self.folder / "project.json", encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk["images"], [])

    def test_remove_images_collects_every_unlink_failure_not_only_the_first(self):
        path_a = self._internal_image("a.png")
        path_b = self._internal_image("b.png")
        path_c = self._internal_image("c.png")
        path_d = self._internal_image("d.png")

        failing = {Path(path_b), Path(path_d)}
        real_unlink = Path.unlink

        def flaky_unlink(self_path, *args, **kwargs):
            if self_path in failing:
                raise PermissionError("simulated: locked by another process")
            return real_unlink(self_path, *args, **kwargs)

        with patch.object(Path, "unlink", flaky_unlink):
            result = self.workspace_manager.remove_images([path_a, path_b, path_c, path_d])

        self.assertEqual(sorted(result.deleted), sorted([path_a, path_c]))
        self.assertEqual(sorted(result.deletion_failed), sorted([path_b, path_d]))
        self.assertEqual(self.workspace_manager.current_workspace.images, [])


class _RemoveImagesLoRAFixture:
    """
    Mission 169 shared fixture (not a TestCase): a real Workspace with the
    real Managers, no widget. Every assertion reads the file on disk, the
    Domain objects and project.json re-read by a brand-new
    WorkspaceManager — never only a result object or a message.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "Project"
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
        create_workspace_with_default_character(self.workspace_manager, self.character_manager, self.folder)

        self.saved_events = []
        self.event_bus.subscribe(WORKSPACE_SAVED, self.saved_events.append)

    # --- fixtures ------------------------------------------------------

    @staticmethod
    def _norm(path):
        return os.path.normcase(str(Path(path).resolve()))

    def _gallery_image(self, name="portrait.png"):
        source = self.external_dir / name
        source.write_bytes(b"fake-bytes-" + name.encode())
        self.workspace_manager.add_images([str(source)])
        return self.workspace_manager.current_workspace.images[-1].file_path

    def _output_image(self, name="ComfyUI_00001_.png"):
        outputs = self.workspace_manager.current_workspace.root / "outputs"
        outputs.mkdir(exist_ok=True)
        generated = outputs / name
        generated.write_bytes(b"generated-" + name.encode())
        self.workspace_manager.add_images([str(generated)])
        return self.workspace_manager.current_workspace.images[-1].file_path

    def _external_gallery_reference(self, name="outside.png"):
        path = str(self.external_dir / name)
        Path(path).write_bytes(b"external-bytes")
        self.workspace_manager.current_workspace.images.append(
            Image(image_id=f"ext-{name}", file_path=path)
        )
        self.workspace_manager.save()
        return path

    def _new_lora(self, name, thumbnail_source=None):
        lora = self.lora_manager.create(name)
        self.lora_manager.select(lora.lora_id)
        if thumbnail_source is not None:
            self.assertIsNotNone(self.lora_manager.set_thumbnail(lora.lora_id, thumbnail_source))
            # The passthrough this whole mission relies on: the thumbnail IS
            # the gallery file, not a copy of it.
            self.assertEqual(self._norm(lora.thumbnail), self._norm(thumbnail_source))
        return lora

    def _second_character(self, name="Second"):
        second = self.character_manager.create(name)
        self.character_manager.select(second.character_id)
        return second

    def _set_thumbnail_directly(self, lora, path):
        lora.thumbnail = path
        self.workspace_manager.save()

    # --- observation ---------------------------------------------------

    def _all_loras(self):
        return [
            (character, lora)
            for character in self.workspace_manager.current_workspace.characters
            for lora in character.loras
        ]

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
            "thumbnails": {lora.lora_id: lora.thumbnail for _character, lora in self._all_loras()},
            "persisted": self._persisted(),
            "exists": {file_path: Path(file_path).exists() for file_path in files},
        }

    @contextlib.contextmanager
    def _observe_mutations(self):
        """Counts WorkspaceManager.save() calls, Path.unlink() calls and WORKSPACE_SAVED events inside the block."""
        record = {"save": 0, "unlink": [], "events": 0}
        real_save = self.workspace_manager.save
        real_unlink = Path.unlink
        events_before = len(self.saved_events)

        def counting_save():
            record["save"] += 1
            return real_save()

        def counting_unlink(path_self, *args, **kwargs):
            record["unlink"].append(str(path_self))
            return real_unlink(path_self, *args, **kwargs)

        with patch.object(self.workspace_manager, "save", counting_save), \
                patch.object(Path, "unlink", counting_unlink):
            try:
                yield record
            finally:
                record["events"] = len(self.saved_events) - events_before

    @contextlib.contextmanager
    def _poisoned_resolve(self, *suffixes):
        """Path.resolve() raises OSError for exactly the paths ending with one of `suffixes`; every other call is the real one."""
        real_resolve = Path.resolve
        poisoned_calls = []

        def resolve(path_self, *args, **kwargs):
            if any(str(path_self).endswith(suffix) for suffix in suffixes):
                poisoned_calls.append(str(path_self))
                raise OSError(5, "simulated: access denied")
            return real_resolve(path_self, *args, **kwargs)

        with patch.object(Path, "resolve", resolve):
            yield poisoned_calls

    def _assert_nothing_happened(self, before, record):
        self.assertEqual(record["save"], 0, "no save() may happen when the removal is refused")
        self.assertEqual(record["unlink"], [], "no file may be unlinked when the removal is refused")
        self.assertEqual(record["events"], 0, "no WORKSPACE_SAVED may be published when the removal is refused")
        self.assertEqual(self._snapshot(*before["exists"]), before)
        for file_path, existed in before["exists"].items():
            self.assertTrue(existed)
            self.assertTrue(Path(file_path).exists(), f"{file_path} must still be on disk")


class WorkspaceManagerRemoveImagesLoRAThumbnailBehaviorTest(_RemoveImagesLoRAFixture, unittest.TestCase):
    """
    Mission 169 — behavioural proofs through the pre-existing public APIs
    only (remove_images(), set_thumbnail(), file system, Domain,
    project.json): no new type and no new attribute is read here, so every
    test of this class also runs against the previous production. They are
    the regressions of the defect: a gallery file still used as a LoRA
    thumbnail was physically deleted by remove_images(). A refusal means
    no file touched, no Workspace.images/LoRA/project.json change, no
    save() and no unlink().
    """

    def test_internal_gallery_image_used_as_thumbnail_is_not_deleted(self):
        gallery_path = self._gallery_image()
        self._new_lora("StyleA", gallery_path)
        before = self._snapshot(gallery_path)

        with self._observe_mutations() as record:
            self.workspace_manager.remove_images([gallery_path])

        self._assert_nothing_happened(before, record)

    def test_image_under_outputs_used_as_thumbnail_is_not_deleted(self):
        output_path = self._output_image()
        self.assertIn("outputs", Path(output_path).parts)
        self._new_lora("StyleA", output_path)
        before = self._snapshot(output_path)

        with self._observe_mutations() as record:
            self.workspace_manager.remove_images([output_path])

        self._assert_nothing_happened(before, record)

    def test_mixed_selection_is_refused_as_a_whole(self):
        used_path = self._gallery_image("used.png")
        free_path = self._gallery_image("free.png")
        self._new_lora("StyleA", used_path)
        before = self._snapshot(used_path, free_path)

        with self._observe_mutations() as record:
            self.workspace_manager.remove_images([used_path, free_path])

        # No partial removal: the free image stays too, in the gallery and on disk.
        self._assert_nothing_happened(before, record)

    def test_several_characters_and_identical_names_all_protect_the_file(self):
        gallery_path = self._gallery_image()
        self._new_lora("Style", gallery_path)
        self._new_lora("Style", gallery_path)
        self._second_character()
        self._new_lora("Style", gallery_path)
        before = self._snapshot(gallery_path)
        self.assertEqual(len(before["thumbnails"]), 3)

        with self._observe_mutations() as record:
            self.workspace_manager.remove_images([gallery_path])

        self._assert_nothing_happened(before, record)

    def test_each_of_several_selected_files_is_protected_by_its_own_lora(self):
        first_path = self._gallery_image("first.png")
        second_path = self._gallery_image("second.png")
        self._new_lora("StyleA", first_path)
        self._new_lora("StyleB", second_path)
        before = self._snapshot(first_path, second_path)

        with self._observe_mutations() as record:
            self.workspace_manager.remove_images([first_path, second_path])

        self._assert_nothing_happened(before, record)

    def test_protection_still_applies_after_a_workspace_rename_with_objects_re_read(self):
        original_path = self._gallery_image()
        self._new_lora("StyleA", original_path)

        self.workspace_manager.rename("RenamedProject")

        # Everything below is read back from the rebuilt Workspace state.
        workspace = self.workspace_manager.current_workspace
        effective_path = workspace.images[0].file_path
        lora = workspace.characters[0].loras[0]
        self.assertNotEqual(self._norm(effective_path), self._norm(original_path))
        self.assertEqual(self._norm(lora.thumbnail), self._norm(effective_path))
        before = self._snapshot(effective_path)

        with self._observe_mutations() as record:
            self.workspace_manager.remove_images([effective_path])

        self._assert_nothing_happened(before, record)

    def test_leaving_the_dataset_does_not_release_a_lora_thumbnail(self):
        gallery_path = self._gallery_image()
        dataset = self.dataset_manager.create("Portraits")
        self.dataset_manager.select(dataset.dataset_id)
        self.dataset_manager.add_images([gallery_path])
        self._new_lora("StyleA", gallery_path)

        # First refusal: the Dataset (historical guard).
        self.workspace_manager.remove_images([gallery_path])
        self.assertTrue(Path(gallery_path).exists())

        # The image leaves the Dataset: only the LoRA still uses the file.
        self.dataset_manager.remove_images([gallery_path])
        before = self._snapshot(gallery_path)

        with self._observe_mutations() as record:
            self.workspace_manager.remove_images([gallery_path])

        self._assert_nothing_happened(before, record)


class WorkspaceManagerRemoveImagesLoRAThumbnailInvariantTest(_RemoveImagesLoRAFixture, unittest.TestCase):
    """
    Mission 169 — invariants already true on the previous production and
    that this mission must keep true (this class also runs against it,
    through pre-existing APIs only): the Dataset guard, the removal of an
    unreferenced image, the by-reference removal of an external or missing
    file even when a LoRA thumbnail names it (Option A: nothing would be
    destroyed), the save() rollback, the unlink() failure report, the
    four-argument RemovalResult, the historical, unwrapped error
    boundary of the classification, and the absence of any LoRA inspection
    when nothing would be deleted.
    """

    def test_dataset_only_refusal_saves_nothing_and_deletes_nothing(self):
        gallery_path = self._gallery_image()
        dataset = self.dataset_manager.create("Portraits")
        self.dataset_manager.select(dataset.dataset_id)
        self.dataset_manager.add_images([gallery_path])
        self._new_lora("Other")  # a LoRA exists but references nothing
        before = self._snapshot(gallery_path)

        with self._observe_mutations() as record:
            result = self.workspace_manager.remove_images([gallery_path])

        self.assertEqual(result.blocked_by, {"Portraits": [gallery_path]})
        self.assertEqual((result.deleted, result.reference_only, result.deletion_failed), ([], [], []))
        self._assert_nothing_happened(before, record)

    def test_dataset_and_lora_references_together_keep_the_dataset_refusal(self):
        gallery_path = self._gallery_image()
        dataset = self.dataset_manager.create("Portraits")
        self.dataset_manager.select(dataset.dataset_id)
        self.dataset_manager.add_images([gallery_path])
        self._new_lora("StyleA", gallery_path)
        before = self._snapshot(gallery_path)

        with self._observe_mutations() as record:
            result = self.workspace_manager.remove_images([gallery_path])

        self.assertEqual(set(result.blocked_by), {"Portraits"})
        self._assert_nothing_happened(before, record)

    def test_unreferenced_image_is_still_deleted_while_another_is_a_thumbnail(self):
        used_path = self._gallery_image("used.png")
        free_path = self._gallery_image("free.png")
        lora = self._new_lora("StyleA", used_path)

        result = self.workspace_manager.remove_images([free_path])

        self.assertEqual(result.deleted, [free_path])
        self.assertFalse(Path(free_path).exists())
        self.assertTrue(Path(used_path).exists())
        self.assertEqual(lora.thumbnail, used_path)
        self.assertEqual(self._persisted()["images"], [used_path])

    def test_external_reference_with_the_same_path_as_a_thumbnail_is_removed_by_reference_only(self):
        external_path = self._external_gallery_reference()
        lora = self._new_lora("ExternalThumb")
        self._set_thumbnail_directly(lora, external_path)

        result = self.workspace_manager.remove_images([external_path])

        # Not destroyed, therefore not protected (the contract of external references).
        self.assertEqual(result.deleted, [])
        self.assertEqual(result.reference_only, [external_path])
        self.assertTrue(Path(external_path).exists())
        self.assertEqual(lora.thumbnail, external_path)
        self.assertEqual(self._persisted()["images"], [])
        self.assertEqual(self._persisted()["thumbnails"][lora.lora_id], external_path)

    def test_missing_file_with_the_same_path_as_a_thumbnail_is_removed_by_reference_only(self):
        gallery_path = self._gallery_image()
        lora = self._new_lora("StyleA", gallery_path)
        Path(gallery_path).unlink()

        result = self.workspace_manager.remove_images([gallery_path])

        self.assertEqual(result.deleted, [])
        self.assertEqual(result.reference_only, [gallery_path])
        self.assertEqual(result.deletion_failed, [])
        self.assertEqual(self.workspace_manager.current_workspace.images, [])
        self.assertEqual(lora.thumbnail, gallery_path)

    def test_a_different_file_as_thumbnail_does_not_prevent_the_deletion(self):
        gallery_path = self._gallery_image()
        unrelated = self.workspace_manager.current_workspace.root / "outputs" / "unrelated.png"
        unrelated.parent.mkdir(exist_ok=True)
        unrelated.write_bytes(b"unrelated")
        lora = self._new_lora("StyleA", str(unrelated))

        result = self.workspace_manager.remove_images([gallery_path])

        self.assertEqual(result.deleted, [gallery_path])
        self.assertFalse(Path(gallery_path).exists())
        self.assertTrue(unrelated.exists())
        self.assertEqual(self._norm(lora.thumbnail), self._norm(unrelated))

    def test_a_lora_without_thumbnail_never_matches(self):
        gallery_path = self._gallery_image()
        self._new_lora("NoThumbnail")

        result = self.workspace_manager.remove_images([gallery_path])

        self.assertEqual(result.deleted, [gallery_path])
        self.assertFalse(Path(gallery_path).exists())

    def test_a_pre_rename_path_matches_nothing(self):
        original_path = self._gallery_image()
        self._new_lora("StyleA", original_path)
        self.workspace_manager.rename("RenamedProject")
        effective_path = self.workspace_manager.current_workspace.images[0].file_path
        before = self._snapshot(effective_path)

        with self._observe_mutations() as record:
            result = self.workspace_manager.remove_images([original_path])

        self.assertEqual((result.deleted, result.reference_only, result.deletion_failed), ([], [], []))
        self._assert_nothing_happened(before, record)

    def test_save_failure_on_a_non_blocked_removal_keeps_the_file_and_restores_the_domain(self):
        gallery_path = self._gallery_image()
        self._new_lora("Other")
        before = self._snapshot(gallery_path)

        with patch.object(WorkspaceStorage, "save", side_effect=WorkspaceStorageError("disk full")):
            with self.assertRaises(WorkspaceManagerError):
                self.workspace_manager.remove_images([gallery_path])

        self.assertEqual(self._snapshot(gallery_path), before)
        self.assertTrue(Path(gallery_path).exists())

    def test_unlink_failure_on_a_non_blocked_removal_is_still_reported(self):
        gallery_path = self._gallery_image()
        self._new_lora("Other")
        real_unlink = Path.unlink

        def flaky_unlink(self_path, *args, **kwargs):
            if self_path == Path(gallery_path):
                raise PermissionError("simulated: locked by another process")
            return real_unlink(self_path, *args, **kwargs)

        with patch.object(Path, "unlink", flaky_unlink):
            result = self.workspace_manager.remove_images([gallery_path])

        self.assertEqual(result.deletion_failed, [gallery_path])
        self.assertEqual(result.deleted, [])
        self.assertTrue(Path(gallery_path).exists())
        self.assertEqual(self._persisted()["images"], [])

    def test_removal_result_keeps_its_four_argument_construction_and_attribute_reads(self):
        from src.managers.workspace_manager import RemovalResult

        by_keyword = RemovalResult(deleted=["a"], reference_only=["b"], blocked_by={"D": ["c"]}, deletion_failed=["d"])
        by_position = RemovalResult(["a"], ["b"], {"D": ["c"]}, ["d"])

        for result in (by_keyword, by_position):
            self.assertEqual(result.deleted, ["a"])
            self.assertEqual(result.reference_only, ["b"])
            self.assertEqual(result.blocked_by, {"D": ["c"]})
            self.assertEqual(result.deletion_failed, ["d"])

    def test_classification_error_without_a_dataset_refusal_stays_a_raw_oserror_before_any_mutation(self):
        requested_path = self._gallery_image("requested.png")
        self._gallery_image("poison_gallery.png")
        self._new_lora("Other")
        before = self._snapshot(requested_path)

        with self._observe_mutations() as record, self._poisoned_resolve("poison_gallery.png") as poisoned:
            with self.assertRaises(OSError) as raised:
                self.workspace_manager.remove_images([requested_path])

        # The historical boundary: a raw OSError, neither wrapped nor retyped.
        self.assertNotIsInstance(raised.exception, WorkspaceManagerError)
        self.assertTrue(poisoned)
        self._assert_nothing_happened(before, record)

    def test_removing_only_external_or_missing_references_never_resolves_a_thumbnail(self):
        # Option A: nothing would be destroyed, so no LoRA thumbnail is even
        # examined — an unreadable one cannot interfere. Through pre-existing
        # APIs only: true on the previous production too.
        external_path = self._external_gallery_reference()
        poisoned_lora = self._new_lora("Poisoned")
        self._set_thumbnail_directly(poisoned_lora, str(self.external_dir / "poison_thumb.png"))

        with self._poisoned_resolve("poison_thumb.png") as poisoned:
            result = self.workspace_manager.remove_images([external_path])

        self.assertEqual(result.reference_only, [external_path])
        self.assertEqual(poisoned, [], "the LoRA thumbnails must not even be resolved")


class WorkspaceManagerRemoveImagesLoRAThumbnailContractTest(_RemoveImagesLoRAFixture, unittest.TestCase):
    """
    Mission 169 — the new result contract and the inspection errors. These
    tests read blocked_by_loras, blocked, LoRAThumbnailReference,
    RemovalInspectionError or lora_thumbnails_blocking_removal(): they
    cannot run on the previous production (the new names are imported
    lazily so this module still imports there) and are NOT evidence of the
    defect — the regressions above are. Injected errors target exactly one
    call (Path.resolve() for one path suffix); every other inspection is
    the real behaviour.
    """

    @staticmethod
    def _types():
        from src.managers.workspace_manager import LoRAThumbnailReference, RemovalInspectionError, RemovalResult
        return LoRAThumbnailReference, RemovalInspectionError, RemovalResult

    # --- result contract -------------------------------------------------

    def test_blocking_result_identifies_the_lora_by_character_and_lora_ids(self):
        LoRAThumbnailReference, _error, _result = self._types()
        gallery_path = self._gallery_image()
        lora = self._new_lora("StyleA", gallery_path)
        character = self.character_manager.principal_character

        result = self.workspace_manager.remove_images([gallery_path])

        self.assertTrue(result.blocked)
        self.assertEqual(result.blocked_by, {})
        self.assertEqual((result.deleted, result.reference_only, result.deletion_failed), ([], [], []))
        self.assertIsInstance(result.blocked_by_loras, tuple)
        self.assertEqual(len(result.blocked_by_loras), 1)
        reference = result.blocked_by_loras[0]
        self.assertIsInstance(reference, LoRAThumbnailReference)
        self.assertEqual(
            (reference.character_id, reference.character_name, reference.lora_id, reference.lora_name),
            (character.character_id, character.name, lora.lora_id, "StyleA"),
        )
        # The stored string, identifying the same effective file as the gallery entry.
        self.assertEqual(reference.thumbnail, lora.thumbnail)
        self.assertEqual(self._norm(reference.thumbnail), self._norm(gallery_path))

    def test_one_reference_per_lora_even_when_names_are_identical(self):
        gallery_path = self._gallery_image()
        first_character = self.character_manager.principal_character
        first = self._new_lora("Style", gallery_path)
        second = self._new_lora("Style", gallery_path)
        other_character = self._second_character()
        third = self._new_lora("Style", gallery_path)

        references = self.workspace_manager.remove_images([gallery_path]).blocked_by_loras

        self.assertEqual(
            [(r.character_id, r.lora_id) for r in references],
            [
                (first_character.character_id, first.lora_id),
                (first_character.character_id, second.lora_id),
                (other_character.character_id, third.lora_id),
            ],
        )
        self.assertEqual(len({r.lora_id for r in references}), 3)
        self.assertEqual({r.lora_name for r in references}, {"Style"})

    def test_dataset_and_lora_with_the_same_name_stay_in_separate_families(self):
        gallery_path = self._gallery_image()
        dataset = self.dataset_manager.create("Style")
        self.dataset_manager.select(dataset.dataset_id)
        self.dataset_manager.add_images([gallery_path])
        lora = self._new_lora("Style", gallery_path)

        result = self.workspace_manager.remove_images([gallery_path])

        self.assertEqual(result.blocked_by, {"Style": [gallery_path]})
        self.assertEqual([(r.lora_id, r.lora_name) for r in result.blocked_by_loras], [(lora.lora_id, "Style")])
        self.assertTrue(result.blocked)

    def test_each_selected_file_is_reported_through_its_own_lora(self):
        first_path = self._gallery_image("first.png")
        second_path = self._gallery_image("second.png")
        lora_a = self._new_lora("StyleA", first_path)
        lora_b = self._new_lora("StyleB", second_path)

        both = self.workspace_manager.remove_images([first_path, second_path]).blocked_by_loras
        only_second = self.workspace_manager.remove_images([second_path]).blocked_by_loras

        self.assertEqual([r.lora_id for r in both], [lora_a.lora_id, lora_b.lora_id])
        self.assertEqual([r.lora_id for r in only_second], [lora_b.lora_id])

    def test_blocked_property_covers_both_families(self):
        LoRAThumbnailReference, _error, RemovalResult = self._types()
        reference = LoRAThumbnailReference("c", "Character", "l", "Lora", "thumb.png")

        self.assertFalse(RemovalResult([], [], {}, []).blocked)
        self.assertTrue(RemovalResult([], [], {"D": ["x"]}, []).blocked)
        self.assertTrue(RemovalResult([], [], {}, [], (reference,)).blocked)
        self.assertTrue(RemovalResult([], [], {"D": ["x"]}, [], (reference,)).blocked)

    def test_non_blocked_results_carry_an_empty_immutable_default(self):
        _reference, _error, RemovalResult = self._types()
        gallery_path = self._gallery_image()
        self._new_lora("Other")

        result = self.workspace_manager.remove_images([gallery_path])

        self.assertEqual(result.deleted, [gallery_path])
        self.assertEqual(result.blocked_by_loras, ())
        self.assertIsInstance(result.blocked_by_loras, tuple)
        self.assertFalse(result.blocked)
        self.assertEqual(RemovalResult([], [], {}, []).blocked_by_loras, ())
        self.assertEqual(len(RemovalResult([], [], {}, [])), 5)

    # --- lora_thumbnails_blocking_removal(): read-only, Option A -----------

    def test_blocking_method_reports_a_physically_deletable_thumbnail_and_is_read_only(self):
        gallery_path = self._gallery_image()
        lora = self._new_lora("StyleA", gallery_path)
        before = self._snapshot(gallery_path)

        with self._observe_mutations() as record:
            references = self.workspace_manager.lora_thumbnails_blocking_removal([gallery_path])

        self.assertEqual([r.lora_id for r in references], [lora.lora_id])
        self._assert_nothing_happened(before, record)

    def test_blocking_method_never_blocks_an_external_reference(self):
        external_path = self._external_gallery_reference()
        self._set_thumbnail_directly(self._new_lora("ExternalThumb"), external_path)

        self.assertEqual(self.workspace_manager.lora_thumbnails_blocking_removal([external_path]), [])

    def test_blocking_method_never_blocks_a_missing_file(self):
        gallery_path = self._gallery_image()
        self._new_lora("StyleA", gallery_path)
        Path(gallery_path).unlink()

        self.assertEqual(self.workspace_manager.lora_thumbnails_blocking_removal([gallery_path]), [])

    def test_blocking_method_ignores_a_different_file_an_unreferenced_image_and_an_unlisted_path(self):
        gallery_path = self._gallery_image()
        free_path = self._gallery_image("free.png")
        thumbnail_file = self.workspace_manager.current_workspace.root / "outputs" / "thumb_only.png"
        thumbnail_file.parent.mkdir(exist_ok=True)
        thumbnail_file.write_bytes(b"thumb")
        self._new_lora("StyleA", str(thumbnail_file))   # inside the root, present, but NOT listed in Workspace.images

        self.assertEqual(self.workspace_manager.lora_thumbnails_blocking_removal([gallery_path, free_path]), [])
        # The path equals a thumbnail, but no gallery entry would be deleted: nothing to protect.
        self.assertEqual(self.workspace_manager.lora_thumbnails_blocking_removal([str(thumbnail_file)]), [])

    def test_blocking_method_without_workspace_returns_nothing(self):
        self.assertEqual(WorkspaceManager().lora_thumbnails_blocking_removal(["anything.png"]), [])

    def test_an_empty_thumbnail_is_skipped_without_resolving_the_current_directory(self):
        gallery_path = self._gallery_image()
        self._new_lora("NoThumbnail")
        real_resolve = Path.resolve
        empty_path_resolutions = []

        def resolve(path_self, *args, **kwargs):
            if str(path_self) == ".":
                empty_path_resolutions.append(path_self)
            return real_resolve(path_self, *args, **kwargs)

        with patch.object(Path, "resolve", resolve):
            references = self.workspace_manager.lora_thumbnails_blocking_removal([gallery_path])

        self.assertEqual(references, [])
        self.assertEqual(empty_path_resolutions, [])

    def test_the_protection_is_recomputed_on_every_call(self):
        gallery_path = self._gallery_image()
        lora = self._new_lora("StyleA")
        other = self.workspace_manager.current_workspace.root / "outputs" / "other.png"
        other.parent.mkdir(exist_ok=True)
        other.write_bytes(b"other")

        self.assertEqual(self.workspace_manager.lora_thumbnails_blocking_removal([gallery_path]), [])

        # A reference appears after the "pre-check": remove_images() must see it.
        self.assertIsNotNone(self.lora_manager.set_thumbnail(lora.lora_id, gallery_path))
        result = self.workspace_manager.remove_images([gallery_path])
        self.assertEqual([r.lora_id for r in result.blocked_by_loras], [lora.lora_id])
        self.assertTrue(Path(gallery_path).exists())

        # ... and disappears again: the next call lets the deletion through.
        self.assertIsNotNone(self.lora_manager.set_thumbnail(lora.lora_id, str(other)))
        result = self.workspace_manager.remove_images([gallery_path])
        self.assertEqual(result.deleted, [gallery_path])
        self.assertFalse(Path(gallery_path).exists())

    # --- inspection errors ------------------------------------------------

    def test_inspection_failure_without_a_dataset_refusal_raises_before_any_mutation(self):
        _reference, RemovalInspectionError, _result = self._types()
        gallery_path = self._gallery_image()
        poisoned_lora = self._new_lora("Poisoned")
        self._set_thumbnail_directly(poisoned_lora, str(self.external_dir / "poison_thumb.png"))
        before = self._snapshot(gallery_path)

        with self._observe_mutations() as record, self._poisoned_resolve("poison_thumb.png") as poisoned:
            with self.assertRaises(RemovalInspectionError) as raised:
                self.workspace_manager.remove_images([gallery_path])

        self.assertIsInstance(raised.exception, WorkspaceManagerError)
        self.assertIsInstance(raised.exception.__cause__, OSError)
        self.assertTrue(poisoned)
        self._assert_nothing_happened(before, record)

    def test_a_reference_that_cannot_be_examined_is_never_skipped(self):
        _reference, RemovalInspectionError, _result = self._types()
        for poisoned_first in (True, False):
            with self.subTest(poisoned_first=poisoned_first):
                self.setUp()   # a fresh Workspace for each order
                gallery_path = self._gallery_image()
                if poisoned_first:
                    self._set_thumbnail_directly(
                        self._new_lora("Poisoned"), str(self.external_dir / "poison_thumb.png"))
                    self._new_lora("Matching", gallery_path)
                else:
                    self._new_lora("Matching", gallery_path)
                    self._set_thumbnail_directly(
                        self._new_lora("Poisoned"), str(self.external_dir / "poison_thumb.png"))
                before = self._snapshot(gallery_path)

                with self._observe_mutations() as record, self._poisoned_resolve("poison_thumb.png"):
                    with self.assertRaises(RemovalInspectionError):
                        self.workspace_manager.remove_images([gallery_path])

                self._assert_nothing_happened(before, record)

    def test_a_non_string_thumbnail_is_reported_as_an_inspection_error(self):
        _reference, RemovalInspectionError, _result = self._types()
        gallery_path = self._gallery_image()
        malformed = self._new_lora("Malformed")
        malformed.thumbnail = 42     # a hand-edited project.json can hold anything
        before = self._snapshot(gallery_path)

        with self._observe_mutations() as record:
            with self.assertRaises(RemovalInspectionError) as raised:
                self.workspace_manager.remove_images([gallery_path])

        self.assertIsInstance(raised.exception.__cause__, TypeError)
        self.assertEqual(record["save"], 0)
        self.assertEqual(record["unlink"], [])
        self.assertTrue(Path(gallery_path).exists())
        self.assertEqual(self._persisted()["images"], before["persisted"]["images"])

    def test_dataset_refusal_is_preserved_when_the_lora_inspection_fails(self):
        gallery_path = self._gallery_image()
        dataset = self.dataset_manager.create("Portraits")
        self.dataset_manager.select(dataset.dataset_id)
        self.dataset_manager.add_images([gallery_path])
        poisoned_lora = self._new_lora("Poisoned")
        self._set_thumbnail_directly(poisoned_lora, str(self.external_dir / "poison_thumb.png"))
        before = self._snapshot(gallery_path)

        with self._observe_mutations() as record, self._poisoned_resolve("poison_thumb.png") as poisoned:
            result = self.workspace_manager.remove_images([gallery_path])   # no exception

        self.assertTrue(poisoned, "the enrichment must really have been attempted and have failed")
        self.assertEqual(result.blocked_by, {"Portraits": [gallery_path]})
        self.assertEqual(result.blocked_by_loras, ())
        self.assertEqual((result.deleted, result.reference_only, result.deletion_failed), ([], [], []))
        self._assert_nothing_happened(before, record)

    def test_dataset_refusal_is_preserved_when_the_classification_fails_during_the_enrichment(self):
        gallery_path = self._gallery_image()
        self._gallery_image("poison_gallery.png")      # an unrelated gallery entry
        dataset = self.dataset_manager.create("Portraits")
        self.dataset_manager.select(dataset.dataset_id)
        self.dataset_manager.add_images([gallery_path])
        self._new_lora("StyleA", gallery_path)
        before = self._snapshot(gallery_path)

        # The Dataset guard never resolves that unrelated entry; only the
        # classification run by the enrichment does.
        with self._observe_mutations() as record, self._poisoned_resolve("poison_gallery.png") as poisoned:
            result = self.workspace_manager.remove_images([gallery_path])   # no exception

        self.assertTrue(poisoned)
        self.assertEqual(result.blocked_by, {"Portraits": [gallery_path]})
        self.assertEqual(result.blocked_by_loras, ())
        self._assert_nothing_happened(before, record)

    def test_the_public_inspection_method_retypes_a_classification_failure(self):
        _reference, RemovalInspectionError, _result = self._types()
        gallery_path = self._gallery_image()
        self._gallery_image("poison_gallery.png")

        with self._poisoned_resolve("poison_gallery.png"):
            with self.assertRaises(RemovalInspectionError) as raised:
                self.workspace_manager.lora_thumbnails_blocking_removal([gallery_path])

        self.assertIsInstance(raised.exception.__cause__, OSError)


class WorkspaceVestigialFieldsRemovalTest(unittest.TestCase):
    """
    Mission 057: Workspace.datasets/.loras/.training (never consumed by
    any Manager — DatasetManager/LoRAManager/TrainingManager read
    exclusively from Character.datasets/.loras/.trainings) and
    Character.history (never populated nor read anywhere) are removed.
    Compatibility contract verified here: a project.json written before
    this removal still loads without error, the now-unread legacy keys
    are simply absent once the workspace is saved again (cleanup of a
    dead schema, not a migration of functional data), and every
    still-real collection (Workspace.models/.workflows,
    Character.datasets/.loras/.trainings/.prompts) survives the cycle
    untouched.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "LegacyProject"

    def _write_legacy_project_json(self):
        # Hand-built payload mirroring exactly what a pre-Mission-057
        # project.json looked like: Workspace.datasets/.loras/.training
        # populated with placeholder junk (proving they are ignored
        # regardless of content, not merely when empty) and a Character
        # carrying a "history" key alongside its real, still-consumed
        # collections.
        self.folder.mkdir(parents=True)
        legacy_payload = {
            "name": "LegacyProject",
            "version": "0.4",
            "images": [],
            "datasets": ["stale-legacy-junk"],
            "models": [{"model_id": "m1", "name": "M", "file_path": ""}],
            "workflows": [{"workflow_id": "w1", "name": "W", "file_path": ""}],
            "loras": ["stale-legacy-junk"],
            "training": {"stale": "legacy-junk"},
            "settings": {},
            "characters": [
                {
                    "character_id": "c1",
                    "name": "Aria",
                    "datasets": [
                        {"dataset_id": "d1", "name": "Portraits", "images": []}
                    ],
                    "loras": [
                        {"lora_id": "l1", "name": "L1", "files": [], "thumbnail": ""}
                    ],
                    "prompts": [
                        {"prompt_id": "p1", "name": "P1", "text": "hello"}
                    ],
                    "trainings": [
                        {"training_id": "t1", "name": "T1", "dataset_id": "d1"}
                    ],
                    "history": ["some", "legacy", "entries"],
                }
            ],
        }
        WorkspaceStorage.save(self.folder, legacy_payload)
        return legacy_payload

    def test_legacy_workspace_json_with_removed_keys_still_loads(self):
        self._write_legacy_project_json()

        manager = WorkspaceManager(event_bus=EventBus())
        workspace = manager.open(self.folder)

        self.assertIsNotNone(workspace)
        self.assertEqual(workspace.name, "LegacyProject")

    def test_legacy_character_json_with_history_key_still_loads(self):
        self._write_legacy_project_json()

        manager = WorkspaceManager(event_bus=EventBus())
        workspace = manager.open(self.folder)

        self.assertEqual(len(workspace.characters), 1)
        self.assertEqual(workspace.characters[0].name, "Aria")

    def test_real_character_collections_survive_the_legacy_load(self):
        self._write_legacy_project_json()

        manager = WorkspaceManager(event_bus=EventBus())
        workspace = manager.open(self.folder)

        character = workspace.characters[0]
        self.assertEqual(len(character.datasets), 1)
        self.assertEqual(character.datasets[0].name, "Portraits")
        self.assertEqual(len(character.loras), 1)
        self.assertEqual(character.loras[0].name, "L1")
        self.assertEqual(len(character.prompts), 1)
        self.assertEqual(character.prompts[0].text, "hello")
        self.assertEqual(len(character.trainings), 1)
        self.assertEqual(character.trainings[0].name, "T1")

    def test_real_workspace_collections_survive_the_legacy_load(self):
        self._write_legacy_project_json()

        manager = WorkspaceManager(event_bus=EventBus())
        workspace = manager.open(self.folder)

        self.assertEqual(len(workspace.models), 1)
        self.assertEqual(workspace.models[0].name, "M")
        self.assertEqual(len(workspace.workflows), 1)
        self.assertEqual(workspace.workflows[0].name, "W")

    def test_resave_no_longer_emits_the_removed_keys(self):
        self._write_legacy_project_json()

        manager = WorkspaceManager(event_bus=EventBus())
        manager.open(self.folder)
        manager.save()

        on_disk = json.loads((self.folder / "project.json").read_text(encoding="utf-8"))

        self.assertNotIn("datasets", on_disk)
        self.assertNotIn("loras", on_disk)
        self.assertNotIn("training", on_disk)
        self.assertNotIn("history", on_disk["characters"][0])

    def test_resave_still_preserves_real_data(self):
        # The removed keys disappear, but nothing functional does — this
        # is a dead-schema cleanup, never an implicit migration of
        # real/active data.
        self._write_legacy_project_json()

        manager = WorkspaceManager(event_bus=EventBus())
        manager.open(self.folder)
        manager.save()

        on_disk = json.loads((self.folder / "project.json").read_text(encoding="utf-8"))

        self.assertEqual(len(on_disk["models"]), 1)
        self.assertEqual(len(on_disk["workflows"]), 1)
        character_on_disk = on_disk["characters"][0]
        self.assertEqual(len(character_on_disk["datasets"]), 1)
        self.assertEqual(len(character_on_disk["loras"]), 1)
        self.assertEqual(len(character_on_disk["prompts"]), 1)
        self.assertEqual(len(character_on_disk["trainings"]), 1)

    def test_workspace_to_dict_never_emits_the_removed_keys_for_a_fresh_workspace(self):
        # Not just a legacy-load edge case: a brand-new Workspace created
        # by this version of the application never writes the removed
        # keys in the first place. Uses the product-level operation
        # (Mission 137) so the principal Character (Mission 026) is
        # present, to also cover its own to_dict() output.
        event_bus = EventBus()
        manager = WorkspaceManager(event_bus=event_bus)
        character_manager = CharacterManager(manager, event_bus=event_bus)
        create_workspace_with_default_character(manager, character_manager, self.folder)

        on_disk = json.loads((self.folder / "project.json").read_text(encoding="utf-8"))

        self.assertNotIn("datasets", on_disk)
        self.assertNotIn("loras", on_disk)
        self.assertNotIn("training", on_disk)
        self.assertEqual(len(on_disk["characters"]), 1)
        self.assertNotIn("history", on_disk["characters"][0])

    def test_create_close_reopen_cycle_has_no_regression(self):
        manager = WorkspaceManager(event_bus=EventBus())
        manager.create(self.folder)
        manager.close()

        self.assertIsNone(manager.current_workspace)

        reopened = WorkspaceManager(event_bus=EventBus())
        workspace = reopened.open(self.folder)

        self.assertIsNotNone(workspace)
        self.assertEqual(workspace.name, "LegacyProject")

    def test_base_page_file_and_all_references_are_gone(self):
        # Mission 057: BasePage was fully unused (zero inheritance across
        # every Page in the project) and is removed outright, not just
        # deprecated.
        base_page_path = Path("src/ui/pages/base_page.py")
        self.assertFalse(base_page_path.exists())

        pages_dir = Path("src/ui/pages")
        for python_file in pages_dir.glob("*.py"):
            source = python_file.read_text(encoding="utf-8")
            self.assertNotIn("BasePage", source, f"stray reference in {python_file}")
            self.assertNotIn("base_page", source, f"stray reference in {python_file}")


class WorkspaceFromDictCharactersDefensiveParsingTest(unittest.TestCase):
    """
    Mission 137: Workspace.from_dict()'s "characters" list was the one
    collection in this file missing the isinstance(x, dict) guard
    already applied to models/workflows three lines above it — a
    malformed entry from a manually edited project.json (never a real
    migration) crashed WorkspaceManager.open() instead of being silently
    ignored like every other collection here.
    """

    def test_non_dict_entries_are_ignored_and_the_valid_one_still_loads(self):
        valid_dict = {"character_id": "c1", "name": "Aria"}

        workspace = Workspace.from_dict({
            "name": "Project",
            "characters": [None, "x", 42, valid_dict],
        })

        self.assertEqual(len(workspace.characters), 1)
        self.assertEqual(workspace.characters[0].character_id, "c1")
        self.assertEqual(workspace.characters[0].name, "Aria")

    def test_missing_characters_key_still_loads_with_an_empty_list(self):
        workspace = Workspace.from_dict({"name": "Project"})

        self.assertEqual(workspace.characters, [])

    def test_valid_project_json_characters_are_unaffected(self):
        # Non-regression: a normal, well-formed characters list must
        # still load exactly as before this guard was added.
        workspace = Workspace.from_dict({
            "name": "Project",
            "characters": [
                {"character_id": "c1", "name": "Aria"},
                {"character_id": "c2", "name": "Kai"},
            ],
        })

        self.assertEqual([c.name for c in workspace.characters], ["Aria", "Kai"])


if __name__ == "__main__":
    unittest.main()
