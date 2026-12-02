from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QByteArray, QObject, pyqtSlot
from qgis.PyQt.QtNetwork import QHostAddress, QTcpServer, QTcpSocket

_TILE_PATH = re.compile(r"^/mvt/([^/]+)/(\d+)/(\d+)/(\d+)(?:\.pbf)?$")


class MvtTileProxy(QObject):
    def __init__(self, fetch_tile_async, parent=None):
        super().__init__(parent)
        self._fetch_tile_async = fetch_tile_async
        self._layers = {}
        self._server = QTcpServer(self)
        self._server.newConnection.connect(self._on_connection)
        if not self._server.listen(QHostAddress.SpecialAddress.LocalHost, 0):
            raise RuntimeError(
                f"Unable to start MVT tile proxy: {self._server.errorString()}"
            )
        self.port = int(self._server.serverPort())

    def register_layer(self, layer_id, layer_name, key=None, filter_param=None):
        layer_id = str(layer_id)
        previous = self._layers.get(layer_id) or {}
        self._layers[layer_id] = {
            "layerName": str(layer_name or layer_id),
            "key": key,
            "filter": filter_param,
            "generation": int(previous.get("generation") or 0),
        }

    def unregister_layer(self, layer_id):
        self._layers.pop(str(layer_id), None)

    def bump_generation(self, layer_id):
        entry = self._layers.get(str(layer_id))
        if entry is None:
            return 0
        entry["generation"] = int(entry.get("generation") or 0) + 1
        return entry["generation"]

    def proxy_url_template(self, layer_id):
        layer_id = str(layer_id)
        entry = self._layers.get(layer_id) or {}
        generation = int(entry.get("generation") or 0)
        return (
            f"http://127.0.0.1:{self.port}/mvt/{layer_id}/{{z}}/{{x}}/{{y}}.pbf"
            f"?g={generation}"
        )

    def stop(self):
        self._layers.clear()
        if self._server.isListening():
            self._server.close()

    @pyqtSlot()
    def _on_connection(self):
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            socket.setParent(self)
            socket.readyRead.connect(self._on_ready_read)
            socket.disconnected.connect(socket.deleteLater)
            self._read_request(socket)

    @pyqtSlot()
    def _on_ready_read(self):
        socket = self.sender()
        self._read_request(socket)

    def _read_request(self, socket):
        if not isinstance(socket, QTcpSocket) or sip.isdeleted(socket):
            return

        try:
            if socket.bytesAvailable() <= 0:
                return
            # Leave partial headers buffered until the complete request arrives.
            raw = bytes(socket.peek(socket.bytesAvailable())).decode("latin-1")
        except RuntimeError:
            return
        except UnicodeDecodeError:
            self._write_response(socket, 400, b"Bad Request")
            return

        if "\r\n\r\n" not in raw and "\n\n" not in raw:
            return

        socket.readAll()
        try:
            socket.readyRead.disconnect()
        except TypeError:
            pass

        parts = raw.split("\n", 1)[0].strip().split(" ")
        if len(parts) < 2 or parts[0].upper() != "GET":
            self._write_response(socket, 405, b"Method Not Allowed")
            return

        parsed = urlparse(parts[1])
        match = _TILE_PATH.match(parsed.path)
        if not match:
            self._write_response(socket, 404, b"Not Found")
            return

        layer_id, z_s, x_s, y_s = match.groups()
        entry = self._layers.get(layer_id)
        if entry is None:
            self._write_response(socket, 404, b"Unknown layer")
            return

        try:
            z, x, y = int(z_s), int(x_s), int(y_s)
        except ValueError:
            self._write_response(socket, 400, b"Bad tile coordinates")
            return

        generation = parse_qs(parsed.query).get("g", [None])[0]
        current_g = entry.get("generation") or 0
        if generation is not None and str(generation) != str(current_g):
            self._write_response(socket, 404, b"Stale generation")
            return

        def done(data=b""):
            body = data if isinstance(data, (bytes, bytearray)) else b""
            if not body:
                self._write_response(socket, 204, b"")
                return
            self._write_response(
                socket, 200, body, content_type="application/vnd.mapbox-vector-tile"
            )

        try:
            self._fetch_tile_async(
                {
                    "layerName": entry["layerName"],
                    "key": entry.get("key"),
                    "z": z,
                    "x": x,
                    "y": y,
                    "filterParam": entry.get("filter"),
                },
                done,
            )
        except Exception:  # noqa: BLE001
            self._write_response(socket, 502, b"Upstream fetch failed")

    @staticmethod
    def _write_response(socket, status, body, content_type="text/plain"):
        reason = {
            200: "OK",
            204: "No Content",
            400: "Bad Request",
            404: "Not Found",
            405: "Method Not Allowed",
            502: "Bad Gateway",
        }.get(status, "Error")
        cache_control = "public, max-age=86400" if status == 200 else "no-store"
        headers = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n"
            f"Cache-Control: {cache_control}\r\n"
            "\r\n"
        )
        try:
            socket.write(QByteArray(headers.encode("ascii")))
            if body:
                socket.write(QByteArray(body))
            socket.disconnectFromHost()
        except RuntimeError:
            pass
