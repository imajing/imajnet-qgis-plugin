import mimetypes
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QByteArray, QObject, pyqtSlot
from qgis.PyQt.QtNetwork import QHostAddress, QTcpServer, QTcpSocket

from ...imajnet_config import APP_BROWSER_HOST, APP_BROWSER_PORT, APP_BROWSER_URL


class StaticWebAppServer(QObject):
    """Serve one packaged SPA over its configured loopback HTTP port."""

    def __init__(self, index_file, parent=None):
        super().__init__(parent)
        self._root = Path(index_file).resolve().parent
        self._index = (self._root / "index.html").resolve()
        if not self._index.is_file():
            raise FileNotFoundError(self._index)

        self._server = QTcpServer(self)
        self._server.newConnection.connect(self._on_connection)
        if not self._server.listen(QHostAddress(APP_BROWSER_HOST), APP_BROWSER_PORT):
            raise RuntimeError(
                f"Unable to start webapp server: {self._server.errorString()}"
            )

    @property
    def url(self):
        return APP_BROWSER_URL

    def stop(self):
        if self._server.isListening():
            self._server.close()

    @pyqtSlot()
    def _on_connection(self):
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            socket.setParent(self)
            socket.setProperty("requestBuffer", QByteArray())
            socket.readyRead.connect(self._on_ready_read)
            socket.disconnected.connect(socket.deleteLater)

    @pyqtSlot()
    def _on_ready_read(self):
        socket = self.sender()
        if not isinstance(socket, QTcpSocket) or sip.isdeleted(socket):
            return

        buffer = socket.property("requestBuffer") or QByteArray()
        buffer += socket.readAll()
        if buffer.size() > 64 * 1024:
            self._respond(socket, 431, b"Request Header Fields Too Large")
            return
        socket.setProperty("requestBuffer", buffer)
        raw = bytes(buffer)
        if b"\r\n\r\n" not in raw:
            return

        try:
            method, target, _version = raw.split(b"\r\n", 1)[0].split(b" ", 2)
            target = target.decode("ascii")
        except (ValueError, UnicodeDecodeError):
            self._respond(socket, 400, b"Bad Request")
            return

        if method not in (b"GET", b"HEAD"):
            self._respond(socket, 405, b"Method Not Allowed")
            return

        path = unquote(urlsplit(target).path).lstrip("/")
        candidate = (self._root / path).resolve() if path else self._index
        try:
            candidate.relative_to(self._root)
        except ValueError:
            self._respond(socket, 404, b"Not Found")
            return

        # Client-side routes have no suffix and fall back to the SPA entry point.
        if not candidate.is_file() and not Path(path).suffix:
            candidate = self._index
        if not candidate.is_file():
            self._respond(socket, 404, b"Not Found")
            return

        try:
            body = candidate.read_bytes()
        except OSError:
            self._respond(socket, 500, b"Unable to read webapp file")
            return

        content_type = (
            mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        )
        # Cache files with hashed names long-term; revalidate unchanged filenames
        # so updates to assets are picked up.
        fingerprinted_asset = (
            candidate.relative_to(self._root).parts[0] == "assets"
            and re.search(r"-[A-Za-z0-9_-]{8,}\.", candidate.name) is not None
        )
        cache = (
            "public, max-age=31536000, immutable" if fingerprinted_asset else "no-cache"
        )
        self._respond(
            socket,
            200,
            body,
            content_type=content_type,
            cache_control=cache,
            send_body=method != b"HEAD",
        )

    @staticmethod
    def _respond(
        socket,
        status,
        body,
        content_type="text/plain; charset=utf-8",
        cache_control="no-store",
        send_body=True,
    ):
        reason = {
            200: "OK",
            400: "Bad Request",
            404: "Not Found",
            405: "Method Not Allowed",
            431: "Request Header Fields Too Large",
            500: "Internal Server Error",
        }.get(status, "Error")
        headers = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"Cache-Control: {cache_control}\r\n"
            "X-Content-Type-Options: nosniff\r\n"
            "Connection: close\r\n\r\n"
        )
        try:
            socket.write(QByteArray(headers.encode("ascii")))
            if send_body and body:
                socket.write(QByteArray(body))

            socket.disconnectFromHost()
        except RuntimeError:
            pass
