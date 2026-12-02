"""Own a Windows browser process tree, including children of launcher wrappers."""

import ctypes
import subprocess
from ctypes import wintypes


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("process_time", ctypes.c_longlong),
        ("job_time", ctypes.c_longlong),
        ("flags", wintypes.DWORD),
        ("min_working_set", ctypes.c_size_t),
        ("max_working_set", ctypes.c_size_t),
        ("active_processes", wintypes.DWORD),
        ("affinity", ctypes.c_size_t),
        ("priority", wintypes.DWORD),
        ("scheduling", wintypes.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("basic", _BasicLimits),
        ("io_counters", ctypes.c_ulonglong * 6),
        ("process_memory", ctypes.c_size_t),
        ("job_memory", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t),
        ("peak_job_memory", ctypes.c_size_t),
    ]


class _Accounting(ctypes.Structure):
    _fields_ = [
        ("times", ctypes.c_longlong * 4),
        ("page_faults", wintypes.DWORD),
        ("total_processes", wintypes.DWORD),
        ("active_processes", wintypes.DWORD),
        ("terminated_processes", wintypes.DWORD),
    ]


class WindowsBrowserProcess:
    def __init__(self, command):
        import _winapi

        self._api = _winapi
        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        for name, arguments, result in (
            ("CreateJobObjectW", (ctypes.c_void_p, wintypes.LPCWSTR), wintypes.HANDLE),
            (
                "SetInformationJobObject",
                (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD),
                wintypes.BOOL,
            ),
            (
                "AssignProcessToJobObject",
                (wintypes.HANDLE, wintypes.HANDLE),
                wintypes.BOOL,
            ),
            (
                "QueryInformationJobObject",
                (
                    wintypes.HANDLE,
                    ctypes.c_int,
                    ctypes.c_void_p,
                    wintypes.DWORD,
                    ctypes.c_void_p,
                ),
                wintypes.BOOL,
            ),
            ("ResumeThread", (wintypes.HANDLE,), wintypes.DWORD),
        ):
            function = getattr(self._kernel, name)
            function.argtypes = arguments
            function.restype = result

        self._handle = None
        self._job = self._kernel.CreateJobObjectW(None, None)
        if not self._job:
            raise ctypes.WinError(ctypes.get_last_error())

        thread = None
        try:
            limits = _ExtendedLimits()
            limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not self._kernel.SetInformationJobObject(
                self._job, 9, ctypes.byref(limits), ctypes.sizeof(limits)
            ):
                raise ctypes.WinError(ctypes.get_last_error())

            self._handle, thread, self.pid, _ = _winapi.CreateProcess(
                None,
                subprocess.list2cmdline(command),
                None,
                None,
                False,
                0x4 | _winapi.CREATE_NO_WINDOW,  # CREATE_SUSPENDED
                None,
                None,
                subprocess.STARTUPINFO(),
            )
            if not self._kernel.AssignProcessToJobObject(self._job, self._handle):
                raise ctypes.WinError(ctypes.get_last_error())

            if self._kernel.ResumeThread(thread) == 0xFFFFFFFF:
                raise ctypes.WinError(ctypes.get_last_error())

        except OSError:
            try:
                if self._handle is not None:
                    _winapi.TerminateProcess(self._handle, 1)
            finally:
                self.close()
            raise
        finally:
            if thread is not None:
                _winapi.CloseHandle(thread)

    def poll(self):
        if self._api.WaitForSingleObject(self._handle, 0) == self._api.WAIT_TIMEOUT:
            return None
        return self._api.GetExitCodeProcess(self._handle)

    def has_running_children(self):
        accounting = _Accounting()
        if not self._kernel.QueryInformationJobObject(
            self._job, 1, ctypes.byref(accounting), ctypes.sizeof(accounting), None
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return accounting.active_processes > 0

    def close(self):
        if self._job is not None:
            self._api.CloseHandle(self._job)
            self._job = None
        if self._handle is not None:
            self._api.WaitForSingleObject(self._handle, 2000)
            self._api.CloseHandle(self._handle)
            self._handle = None
