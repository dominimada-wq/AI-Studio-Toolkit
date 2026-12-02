"""
Mission 192: the appraisal fields of TrainingJob (Domain layer).

A job carries the user's explicit appraisal of its final LoRA: a status,
the date of the last decision and the fingerprint (size, modification
time in nanoseconds, SHA-256) of the file the decision was made on. The
absence of a decision is the empty status and reads as "not assessed":
every job saved before these fields existed, and every job the user never
judged, looks exactly like this. Nothing is ever inferred.

These tests only exercise the Domain object: defaults, symmetric
serialization, tolerance to a hand-edited project.json, and the way the
fields travel through Training. No Qt, no Manager, no file access.
"""

import unittest

from src.domain.training import Training
from src.domain.training_job import TrainingJob

SHA = "a" * 64


class TrainingJobValidationFieldsTest(unittest.TestCase):
    def test_a_new_job_has_no_decision(self):
        job = TrainingJob()
        self.assertEqual(job.validation_status, "")
        self.assertEqual(job.validation_at, 0.0)
        self.assertEqual(job.validated_file_size, 0)
        self.assertEqual(job.validated_file_mtime_ns, 0)
        self.assertEqual(job.validated_file_sha256, "")

    def test_to_dict_exposes_every_field(self):
        job = TrainingJob(
            job_id="j1",
            validation_status="validated",
            validation_at=1234.5,
            validated_file_size=198020960,
            validated_file_mtime_ns=1_700_000_000_123_456_789,
            validated_file_sha256=SHA,
        )
        data = job.to_dict()
        self.assertEqual(data["validation_status"], "validated")
        self.assertEqual(data["validation_at"], 1234.5)
        self.assertEqual(data["validated_file_size"], 198020960)
        self.assertEqual(data["validated_file_mtime_ns"], 1_700_000_000_123_456_789)
        self.assertEqual(data["validated_file_sha256"], SHA)

    def test_round_trip_is_symmetric(self):
        job = TrainingJob(
            job_id="j1",
            state="succeeded",
            validation_status="unsatisfactory",
            validation_at=99.0,
            validated_file_size=7,
            validated_file_mtime_ns=5,
            validated_file_sha256=SHA,
        )
        again = TrainingJob.from_dict(job.to_dict())
        self.assertEqual(again, job)
        self.assertEqual(again.to_dict(), job.to_dict())

    def test_a_job_saved_before_the_fields_existed_reads_as_not_assessed(self):
        legacy = {
            "job_id": "old",
            "state": "succeeded",
            "config_snapshot_path": "c",
            "expected_output_path": "e",
            "final_output_path": "f",
            "created_at": 1.0,
            "ended_at": 2.0,
            "error_message": "",
            "imported_lora_id": "lib",
        }
        job = TrainingJob.from_dict(legacy)
        self.assertEqual(job.validation_status, "")
        self.assertEqual(job.validation_at, 0.0)
        self.assertEqual(job.validated_file_size, 0)
        self.assertEqual(job.validated_file_mtime_ns, 0)
        self.assertEqual(job.validated_file_sha256, "")
        self.assertEqual(job.final_output_path, "f")
        self.assertEqual(job.imported_lora_id, "lib")

    def test_null_values_read_as_not_assessed(self):
        job = TrainingJob.from_dict({key: None for key in (
            "validation_status", "validation_at", "validated_file_size",
            "validated_file_mtime_ns", "validated_file_sha256")})
        self.assertEqual(job.validation_status, "")
        self.assertEqual(job.validation_at, 0.0)
        self.assertEqual(job.validated_file_size, 0)
        self.assertEqual(job.validated_file_mtime_ns, 0)
        self.assertEqual(job.validated_file_sha256, "")

    def test_badly_typed_values_never_become_a_decision(self):
        # Truthy values of the wrong type must be rejected too: a number
        # or a list in the status, a string or a boolean in a number.
        for bad in (42, 3.5, ["validated"], {"validated": True}, True):
            with self.subTest(status=bad):
                self.assertEqual(
                    TrainingJob.from_dict({"validation_status": bad}).validation_status, "")
        for bad in ("12", "abc", True, [1], {"a": 1}, None):
            with self.subTest(number=bad):
                job = TrainingJob.from_dict({
                    "validation_at": bad,
                    "validated_file_size": bad,
                    "validated_file_mtime_ns": bad,
                })
                self.assertEqual(job.validation_at, 0.0)
                self.assertEqual(job.validated_file_size, 0)
                self.assertEqual(job.validated_file_mtime_ns, 0)
        for bad in (42, True, ["x"], {}):
            with self.subTest(sha=bad):
                self.assertEqual(
                    TrainingJob.from_dict({"validated_file_sha256": bad}).validated_file_sha256, "")

    def test_a_float_is_accepted_for_the_date_and_an_integer_for_the_sizes(self):
        job = TrainingJob.from_dict({
            "validation_at": 12,
            "validated_file_size": 3,
            "validated_file_mtime_ns": 4,
        })
        self.assertEqual(job.validation_at, 12.0)
        self.assertIsInstance(job.validation_at, float)
        self.assertEqual(job.validated_file_size, 3)
        self.assertEqual(job.validated_file_mtime_ns, 4)

    def test_the_domain_does_not_judge_the_status_string(self):
        # Which strings the Toolkit understands is decided where decisions
        # are recorded and read, not here: an unknown string survives a
        # round trip untouched (it is read as "not assessed" by consumers).
        job = TrainingJob.from_dict({"validation_status": "something-else"})
        self.assertEqual(job.validation_status, "something-else")
        self.assertEqual(job.to_dict()["validation_status"], "something-else")

    def test_jobs_keep_their_decision_through_training(self):
        training = Training(
            training_id="t1",
            jobs=[
                TrainingJob(job_id="a"),
                TrainingJob(job_id="b", validation_status="validated", validation_at=2.0,
                            validated_file_size=9, validated_file_mtime_ns=8,
                            validated_file_sha256=SHA),
            ],
        )
        again = Training.from_dict(training.to_dict())
        self.assertEqual([j.validation_status for j in again.jobs], ["", "validated"])
        self.assertEqual(again.jobs[1].validated_file_sha256, SHA)
        self.assertEqual(again.jobs[0].validation_at, 0.0)

    def test_two_jobs_never_share_their_decision(self):
        first = TrainingJob(job_id="a", validation_status="validated")
        second = TrainingJob(job_id="b")
        self.assertEqual(second.validation_status, "")
        second.validation_status = "unsatisfactory"
        self.assertEqual(first.validation_status, "validated")


if __name__ == "__main__":
    unittest.main()
