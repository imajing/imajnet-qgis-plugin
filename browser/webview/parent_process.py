"""Watch the launching QGIS process without depending on its WebSocket."""

import os


def parent_process_checker(pid):
    """Return an alive check and cleanup callback; neither blocks."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        # Keep a handle to this exact process, avoiding PID reuse after a crash.
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            error = ctypes.get_last_error()
            if error == 87:  # Process already gone (ERROR_INVALID_PARAMETER).
                return lambda: False, lambda: None
            raise ctypes.WinError(error)

        def alive():
            result = kernel32.WaitForSingleObject(handle, 0)
            if result == 0xFFFFFFFF:
                raise ctypes.WinError(ctypes.get_last_error())
            return result == 0x00000102  # WAIT_TIMEOUT means still running.

        return alive, lambda: kernel32.CloseHandle(handle)

    # The WebView is a direct child. Unix reparents it when QGIS dies, which
    # also avoids mistaking a reused PID for the original QGIS process.
    return lambda: os.getppid() == pid, lambda: None


def watch_parent_process(QtCore, application, pid, on_exit):
    if pid is None:
        return
    alive, cleanup = parent_process_checker(pid)
    timer = QtCore.QTimer(application)
    timer.setInterval(1000)
    closed = False

    def release():
        nonlocal closed
        if not closed:
            closed = True
            timer.stop()
            cleanup()

    def check():
        try:
            running = alive()
        except OSError as error:
            print(f"Unable to monitor QGIS process: {error}", flush=True)
            release()
            return
        if not running:
            release()
            on_exit()

    timer.timeout.connect(check)
    application.aboutToQuit.connect(release)
    timer.start()
    QtCore.QTimer.singleShot(0, check)
