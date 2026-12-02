"""
Computes the fingerprint of one file off the Qt thread.

A plain daemon ``threading.Thread`` with Qt signals, the same choice as
CaptionCheckWorker and the training artifacts window (a QThread destroyed
while running aborts the process). Every request has a serial number so
the receiver can ignore the result of a superseded request. A cancelled
worker emits nothing at all; a failed one reports the cause and returns no
fingerprint.
"""

import threading

from PySide6.QtCore import QObject, Signal

from src.infrastructure.storage.file_fingerprint import (
    FileFingerprintError,
    FingerprintCancelled,
    compute_fingerprint,
)

_LIVE_LOCK = threading.Lock()
_LIVE_WORKERS = set()


class FingerprintWorker(QObject):
    finished_with_result = Signal(int, object)  # serial, FileFingerprint
    failed = Signal(int, str)  # serial, message

    def __init__(self, path, serial: int):
        super().__init__(None)
        self._path = path
        self.serial = serial
        self._cancelled = threading.Event()
        self._thread = None

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def start(self) -> None:
        with _LIVE_LOCK:
            _LIVE_WORKERS.add(self)
        self._thread = threading.Thread(target=self._run, name="file-fingerprint", daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        self._cancelled.set()

    def join(self, timeout=None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _emit(self, signal, *args) -> None:
        if self._cancelled.is_set():
            return
        try:
            signal.emit(*args)
        except RuntimeError:
            pass  # the receiving side no longer exists

    def _run(self) -> None:
        try:
            try:
                result = compute_fingerprint(self._path, should_cancel=self._cancelled.is_set)
            except FingerprintCancelled:
                return
            except FileFingerprintError as exc:
                self._emit(self.failed, self.serial, str(exc))
                return
            except Exception as exc:  # noqa: BLE001 — reported, never reassuring
                self._emit(self.failed, self.serial, f"{type(exc).__name__}: {exc}")
                return
            self._emit(self.finished_with_result, self.serial, result)
        finally:
            with _LIVE_LOCK:
                _LIVE_WORKERS.discard(self)


def live_worker_count() -> int:
    with _LIVE_LOCK:
        return len(_LIVE_WORKERS)
