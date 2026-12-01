"""
Mission 190: type of the nested containers of project.json.

WorkspaceStorage.load() already holds the four top-level collections to
one rule (Mission 179). Thirteen nested containers now follow the same
rule when the file is read:

* the key is absent, or its value is null: accepted, with its historical
  meaning (empty collection or default settings);
* the value has the expected container type (a list, or an object),
  empty or not: accepted -- its elements keep their existing treatment
  by the Domain (elements that are not objects are skipped, legacy text
  image paths are accepted), and their business content is not checked;
* any other value that is present is refused with the storage's own
  error, whatever the value: the test is on the type, never on
  truthiness, so {}, [], "", 0, 0.0 and false are refused when they do
  not have the expected type, like their non-empty variants.

The message is "<file> has a '<path>' value that is not a list|an object
(found <JSON type>)", with exactly one error log record and no chained
cause. Only the first faulty container is reported, in a fixed order:
settings, then each character in list order and, within it, datasets
(each dataset's images then entries), loras (each LoRA's files), prompts,
trainings (each training's jobs, onetrainer_settings, its
optimizer_settings and their extra_overrides). load() never writes,
repairs or creates anything; a refused project never becomes active.

Out of scope here: generation parameters (generation_metadata and its
references), other storages (LoRA library, application settings, caption
reports), the type of the elements of a correct container, and business
validation.

MainWindowNestedContainerErrorTest builds a real MainWindow under a test
exemption granted for Mission 190 only (propagation of the refusal to
the existing error dialog). It runs on the CPU only, in temporary
folders: LOCALAPPDATA and USERPROFILE point to a temporary folder so no
real settings or LoRA library are read, and any network request or
process launch fails the test. No engine, generation or training is
involved.
"""

import copy
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.core.event_bus import EventBus
from src.infrastructure.storage.workspace_storage import WorkspaceStorage, WorkspaceStorageError
from src.managers.workspace_manager import (
    WORKSPACE_CLOSED,
    WORKSPACE_CREATED,
    WORKSPACE_OPENED,
    WORKSPACE_RENAMED,
    WORKSPACE_SAVED,
    WorkspaceManager,
    WorkspaceManagerError,
)

LOGGER_NAME = "src.infrastructure.storage.workspace_storage"
ABSENT = object()

VALUES = [
    ("absent", ABSENT),
    ("null", None),
    ("empty list", []),
    ("empty object", {}),
    ("false", False),
    ("true", True),
    ("zero", 0),
    ("non-zero integer", 7),
    ("decimal", 1.5),
    ("empty string", ""),
    ("non-empty string", "abc"),
    ("non-empty list", ["not an object"]),
    ("non-empty object", {"k": "v"}),
]

T = ["characters", 0, "trainings", 0]
S = T + ["onetrainer_settings"]

# (path shown in the message, location of the container, key, expected type)
FIELDS = [
    ("settings", [], "settings", dict),
    ("characters[0].datasets", ["characters", 0], "datasets", list),
    ("characters[0].datasets[0].images", ["characters", 0, "datasets", 0], "images", list),
    ("characters[0].datasets[0].entries", ["characters", 0, "datasets", 0], "entries", dict),
    ("characters[0].loras", ["characters", 0], "loras", list),
    ("characters[0].loras[0].files", ["characters", 0, "loras", 0], "files", list),
    ("characters[0].prompts", ["characters", 0], "prompts", list),
    ("characters[0].trainings", ["characters", 0], "trainings", list),
    ("characters[0].trainings[0].jobs", T, "jobs", list),
    ("characters[0].trainings[0].onetrainer_settings", T, "onetrainer_settings", dict),
    (
        "characters[0].trainings[0].onetrainer_settings.optimizer_settings",
        S, "optimizer_settings", dict,
    ),
    (
        "characters[0].trainings[0].onetrainer_settings.optimizer_settings.extra_overrides",
        S + ["optimizer_settings"], "extra_overrides", dict,
    ),
    (
        "characters[0].trainings[0].onetrainer_settings.extra_overrides",
        S, "extra_overrides", dict,
    ),
]


def _character(index=0, datasets=1, loras=1, trainings=1):
    return {
        "character_id": f"c{index}",
        "name": f"Character {index}",
        "datasets": [
            {
                "dataset_id": f"d{index}-{d}",
                "name": f"Dataset {d}",
                "images": [{"image_id": f"i{index}-{d}", "file_path": f"img{d}.png"}],
                "entries": {f"i{index}-{d}": {"caption": "a caption"}},
            }
            for d in range(datasets)
        ],
        "loras": [
            {"lora_id": f"l{index}-{k}", "name": f"LoRA {k}", "files": [f"lora{k}.safetensors"]}
            for k in range(loras)
        ],
        "prompts": [{"prompt_id": f"p{index}", "name": "Prompt", "text": "a prompt"}],
        "trainings": [
            {
                "training_id": f"t{index}-{t}",
                "name": f"Training {t}",
                "jobs": [{"job_id": f"j{index}-{t}", "state": "succeeded"}],
                "onetrainer_settings": {
                    "optimizer_settings": {"extra_overrides": {}},
                    "extra_overrides": {},
                },
            }
            for t in range(trainings)
        ],
    }


def _document(characters=None):
    return {
        "name": "Project",
        "version": "1",
        "images": [{"image_id": "top", "file_path": "top.png"}],
        "models": [],
        "workflows": [],
        "settings": {"theme": "", "language": ""},
        "characters": characters if characters is not None else [_character()],
    }


def _set(document, location, key, value):
    node = document
    for step in location:
        node = node[step]
    if value is ABSENT:
        node.pop(key, None)
    else:
        node[key] = copy.deepcopy(value)


def _found(value) -> str:
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return "a string"
    if isinstance(value, list):
        return "an array"
    return "an object"


def _accepted(value, expected) -> bool:
    return value is ABSENT or value is None or isinstance(value, expected)


def _write(folder: Path, document) -> bytes:
    folder.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(document).encode("utf-8")
    (folder / WorkspaceStorage.WORKSPACE_FILE).write_bytes(raw)
    return raw


def _snapshot(folder: Path):
    return sorted(
        (str(path.relative_to(folder)), hashlib.sha256(path.read_bytes()).hexdigest())
        for path in folder.rglob("*")
        if path.is_file()
    )


class _TempFolderTest(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _message(self, folder, path, expected, value):
        expected_text = "a list" if expected is list else "an object"
        return (
            f"{folder / WorkspaceStorage.WORKSPACE_FILE} has a '{path}' value "
            f"that is not {expected_text} (found {_found(value)})"
        )

    def _assert_refused_by_storage(self, folder, path, expected, value, raw):
        before = _snapshot(folder)
        with self.assertLogs(LOGGER_NAME, level="ERROR") as logs:
            with self.assertRaises(WorkspaceStorageError) as raised:
                WorkspaceStorage.load(folder)
        self.assertEqual(str(raised.exception), self._message(folder, path, expected, value))
        self.assertIsNone(raised.exception.__cause__)
        self.assertEqual(len(logs.records), 1)
        self.assertEqual((folder / WorkspaceStorage.WORKSPACE_FILE).read_bytes(), raw)
        self.assertEqual(_snapshot(folder), before)


class NestedContainerMatrixTest(_TempFolderTest):
    """13 containers x 13 values = 169 combinations, at both levels."""

    def test_storage_matrix(self):
        for f_index, (path, location, key, expected) in enumerate(FIELDS):
            for v_index, (label, value) in enumerate(VALUES):
                with self.subTest(field=path, value=label):
                    folder = self.tmp / "storage" / f"{f_index}-{v_index}"
                    document = _document()
                    _set(document, location, key, value)
                    raw = _write(folder, document)

                    if _accepted(value, expected):
                        self.assertEqual(WorkspaceStorage.load(folder), document)
                        self.assertEqual((folder / WorkspaceStorage.WORKSPACE_FILE).read_bytes(), raw)
                    else:
                        self._assert_refused_by_storage(folder, path, expected, value, raw)

    def test_manager_matrix_keeps_the_previous_project(self):
        previous_folder = self.tmp / "previous"
        previous_raw = _write(previous_folder, _document())
        events = []
        bus = EventBus()
        manager = WorkspaceManager(event_bus=bus)
        previous = manager.open(previous_folder)
        for name in (WORKSPACE_CREATED, WORKSPACE_OPENED, WORKSPACE_SAVED, WORKSPACE_CLOSED, WORKSPACE_RENAMED):
            bus.subscribe(name, lambda payload=None, name=name: events.append(name))

        for f_index, (path, location, key, expected) in enumerate(FIELDS):
            for v_index, (label, value) in enumerate(VALUES):
                with self.subTest(field=path, value=label):
                    folder = self.tmp / "manager" / f"{f_index}-{v_index}"
                    document = _document()
                    _set(document, location, key, value)
                    raw = _write(folder, document)

                    if _accepted(value, expected):
                        opened = WorkspaceManager(event_bus=EventBus()).open(folder)
                        self.assertIsNotNone(opened)
                    else:
                        with self.assertLogs(LOGGER_NAME, level="ERROR"):
                            with self.assertRaises(WorkspaceManagerError) as raised:
                                manager.open(folder)
                        self.assertEqual(
                            str(raised.exception), self._message(folder, path, expected, value)
                        )
                        self.assertIs(manager.current_workspace, previous)
                        self.assertEqual(events, [])
                        self.assertEqual((folder / WorkspaceStorage.WORKSPACE_FILE).read_bytes(), raw)

        self.assertEqual((previous_folder / WorkspaceStorage.WORKSPACE_FILE).read_bytes(), previous_raw)


class NestedContainerPathAndOrderTest(_TempFolderTest):

    def _two_characters(self):
        return _document([
            _character(0),
            _character(1, datasets=3, loras=2, trainings=2),
        ])

    def _refused(self, document, path, expected, value):
        folder = self.tmp / "p"
        if folder.exists():
            shutil.rmtree(folder)
        raw = _write(folder, document)
        self._assert_refused_by_storage(folder, path, expected, value, raw)

    def test_indices_other_than_zero_appear_in_the_path(self):
        cases = [
            (["characters", 1, "datasets", 2], "entries", [], "characters[1].datasets[2].entries", dict),
            (["characters", 1, "datasets", 2], "images", "abc", "characters[1].datasets[2].images", list),
            (["characters", 1, "loras", 1], "files", 7, "characters[1].loras[1].files", list),
            (["characters", 1, "trainings", 1], "jobs", {}, "characters[1].trainings[1].jobs", list),
            (
                ["characters", 1, "trainings", 1, "onetrainer_settings", "optimizer_settings"],
                "extra_overrides", False,
                "characters[1].trainings[1].onetrainer_settings.optimizer_settings.extra_overrides",
                dict,
            ),
        ]
        for location, key, value, path, expected in cases:
            with self.subTest(path=path):
                document = self._two_characters()
                _set(document, location, key, value)
                self._refused(document, path, expected, value)

    def test_only_the_first_fault_in_the_fixed_order_is_reported(self):
        document = self._two_characters()
        _set(document, ["characters", 1, "trainings", 0], "jobs", 0)
        _set(document, ["characters", 1], "prompts", "")
        _set(document, ["characters", 1, "datasets", 1], "entries", [])
        _set(document, ["characters", 1, "loras", 0], "files", {})
        self._refused(document, "characters[1].datasets[1].entries", dict, [])

    def test_settings_comes_before_the_characters(self):
        document = self._two_characters()
        _set(document, ["characters", 0], "datasets", 1.5)
        _set(document, [], "settings", [])
        self._refused(document, "settings", dict, [])

    def test_the_order_of_the_keys_in_the_file_does_not_change_the_report(self):
        character = _character(0)
        character["datasets"] = True
        character["loras"] = "x"
        reordered = dict(reversed(list(character.items())))
        document = _document([reordered])
        self._refused(document, "characters[0].datasets", list, True)

    def test_an_earlier_character_is_reported_before_a_later_one(self):
        document = self._two_characters()
        _set(document, ["characters", 1], "datasets", 0)
        _set(document, ["characters", 0, "trainings", 0], "onetrainer_settings", "")
        self._refused(document, "characters[0].trainings[0].onetrainer_settings", dict, "")

    def test_mission_179_top_level_refusal_is_unchanged_and_comes_first(self):
        document = self._two_characters()
        document["models"] = {}
        _set(document, ["characters", 0], "datasets", 7)
        folder = self.tmp / "p179"
        raw = _write(folder, document)
        with self.assertLogs(LOGGER_NAME, level="ERROR") as logs:
            with self.assertRaises(WorkspaceStorageError) as raised:
                WorkspaceStorage.load(folder)
        self.assertEqual(
            str(raised.exception),
            f"{folder / WorkspaceStorage.WORKSPACE_FILE} has a 'models' value that is not a list",
        )
        self.assertEqual(len(logs.records), 1)
        self.assertEqual((folder / WorkspaceStorage.WORKSPACE_FILE).read_bytes(), raw)


class NestedContainerCompatibilityTest(_TempFolderTest):

    def test_a_project_with_every_nested_container_absent_opens(self):
        character = {"character_id": "c0", "name": "C"}
        document = _document([character])
        del document["settings"]
        folder = self.tmp / "absent"
        _write(folder, document)

        workspace = WorkspaceManager(event_bus=EventBus()).open(folder)

        self.assertEqual(workspace.characters[0].datasets, [])
        self.assertEqual(workspace.characters[0].loras, [])
        self.assertEqual(workspace.characters[0].prompts, [])
        self.assertEqual(workspace.characters[0].trainings, [])

    def test_a_project_with_every_nested_container_null_opens(self):
        character = _character(0)
        character["datasets"][0]["images"] = None
        character["datasets"][0]["entries"] = None
        character["loras"][0]["files"] = None
        character["trainings"][0]["jobs"] = None
        character["trainings"][0]["onetrainer_settings"]["optimizer_settings"]["extra_overrides"] = None
        character["trainings"][0]["onetrainer_settings"]["extra_overrides"] = None
        document = _document([character])
        document["settings"] = None
        folder = self.tmp / "null"
        _write(folder, document)

        workspace = WorkspaceManager(event_bus=EventBus()).open(folder)

        dataset = workspace.characters[0].datasets[0]
        self.assertEqual((dataset.images, dataset.entries), ([], {}))
        self.assertEqual(workspace.characters[0].loras[0].files, [])
        self.assertEqual(workspace.characters[0].trainings[0].jobs, [])

    def test_elements_of_a_correct_container_keep_their_existing_treatment(self):
        character = _character(0)
        character["datasets"].append("not an object")
        character["datasets"][0]["images"].append("legacy/path.png")
        character["trainings"][0]["jobs"].append(42)
        document = _document([character, "not an object"])
        folder = self.tmp / "elements"
        _write(folder, document)

        workspace = WorkspaceManager(event_bus=EventBus()).open(folder)

        self.assertEqual(len(workspace.characters), 1)
        self.assertEqual(len(workspace.characters[0].datasets), 1)
        self.assertEqual(
            [image.file_path for image in workspace.characters[0].datasets[0].images],
            ["img0.png", "legacy/path.png"],
        )
        self.assertEqual(len(workspace.characters[0].trainings[0].jobs), 1)

    def test_a_saved_project_reopens_identically(self):
        folder = self.tmp / "roundtrip"
        _write(folder, _document([_character(0), _character(1, datasets=2, loras=2, trainings=2)]))
        manager = WorkspaceManager(event_bus=EventBus())
        first = manager.open(folder).to_dict()
        manager.save()

        again = WorkspaceManager(event_bus=EventBus()).open(folder).to_dict()

        self.assertEqual(again, first)
        self.assertIsInstance(WorkspaceStorage.load(folder), dict)

    def test_a_project_created_by_the_application_opens(self):
        folder = self.tmp / "created"
        manager = WorkspaceManager(event_bus=EventBus())
        manager.create(folder)
        manager.save()

        self.assertIsNotNone(WorkspaceManager(event_bus=EventBus()).open(folder))


class MainWindowNestedContainerErrorTest(_TempFolderTest):
    """
    Test exemption for Mission 190 only: a real MainWindow shows the
    refusal through its existing error dialog and keeps the previous
    project. Settings and LoRA library are redirected to a temporary
    folder; any network request or process launch fails the test.
    """

    def setUp(self):
        super().setUp()
        from PySide6.QtWidgets import QApplication
        self._app = QApplication.instance() or QApplication([])

        home = self.tmp / "home"
        home.mkdir()
        env = patch.dict(os.environ, {"LOCALAPPDATA": str(home / "local"), "USERPROFILE": str(home)})
        env.start()
        self.addCleanup(env.stop)

        self.network = patch("urllib.request.urlopen", side_effect=AssertionError("network used"))
        self.process = patch("subprocess.Popen", side_effect=AssertionError("process launched"))
        self.network_mock = self.network.start()
        self.process_mock = self.process.start()
        self.addCleanup(self.network.stop)
        self.addCleanup(self.process.stop)

        from src.ui.main_window import MainWindow
        self.window = MainWindow()
        self.addCleanup(self._close_window)

    def _close_window(self):
        self.window.close()
        self.window.deleteLater()
        from PySide6.QtWidgets import QApplication
        QApplication.processEvents()

    def _open(self, folder, critical=None):
        with patch("src.ui.main_window.QFileDialog.getExistingDirectory", return_value=str(folder)), \
                patch("src.ui.main_window.QMessageBox.critical") as critical_mock:
            self.window.open_project()
        return critical_mock

    def test_the_refusal_reaches_the_error_dialog_and_the_previous_project_stays(self):
        previous_folder = self.tmp / "previous"
        previous_raw = _write(previous_folder, _document())
        self._open(previous_folder).assert_not_called()
        previous = self.window.workspace_manager.current_workspace
        self.assertIsNotNone(previous)

        faulty_folder = self.tmp / "faulty"
        document = _document([_character(0), _character(1, datasets=3)])
        _set(document, ["characters", 1, "datasets", 2], "entries", [])
        faulty_raw = _write(faulty_folder, document)

        with self.assertLogs(LOGGER_NAME, level="ERROR"):
            critical = self._open(faulty_folder)

        critical.assert_called_once()
        self.assertEqual(critical.call_args.args[1], "Erreur")
        self.assertEqual(
            critical.call_args.args[2],
            f"{faulty_folder / WorkspaceStorage.WORKSPACE_FILE} has a "
            "'characters[1].datasets[2].entries' value that is not an object (found an array)",
        )
        self.assertIs(self.window.workspace_manager.current_workspace, previous)
        self.assertEqual((faulty_folder / WorkspaceStorage.WORKSPACE_FILE).read_bytes(), faulty_raw)
        self.assertEqual((previous_folder / WorkspaceStorage.WORKSPACE_FILE).read_bytes(), previous_raw)
        self.network_mock.assert_not_called()
        self.process_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
