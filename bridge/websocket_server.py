"""Native Qt WebSocket server connecting QGIS to the SDK web application.

The server supports both the separate Qt WebEngine process and the system-browser
mode using only Qt modules distributed with QGIS.
"""

import base64
import json
import secrets
import uuid

from qgis.gui import QgsAuthConfigEditor
from qgis.PyQt import sip
from qgis.PyQt.QtCore import (
    QCoreApplication,
    QEventLoop,
    QObject,
    QTimer,
    pyqtSignal,
    pyqtSlot,
)
from qgis.PyQt.QtNetwork import (
    QHostAddress,
)
from qgis.PyQt.QtWidgets import QDialog, QVBoxLayout

try:
    from qgis.PyQt.QtWebSockets import QWebSocketServer
except ModuleNotFoundError as error:
    if error.name != "qgis.PyQt.QtWebSockets":
        raise
    # Some QGIS 4 distributions omit this wrapper but include the Qt6 binding.
    from PyQt6.QtWebSockets import QWebSocketServer

from ..browser.logout_completion import is_logout_complete_url
from ..imajnet_config import (
    BROWSER_LOGOUT_TIMEOUT_MS,
    MAX_SOCKET_MESSAGE_SIZE,
    SOCKET_HOST,
    SOCKET_PORT,
)
from ..utils.imajnet_log import ImajnetLog
from .bridge_dispatcher import BridgeDispatcher, bridge_json_value
from .cookie_sync import CookieSync
from .saved_login import LOGIN_URL, service_login


class SocketBridgeServer(QObject):
    """A secure loopback WebSocket server for any number of browser tabs."""

    broadcast_requested = pyqtSignal(str)
    shutdown_acknowledged = pyqtSignal()
    webview_close_requested = pyqtSignal()

    def __init__(
        self,
        bridge,
        network_access_manager=None,
        host=SOCKET_HOST,
        port=SOCKET_PORT,
        cookie_sync_required=False,
        cookie_sync_required_changed=None,
        session_cookie_changed=None,
        parent=None,
    ):
        super().__init__(parent)
        self.host = host
        self.requested_port = int(port)
        self.port = None
        self._dispatcher = BridgeDispatcher(bridge)
        self._iface = bridge.iface
        self._login_manager_dialog = None
        self.credential_token = secrets.token_urlsafe(32)
        self._cookie_sync = CookieSync(network_access_manager)
        self.destroyed.connect(self._cookie_sync.clear)
        self._cookie_sync_required = bool(cookie_sync_required)
        self._cookie_sync_required_changed = cookie_sync_required_changed
        self._session_cookie_changed = session_cookie_changed
        self._server = None
        self._clients = set()
        self._stopping = False
        self._mvt_tile_waiters = {}
        self.broadcast_requested.connect(self._broadcast)

    def start(self):
        if self._server is not None:
            return self.port

        self._stopping = False

        server = QWebSocketServer(
            "Imajnet QGIS bridge", QWebSocketServer.SslMode.NonSecureMode, self
        )
        server.newConnection.connect(self._on_new_connection)
        server.serverError.connect(self._on_server_error)

        if not server.listen(QHostAddress(self.host), self.requested_port):
            error = server.errorString()
            server.deleteLater()
            raise RuntimeError(f"Unable to start QGIS WebSocket bridge: {error}")

        self._server = server
        self.port = int(server.serverPort())
        ImajnetLog.info(
            f"QGIS WebSocket bridge listening on ws://{self.host}:{self.port}"
        )

        return self.port

    @pyqtSlot()
    def _on_new_connection(self):
        if self._server is None or self._stopping:
            return

        while self._server.hasPendingConnections():
            client = self._server.nextPendingConnection()
            client.setParent(self._server)
            client.setMaxAllowedIncomingFrameSize(MAX_SOCKET_MESSAGE_SIZE)
            client.setMaxAllowedIncomingMessageSize(MAX_SOCKET_MESSAGE_SIZE)
            client.textMessageReceived.connect(
                lambda message, current_client=client: self._on_message(
                    current_client, message
                )
            )
            client.disconnected.connect(
                lambda current_client=client: self._on_disconnected(current_client)
            )
            self._clients.add(client)
            self._send_init(client)
            ImajnetLog.info(
                f"QGIS WebSocket bridge client connected: {self._client_name(client)}"
            )

    def _on_message(self, client, message):
        if self._stopping:
            return

        try:
            request = json.loads(message)
            if isinstance(request, dict) and request.get("type") == "service-login":
                self._on_service_login(client, request)
                return

            if isinstance(request, dict) and request.get("type") == "control":
                action = request.get("action")

                if action == "webview-close-requested":
                    # Do not tear down QWebSocket from its own read callback.
                    # Cleanup runs nested event loops and eventually aborts the
                    # clients; wait until Qt has unwound textMessageReceived.
                    QTimer.singleShot(0, self._request_webview_close)
                    return

                if action == "shutdown-complete":
                    self.shutdown_acknowledged.emit()
                    return

                if action == "backend-logout-complete":
                    self.backend_logout_complete(request.get("url", ""))
                    return

                raise ValueError("Invalid bridge control action")

            if isinstance(request, dict) and request.get("type") == "cookie":
                session_ready = self._cookie_sync.handle(request)
                if (
                    session_ready is not None
                    and self._session_cookie_changed is not None
                ):
                    self._session_cookie_changed(session_ready)

                return

            if isinstance(request, dict) and request.get("type") == "mvt-tile-response":
                self._on_mvt_tile_response(request)
                return

            if not isinstance(request, dict) or request.get("type") != "call":
                raise ValueError("Bridge request must be a call object")
            response = self._dispatcher.dispatch(request)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            ImajnetLog.error(f"Invalid WebSocket bridge message: {exc}")
            return

        if not self._stopping and client in self._clients:
            client.sendTextMessage(self._serialize(response))

    def _request_webview_close(self):
        if not self._stopping:
            self.webview_close_requested.emit()

    def _on_service_login(self, client, request):
        # Only the native WebView process gets this per-launch capability.
        # Never expose credential operations through the JavaScript RPC surface.
        token = request.get("token")
        if not isinstance(token, str) or not secrets.compare_digest(
            token, self.credential_token
        ):
            return

        if request.get("url") != LOGIN_URL:
            return

        if request.get("action") == "manage":
            QTimer.singleShot(
                0, lambda: self._open_login_manager(client, request.get("requestId"))
            )
            return

        response = {
            "type": "service-login-result",
            "requestId": request.get("requestId"),
            "ok": False,
        }

        try:
            response["credentials"] = service_login(
                request.get("action"), request.get("credentials")
            )
            response["ok"] = True
        except (ValueError, TypeError, RuntimeError):
            # No payload/exception logging: it may contain credentials.
            response["error"] = (
                "Unable to access saved login. Check QGIS Authentication Manager."
            )
        client.sendTextMessage(self._serialize(response))

    def _open_login_manager(self, client, request_id):
        if self._stopping:
            return

        if self._login_manager_dialog is not None:
            self._login_manager_dialog.raise_()
            self._login_manager_dialog.activateWindow()
            return

        dialog = QDialog(self._iface.mainWindow())
        dialog.setWindowTitle(
            QCoreApplication.translate(
                "@QGisImajnetPlugin",
                "Manage saved logins — QGIS Authentication",
            )
        )
        dialog.resize(760, 450)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QgsAuthConfigEditor(dialog))
        self._login_manager_dialog = dialog

        def finished(_result):
            self._login_manager_dialog = None
            if not self._stopping and client in self._clients:
                client.sendTextMessage(
                    self._serialize(
                        {
                            "type": "service-login-result",
                            "requestId": request_id,
                            "ok": True,
                        }
                    )
                )

            dialog.deleteLater()

        dialog.finished.connect(finished)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _send_init(self, client):
        """Push host init config once per connection"""
        plugin = getattr(self._dispatcher._bridge, "_plugin", None)
        server_env = "test"
        if plugin is not None:
            getter = getattr(plugin, "getServerEnv", None)
            if callable(getter):
                value = getter()
                if isinstance(value, str) and value:
                    server_env = value

        if self._stopping or client not in self._clients:
            return

        client.sendTextMessage(
            self._serialize(
                {
                    "type": "init",
                    "payload": bridge_json_value(
                        {
                            "serverEnv": server_env,
                        }
                    ),
                }
            )
        )

    @staticmethod
    def _serialize(message):
        return json.dumps(message, separators=(",", ":"), ensure_ascii=False)

    @staticmethod
    def _client_name(client):
        return f"{client.peerAddress().toString()}:{client.peerPort()}"

    @pyqtSlot()
    def _on_server_error(self):
        if self._server is not None:
            ImajnetLog.error(
                f"QGIS WebSocket bridge server error: {self._server.errorString()}"
            )

    def _on_disconnected(self, client):
        self._clients.discard(client)
        if not self._stopping:
            ImajnetLog.info(
                "QGIS WebSocket bridge client disconnected: "
                f"{self._client_name(client)}"
            )

    def emit(self, event_name, payload):
        """Broadcast a QGIS event to every connected browser tab."""
        if self._stopping:
            return
        self.broadcast_requested.emit(
            self._serialize(
                {
                    "type": "event",
                    "event": event_name,
                    "payload": bridge_json_value(payload),
                }
            )
        )

    def request_mvt_tile(self, payload, done, timeout_ms=25000):
        if not callable(done):
            return
        if self._stopping or not self._clients or not self._cookie_sync.authenticated:
            done(b"")
            return

        request_id = str(uuid.uuid4())
        finished = {"done": False}

        def finish(data=b""):
            if finished["done"]:
                return
            finished["done"] = True
            self._mvt_tile_waiters.pop(request_id, None)
            try:
                done(data if isinstance(data, (bytes, bytearray)) else b"")
            except (RuntimeError, TypeError, ValueError):
                pass

        def on_timeout():
            if finished["done"]:
                return
            ImajnetLog.error(
                f"MVT bridge timeout after {timeout_ms} ms: "
                "the browser did not return a tile response"
            )
            finish(b"")

        self._mvt_tile_waiters[request_id] = finish
        QTimer.singleShot(timeout_ms, on_timeout)
        self.emit(
            "qgis:mvt-tile-request",
            {
                "id": request_id,
                "layerName": payload.get("layerName"),
                "key": payload.get("key"),
                "z": payload.get("z"),
                "x": payload.get("x"),
                "y": payload.get("y"),
                "filterParam": payload.get("filterParam"),
            },
        )

    def _on_mvt_tile_response(self, message):
        request_id = message.get("id")
        waiter = self._mvt_tile_waiters.get(request_id)
        if waiter is None:
            return

        if not message.get("ok"):
            error = message.get("error")
            if isinstance(error, str) and error:
                ImajnetLog.error(f"MVT fetch failed: {error}")
            waiter(b"")
            return

        try:
            waiter(base64.b64decode(message.get("data") or "", validate=True))
        except (TypeError, ValueError):
            waiter(b"")

    def set_authenticated(self, authenticated, clear_session=False):
        if clear_session:
            self._cookie_sync.clear_session()
        else:
            self._cookie_sync.set_authenticated(authenticated)
        if self._session_cookie_changed is not None:
            self._session_cookie_changed(
                not self._cookie_sync_required or self._cookie_sync.session_cookie_ready
            )

    def set_cookie_sync_required(self, required):
        self._cookie_sync_required = bool(required)

        if self._cookie_sync_required_changed is not None:
            self._cookie_sync_required_changed(self._cookie_sync_required)

        if self._session_cookie_changed is not None:
            ready = (
                not self._cookie_sync_required or self._cookie_sync.session_cookie_ready
            )
            self._session_cookie_changed(ready)

    def sync_browser_cookie(self, action, encoded_raw):
        """Accept a cookie observed by an app-mode chromium browser."""
        session_ready = self._cookie_sync.handle({"action": action, "raw": encoded_raw})
        if session_ready is not None and self._session_cookie_changed is not None:
            self._session_cookie_changed(session_ready)

    @pyqtSlot(str)
    def _broadcast(self, message):
        if self._stopping:
            return
        for client in tuple(self._clients):
            client.sendTextMessage(message)

    def backend_logout_complete(self, url):
        if not is_logout_complete_url(url):
            return
        self.set_authenticated(False, clear_session=True)
        self.shutdown_acknowledged.emit()

    def request_page_shutdown(self, logout=True, timeout_ms=None):
        """Ask the browser page to deactivate and await its acknowledgement."""
        if self._stopping or not self._clients or not self._cookie_sync.authenticated:
            return False

        acknowledged = False
        loop = QEventLoop()

        def on_acknowledged():
            nonlocal acknowledged
            acknowledged = True
            loop.quit()

        self.shutdown_acknowledged.connect(on_acknowledged)
        QTimer.singleShot(
            timeout_ms
            if timeout_ms is not None
            else (BROWSER_LOGOUT_TIMEOUT_MS if logout else 2000),
            loop.quit,
        )
        self.emit("qgis:shutdown", {"logout": bool(logout)})
        loop.exec()
        self.shutdown_acknowledged.disconnect(on_acknowledged)
        if logout and not acknowledged:
            ImajnetLog.error(
                "Timed out waiting for backend logout; clearing local cookies only"
            )
        return acknowledged

    def stop(self):
        if self._stopping:
            return
        self._stopping = True
        for finish in tuple(self._mvt_tile_waiters.values()):
            finish(b"")
        if self._login_manager_dialog is not None and not sip.isdeleted(
            self._login_manager_dialog
        ):
            self._login_manager_dialog.close()

        server = self._server
        self._server = None

        if server is not None and not sip.isdeleted(server):
            try:
                server.newConnection.disconnect(self._on_new_connection)
            except TypeError:
                pass
            # Stop accepting reconnects before closing existing clients.
            server.close()

        for client in tuple(self._clients):
            if sip.isdeleted(client):
                continue

            try:
                client.textMessageReceived.disconnect()
                client.disconnected.disconnect()
            except TypeError:
                pass

            client.abort()
        self._clients.clear()

        if server is not None and not sip.isdeleted(server):
            server.deleteLater()

        self.port = None
        self._dispatcher.clear()
        self._cookie_sync.clear()
        self._cookie_sync_required_changed = None
        self._session_cookie_changed = None
