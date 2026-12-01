"""
Mission 191 (EF-09): read-only survey of a training job folder.

Small files in temporary folders reproduce the real layout. Windows
junctions and hard links are REAL (created with the Windows API in the
temporary folder). Symbolic links need a Windows privilege on this
machine: when os.symlink() is refused, the symbolic-link case is tested
with a SIMULATED link (is_link_or_reparse_point patched) and the test says
so. Access errors and files vanishing during the survey are SIMULATED
(patched os.scandir / os.stat). Every test checks that nothing is written.
"""

import hashlib
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.infrastructure.storage import training_artifacts
from src.infrastructure.storage.training_artifacts import (
    CATEGORY_BACKUP,
    CATEGORY_CACHE,
    CATEGORY_CONCEPT,
    CATEGORY_CONFIG,
    CATEGORY_FINAL_LORA,
    CATEGORY_LOGS,
    CATEGORY_UNCLASSIFIED,
    ScanCancelled,
    is_link_or_reparse_point,
    survey_folder_size,
    survey_job_folder,
)


def _write(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def make_job(folder: Path, points=((10, 20),), final=7, incomplete=()) -> Path:
    """A job folder like create_job() + OneTrainer leave it. points:
    (lora size, optimizer size) per complete backup point."""
    _write(folder / "onetrainer_config.json", 3)
    _write(folder / "command.pipe", 0)
    _write(folder / "workspace" / "config" / "args.json", 2)
    _write(folder / "workspace" / "tensorboard" / "events.0", 5)
    _write(folder / "debug" / "trace.txt", 1)
    _write(folder / "cache" / "image" / "a.pt", 11)
    _write(folder / "cache" / "text" / "a.pt", 13)
    _write(folder / "concept" / "img.png", 17)
    _write(folder / "concept" / "img.txt", 1)
    for index, (lora, optimizer) in enumerate(points):
        point = folder / "workspace" / "backup" / f"2026-11-0{index + 1}_10-00-00-backup-{index}"
        _write(point / "meta.json", 2)
        _write(point / "lora" / "lora.safetensors", lora)
        _write(point / "optimizer" / "optimizer.pt", optimizer)
        _write(point / "onetrainer_config" / "args.json", 1)
    for name in incomplete:
        _write(folder / "workspace" / "backup" / name / "lora" / "lora.safetensors", 4)
    if final is not None:
        _write(folder / "output" / "lora.safetensors", final)
    return folder


def snapshot(folder: Path):
    return sorted(
        (str(p.relative_to(folder)), hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        for p in folder.rglob("*") if p.is_file()
    )


class _TempTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)


class SurveyClassificationTest(_TempTest):

    def test_every_category_is_measured_by_position(self):
        job = make_job(self.tmp / "job", points=((10, 20), (30, 40)), final=7)
        before = snapshot(job)

        survey = survey_job_folder(job)

        self.assertTrue(survey.exists)
        self.assertEqual(survey.sizes[CATEGORY_FINAL_LORA], 7)
        self.assertEqual(survey.final_lora_size, 7)
        self.assertEqual(survey.sizes[CATEGORY_BACKUP], (2 + 10 + 20 + 1) + (2 + 30 + 40 + 1))
        self.assertEqual(survey.sizes[CATEGORY_CACHE], 24)
        self.assertEqual(survey.sizes[CATEGORY_CONCEPT], 18)
        self.assertEqual(survey.sizes[CATEGORY_LOGS], 6)
        self.assertEqual(survey.sizes[CATEGORY_CONFIG], 3 + 0 + 2)
        self.assertEqual(survey.sizes[CATEGORY_UNCLASSIFIED], 0)
        self.assertEqual(survey.total_size, sum(survey.sizes.values()))
        self.assertEqual([p.name for p in survey.backups], sorted(p.name for p in survey.backups))
        self.assertTrue(all(point.complete for point in survey.backups))
        self.assertEqual(survey.backups[-1].size, 2 + 30 + 40 + 1)
        self.assertFalse(survey.partial)
        self.assertEqual(snapshot(job), before)

    def test_the_extension_never_decides_the_category(self):
        job = make_job(self.tmp / "job", points=())
        _write(job / "lora.safetensors", 9)          # at the root: not the final LoRA
        _write(job / "output" / "other.safetensors", 5)
        _write(job / "workspace" / "backup" / "stray.pt", 3)

        survey = survey_job_folder(job)

        self.assertEqual(survey.sizes[CATEGORY_UNCLASSIFIED], 9 + 5 + 3)
        self.assertEqual(
            sorted(survey.unclassified_paths),
            ["lora.safetensors", "output/other.safetensors", "workspace/backup/stray.pt"],
        )
        self.assertEqual(survey.sizes[CATEGORY_FINAL_LORA], 7)

    def test_incomplete_and_empty_backup_points(self):
        job = make_job(self.tmp / "job", points=((10, 20),), incomplete=("2026-11-09_00-00-00-backup-9",))
        (job / "workspace" / "backup" / "2026-11-10_empty").mkdir()

        survey = survey_job_folder(job)

        by_name = {point.name: point for point in survey.backups}
        self.assertTrue(by_name["2026-11-01_10-00-00-backup-0"].complete)
        self.assertFalse(by_name["2026-11-09_00-00-00-backup-9"].complete)
        self.assertFalse(by_name["2026-11-10_empty"].complete)
        self.assertEqual(by_name["2026-11-10_empty"].size, 0)

    def test_zero_size_final_lora_is_present_but_empty(self):
        job = make_job(self.tmp / "job", final=0)

        survey = survey_job_folder(job)

        self.assertEqual(survey.final_lora_size, 0)

    def test_missing_folder(self):
        survey = survey_job_folder(self.tmp / "absent")

        self.assertFalse(survey.exists)
        self.assertEqual(survey.total_size, 0)


class SurveyLinksTest(_TempTest):

    @unittest.skipUnless(sys.platform == "win32", "Windows junctions")
    def test_a_real_junction_is_reported_and_never_crossed(self):
        import _winapi
        job = make_job(self.tmp / "job")
        outside = self.tmp / "outside"
        _write(outside / "big.bin", 999)
        shutil.rmtree(job / "cache")
        _winapi.CreateJunction(str(outside), str(job / "cache"))
        before = snapshot(outside)

        survey = survey_job_folder(job)

        self.assertTrue(is_link_or_reparse_point(job / "cache"))
        self.assertIn("cache", survey.skipped_links)
        self.assertEqual(survey.sizes[CATEGORY_CACHE], 0)
        self.assertNotIn(999, [survey.sizes[c] for c in survey.sizes])
        self.assertTrue(survey.partial)
        self.assertEqual(snapshot(outside), before)

    @unittest.skipUnless(sys.platform == "win32", "Windows junctions")
    def test_a_job_folder_that_is_itself_a_real_junction_is_not_surveyed(self):
        import _winapi
        real = make_job(self.tmp / "real")
        _winapi.CreateJunction(str(real), str(self.tmp / "link"))

        survey = survey_job_folder(self.tmp / "link")

        self.assertEqual(survey.skipped_links, ["."])
        self.assertEqual(survey.total_size, 0)

    def test_a_symbolic_link_is_reported_and_never_followed(self):
        job = make_job(self.tmp / "job")
        target = self.tmp / "outside.bin"
        _write(target, 555)
        link = job / "concept" / "linked.bin"
        try:
            os.symlink(target, link)
            simulated = False
        except OSError:
            # No privilege for symbolic links here: SIMULATED link.
            _write(link, 555)
            simulated = True
        real_check = training_artifacts.is_link_or_reparse_point

        def fake_check(path):
            return Path(path) == link or real_check(path)

        with patch.object(training_artifacts, "is_link_or_reparse_point", side_effect=fake_check) \
                if simulated else _no_patch():
            survey = survey_job_folder(job)

        self.assertIn("concept/linked.bin", survey.skipped_links)
        self.assertEqual(survey.sizes[CATEGORY_CONCEPT], 18)


class _no_patch:
    def __enter__(self):
        return None

    def __exit__(self, *args):
        return False


class SurveyHardLinksAndCopiesTest(_TempTest):

    def test_a_real_hard_link_is_counted_once_but_keeps_its_role(self):
        job = make_job(self.tmp / "job", final=50)
        os.link(job / "output" / "lora.safetensors", job / "output" / "aaa_hardlink.bin")

        survey = survey_job_folder(job)

        # aaa_ is listed first: the final LoRA is still found and present.
        self.assertEqual(survey.final_lora_size, 50)
        self.assertEqual(survey.shared_file_count, 1)
        self.assertEqual(survey.sizes[CATEGORY_FINAL_LORA] + survey.sizes[CATEGORY_UNCLASSIFIED], 50)

    def test_a_hard_link_shared_by_two_jobs_is_counted_once_in_an_analysis(self):
        first = make_job(self.tmp / "a", points=((100, 0),))
        second = make_job(self.tmp / "b", points=())
        _write(second / "workspace" / "backup" / "p" / "meta.json", 2)
        (second / "workspace" / "backup" / "p" / "lora").mkdir(parents=True)
        os.link(
            first / "workspace" / "backup" / "2026-11-01_10-00-00-backup-0" / "lora" / "lora.safetensors",
            second / "workspace" / "backup" / "p" / "lora" / "lora.safetensors",
        )
        seen = set()

        one = survey_job_folder(first, seen_identities=seen)
        two = survey_job_folder(second, seen_identities=seen)

        self.assertEqual(one.sizes[CATEGORY_BACKUP], 2 + 100 + 0 + 1)
        self.assertEqual(two.sizes[CATEGORY_BACKUP], 2)
        self.assertEqual(two.shared_file_count, 1)

    def test_independent_copies_are_counted_separately(self):
        job = make_job(self.tmp / "job", final=50)
        shutil.copy2(job / "output" / "lora.safetensors", job / "output" / "copy.bin")

        survey = survey_job_folder(job)

        self.assertEqual(survey.sizes[CATEGORY_FINAL_LORA], 50)
        self.assertEqual(survey.sizes[CATEGORY_UNCLASSIFIED], 50)
        self.assertEqual(survey.shared_file_count, 0)


class SurveyErrorsAndCancellationTest(_TempTest):

    def test_a_folder_that_cannot_be_listed_is_reported_and_the_rest_surveyed(self):
        # SIMULATED access denial on the cache folder.
        job = make_job(self.tmp / "job")
        real_scandir = os.scandir
        denied = job / "cache"

        def fake_scandir(path):
            if Path(path) == denied:
                raise PermissionError(13, "Accès refusé", str(path))
            return real_scandir(path)

        with patch.object(training_artifacts.os, "scandir", side_effect=fake_scandir):
            survey = survey_job_folder(job)

        self.assertEqual(survey.sizes[CATEGORY_CACHE], 0)
        self.assertEqual(survey.sizes[CATEGORY_FINAL_LORA], 7)
        self.assertTrue(survey.partial)
        self.assertTrue(any("cache" in error for error in survey.errors))

    def test_a_file_vanishing_during_the_survey_is_reported(self):
        # SIMULATED: the file is listed, then stat() finds it gone.
        job = make_job(self.tmp / "job")
        real_stat = os.stat
        gone = job / "concept" / "img.png"

        def fake_stat(path, *args, **kwargs):
            if Path(path) == gone:
                raise FileNotFoundError(2, "Fichier introuvable", str(path))
            return real_stat(path, *args, **kwargs)

        with patch.object(training_artifacts.os, "stat", side_effect=fake_stat):
            survey = survey_job_folder(job)

        self.assertEqual(survey.sizes[CATEGORY_CONCEPT], 1)
        self.assertTrue(any("concept/img.png" in error for error in survey.errors))

    def test_cancellation_stops_the_survey(self):
        job = make_job(self.tmp / "job")

        with self.assertRaises(ScanCancelled):
            survey_job_folder(job, should_cancel=lambda: True)

    def test_folder_size_helper(self):
        _write(self.tmp / "c" / "a.png", 4)
        _write(self.tmp / "c" / "sub" / "b.txt", 6)

        size, skipped, errors = survey_folder_size(self.tmp / "c")

        self.assertEqual((size, skipped, errors), (10, [], []))
        self.assertEqual(survey_folder_size(self.tmp / "missing"), (0, [], []))


if __name__ == "__main__":
    unittest.main()
