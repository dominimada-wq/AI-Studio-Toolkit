"""
Opening an image with a program outside AI Studio Toolkit.

The Windows calls themselves are replaced by doubles: no "Open with" dialog
and no Explorer window is ever opened by these tests. Real files are used,
including names with spaces and accented letters.
"""

import ctypes
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from src.infrastructure import external_open
from src.infrastructure.external_open import (
    HRESULT_CANCELLED,
    OAIF_EXEC,
    OAIF_HIDE_REGISTRATION,
    ExternalOpenError,
    explorer_command_line,
    reveal_in_explorer,
    show_open_with_dialog,
)

OAIF_ALLOW_REGISTRATION = 0x00000001
OAIF_REGISTER_EXT = 0x00000002


class _FakeOpenWith:
    def __init__(self, result=0):
        self.result = result
        self.calls = []

    def __call__(self, parent_handle, info):
        self.calls.append((parent_handle, info.pcszFile, info.pcszClass, info.oaifInFlags))
        return self.result


class ExternalOpenTest(unittest.TestCase):

    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        folder = self.tmp_dir / "Dossier avec espaces é"
        folder.mkdir()
        self.image = folder / "Kaëlya Dia Identité (4).png"
        self.image.write_bytes(b"\x89PNG\r\n\x1a\n")
        self.missing = folder / "absente é.png"

    def test_open_with_receives_the_exact_path_with_spaces_and_accents(self):
        fake = _FakeOpenWith()

        self.assertTrue(show_open_with_dialog(self.image, parent_handle=1234, _open_with=fake))

        self.assertEqual(len(fake.calls), 1)
        parent, file_path, file_class, flags = fake.calls[0]
        self.assertEqual(parent, 1234)
        self.assertEqual(file_path, str(self.image.resolve()))
        self.assertIn("Kaëlya Dia Identité (4).png", file_path)
        self.assertIn("Dossier avec espaces é", file_path)
        self.assertIsNone(file_class)

    def test_open_with_never_offers_to_change_file_associations(self):
        fake = _FakeOpenWith()

        show_open_with_dialog(self.image, _open_with=fake)

        flags = fake.calls[0][3]
        self.assertEqual(flags, OAIF_EXEC | OAIF_HIDE_REGISTRATION)
        self.assertFalse(flags & OAIF_ALLOW_REGISTRATION)
        self.assertFalse(flags & OAIF_REGISTER_EXT)

    def test_a_cancelled_dialog_is_not_an_error(self):
        # HRESULTs come back from ctypes as signed 32-bit values.
        signed_cancel = HRESULT_CANCELLED - (1 << 32)

        self.assertFalse(show_open_with_dialog(self.image, _open_with=_FakeOpenWith(signed_cancel)))
        self.assertFalse(show_open_with_dialog(self.image, _open_with=_FakeOpenWith(HRESULT_CANCELLED)))

    def test_a_windows_failure_is_reported(self):
        failure = 0x80070002 - (1 << 32)

        with self.assertRaises(ExternalOpenError) as ctx:
            show_open_with_dialog(self.image, _open_with=_FakeOpenWith(failure))

        self.assertIn("0x80070002", str(ctx.exception))

    def test_a_missing_file_is_refused_before_any_windows_call(self):
        fake = _FakeOpenWith()

        with self.assertRaises(ExternalOpenError) as ctx:
            show_open_with_dialog(self.missing, _open_with=fake)

        self.assertEqual(fake.calls, [])
        self.assertIn("introuvable", str(ctx.exception))
        self.assertIn("absente é.png", str(ctx.exception))

    def test_a_folder_is_not_a_file(self):
        fake = _FakeOpenWith()

        with self.assertRaises(ExternalOpenError):
            show_open_with_dialog(self.image.parent, _open_with=fake)

        self.assertEqual(fake.calls, [])

    def test_explorer_receives_its_documented_select_syntax_with_the_path_quoted(self):
        launched = []

        reveal_in_explorer(self.image, _launch=launched.append)

        self.assertEqual(len(launched), 1)
        command_line = launched[0]
        self.assertIsInstance(command_line, str)
        self.assertTrue(command_line.endswith(f'/select,"{self.image.resolve()}"'))
        self.assertIn("explorer.exe", command_line.lower())
        self.assertIn("Kaëlya Dia Identité (4).png", command_line)

    def test_explorer_is_called_by_its_full_path(self):
        command_line = explorer_command_line(r"C:\x y\é.png")

        self.assertTrue(command_line.startswith('"'))
        executable = command_line.split('"')[1]
        self.assertTrue(Path(executable).is_absolute())
        self.assertEqual(Path(executable).name.lower(), "explorer.exe")

    def test_explorer_is_not_launched_for_a_missing_file(self):
        launched = []

        with self.assertRaises(ExternalOpenError):
            reveal_in_explorer(self.missing, _launch=launched.append)

        self.assertEqual(launched, [])

    def test_the_image_file_is_left_untouched(self):
        before = self.image.read_bytes()
        mtime = self.image.stat().st_mtime_ns

        show_open_with_dialog(self.image, _open_with=_FakeOpenWith())
        reveal_in_explorer(self.image, _launch=lambda _command: None)

        self.assertEqual(self.image.read_bytes(), before)
        self.assertEqual(self.image.stat().st_mtime_ns, mtime)

    def test_support_follows_the_platform(self):
        self.assertEqual(external_open.is_supported(), sys.platform == "win32")

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_the_windows_function_exists_in_shell32(self):
        # Resolves the function without calling it: no dialog is shown.
        self.assertTrue(hasattr(ctypes.WinDLL("shell32"), "SHOpenWithDialog"))


if __name__ == "__main__":
    unittest.main()
