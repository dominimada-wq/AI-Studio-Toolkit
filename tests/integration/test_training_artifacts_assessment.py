"""
Mission 192: the user's appraisal of a job's final LoRA, as the training
artifacts analysis (Mission 191) shows and checks it.

What these tests pin down:

* an appraisal is shown next to the job and checked against the final
  file, read-only; whatever the appraisal, **every backup point stays
  protected and none is ever eligible** ("validated" alone never makes a
  point eligible: the retention decision belongs to a later cleanup
  mission);
* an unsatisfactory LoRA keeps its backup points in a bucket of their own;
* the quick check (size and date) never claims identical content, and the
  SHA-256 is recomputed only for a job with a decision whose size is equal
  and whose date differs -- never for a job without a decision, never when
  the quick check succeeds, never when the size differs;
* a decision is never erased or altered by a check, and the analysis
  writes nothing.

Real managers on a temporary project; job folders reproduce the real
layout with tiny files (the final LoRA is 7 bytes). No engine, no
generation, no training, no network.
"""

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from src.infrastructure.storage.file_fingerprint import (
    FileChangedError,
    FingerprintCancelled,
    compute_fingerprint,
)
from src.infrastructure.storage.training_artifacts import ScanCancelled
from src.managers import lora_assessment
from src.managers import training_artifacts_analysis as analysis_module
from src.managers.lora_assessment import (
    ASSESSMENT_EVALUATING,
    ASSESSMENT_NONE,
    ASSESSMENT_UNSATISFACTORY,
    ASSESSMENT_VALIDATED,
    CHECK_CONTENT_VERIFIED,
    CHECK_MISSING,
    CHECK_MODIFIED,
    CHECK_NOT_ASSESSED,
    CHECK_QUICK_OK,
    CHECK_UNVERIFIABLE,
)
from src.managers.training_artifacts_analysis import (
    BUCKET_ANOMALY,
    BUCKET_ELIGIBLE,
    BUCKET_RETENTION_PENDING,
    BUCKET_STATE_PROTECTED,
    BUCKET_UNSATISFACTORY,
    REASON_FINAL_ELSEWHERE,
    REASON_FINAL_MISSING,
    REASON_MISSING_FOLDER,
    REASON_RETENTION_EVALUATING,
    REASON_RETENTION_NOT_ASSESSED,
    REASON_RETENTION_VALIDATED,
    REASON_UNSATISFACTORY,
)
from tests.integration.test_training_artifacts_analysis import POINT, _AnalysisTest, _Project, _job
from tests.integration.test_training_artifacts_scan import make_job, snapshot

LATER_NS = 10_000_000_000


class _AssessmentCase(_AnalysisTest):
    """A project whose jobs are built with the appraisal fields filled from
    the real final file, then possibly altered by the test."""

    def _project(self, specs):
        """specs: job_id -> dict(status, state, final=<bytes or None>, folder=True,
        elsewhere=False). Returns the project and the final file paths."""
        root = self.tmp / "p"
        finals, jobs = {}, []
        for job_id, spec in specs.items():
            folder = root / "training" / "t" / "jobs" / job_id
            if spec.get("folder", True):
                make_job(folder, final=None if spec.get("final", True) is None else 7)
            final = folder / "output" / "lora.safetensors"
            finals[job_id] = final
            fingerprint = compute_fingerprint(final) if final.is_file() else None
            record = _job(job_id, spec.get("state", "succeeded"), str(final))
            if "elsewhere" in spec:
                record["final_output_path"] = str(self.tmp / "ailleurs" / "lora.safetensors")
            status = spec.get("status", ASSESSMENT_NONE)
            if status is not ASSESSMENT_NONE:
                record["validation_status"] = status
                record["validation_at"] = 1_700_000_000.0
                if fingerprint is not None:
                    record["validated_file_size"] = fingerprint.size
                    record["validated_file_mtime_ns"] = fingerprint.mtime_ns
                    record["validated_file_sha256"] = fingerprint.sha256
                else:
                    record["validated_file_size"] = 7
                    record["validated_file_mtime_ns"] = 1
                    record["validated_file_sha256"] = "0" * 64
            record.update(spec.get("extra", {}))
            jobs.append(record)
        project = _Project(root, {"t": jobs})
        return project, finals

    def _hash_calls(self):
        calls = []
        real = lora_assessment.compute_fingerprint

        def counting(path, *args, **kwargs):
            calls.append(Path(path).parent.parent.name)
            return real(path, *args, **kwargs)

        return calls, patch.object(lora_assessment, "compute_fingerprint", side_effect=counting)


class EligibilityTest(_AssessmentCase):

    def test_no_appraisal_ever_makes_a_backup_point_eligible(self):
        statuses = {
            "none": ASSESSMENT_NONE, "evaluating": ASSESSMENT_EVALUATING,
            "validated": ASSESSMENT_VALIDATED, "unsatisfactory": ASSESSMENT_UNSATISFACTORY,
        }
        specs = {name: {"status": status} for name, status in statuses.items()}
        project, _ = self._project(specs)
        self._open(project)

        analysis = self._analyse()

        self.assertEqual(analysis.eligible_now, 0)
        for job in analysis.jobs:
            self.assertEqual(job.eligible, 0, job.job_id)
            self.assertNotEqual(job.bucket, BUCKET_ELIGIBLE, job.job_id)
            self.assertEqual(job.protected_backup_size, job.backup_size, job.job_id)

    def test_validated_keeps_the_points_with_its_own_reason(self):
        project, _ = self._project({"v": {"status": ASSESSMENT_VALIDATED}})
        self._open(project)

        job = self._analyse().jobs[0]

        self.assertEqual(job.assessment, ASSESSMENT_VALIDATED)
        self.assertEqual(job.bucket, BUCKET_RETENTION_PENDING)
        self.assertEqual(job.reasons, [REASON_RETENTION_VALIDATED])
        self.assertIn("n'autorise aucun nettoyage", REASON_RETENTION_VALIDATED)
        self.assertEqual(job.bucket_size, POINT)

    def test_each_appraisal_has_its_own_reason(self):
        project, _ = self._project({
            "none": {}, "ev": {"status": ASSESSMENT_EVALUATING}, "un": {"status": ASSESSMENT_UNSATISFACTORY},
        })
        self._open(project)

        jobs = self._by_job(self._analyse())

        self.assertEqual(jobs["none"].reasons, [REASON_RETENTION_NOT_ASSESSED])
        self.assertEqual(jobs["ev"].reasons, [REASON_RETENTION_EVALUATING])
        self.assertEqual(jobs["un"].reasons, [REASON_UNSATISFACTORY])
        self.assertEqual(jobs["none"].bucket, BUCKET_RETENTION_PENDING)
        self.assertEqual(jobs["ev"].bucket, BUCKET_RETENTION_PENDING)

    def test_unsatisfactory_points_have_a_bucket_of_their_own(self):
        project, _ = self._project({
            "un": {"status": ASSESSMENT_UNSATISFACTORY}, "ok": {"status": ASSESSMENT_VALIDATED},
        })
        self._open(project)

        analysis = self._analyse()
        jobs = self._by_job(analysis)

        self.assertEqual(jobs["un"].bucket, BUCKET_UNSATISFACTORY)
        self.assertEqual(jobs["un"].unsatisfactory_protected, POINT)
        self.assertEqual(jobs["un"].retention_pending, 0)
        self.assertEqual(analysis.unsatisfactory_protected, POINT)
        self.assertEqual(analysis.retention_pending, POINT)
        self.assertIn("reprendre ou poursuivre", REASON_UNSATISFACTORY)

    def test_the_five_buckets_still_add_up_to_the_backup_total(self):
        project, _ = self._project({
            "a": {}, "b": {"status": ASSESSMENT_VALIDATED}, "c": {"status": ASSESSMENT_UNSATISFACTORY},
            "d": {"state": "failed"}, "e": {"final": None, "status": ASSESSMENT_VALIDATED},
        })
        self._open(project)

        analysis = self._analyse()

        self.assertEqual(
            analysis.state_protected + analysis.retention_pending + analysis.unsatisfactory_protected
            + analysis.eligible_now + analysis.anomaly_backups,
            analysis.backups_total,
        )
        self.assertEqual(analysis.backups_total, 5 * POINT)

    def test_existing_protections_come_first_whatever_the_appraisal(self):
        project, _ = self._project({
            "failed": {"state": "failed", "status": ASSESSMENT_VALIDATED},
            "nofinal": {"final": None, "status": ASSESSMENT_VALIDATED},
            "elsewhere": {"elsewhere": True, "status": ASSESSMENT_UNSATISFACTORY},
        })
        self._open(project)

        jobs = self._by_job(self._analyse())

        self.assertEqual(jobs["failed"].bucket, BUCKET_STATE_PROTECTED)
        self.assertEqual(jobs["nofinal"].bucket, BUCKET_ANOMALY)
        self.assertEqual(jobs["nofinal"].reasons, [REASON_FINAL_MISSING])
        self.assertEqual(jobs["elsewhere"].bucket, BUCKET_ANOMALY)
        self.assertEqual(jobs["elsewhere"].reasons, [REASON_FINAL_ELSEWHERE])
        # The appraisal itself is still reported.
        self.assertEqual(jobs["failed"].assessment, ASSESSMENT_VALIDATED)
        self.assertEqual(jobs["elsewhere"].assessment, ASSESSMENT_UNSATISFACTORY)


class UnderstandingTheStatusTest(_AssessmentCase):

    def test_an_unknown_or_badly_typed_status_is_never_a_decision(self):
        for bad in ("hello", "VALIDATED", " validated", 1, True, ["validated"], {"x": 1}):
            with self.subTest(status=bad):
                project, _ = self._project({"j": {"extra": {"validation_status": bad}}})
                self._open(project)
                with patch.object(lora_assessment, "compute_fingerprint",
                                  side_effect=AssertionError("must not read")):
                    job = self._analyse().jobs[0]
                self.assertEqual(job.assessment, ASSESSMENT_NONE)
                self.assertEqual(job.assessment_check, CHECK_NOT_ASSESSED)
                self.assertEqual(job.reasons, [REASON_RETENTION_NOT_ASSESSED])

    def test_a_job_saved_without_any_appraisal_field_is_not_assessed(self):
        project, _ = self._project({"old": {}})
        self._open(project)

        job = self._analyse().jobs[0]

        self.assertEqual((job.assessment, job.assessment_at, job.assessment_check),
                         (ASSESSMENT_NONE, 0.0, CHECK_NOT_ASSESSED))


class CheckingTheFileTest(_AssessmentCase):

    def test_unchanged_size_and_date_is_only_a_quick_check_and_reads_nothing(self):
        project, _ = self._project({"j": {"status": ASSESSMENT_VALIDATED}})
        self._open(project)
        calls, spy = self._hash_calls()

        with spy:
            job = self._analyse().jobs[0]

        self.assertEqual(calls, [])
        self.assertEqual(job.assessment_check, CHECK_QUICK_OK)
        self.assertFalse(job.assessment_content_read)
        self.assertFalse(job.assessment_date_differs)

    def test_a_different_size_is_modified_and_reads_nothing(self):
        project, finals = self._project({"j": {"status": ASSESSMENT_VALIDATED}})
        finals["j"].write_bytes(b"x" * 8)
        self._open(project)
        calls, spy = self._hash_calls()

        with spy:
            job = self._analyse().jobs[0]

        self.assertEqual(calls, [])
        self.assertEqual(job.assessment_check, CHECK_MODIFIED)
        self.assertFalse(job.assessment_content_read)
        self.assertEqual(job.assessment, ASSESSMENT_VALIDATED)  # the decision is kept

    def test_a_different_date_with_the_same_content_is_verified_by_sha256(self):
        project, finals = self._project({"j": {"status": ASSESSMENT_VALIDATED}})
        info = os.stat(finals["j"])
        os.utime(finals["j"], ns=(info.st_atime_ns, info.st_mtime_ns + LATER_NS))
        self._open(project)
        calls, spy = self._hash_calls()

        with spy:
            job = self._analyse().jobs[0]

        self.assertEqual(calls, ["j"])
        self.assertEqual(job.assessment_check, CHECK_CONTENT_VERIFIED)
        self.assertTrue(job.assessment_content_read)
        self.assertTrue(job.assessment_date_differs)

    def test_a_different_date_with_other_content_of_the_same_size_is_modified(self):
        project, finals = self._project({"j": {"status": ASSESSMENT_VALIDATED}})
        finals["j"].write_bytes(b"y" * 7)
        info = os.stat(finals["j"])
        os.utime(finals["j"], ns=(info.st_atime_ns, info.st_mtime_ns + LATER_NS))
        self._open(project)

        job = self._analyse().jobs[0]

        self.assertEqual(job.assessment_check, CHECK_MODIFIED)
        self.assertTrue(job.assessment_content_read)
        self.assertEqual(job.assessment, ASSESSMENT_VALIDATED)

    def test_a_rewrite_keeping_size_and_date_is_not_seen_by_the_quick_check(self):
        project, finals = self._project({"j": {"status": ASSESSMENT_VALIDATED}})
        info = os.stat(finals["j"])
        finals["j"].write_bytes(b"y" * 7)
        os.utime(finals["j"], ns=(info.st_atime_ns, info.st_mtime_ns))
        self._open(project)

        job = self._analyse().jobs[0]

        # Reported for what it is: "size and date unchanged", never as
        # identical content.
        self.assertEqual(job.assessment_check, CHECK_QUICK_OK)
        self.assertFalse(job.assessment_content_read)

    def test_the_content_is_read_only_where_it_must_be(self):
        project, finals = self._project({
            "none": {},
            "quick": {"status": ASSESSMENT_VALIDATED},
            "size": {"status": ASSESSMENT_VALIDATED},
            "date": {"status": ASSESSMENT_UNSATISFACTORY},
            "evaluating": {"status": ASSESSMENT_EVALUATING},
        })
        finals["size"].write_bytes(b"x" * 9)
        for name in ("date",):
            info = os.stat(finals[name])
            os.utime(finals[name], ns=(info.st_atime_ns, info.st_mtime_ns + LATER_NS))
        self._open(project)
        calls, spy = self._hash_calls()

        with spy:
            jobs = self._by_job(self._analyse())

        self.assertEqual(calls, ["date"])
        self.assertTrue(jobs["date"].assessment_content_read)
        for name in ("none", "quick", "size", "evaluating"):
            self.assertFalse(jobs[name].assessment_content_read, name)

    def test_a_missing_final_file_is_reported_and_the_decision_kept(self):
        project, _ = self._project({"j": {"status": ASSESSMENT_VALIDATED, "final": None}})
        self._open(project)

        job = self._analyse().jobs[0]

        self.assertEqual(job.assessment, ASSESSMENT_VALIDATED)
        self.assertEqual(job.assessment_check, CHECK_MISSING)

    def test_a_folder_that_was_not_analysed_is_never_opened(self):
        project, _ = self._project({"j": {"status": ASSESSMENT_VALIDATED, "folder": False}})
        self._open(project)

        with patch.object(lora_assessment, "read_state",
                          side_effect=AssertionError("must not look at the file")):
            job = self._analyse().jobs[0]

        self.assertEqual(job.reasons, [REASON_MISSING_FOLDER])
        self.assertEqual(job.assessment, ASSESSMENT_VALIDATED)
        self.assertEqual(job.assessment_check, CHECK_UNVERIFIABLE)
        self.assertIn("non analysé", job.assessment_check_detail)

    def test_a_read_that_cannot_be_trusted_is_reported_and_the_analysis_goes_on(self):
        project, finals = self._project({
            "date": {"status": ASSESSMENT_VALIDATED}, "other": {"status": ASSESSMENT_VALIDATED},
        })
        info = os.stat(finals["date"])
        os.utime(finals["date"], ns=(info.st_atime_ns, info.st_mtime_ns + LATER_NS))
        self._open(project)

        with patch.object(lora_assessment, "compute_fingerprint",
                          side_effect=FileChangedError("a changé pendant le calcul")):
            analysis = self._analyse()
        jobs = self._by_job(analysis)

        self.assertEqual(jobs["date"].assessment_check, CHECK_UNVERIFIABLE)
        self.assertIn("a changé pendant le calcul", jobs["date"].assessment_check_detail)
        self.assertEqual(jobs["other"].assessment_check, CHECK_QUICK_OK)
        self.assertEqual(len(analysis.jobs), 2)

    def test_cancelling_during_the_content_check_cancels_the_whole_analysis(self):
        project, finals = self._project({"j": {"status": ASSESSMENT_VALIDATED}})
        info = os.stat(finals["j"])
        os.utime(finals["j"], ns=(info.st_atime_ns, info.st_mtime_ns + LATER_NS))
        self._open(project)

        with patch.object(analysis_module, "check_assessment", side_effect=FingerprintCancelled()):
            with self.assertRaises(ScanCancelled):
                self._analyse()


class ReadOnlyTest(_AssessmentCase):

    def test_the_analysis_writes_nothing_and_keeps_every_decision(self):
        project, finals = self._project({
            "v": {"status": ASSESSMENT_VALIDATED}, "u": {"status": ASSESSMENT_UNSATISFACTORY},
            "date": {"status": ASSESSMENT_VALIDATED}, "size": {"status": ASSESSMENT_VALIDATED},
        })
        info = os.stat(finals["date"])
        os.utime(finals["date"], ns=(info.st_atime_ns, info.st_mtime_ns + LATER_NS))
        finals["size"].write_bytes(b"x" * 11)
        self._open(project)
        before = snapshot(project.root)
        decisions = {
            j.job_id: (j.validation_status, j.validation_at, j.validated_file_size,
                       j.validated_file_mtime_ns, j.validated_file_sha256)
            for t in self.training_manager.trainings for j in t.jobs
        }
        states = {j.job_id: j.state for t in self.training_manager.trainings for j in t.jobs}

        analysis = self._analyse()

        self.assertEqual(snapshot(project.root), before)
        self.assertEqual(
            {j.job_id: (j.validation_status, j.validation_at, j.validated_file_size,
                        j.validated_file_mtime_ns, j.validated_file_sha256)
             for t in self.training_manager.trainings for j in t.jobs},
            decisions,
        )
        self.assertEqual({j.job_id: j.state for t in self.training_manager.trainings for j in t.jobs}, states)
        self.assertEqual(self.events, [])
        self.assertEqual(analysis.eligible_now, 0)


if __name__ == "__main__":
    unittest.main()
