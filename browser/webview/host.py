import os
import sys

from qgis.core import QgsSettings
from qgis.PyQt import QtCore
from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtWidgets import QWidget

from ...imajnet_config import (
    IMAJNET_USE_VITE_PROXY,
    SOCKET_URL,
    WEBVIEW_CLOSE_ON_QGIS_EXIT,
)
from ...utils.imajnet_log import ImajnetLog

APP_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")


def _python_program():
    if os.name == "nt":
        pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if os.path.isfile(pythonw):
            return pythonw
    return sys.executable


class EmbeddedWebView(QWidget):
    """Lifecycle proxy for the standalone, GPU-enabled WebEngine process."""

    closed = QtCore.pyqtSignal()

    def __init__(self, parent=None, show_dev_tools=False):
        super().__init__(parent)
        self._process = None
        self._socket_bridge = None
        self._url = None
        self._closing = False
        self._log_text = ""
        self._show_dev_tools = show_dev_tools
        self.hide()

    def set_socket_bridge(self, socket_bridge):
        self._socket_bridge = socket_bridge

    def detach_process(self, parent):
        """Hand a running window to the development reloader."""
        process = self._process
        if process is None or process.state() != QtCore.QProcess.ProcessState.Running:
            return None

        self._send_webview_command("prepare-dev-reload")
        process.readyReadStandardOutput.disconnect(self._read_output)
        process.finished.disconnect(self._on_process_finished)
        process.errorOccurred.disconnect(self._on_process_error)
        process.setParent(parent)
        self._process = None
        return process

    def adopt_process(self, process):
        """Attach a preserved window to this newly created host."""
        if self._process is not None:
            raise RuntimeError("WebView already has a process")

        if process.state() != QtCore.QProcess.ProcessState.Running:
            raise RuntimeError("Preserved WebView process is no longer running")

        process.setParent(self)
        self._process = process
        self._log_browser()
        process.readyReadStandardOutput.connect(self._read_output)
        process.finished.connect(self._on_process_finished)
        process.errorOccurred.connect(self._on_process_error)

    def load(self, url):
        self._url = url if isinstance(url, QUrl) else QUrl(str(url))
        if self._process is None:
            self._start()

    def reload(self):
        self._send_webview_command("reload")

    def stop(self):
        self._send_webview_command("stop")

    def showDevTools(self):
        self._send_webview_command("devtools")

    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)

    def shutdown(self):
        if self._closing:
            return

        self._closing = True
        process = self._process
        if (
            process is not None
            and process.state() != QtCore.QProcess.ProcessState.NotRunning
        ):
            # Let the child close its WebSocket, DevTools, and WebEngine objects
            # before falling back to terminating the process.
            self._send_webview_command("quit")
            # Keep QGIS socket events flowing while the child receives quit.
            # QProcess.waitForFinished blocks those unrelated socket events.
            loop = QtCore.QEventLoop()
            timer = QtCore.QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)
            process.finished.connect(loop.quit)
            timer.start(2000)

            if process.state() != QtCore.QProcess.ProcessState.NotRunning:
                loop.exec()

            timer.stop()
            process.finished.disconnect(loop.quit)
            if process.state() != QtCore.QProcess.ProcessState.NotRunning:
                process.terminate()

                if not process.waitForFinished(1000):
                    process.kill()
                    process.waitForFinished(1000)

        self._process = None

    def _start(self):
        if self._url is None or not self._url.isValid():
            return
        process = QtCore.QProcess(self)
        process.started.connect(self._log_browser)
        process.setProcessChannelMode(QtCore.QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(self._read_output)
        process.finished.connect(self._on_process_finished)
        process.errorOccurred.connect(self._on_process_error)
        self._process = process
        arguments = [
            "-u",
            APP_PATH,
            "--url",
            self._url.toString(),
            "--socket-url",
            SOCKET_URL,
            "--profile-settings",
            QgsSettings().fileName(),
        ]

        if self._socket_bridge is not None:
            arguments.append(
                f"--credential-token={self._socket_bridge.credential_token}"
            )

        if self._show_dev_tools:
            arguments.append("--show-devtools")
        if WEBVIEW_CLOSE_ON_QGIS_EXIT:
            arguments.extend(["--parent-pid", str(os.getpid())])
        if IMAJNET_USE_VITE_PROXY:
            arguments.append("--vite-proxy")
        process.start(_python_program(), arguments)

    def _log_browser(self):
        ImajnetLog.info("Current browser: WebView")

    def _send_webview_command(self, command, **options):
        if self._socket_bridge is not None:
            self._socket_bridge.emit(
                "qgis:webview-command", {"command": command, **options}
            )

    def _on_process_finished(self, exit_code, _status):
        self._read_output()
        self._process = None

        if self._closing:
            return

        if exit_code != 0:
            detail = self._log_text.strip()
            message = f"Imajnet external WebView stopped ({exit_code})"

            if detail:
                message = f"{message}\n{detail[-500:]}"

            ImajnetLog.error(message)

        self.closed.emit()

    def _on_process_error(self, _error):
        if self._closing or self._process is None:
            return

        message = self._process.errorString()
        if message:
            ImajnetLog.error(f"Imajnet external WebView error: {message}")

        if _error == QtCore.QProcess.ProcessError.FailedToStart:
            QtCore.QTimer.singleShot(0, self.closed.emit)

    def _read_output(self):
        if self._process is None:
            return

        text = bytes(self._process.readAllStandardOutput()).decode("utf-8", "replace")
        if text:
            self._log_text = (self._log_text + text)[-4000:]
