"""
Mission 192: recording the user's appraisal of a job's final LoRA
(TrainingManager) and checking it against the file (lora_assessment).

The appraisal is a declaration of the user, tied to the fingerprint of the
file it was made on. Recording or withdrawing it:

* never touches the job's state, output path or import link;
* is strictly idempotent (same status, same fingerprint: nothing saved);
* is rolled back, leaving the previous decision intact, when the save
  fails;
* publishes no event of its own;
* is refused for a job that did not succeed and for an unknown status.

The check against the file has two levels that are never confused: the
quick check (size and date: "nothing seems to have changed", never a proof
of identical content) and the content check (SHA-256 recomputed, the only
one allowed to say the content is identical). It is read-only whatever the
result.

Everything runs on the CPU in temporary folders; no engine, no generation,
no training, no network.
"""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.core.event_bus import EventBus
from src.domain.image import Image
from src.domain.training_job import TrainingJob
from src.infrastructure.storage.file_fingerprint import (
    FileChangedError,
    FileFingerprint,
    FileUnreadableError,
    FingerprintCancelled,
    compute_fingerprint,
)
from src.managers import lora_assessment
from src.managers.character_manager import CharacterManager
from src.managers.dataset_manager import DatasetManager
from src.managers.lora_assessment import (
    ASSESSMENT_EVALUATING,
    ASSESSMENT_NONE,
    ASSESSMENT_UNSATISFACTORY,
    ASSESSMENT_VALIDATED,
    CHECK_CONTENT_VERIFIED,
    CHECK_DATE_DIFFERS,
    CHECK_MISSING,
    CHECK_MODIFIED,
    CHECK_NOT_ASSESSED,
    CHECK_QUICK_OK,
    CHECK_UNVERIFIABLE,
    check_assessment,
    normalise_status,
)
from src.managers.training_manager import (
    TRAINING_ARCHITECTURE_SD15,
    TRAINING_JOB_STATE_FAILED,
    TRAINING_JOB_STATE_SUCCEEDED,
    TrainingJobError,
    TrainingManager,
)
from src.managers.workspace_lifecycle import create_workspace_with_default_character
from src.managers.workspace_manager import WORKSPACE_SAVED, WorkspaceManager, WorkspaceManagerError

LORA_BYTES = bytes(range(256)) * 20


def fingerprint_of(path) -> FileFingerprint:
    return compute_fingerprint(path)


class _ProjectCase(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.folder = Path(self.tmp_dir) / "Project"

        self.event_bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.event_bus)
        self.character_manager = CharacterManager(self.workspace_manager, event_bus=self.event_bus)
        self.dataset_manager = DatasetManager(
            self.character_manager, self.workspace_manager, event_bus=self.event_bus
        )
        self.training_manager = TrainingManager(
            self.character_manager, self.workspace_manager, event_bus=self.event_bus
        )
        create_workspace_with_default_character(
            self.workspace_manager, self.character_manager, self.folder
        )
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
        self.job = self._succeeded_job()

    def _succeeded_job(self):
        job = self.training_manager.create_job(self.training.training_id)
        output = Path(job.expected_output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(LORA_BYTES)
        self.training_manager.update_job_state(
            job.job_id, TRAINING_JOB_STATE_SUCCEEDED, final_output_path=job.expected_output_path
        )
        return job

    def _decision(self, job=None, status=ASSESSMENT_VALIDATED, at=1000.0):
        job = job or self.job
        fp = fingerprint_of(job.final_output_path)
        self.training_manager.set_job_validation(job.job_id, status, fp, at=at)
        return fp

    def _recorded(self, job=None):
        job = job or self.job
        return (
            job.validation_status,
            job.validation_at,
            job.validated_file_size,
            job.validated_file_mtime_ns,
            job.validated_file_sha256,
        )


class SetJobValidationTest(_ProjectCase):
    def test_records_status_date_and_fingerprint(self):
        fp = fingerprint_of(self.job.final_output_path)
        self.assertTrue(
            self.training_manager.set_job_validation(
                self.job.job_id, ASSESSMENT_VALIDATED, fp, at=1234.5
            )
        )
        self.assertEqual(
            self._recorded(), (ASSESSMENT_VALIDATED, 1234.5, fp.size, fp.mtime_ns, fp.sha256)
        )

    def test_the_date_is_the_clock_when_none_is_given(self):
        fp = fingerprint_of(self.job.final_output_path)
        with patch("src.managers.training_manager.time.time", return_value=777.0):
            self.training_manager.set_job_validation(self.job.job_id, ASSESSMENT_EVALUATING, fp)
        self.assertEqual(self.job.validation_at, 777.0)

    def test_every_decision_can_be_recorded(self):
        for status in (ASSESSMENT_EVALUATING, ASSESSMENT_VALIDATED, ASSESSMENT_UNSATISFACTORY):
            with self.subTest(status=status):
                self._decision(status=status)
                self.assertEqual(self.job.validation_status, status)

    def test_nothing_else_about_the_job_changes(self):
        before = (
            self.job.state, self.job.final_output_path, self.job.expected_output_path,
            self.job.imported_lora_id, self.job.error_message, self.job.ended_at,
            self.job.config_snapshot_path,
        )
        self._decision()
        after = (
            self.job.state, self.job.final_output_path, self.job.expected_output_path,
            self.job.imported_lora_id, self.job.error_message, self.job.ended_at,
            self.job.config_snapshot_path,
        )
        self.assertEqual(before, after)
        self.assertEqual(Path(self.job.final_output_path).read_bytes(), LORA_BYTES)

    def test_unknown_job_returns_false(self):
        fp = fingerprint_of(self.job.final_output_path)
        with patch.object(self.workspace_manager, "save") as save:
            self.assertFalse(
                self.training_manager.set_job_validation("nope", ASSESSMENT_VALIDATED, fp)
            )
        save.assert_not_called()

    def test_an_unknown_status_is_refused_and_nothing_changes(self):
        fp = fingerprint_of(self.job.final_output_path)
        for bad in ("", "pending", "VALIDATED", None, 3):
            with self.subTest(status=bad):
                with patch.object(self.workspace_manager, "save") as save:
                    with self.assertRaises(TrainingJobError):
                        self.training_manager.set_job_validation(self.job.job_id, bad, fp)
                save.assert_not_called()
                self.assertEqual(self._recorded(), (ASSESSMENT_NONE, 0.0, 0, 0, ""))

    def test_a_job_that_did_not_succeed_is_refused(self):
        failed = self.training_manager.create_job(self.training.training_id)
        self.training_manager.update_job_state(failed.job_id, TRAINING_JOB_STATE_FAILED)
        fp = fingerprint_of(self.job.final_output_path)
        with patch.object(self.workspace_manager, "save") as save:
            with self.assertRaises(TrainingJobError):
                self.training_manager.set_job_validation(failed.job_id, ASSESSMENT_VALIDATED, fp)
        save.assert_not_called()
        self.assertEqual(failed.validation_status, ASSESSMENT_NONE)

    def test_the_same_decision_is_idempotent(self):
        fp = self._decision(at=10.0)
        with patch.object(self.workspace_manager, "save") as save:
            result = self.training_manager.set_job_validation(
                self.job.job_id, ASSESSMENT_VALIDATED, fp, at=99.0
            )
        self.assertFalse(result)
        save.assert_not_called()
        self.assertEqual(self.job.validation_at, 10.0)

    def test_a_different_status_or_fingerprint_is_a_new_decision(self):
        fp = self._decision(at=10.0)
        self.assertTrue(
            self.training_manager.set_job_validation(
                self.job.job_id, ASSESSMENT_UNSATISFACTORY, fp, at=20.0
            )
        )
        self.assertEqual((self.job.validation_status, self.job.validation_at),
                         (ASSESSMENT_UNSATISFACTORY, 20.0))
        other = FileFingerprint(size=fp.size, mtime_ns=fp.mtime_ns + 1, sha256="b" * 64)
        self.assertTrue(
            self.training_manager.set_job_validation(
                self.job.job_id, ASSESSMENT_UNSATISFACTORY, other, at=30.0
            )
        )
        self.assertEqual(self.job.validated_file_sha256, "b" * 64)
        self.assertEqual(self.job.validation_at, 30.0)

    def test_a_failed_save_leaves_no_decision_for_a_first_recording(self):
        fp = fingerprint_of(self.job.final_output_path)
        with patch.object(self.workspace_manager, "save",
                          side_effect=WorkspaceManagerError("disk full")):
            with self.assertRaises(WorkspaceManagerError):
                self.training_manager.set_job_validation(
                    self.job.job_id, ASSESSMENT_VALIDATED, fp, at=5.0
                )
        self.assertEqual(self._recorded(), (ASSESSMENT_NONE, 0.0, 0, 0, ""))

    def test_a_failed_save_leaves_the_previous_decision_intact(self):
        fp = self._decision(status=ASSESSMENT_VALIDATED, at=10.0)
        previous = self._recorded()
        other = FileFingerprint(size=fp.size, mtime_ns=fp.mtime_ns + 5, sha256="c" * 64)
        with patch.object(self.workspace_manager, "save",
                          side_effect=WorkspaceManagerError("disk full")):
            with self.assertRaises(WorkspaceManagerError):
                self.training_manager.set_job_validation(
                    self.job.job_id, ASSESSMENT_UNSATISFACTORY, other, at=50.0
                )
        self.assertEqual(self._recorded(), previous)

    def test_no_event_of_its_own_is_published(self):
        fp = fingerprint_of(self.job.final_output_path)
        names = []
        real_publish = self.event_bus.publish

        def spy(name, payload=None):
            names.append(name)
            return real_publish(name, payload)

        with patch.object(self.event_bus, "publish", side_effect=spy):
            self.training_manager.set_job_validation(self.job.job_id, ASSESSMENT_VALIDATED, fp)
            self.training_manager.clear_job_validation(self.job.job_id)
        # Saving the project publishes its own event, nothing else.
        self.assertTrue(names)
        self.assertEqual(set(names), {WORKSPACE_SAVED})

    def test_other_jobs_are_not_affected(self):
        other = self._succeeded_job()
        self._decision(self.job, ASSESSMENT_UNSATISFACTORY)
        self.assertEqual(self._recorded(other), (ASSESSMENT_NONE, 0.0, 0, 0, ""))

    def test_the_decision_survives_close_and_reopen(self):
        fp = self._decision(at=42.0)
        self.workspace_manager.close()

        bus = EventBus()
        workspace_manager = WorkspaceManager(event_bus=bus)
        character_manager = CharacterManager(workspace_manager, event_bus=bus)
        training_manager = TrainingManager(character_manager, workspace_manager, event_bus=bus)
        workspace_manager.open(self.folder)
        reloaded = next(
            j for t in training_manager.trainings for j in t.jobs if j.job_id == self.job.job_id
        )
        self.assertEqual(
            (reloaded.validation_status, reloaded.validation_at, reloaded.validated_file_size,
             reloaded.validated_file_mtime_ns, reloaded.validated_file_sha256),
            (ASSESSMENT_VALIDATED, 42.0, fp.size, fp.mtime_ns, fp.sha256),
        )


class ClearJobValidationTest(_ProjectCase):
    def test_goes_back_to_not_assessed_without_any_history(self):
        self._decision(status=ASSESSMENT_UNSATISFACTORY)
        self.assertTrue(self.training_manager.clear_job_validation(self.job.job_id))
        self.assertEqual(self._recorded(), (ASSESSMENT_NONE, 0.0, 0, 0, ""))
        self.assertEqual(
            self.job.to_dict(), TrainingJob.from_dict(self.job.to_dict()).to_dict()
        )

    def test_nothing_recorded_is_idempotent(self):
        with patch.object(self.workspace_manager, "save") as save:
            self.assertFalse(self.training_manager.clear_job_validation(self.job.job_id))
        save.assert_not_called()

    def test_unknown_job_returns_false(self):
        self.assertFalse(self.training_manager.clear_job_validation("nope"))

    def test_needs_no_file(self):
        self._decision()
        os.remove(self.job.final_output_path)
        self.assertTrue(self.training_manager.clear_job_validation(self.job.job_id))
        self.assertEqual(self.job.validation_status, ASSESSMENT_NONE)

    def test_a_failed_save_keeps_the_decision(self):
        self._decision(at=12.0)
        previous = self._recorded()
        with patch.object(self.workspace_manager, "save",
                          side_effect=WorkspaceManagerError("disk full")):
            with self.assertRaises(WorkspaceManagerError):
                self.training_manager.clear_job_validation(self.job.job_id)
        self.assertEqual(self._recorded(), previous)

    def test_a_job_that_was_never_judged_stays_identical_to_one_that_was_withdrawn(self):
        fresh = self._succeeded_job()
        self._decision()
        self.training_manager.clear_job_validation(self.job.job_id)
        self.assertEqual(self._recorded(self.job), self._recorded(fresh))


class NormaliseStatusTest(unittest.TestCase):
    def test_only_the_three_decisions_are_understood(self):
        for value in (ASSESSMENT_EVALUATING, ASSESSMENT_VALIDATED, ASSESSMENT_UNSATISFACTORY):
            self.assertEqual(normalise_status(value), value)

    def test_everything_else_reads_as_not_assessed(self):
        for value in ("", "pending", "Validated", " validated", None, 1, True, ["validated"]):
            with self.subTest(value=value):
                self.assertEqual(normalise_status(value), ASSESSMENT_NONE)


class CheckAssessmentTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "lora.safetensors"
        self.path.write_bytes(LORA_BYTES)
        self.fp = compute_fingerprint(self.path)
        self.job = TrainingJob(
            job_id="j", state=TRAINING_JOB_STATE_SUCCEEDED,
            validation_status=ASSESSMENT_VALIDATED, validation_at=1.0,
            validated_file_size=self.fp.size, validated_file_mtime_ns=self.fp.mtime_ns,
            validated_file_sha256=self.fp.sha256,
        )

    def _no_read(self):
        return patch.object(lora_assessment, "compute_fingerprint",
                            side_effect=AssertionError("the content must not be read"))

    def test_without_a_decision_nothing_is_checked_and_nothing_is_read(self):
        for status in ("", "pending", None):
            job = TrainingJob(validation_status=status if status is not None else "")
            with self.subTest(status=status), self._no_read():
                self.assertEqual(
                    check_assessment(job, self.path, check_content=True).result, CHECK_NOT_ASSESSED
                )

    def test_size_and_date_unchanged_is_only_a_quick_check(self):
        with self._no_read():
            result = check_assessment(self.job, self.path, check_content=True)
        self.assertEqual(result.result, CHECK_QUICK_OK)
        self.assertFalse(result.content_read)
        self.assertFalse(result.date_differs)

    def test_the_quick_check_cannot_see_a_rewrite_that_keeps_size_and_date(self):
        info = os.stat(self.path)
        self.path.write_bytes(b"\xff" * len(LORA_BYTES))
        os.utime(self.path, ns=(info.st_atime_ns, info.st_mtime_ns))
        result = check_assessment(self.job, self.path, check_content=True)
        # This is exactly why "quick ok" is never worded as "identical".
        self.assertEqual(result.result, CHECK_QUICK_OK)
        self.assertFalse(result.content_read)

    def test_a_different_size_is_modified_without_reading(self):
        self.path.write_bytes(LORA_BYTES + b"x")
        with self._no_read():
            result = check_assessment(self.job, self.path, check_content=True)
        self.assertEqual(result.result, CHECK_MODIFIED)
        self.assertFalse(result.content_read)

    def test_a_different_date_is_not_read_when_the_content_check_is_off(self):
        os.utime(self.path, ns=(self.fp.mtime_ns, self.fp.mtime_ns + 10_000_000_000))
        with self._no_read():
            result = check_assessment(self.job, self.path, check_content=False)
        self.assertEqual(result.result, CHECK_DATE_DIFFERS)
        self.assertFalse(result.content_read)

    def test_a_different_date_with_the_same_content_is_verified_by_sha256(self):
        os.utime(self.path, ns=(self.fp.mtime_ns, self.fp.mtime_ns + 10_000_000_000))
        result = check_assessment(self.job, self.path, check_content=True)
        self.assertEqual(result.result, CHECK_CONTENT_VERIFIED)
        self.assertTrue(result.content_read)
        self.assertTrue(result.date_differs)

    def test_a_different_date_with_other_content_of_the_same_size_is_modified(self):
        self.path.write_bytes(bytes(reversed(LORA_BYTES)))
        os.utime(self.path, ns=(self.fp.mtime_ns, self.fp.mtime_ns + 10_000_000_000))
        result = check_assessment(self.job, self.path, check_content=True)
        self.assertEqual(result.result, CHECK_MODIFIED)
        self.assertTrue(result.content_read)

    def test_a_missing_empty_or_linked_file_is_missing(self):
        os.remove(self.path)
        self.assertEqual(check_assessment(self.job, self.path).result, CHECK_MISSING)
        self.path.write_bytes(b"")
        self.assertEqual(check_assessment(self.job, self.path).result, CHECK_MISSING)
        self.assertEqual(check_assessment(self.job, "").result, CHECK_MISSING)

    def test_an_unreadable_content_is_unverifiable_with_its_cause(self):
        os.utime(self.path, ns=(self.fp.mtime_ns, self.fp.mtime_ns + 10_000_000_000))
        for error in (FileChangedError("changed"), FileUnreadableError("denied")):
            with self.subTest(error=type(error).__name__):
                with patch.object(lora_assessment, "compute_fingerprint", side_effect=error):
                    result = check_assessment(self.job, self.path, check_content=True)
                self.assertEqual(result.result, CHECK_UNVERIFIABLE)
                self.assertIn(str(error), result.detail)

    def test_a_decision_without_a_recorded_fingerprint_cannot_be_checked(self):
        self.job.validated_file_sha256 = ""
        self.assertEqual(check_assessment(self.job, self.path).result, CHECK_UNVERIFIABLE)
        self.job.validated_file_sha256 = self.fp.sha256
        self.job.validated_file_size = 0
        self.assertEqual(check_assessment(self.job, self.path).result, CHECK_UNVERIFIABLE)

    def test_cancelling_the_content_check_propagates_and_returns_nothing(self):
        os.utime(self.path, ns=(self.fp.mtime_ns, self.fp.mtime_ns + 10_000_000_000))
        with self.assertRaises(FingerprintCancelled):
            check_assessment(self.job, self.path, check_content=True, should_cancel=lambda: True)

    def test_a_check_never_modifies_the_job_or_the_file(self):
        before = (self.job.to_dict(), os.stat(self.path).st_mtime_ns, self.path.read_bytes())
        os.utime(self.path, ns=(self.fp.mtime_ns, self.fp.mtime_ns + 10_000_000_000))
        mtime = os.stat(self.path).st_mtime_ns
        check_assessment(self.job, self.path, check_content=True)
        self.assertEqual(self.job.to_dict(), before[0])
        self.assertEqual(os.stat(self.path).st_mtime_ns, mtime)
        self.assertEqual(self.path.read_bytes(), before[2])


if __name__ == "__main__":
    unittest.main()
