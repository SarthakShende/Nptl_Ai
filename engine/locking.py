from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Optional

from .safety import safe_unlink, validate_output_path
from .utils import ensure_parent, is_windows


class ProcessLock:
    """Cross-platform single-process lock using an atomic lock file.

    Stores PID in the lock file. Detects stale locks when the PID is no longer running.
    """

    def __init__(self, lock_path: Path):
        self.lock_path = validate_output_path(lock_path, kind="file", label="lock file")
        self._fd: Optional[int] = None
        self.acquired = False

    def acquire(self, timeout_seconds: float = 0.0) -> bool:
        ensure_parent(self.lock_path)
        deadline = time.time() + timeout_seconds
        while True:
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
                os.write(fd, str(os.getpid()).encode("utf-8"))
                os.fsync(fd)
                self._fd = fd
                self.acquired = True
                return True
            except FileExistsError:
                if self._is_stale():
                    try:
                        safe_unlink(self.lock_path)
                        continue
                    except Exception:
                        pass
                if timeout_seconds > 0 and time.time() < deadline:
                    time.sleep(0.2)
                    continue
                return False
            except Exception:
                return False

    def _is_stale(self) -> bool:
        try:
            content = self.lock_path.read_text(encoding="utf-8", errors="ignore").strip()
        except Exception:
            return False
        if not content:
            return True
        try:
            pid = int(content.splitlines()[0].strip())
        except Exception:
            return True
        return not _pid_is_running(pid)

    def release(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except Exception:
                pass
            self._fd = None
        try:
            if self.lock_path.exists():
                # Only remove if it's our PID
                content = ""
                try:
                    content = self.lock_path.read_text(encoding="utf-8", errors="ignore").strip()
                except Exception:
                    content = ""
                if content == str(os.getpid()) or content == "":
                    safe_unlink(self.lock_path)
        except Exception:
            pass
        self.acquired = False

    def __enter__(self):
        ok = self.acquire()
        if not ok:
            raise RuntimeError(f"Could not acquire lock: {self.lock_path}")
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False


def _pid_is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if is_windows():
        # os.kill(pid, 0) behaves differently on Windows; use ctypes OpenProcess
        try:
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return True
            return False
        except Exception:
            # Fall back: assume running if we can't prove otherwise
            return True
    else:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except Exception:
            return True
