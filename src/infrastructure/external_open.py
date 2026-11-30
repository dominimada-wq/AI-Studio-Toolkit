"""
Opening an image file with a program outside AI Studio Toolkit (Windows).

Infrastructure: no Qt, no Domain object -- a file path goes in, a Windows
call goes out. Two operations:

``show_open_with_dialog(path)``
    Windows' own "Open with" dialog (``SHOpenWithDialog`` in shell32). It
    lists the installed programs able to open the file and lets the user
    browse for another one; the chosen program then opens the file. The
    "always use this app" option is hidden: the dialog never changes the
    user's file associations.

``reveal_in_explorer(path)``
    File Explorer opens the file's folder with the file selected.

Nothing goes through a command interpreter and nothing is uploaded. The
file itself is never written by these functions; a program the user opens
it with may of course save changes to it.
"""

import ctypes
import os
import subprocess
import sys

OAIF_EXEC = 0x00000004
OAIF_HIDE_REGISTRATION = 0x00000020

# HRESULT_FROM_WIN32(ERROR_CANCELLED): the user closed the dialog.
HRESULT_CANCELLED = 0x800704C7


class ExternalOpenError(Exception):
    """The file cannot be handed to Windows (missing file, Windows refusal)."""


class _OpenAsInfo(ctypes.Structure):
    _fields_ = [
        ("pcszFile", ctypes.c_wchar_p),
        ("pcszClass", ctypes.c_wchar_p),
        ("oaifInFlags", ctypes.c_uint),
    ]


def is_supported() -> bool:
    """Both operations rely on Windows; elsewhere they are not offered."""
    return sys.platform == "win32"


def _existing_file(path) -> str:
    absolute = os.path.abspath(str(path))
    if not os.path.isfile(absolute):
        raise ExternalOpenError(f"Le fichier est introuvable : {absolute}")
    return absolute


def _windows_open_with(parent_handle: int, info: _OpenAsInfo) -> int:
    shell32 = ctypes.WinDLL("shell32")
    function = shell32.SHOpenWithDialog
    function.argtypes = [ctypes.c_void_p, ctypes.POINTER(_OpenAsInfo)]
    function.restype = ctypes.c_long
    return function(parent_handle or None, ctypes.byref(info))


def show_open_with_dialog(path, parent_handle: int = 0, _open_with=None) -> bool:
    """
    Shows Windows' "Open with" dialog for this file. Returns True when a
    program was chosen, False when the user cancelled. Raises
    ExternalOpenError for a missing file or a Windows failure.
    """
    file_path = _existing_file(path)
    info = _OpenAsInfo(file_path, None, OAIF_EXEC | OAIF_HIDE_REGISTRATION)
    result = (_open_with or _windows_open_with)(parent_handle, info)
    code = result & 0xFFFFFFFF
    if code == 0:
        return True
    if code == HRESULT_CANCELLED:
        return False
    raise ExternalOpenError(
        f"Windows n'a pas pu afficher la fenêtre « Ouvrir avec » (code 0x{code:08X})."
    )


def explorer_command_line(path) -> str:
    """
    The documented ``explorer.exe /select,"<file>"`` form. A Windows path
    cannot contain a double quote, so quoting the path keeps spaces and
    accented letters intact.
    """
    explorer = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe")
    return f'"{explorer}" /select,"{path}"'


def reveal_in_explorer(path, _launch=None) -> None:
    """Opens File Explorer on the file's folder with the file selected."""
    file_path = _existing_file(path)
    command_line = explorer_command_line(file_path)
    # A string (not a list) is handed as is to CreateProcess on Windows:
    # no shell is involved (shell=False), and Explorer receives exactly
    # its documented syntax. Explorer's exit code is not meaningful.
    (_launch or subprocess.Popen)(command_line)
