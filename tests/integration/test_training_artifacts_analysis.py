"""
Mission 191 (EF-09): read-only analysis of the training intermediate files
of the open project, and the protection policy validated by the architect.

Real WorkspaceManager / CharacterManager / TrainingManager on a temporary
project whose project.json is written by the test, and job folders that
reproduce the real layout with small files. The TrainingManager is built
after the project is opened, so its stale-job recovery never runs here:
the analysis itself must never change any state. Nothing is written.
"""

import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.core.event_bus import EventBus
from src.infrastructure.storage.training_artifacts import ScanCancelled
from src.managers import training_artifacts_analysis as analysis_module
from src.managers.character_manager import CharacterManager
from src.managers.training_artifacts_analysis import (
    BUCKET_ANOMALY,
    BUCKET_RETENTION_PENDING,
    BUCKET_STATE_PROTECTED,
    NoProjectOpenError,
    REASON_FINAL_ELSEWHERE,
    REASON_FINAL_MISSING,
    REASON_INCOMPLETE_POINT,
    REASON_MISSING_FOLDER,
    REASON_ORPHAN,
    REASON_RETENTION_NOT_ASSESSED,
    REASON_SHARED_PATH,
    REASON_STATE_UNRECOGNIZED,
    REASON_UNSAFE_PATH,
    analyse_training_artifacts,
)
from src.managers.training_manager import TrainingManager
from src.managers.workspace_manager import (
    WORKSPACE_CLOSED,
    WORKSPACE_CREATED,
    WORKSPACE_OPENED,
    WORKSPACE_SAVED,
    WorkspaceManager,
)
from tests.integration.test_training_artifacts_scan import make_job, snapshot

POINT = 2 + 10 + 20 + 1  # one complete backup point made by make_job()


class _FakeLibrary:
    def __init__(self, known):
        self.known = set(known)

    def get(self, lora_id):
        return object() if lora_id in self.known else None


class _Project:
    def __init__(self, root: Path, jobs_by_training, extra=None):
        self.root = root
        characters = [{
            "character_id": "c1",
            "name": "Kaëlya",
            "trainings": [
                {"training_id": tid, "name": f"Entraînement {tid}", "jobs": jobs}
                for tid, jobs in jobs_by_training.items()
            ],
        }]
        document = {"name": "Projet d'essai", "version": "1", "images": [], "models": [],
                    "workflows": [], "settings": {}, "characters": characters}
        if extra:
            document.update(extra)
        root.mkdir(parents=True, exist_ok=True)
        (root / "project.json").write_text(json.dumps(document), encoding="utf-8")

    def job_folder(self, training_id, job_id):
        return self.root / "training" / training_id / "jobs" / job_id


def _job(job_id, state, final_output_path="", imported=""):
    return {"job_id": job_id, "state": state, "final_output_path": final_output_path,
            "imported_lora_id": imported, "created_at": 1700000000.0, "ended_at": 1700003600.0}


class _AnalysisTest(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _open(self, project):
        self.bus = EventBus()
        self.workspace_manager = WorkspaceManager(event_bus=self.bus)
        self.workspace_manager.open(project.root)
        self.training_manager = TrainingManager(
            CharacterManager(self.workspace_manager, event_bus=self.bus),
            self.workspace_manager, event_bus=self.bus,
        )
        self.events = []
        for name in (WORKSPACE_CREATED, WORKSPACE_OPENED, WORKSPACE_SAVED, WORKSPACE_CLOSED,
                     "training_job.state_changed", "training_job.created"):
            self.bus.subscribe(name, lambda payload=None, name=name: self.events.append(name))

    def _analyse(self, library=None, **kwargs):
        return analyse_training_artifacts(self.workspace_manager, self.training_manager, library, **kwargs)

    @staticmethod
    def _by_job(analysis):
        return {job.job_id: job for job in analysis.jobs}


class ProtectionPolicyTest(_AnalysisTest):

    def _build(self):
        expected = lambda tid, jid: str(self.tmp / "p" / "training" / tid / "jobs" / jid / "output" / "lora.safetensors")
        jobs = {
            "t1": [
                _job("ok", "succeeded", expected("t1", "ok"), imported="lib-1"),
                _job("notimported", "succeeded", expected("t1", "notimported")),
                _job("nofinal", "succeeded", expected("t1", "nofinal")),
                _job("emptyfinal", "succeeded", expected("t1", "emptyfinal")),
                _job("elsewhere", "succeeded", str(self.tmp / "ailleurs" / "lora.safetensors")),
                _job("withincomplete", "succeeded", expected("t1", "withincomplete")),
            ],
            "t2": [
                _job("failed", "failed"), _job("cancelled", "cancelled"), _job("unknown", "unknown"),
                _job("running", "running"), _job("starting", "starting"), _job("weird", "paused"),
            ],
        }
        project = _Project(self.tmp / "p", jobs)
        for tid, items in jobs.items():
            for item in items:
                jid = item["job_id"]
                final = {"nofinal": None, "emptyfinal": 0}.get(jid, 7)
                incomplete = ("zz-incomplete",) if jid == "withincomplete" else ()
                make_job(project.job_folder(tid, jid), final=final, incomplete=incomplete)
        return project

    def test_each_state_falls_in_the_validated_policy(self):
        project = self._build()
        self._open(project)
        before = snapshot(project.root)
        states_before = {j.job_id: j.state for t in self.training_manager.trainings for j in t.jobs}

        analysis = self._analyse(_FakeLibrary({"lib-1"}))
        jobs = self._by_job(analysis)

        self.assertEqual(jobs["ok"].bucket, BUCKET_RETENTION_PENDING)
        self.assertEqual(jobs["ok"].reasons, [REASON_RETENTION_NOT_ASSESSED])
        self.assertTrue(jobs["ok"].imported)
        self.assertEqual(jobs["notimported"].bucket, BUCKET_RETENTION_PENDING)
        self.assertFalse(jobs["notimported"].imported)
        for jid, reason in (("nofinal", REASON_FINAL_MISSING), ("emptyfinal", REASON_FINAL_MISSING),
                            ("elsewhere", REASON_FINAL_ELSEWHERE), ("weird", REASON_STATE_UNRECOGNIZED)):
            self.assertEqual(jobs[jid].bucket, BUCKET_ANOMALY, jid)
            self.assertEqual(jobs[jid].reasons, [reason], jid)
        for jid in ("failed", "cancelled", "unknown", "running", "starting"):
            self.assertEqual(jobs[jid].bucket, BUCKET_STATE_PROTECTED, jid)
        self.assertEqual(jobs["withincomplete"].bucket, BUCKET_RETENTION_PENDING)
        self.assertIn(REASON_INCOMPLETE_POINT, jobs["withincomplete"].reasons)
        self.assertEqual(jobs["withincomplete"].incomplete_backup_count, 1)

        # No job of this project was ever appraised, and no rule makes a
        # backup point eligible: nothing is eligible.
        self.assertTrue(all(job.assessment == "" for job in analysis.jobs))
        self.assertEqual(analysis.eligible_now, 0)
        self.assertTrue(all(job.eligible == 0 for job in analysis.jobs))

        # Read only: files, project.json, states, events.
        self.assertEqual(snapshot(project.root), before)
        self.assertEqual({j.job_id: j.state for t in self.training_manager.trainings for j in t.jobs}, states_before)
        self.assertEqual(self.events, [])

    def test_the_five_buckets_add_up_to_the_backup_total(self):
        self._open(self._build())

        analysis = self._analyse()

        self.assertEqual(analysis.backups_total, 12 * POINT + 4)
        self.assertEqual(
            analysis.state_protected + analysis.retention_pending + analysis.unsatisfactory_protected
            + analysis.eligible_now + analysis.anomaly_backups,
            analysis.backups_total,
        )
        self.assertEqual(analysis.state_protected, 5 * POINT)
        self.assertEqual(analysis.retention_pending, 3 * POINT)
        self.assertEqual(analysis.unsatisfactory_protected, 0)
        self.assertEqual(analysis.anomaly_backups, 4 * POINT + 4)
        self.assertGreaterEqual(analysis.anomaly_protected, analysis.anomaly_backups)
        self.assertEqual(analysis.other_intermediate, 12 * (24 + 18 + 6))
        self.assertEqual(analysis.training_count, 2)
        self.assertEqual(analysis.job_count, 12)
        self.assertFalse(analysis.partial)


class SpecialCasesTest(_AnalysisTest):

    def test_no_project_open(self):
        self.workspace_manager = WorkspaceManager()
        self.training_manager = TrainingManager(CharacterManager(self.workspace_manager), self.workspace_manager)

        with self.assertRaises(NoProjectOpenError):
            self._analyse()

    def test_project_without_training_and_training_without_job(self):
        project = _Project(self.tmp / "p", {"prepared": []})
        (project.root / "training" / "prepared" / "concept").mkdir(parents=True)
        (project.root / "training" / "prepared" / "concept" / "a.png").write_bytes(b"x" * 9)
        self._open(project)

        analysis = self._analyse()

        self.assertEqual((analysis.training_count, analysis.job_count), (1, 0))
        self.assertEqual(analysis.training_level_size, 9)
        self.assertEqual(analysis.other_intermediate, 9)
        self.assertEqual(analysis.backups_total, 0)

    def test_missing_job_folder_is_reported_not_fatal(self):
        project = _Project(self.tmp / "p", {"t": [_job("gone", "succeeded"), _job("here", "failed")]})
        make_job(project.job_folder("t", "here"))
        self._open(project)

        jobs = self._by_job(self._analyse())

        self.assertFalse(jobs["gone"].analysed)
        self.assertEqual(jobs["gone"].reasons, [REASON_MISSING_FOLDER])
        self.assertTrue(jobs["here"].analysed)

    def test_orphan_job_folder_is_measured_and_protected(self):
        project = _Project(self.tmp / "p", {"t": [_job("known", "failed")]})
        make_job(project.job_folder("t", "known"))
        make_job(project.job_folder("t", "orphan"))
        make_job(project.job_folder("unknown-training", "orphan2"))
        self._open(project)

        jobs = self._by_job(self._analyse())

        for jid in ("orphan", "orphan2"):
            self.assertFalse(jobs[jid].in_project)
            self.assertEqual(jobs[jid].bucket, BUCKET_ANOMALY)
            self.assertEqual(jobs[jid].reasons, [REASON_ORPHAN])
            self.assertEqual(jobs[jid].backup_size, POINT)

    def test_two_jobs_sharing_one_folder(self):
        project = _Project(self.tmp / "p", {"t": [_job("same", "failed"), _job("same", "failed")]})
        make_job(project.job_folder("t", "same"))
        self._open(project)

        analysis = self._analyse()

        self.assertEqual(analysis.jobs[1].reasons, [REASON_SHARED_PATH])
        self.assertEqual(analysis.backups_total, POINT)

    @unittest.skipUnless(sys.platform == "win32", "Windows junctions")
    def test_a_job_folder_that_is_a_real_junction_is_not_analysed(self):
        import _winapi
        project = _Project(self.tmp / "p", {"t": [_job("linked", "succeeded")]})
        outside = make_job(self.tmp / "outside" / "job")
        (project.root / "training" / "t" / "jobs").mkdir(parents=True)
        _winapi.CreateJunction(str(outside), str(project.job_folder("t", "linked")))
        before = snapshot(self.tmp / "outside")
        self._open(project)

        jobs = self._by_job(self._analyse())

        self.assertEqual(jobs["linked"].reasons, [REASON_UNSAFE_PATH])
        self.assertEqual(jobs["linked"].backup_size, 0)
        self.assertEqual(snapshot(self.tmp / "outside"), before)

    def test_free_space_unavailable_is_reported(self):
        project = _Project(self.tmp / "p", {})
        self._open(project)

        with patch.object(analysis_module.shutil, "disk_usage", side_effect=OSError("disque indisponible")):
            analysis = self._analyse()

        self.assertIsNone(analysis.free_bytes)
        self.assertIn("Espace libre du disque indisponible.", analysis.notes)

    def test_free_space_and_identity(self):
        project = _Project(self.tmp / "p", {})
        self._open(project)

        analysis = self._analyse(clock=lambda: 1234.0)

        self.assertEqual(analysis.project_name, "Projet d'essai")
        self.assertEqual(Path(analysis.project_root), project.root)
        self.assertGreater(analysis.free_bytes, 0)
        self.assertEqual(analysis.analysed_at, 1234.0)

    def test_progress_and_cancellation(self):
        project = _Project(self.tmp / "p", {"t": [_job(f"j{i}", "failed") for i in range(3)]})
        for i in range(3):
            make_job(project.job_folder("t", f"j{i}"))
        self._open(project)
        steps = []

        self._analyse(progress=lambda done, total: steps.append((done, total)))

        self.assertEqual(steps[0], (0, 4))
        self.assertEqual(steps[-1], (4, 4))
        with self.assertRaises(ScanCancelled):
            self._analyse(should_cancel=lambda: True)

    def test_a_partial_job_is_protected_and_flagged(self):
        # SIMULATED access error inside one job.
        project = _Project(self.tmp / "p", {"t": [_job("ok", "succeeded")]})
        folder = make_job(project.job_folder("t", "ok"))
        self._open(project)
        from src.infrastructure.storage import training_artifacts
        real_scandir = training_artifacts.os.scandir

        def fake_scandir(path):
            if Path(path) == folder / "cache":
                raise PermissionError(13, "Accès refusé", str(path))
            return real_scandir(path)

        with patch.object(training_artifacts.os, "scandir", side_effect=fake_scandir):
            analysis = self._analyse()

        job = analysis.jobs[0]
        self.assertTrue(job.partial)
        self.assertEqual(job.bucket, BUCKET_ANOMALY)
        self.assertTrue(analysis.partial)
        self.assertEqual(analysis.retention_pending, 0)


if __name__ == "__main__":
    unittest.main()
