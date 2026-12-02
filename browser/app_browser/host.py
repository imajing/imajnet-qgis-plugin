import base64
import os
import shutil
import sys
import tempfile
from pathlib import Path

from qgis.core import QgsSettings
from qgis.PyQt import QtCore, sip
from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtWidgets import QWidget

from ...imajnet_config import (
    APP_BROWSER_EXECUTABLE,
    APP_BROWSER_EXTRA_FLAGS,
    APP_BROWSER_INITIAL_SIZE,
    APP_BROWSER_PERSIST_PROFILE,
    APP_BROWSER_PREFERENCE,
    APP_BROWSER_START_MAXIMIZED,
    APP_BROWSER_STARTUP_TIMEOUT_SECONDS,
    IMAJNET_USE_VITE_PROXY,
    VITE_URL,
)
from ...utils.imajnet_log import ImajnetLog
from ..browser_settings import saved_browser_executable
from .browser_discovery import format_browser_version
from .devtools_client import DevToolsClient
from .static_server import StaticWebAppServer
from .window_geometry import (
    load_window_bounds,
    restore_window_bounds,
    save_window_bounds,
)

LAUNCHER_PATH = Path(__file__).with_name("launcher.py")


def _python_program():
    if os.name == "nt":
        pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if os.path.isfile(pythonw):
            return pythonw
    return sys.executable


# On windows this would be C:\Users\<USER>\AppData\Roaming\QGIS\QGIS4\profiles\default\QGIS\imajnet-chromium-app
def persistent_profile_directory():
    return Path(QgsSettings().fileName()).resolve().parent / "imajnet-chromium-app"


class ChromiumAppView(QWidget):
    """Manage the Chromium app window and its process."""

    closed = QtCore.pyqtSignal()

    def __init__(self, parent=None, show_dev_tools=False):
        super().__init__(parent)
        self._show_dev_tools = show_dev_tools
        self._socket_bridge = None
        self._server = None
        self._process = None
        self._devtools = DevToolsClient(
            self,
            allow_devtools=QgsSettings().value("imajnet/devMode", False, type=bool),
        )
        self._devtools.cookie_changed.connect(self._sync_cookie)
        self._devtools.browser_version_received.connect(self._log_browser_version)
        self._devtools.window_bounds_received.connect(self._save_window_bounds)
        self._devtools.logout_completed.connect(self._on_logout_completed)
        self._devtools.close_requested.connect(self.closed.emit)
        self._last_window_bounds = load_window_bounds()
        self._temporary_profile = None
        self._output = ""
        self._output_line_buffer = b""
        self._closing = False
        self._requested_url = None
        self._fallback = None
        self._devtools_port = None
        self._dev_reload_pending = False
        self.hide()

    def set_socket_bridge(self, socket_bridge):
        self._socket_bridge = socket_bridge
        if self._fallback is not None:
            self._fallback.set_socket_bridge(socket_bridge)

    def load(self, url):
        local_url = url if isinstance(url, QUrl) else QUrl(str(url))
        self._requested_url = local_url
        if self._fallback is not None:
            self._fallback.load(local_url)
            return

        if self._process is not None and self._process.state() == (
            QtCore.QProcess.ProcessState.Running
        ):
            if self._dev_reload_pending:
                self._dev_reload_pending = False
                # Reload the retained page after the new plugin's bridge is ready.
                self._devtools.reload_page(ignore_cache=True)
            return

        if IMAJNET_USE_VITE_PROXY:
            try:
                self._start(VITE_URL)
            except (OSError, RuntimeError) as error:
                self._start_webview_fallback(str(error))
            return

        if not local_url.isLocalFile():
            raise ValueError("Chromium app mode expects the packaged webapp index file")

        try:
            self._server = StaticWebAppServer(local_url.toLocalFile(), self)
            self._start(self._server.url)
        except (OSError, RuntimeError) as error:
            self._start_webview_fallback(str(error))

    def set_logout_url(self, url):
        self._devtools.set_logout_url(url)

    def reload(self):
        if self._fallback is not None:
            self._fallback.reload()
            return
        self._devtools.reload_page()

    def stop(self):
        if self._fallback is not None:
            self._fallback.stop()
            return
        self._devtools.stop_page()

    def showDevTools(self):
        if self._fallback is not None:
            self._fallback.showDevTools()
            return
        self._devtools.open_dev_tools()

    @property
    def supports_browser_dev_tools(self):
        return self._fallback is None

    @property
    def browser_version(self):
        return self._devtools.browser_version if self._fallback is None else ""

    @property
    def browser_kind(self):
        if self._fallback is None and self._process is not None:
            return self._process.property("imajnetBrowserKind") or ""
        return ""

    def detach_process(self, parent):
        """Hand the running browser process to the development reloader."""
        if self._fallback is not None:
            process = self._fallback.detach_process(parent)
            if process is not None:
                process.setProperty("imajnetBackend", "webview")
                self._fallback = None
            return process

        # The packaged app depends on the plugin's local static server. Only a
        # Vite server should safely survive replacement of the plugin host.
        if not IMAJNET_USE_VITE_PROXY:
            return None

        process = self._process
        if process is None or process.state() != QtCore.QProcess.ProcessState.Running:
            return None

        process.setProperty("imajnetBackend", "chromium")
        process.setProperty("imajnetDevToolsPort", self._devtools_port)
        process.setProperty("imajnetTargetId", self._devtools.target_id)
        process.readyReadStandardOutput.disconnect(self._read_output)
        process.finished.disconnect(self._on_finished)
        process.errorOccurred.disconnect(self._on_process_error)
        process.setParent(parent)
        self._devtools.stop()
        self._process = None
        return process

    def adopt_process(self, process):
        """Attach a browser process preserved by the development reloader."""
        if self._process is not None or self._fallback is not None:
            raise RuntimeError("Browser view already has a process")
        if process.state() != QtCore.QProcess.ProcessState.Running:
            raise RuntimeError("Preserved browser process is no longer running")

        if process.property("imajnetBackend") == "webview":
            from ..webview.host import EmbeddedWebView

            fallback = EmbeddedWebView(self, show_dev_tools=self._show_dev_tools)
            fallback.closed.connect(self.closed)
            fallback.adopt_process(process)
            self._fallback = fallback
            return

        process.setParent(self)
        process.readyReadStandardOutput.connect(self._read_output)
        process.finished.connect(self._on_finished)
        process.errorOccurred.connect(self._on_process_error)
        self._process = process
        port = process.property("imajnetDevToolsPort")
        if port is not None:
            self._devtools_port = int(port)
            self._devtools.start(
                self._devtools_port, target_id=process.property("imajnetTargetId")
            )
        self._dev_reload_pending = True

    def shutdown(self):
        if self._closing:
            return

        self._closing = True
        if self._fallback is not None:
            self._fallback.shutdown()
            self._fallback = None

        self._devtools.close_browser()
        if self._process is not None:
            # Keep Qt events flowing briefly so Browser.close can cleanup and
            # Chromium can persist its profile before the watchdog fallback.
            self._wait_for_process(1000)
            process = self._running_process()
            if process is not None:
                process.write(b"quit\n")
                process.waitForBytesWritten(250)
                self._wait_for_process(1500)
            process = self._running_process()
            if process is not None:
                process.terminate()
                if not process.waitForFinished(500) and not sip.isdeleted(process):
                    process.kill()

            self._process = None
        self._devtools.stop()

        if self._server is not None:
            self._server.stop()
            self._server = None
        if self._temporary_profile is not None:
            shutil.rmtree(self._temporary_profile, ignore_errors=True)
            self._temporary_profile = None

    def _start(self, url):
        if APP_BROWSER_PERSIST_PROFILE:
            profile = persistent_profile_directory()
        else:
            self._temporary_profile = tempfile.mkdtemp(prefix="imajnet-chromium-")
            profile = Path(self._temporary_profile)

        process = QtCore.QProcess(self)
        process.setProcessChannelMode(QtCore.QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(self._read_output)
        process.finished.connect(self._on_finished)
        process.errorOccurred.connect(self._on_process_error)
        self._process = process
        args = [
            "-u",
            str(LAUNCHER_PATH),
            "--url",
            url,
            "--profile",
            str(profile),
            "--parent-pid",
            str(os.getpid()),
            "--preference",
            ",".join(APP_BROWSER_PREFERENCE),
            "--startup-timeout",
            str(APP_BROWSER_STARTUP_TIMEOUT_SECONDS),
        ]
        executable = saved_browser_executable() or APP_BROWSER_EXECUTABLE
        if executable:
            args.extend(["--browser", executable])

        bounds = restore_window_bounds(load_window_bounds())
        width, height = APP_BROWSER_INITIAL_SIZE
        args.extend(
            [
                "--width",
                str(bounds.get("width", width)),
                "--height",
                str(bounds.get("height", height)),
            ]
        )
        if "left" in bounds and "top" in bounds:
            args.extend(["--left", str(bounds["left"]), "--top", str(bounds["top"])])
        if APP_BROWSER_START_MAXIMIZED or bounds.get("windowState") == "maximized":
            args.append("--start-maximized")
        for flag in APP_BROWSER_EXTRA_FLAGS:
            args.append(f"--extra-flag={flag}")
        # Keep the hidden logout page alive after the last visible window closes.
        # Do not remove, it will fail logout.
        args.append("--extra-flag=--keep-alive-for-test")
        if self._show_dev_tools:
            args.append("--show-devtools")
        process.start(_python_program(), args)

    def _save_window_bounds(self, bounds):
        self._last_window_bounds = save_window_bounds(bounds, self._last_window_bounds)

    def _running_process(self):
        process = self._process
        if process is None:
            return None
        if sip.isdeleted(process):
            self._process = None
            return None
        if process.state() == QtCore.QProcess.ProcessState.NotRunning:
            return None
        return process

    def _wait_for_process(self, timeout_ms):
        process = self._running_process()
        if process is None:
            return

        loop = QtCore.QEventLoop()
        timer = QtCore.QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        process.finished.connect(loop.quit)
        process.destroyed.connect(loop.quit)
        timer.start(timeout_ms)
        loop.exec()
        timer.stop()
        try:
            process.finished.disconnect(loop.quit)
            process.destroyed.disconnect(loop.quit)
        except (TypeError, RuntimeError):
            # Qt may delete the process while the nested event loop runs.
            pass

    def _read_output(self):
        if self._process is None or sip.isdeleted(self._process):
            return

        output = bytes(self._process.readAllStandardOutput())
        text = output.decode("utf-8", "replace")
        self._output = (self._output + text)[-4000:]
        lines = (self._output_line_buffer + output).split(b"\n")
        self._output_line_buffer = lines.pop()
        for raw_line in lines:
            line = raw_line.decode("utf-8", "replace").rstrip("\r")
            if line.startswith("BROWSER_KIND="):
                self._process.setProperty("imajnetBrowserKind", line.partition("=")[2])
            elif line.startswith("DEVTOOLS_PORT="):
                try:
                    self._devtools_port = int(line.partition("=")[2])
                    self._process.setProperty(
                        "imajnetDevToolsPort", self._devtools_port
                    )
                    self._devtools.start(self._devtools_port)
                except ValueError:
                    pass
            elif line.startswith("BROWSER_ERROR="):
                ImajnetLog.error(line.partition("=")[2])
            elif line.startswith("ERROR="):
                detail = line.partition("=")[2]
                ImajnetLog.error(detail)
                self._start_webview_fallback(detail)
            elif line.startswith("WARNING="):
                ImajnetLog.warning(line.partition("=")[2])

    def _sync_cookie(self, action, raw):
        if self._socket_bridge is None:
            return

        self._socket_bridge.sync_browser_cookie(
            action, base64.b64encode(bytes(raw)).decode("ascii")
        )

    def _log_browser_version(self, version):
        ImajnetLog.info(
            f"Current browser: {format_browser_version(version, self.browser_kind)}"
        )

    def _on_logout_completed(self, url):
        if self._socket_bridge is not None:
            self._socket_bridge.backend_logout_complete(url)

    def _on_finished(self, exit_code, _status):
        self._read_output()
        self._process = None
        if self._closing or self._fallback is not None:
            return

        if self._devtools_port is None:
            self._start_webview_fallback(
                "Chromium exited before remote debugging was ready"
            )
            return

        if exit_code:
            ImajnetLog.error(
                f"Imajnet Chromium app stopped ({exit_code})\n"
                f"{self._output.strip()[-500:]}"
            )
        self.closed.emit()

    def _on_process_error(self, _error):
        if self._closing or self._process is None:
            return
        self._start_webview_fallback(self._process.errorString())

    def _start_webview_fallback(self, detail=""):
        if self._closing or self._fallback is not None or self._requested_url is None:
            return

        self._devtools.stop()
        from ..webview.host import EmbeddedWebView

        message = "Chromium app is unavailable, switching to WebView"
        if detail:
            message += f": {detail}"
        ImajnetLog.error(message)

        if self._server is not None:
            self._server.stop()
            self._server = None

        fallback = EmbeddedWebView(self, show_dev_tools=self._show_dev_tools)
        fallback.closed.connect(self.closed)
        if self._socket_bridge is not None:
            fallback.set_socket_bridge(self._socket_bridge)
        self._fallback = fallback
        fallback.load(self._requested_url)
