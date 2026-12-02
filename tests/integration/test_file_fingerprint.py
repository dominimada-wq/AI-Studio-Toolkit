"""
Mission 192: fingerprint of a single file (Infrastructure layer).

``read_state`` and ``states_match`` are the quick check (size and
modification time): they say that nothing seems to have changed, never
that the content is identical. ``compute_fingerprint`` is the only
function that establishes the content (SHA-256) and it returns nothing at
all if the file may have changed while it was read, if the read fails or
if it is cancelled.

Everything runs on small temporary files: no real LoRA, no engine, no
network. "Changed during the read" is simulated through the cancellation
callback, which is polled before every block and may modify the file as a
side effect.
"""

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.infrastructure.storage import file_fingerprint as module
from src.infrastructure.storage.file_fingerprint import (
    FileChangedError,
    FileState,
    FileUnreadableError,
    FingerprintCancelled,
    compute_fingerprint,
    read_state,
    states_match,
)

CONTENT = bytes(range(256)) * 40  # 10 240 bytes
SMALL_CHUNK = 1000


class _TempFileCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name)
        self.path = self.folder / "lora.safetensors"
        self.path.write_bytes(CONTENT)


class QuickCheckTest(_TempFileCase):
    def test_read_state_reports_size_and_date_without_opening(self):
        state = read_state(self.path)
        info = os.stat(self.path)
        self.assertEqual(state.size, len(CONTENT))
        self.assertEqual(state.mtime_ns, info.st_mtime_ns)

    def test_equal_size_and_date_match_but_prove_nothing_about_the_content(self):
        before = read_state(self.path)
        info = os.stat(self.path)
        # Rewrite different bytes of the same length and restore the date:
        # the quick check cannot see it...
        self.path.write_bytes(b"\xff" * len(CONTENT))
        os.utime(self.path, ns=(info.st_atime_ns, info.st_mtime_ns))
        after = read_state(self.path)
        self.assertTrue(states_match(before, after))
        # ... only reading the content does.
        self.assertNotEqual(
            hashlib.sha256(CONTENT).hexdigest(),
            compute_fingerprint(self.path).sha256,
        )

    def test_a_different_size_or_date_does_not_match(self):
        base = FileState(size=10, mtime_ns=5)
        self.assertFalse(states_match(base, FileState(size=11, mtime_ns=5)))
        self.assertFalse(states_match(base, FileState(size=10, mtime_ns=6)))
        self.assertTrue(states_match(base, FileState(size=10, mtime_ns=5)))

    def test_file_index_is_compared_only_when_both_are_known(self):
        a = FileState(size=1, mtime_ns=1, file_id=7)
        self.assertFalse(states_match(a, FileState(size=1, mtime_ns=1, file_id=8)))
        self.assertTrue(states_match(a, FileState(size=1, mtime_ns=1, file_id=0)))
        self.assertTrue(states_match(FileState(size=1, mtime_ns=1), a))

    def test_unreadable_targets_are_refused(self):
        with self.assertRaises(FileUnreadableError):
            read_state(self.folder / "missing.safetensors")
        empty = self.folder / "empty.safetensors"
        empty.write_bytes(b"")
        with self.assertRaises(FileUnreadableError):
            read_state(empty)
        with self.assertRaises(FileUnreadableError):
            read_state(self.folder)

    def test_a_link_or_reparse_point_is_refused(self):
        with mock.patch.object(module, "is_link_or_reparse_point", return_value=True):
            with self.assertRaises(FileUnreadableError):
                read_state(self.path)
            with self.assertRaises(FileUnreadableError):
                compute_fingerprint(self.path)


class ComputeFingerprintTest(_TempFileCase):
    def test_the_fingerprint_is_the_exact_sha256_size_and_date(self):
        result = compute_fingerprint(self.path)
        info = os.stat(self.path)
        self.assertEqual(result.sha256, hashlib.sha256(CONTENT).hexdigest())
        self.assertEqual(result.size, len(CONTENT))
        self.assertEqual(result.mtime_ns, info.st_mtime_ns)

    def test_the_result_does_not_depend_on_the_block_size(self):
        expected = hashlib.sha256(CONTENT).hexdigest()
        for size in (1, 7, SMALL_CHUNK, len(CONTENT), len(CONTENT) + 1, 1 << 20):
            with self.subTest(chunk=size):
                self.assertEqual(compute_fingerprint(self.path, chunk_size=size).sha256, expected)

    def test_two_files_of_the_same_size_have_different_fingerprints(self):
        other = self.folder / "other.safetensors"
        other.write_bytes(bytes(reversed(CONTENT)))
        first = compute_fingerprint(self.path)
        second = compute_fingerprint(other)
        self.assertEqual(first.size, second.size)
        self.assertNotEqual(first.sha256, second.sha256)

    def test_the_file_is_never_modified(self):
        info = os.stat(self.path)
        compute_fingerprint(self.path, chunk_size=SMALL_CHUNK)
        after = os.stat(self.path)
        self.assertEqual((info.st_size, info.st_mtime_ns), (after.st_size, after.st_mtime_ns))
        self.assertEqual(self.path.read_bytes(), CONTENT)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["lora.safetensors"])

    def test_missing_empty_and_unreadable_files_give_no_fingerprint(self):
        with self.assertRaises(FileUnreadableError):
            compute_fingerprint(self.folder / "missing.safetensors")
        empty = self.folder / "empty.safetensors"
        empty.write_bytes(b"")
        with self.assertRaises(FileUnreadableError):
            compute_fingerprint(empty)
        with mock.patch("builtins.open", side_effect=PermissionError("denied")):
            with self.assertRaises(FileUnreadableError):
                compute_fingerprint(self.path)

    def test_a_read_error_in_the_middle_gives_no_fingerprint(self):
        real_open = open

        class _Failing:
            def __init__(self, handle):
                self._handle = handle
                self._reads = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self._handle.close()

            def fileno(self):
                return self._handle.fileno()

            def read(self, size):
                self._reads += 1
                if self._reads == 3:
                    raise OSError("disk error")
                return self._handle.read(size)

        with mock.patch("builtins.open", lambda *a, **k: _Failing(real_open(*a, **k))):
            with self.assertRaises(FileUnreadableError):
                compute_fingerprint(self.path, chunk_size=SMALL_CHUNK)


class ChangeDuringTheReadTest(_TempFileCase):
    def _mutate_at_block(self, block_number, action):
        calls = {"n": 0}

        def should_cancel():
            calls["n"] += 1
            if calls["n"] == block_number:
                action()
            return False

        return should_cancel

    def test_growing_during_the_read_gives_no_fingerprint(self):
        def grow():
            with open(self.path, "ab") as handle:
                handle.write(b"more")

        with self.assertRaises(FileChangedError):
            compute_fingerprint(self.path, should_cancel=self._mutate_at_block(3, grow),
                                chunk_size=SMALL_CHUNK)

    def test_truncating_during_the_read_gives_no_fingerprint(self):
        def truncate():
            with open(self.path, "r+b") as handle:
                handle.truncate(len(CONTENT) // 2)

        with self.assertRaises(FileChangedError):
            compute_fingerprint(self.path, should_cancel=self._mutate_at_block(2, truncate),
                                chunk_size=SMALL_CHUNK)

    def test_rewriting_in_place_during_the_read_gives_no_fingerprint(self):
        # Same size, new content: the modification time moves.
        def rewrite():
            info = os.stat(self.path)
            with open(self.path, "r+b") as handle:
                handle.write(b"\x00" * 16)
            os.utime(self.path, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))

        with self.assertRaises(FileChangedError):
            compute_fingerprint(self.path, should_cancel=self._mutate_at_block(3, rewrite),
                                chunk_size=SMALL_CHUNK)

    def test_a_file_replaced_by_another_one_during_the_read_gives_no_fingerprint(self):
        real_read_state = module.read_state
        calls = {"n": 0}

        def replaced(path):
            calls["n"] += 1
            state = real_read_state(path)
            if calls["n"] == 2:  # the check made after the read
                return FileState(size=state.size, mtime_ns=state.mtime_ns + 1, file_id=state.file_id)
            return state

        with mock.patch.object(module, "read_state", side_effect=replaced):
            with self.assertRaises(FileChangedError):
                compute_fingerprint(self.path, chunk_size=SMALL_CHUNK)

    def test_a_file_that_changed_after_the_first_look_gives_no_fingerprint(self):
        real_read_state = module.read_state
        first = real_read_state(self.path)
        stale = FileState(size=first.size, mtime_ns=first.mtime_ns - 1, file_id=first.file_id)
        with mock.patch.object(module, "read_state", side_effect=[stale, first]):
            with self.assertRaises(FileChangedError):
                compute_fingerprint(self.path)


class ShortReadTest(_TempFileCase):
    def test_fewer_bytes_than_announced_give_no_fingerprint_even_if_the_state_is_unchanged(self):
        # The file looks untouched (same size and date before, during and
        # after) but the stream ends early: the bytes counted are the last
        # safeguard, so no fingerprint is returned for a partial read.
        real_open = open

        class _EarlyEnd:
            def __init__(self, handle):
                self._handle = handle
                self._reads = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self._handle.close()

            def fileno(self):
                return self._handle.fileno()

            def read(self, size):
                self._reads += 1
                if self._reads > 3:
                    return b""
                return self._handle.read(size)

        with mock.patch("builtins.open", lambda *a, **k: _EarlyEnd(real_open(*a, **k))):
            with self.assertRaises(FileChangedError):
                compute_fingerprint(self.path, chunk_size=SMALL_CHUNK)


class CancellationTest(_TempFileCase):
    def test_cancelling_returns_nothing_and_releases_the_file(self):
        calls = {"n": 0}

        def should_cancel():
            calls["n"] += 1
            return calls["n"] >= 3

        with self.assertRaises(FingerprintCancelled):
            compute_fingerprint(self.path, should_cancel=should_cancel, chunk_size=SMALL_CHUNK)
        # The handle is closed: the file can be renamed and removed.
        moved = self.folder / "moved.safetensors"
        os.replace(self.path, moved)
        os.remove(moved)

    def test_cancelling_before_the_first_block_reads_nothing(self):
        with mock.patch("hashlib.sha256") as sha:
            with self.assertRaises(FingerprintCancelled):
                compute_fingerprint(self.path, should_cancel=lambda: True)
        sha.return_value.update.assert_not_called()

    def test_a_cancel_poll_that_never_fires_changes_nothing(self):
        result = compute_fingerprint(self.path, should_cancel=lambda: False, chunk_size=SMALL_CHUNK)
        self.assertEqual(result.sha256, hashlib.sha256(CONTENT).hexdigest())


if __name__ == "__main__":
    unittest.main()
