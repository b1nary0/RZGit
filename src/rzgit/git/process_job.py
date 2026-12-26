"""A Windows job object: a process and everything it starts, stopped together (spec §4.1).

Windows has no process groups to signal, and ``git.exe`` on the PATH is a small wrapper that
starts the real git: killing it alone leaves git running, and a read of its output waiting for
ever. A process put in a job takes the processes it starts later with it. Nothing on other
platforms uses this.

The process runs for a moment before it is in its job: what it starts within that moment
escapes a stop. The wrapper takes far longer to start git.
"""

from __future__ import annotations

import subprocess
import sys

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    class JobPopen(subprocess.Popen[bytes]):
        """A process in a job of its own from its start; ``kill`` stops the whole job.
        Closing the job stops nothing: what git leaves running on purpose (its
        maintenance, a credential cache) stays."""

        _job: int | None = None

        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, **kwargs)  # type: ignore[call-overload]
            job = _kernel32.CreateJobObjectW(None, None)
            handle = int(self._handle)  # type: ignore[attr-defined]

            if job and _kernel32.AssignProcessToJobObject(job, handle):
                self._job = job
            elif job:  # it ended already
                _kernel32.CloseHandle(job)

        def kill(self) -> None:
            if self.poll() is not None:  # ended and reaped, as Popen's own kill checks
                return

            if self._job is None or not _kernel32.TerminateJobObject(self._job, 1):
                super().kill()

        def __del__(self) -> None:
            job, self._job = self._job, None

            if job is not None:
                _kernel32.CloseHandle(job)

            super().__del__()
