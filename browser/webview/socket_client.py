"""Native WebView WebSocket client; Qt bindings are supplied at startup."""

import base64
import json

from imajnet_config import SSO_LOGIN_URL


def create_cookie_socket_class(QtCore, QtNetwork, QtWebSockets, args):
    signal = getattr(QtCore, "pyqtSignal", None) or QtCore.Signal

    class CookieSocket(QtCore.QObject):
        commandReceived = signal(str, object)

        def __init__(self, url, parent=None):
            super().__init__(parent)
            self._url = QtCore.QUrl(url)
            self._socket = QtWebSockets.QWebSocket()
            self._queue = []
            self._closing = False
            self._has_connected = False
            self._reconnect_timer = QtCore.QTimer(self)
            self._reconnect_timer.setSingleShot(True)
            self._reconnect_timer.setInterval(500)
            self._reconnect_timer.timeout.connect(lambda: self._socket.open(self._url))
            self._socket.connected.connect(self._on_connected)
            self._socket.disconnected.connect(self._on_disconnected)
            self._socket.errorOccurred.connect(self._on_disconnected)
            self._socket.textMessageReceived.connect(self._on_message)
            self._socket.open(self._url)

        def send_cookie(self, action, cookie):
            message = json.dumps(
                {
                    "type": "cookie",
                    "action": action,
                    "raw": base64.b64encode(bytes(cookie.toRawForm())).decode("ascii"),
                },
                separators=(",", ":"),
            )
            if (
                self._socket.state()
                == QtNetwork.QAbstractSocket.SocketState.ConnectedState
            ):
                self._socket.sendTextMessage(message)
            else:
                self._queue.append(message)

        def close(self):
            self._closing = True
            self._reconnect_timer.stop()
            self._socket.close()

        def request_window_close(self):
            self._socket.sendTextMessage(
                json.dumps({"type": "control", "action": "webview-close-requested"})
            )

        def notify_logout_completed(self, url):
            self._socket.sendTextMessage(
                json.dumps(
                    {
                        "type": "control",
                        "action": "backend-logout-complete",
                        "url": url,
                    }
                )
            )

        def service_login(self, request_id, action, credentials=None):
            if (
                self._socket.state()
                != QtNetwork.QAbstractSocket.SocketState.ConnectedState
            ):
                return False

            self._socket.sendTextMessage(
                json.dumps(
                    {
                        "type": "service-login",
                        "requestId": request_id,
                        "action": action,
                        "url": SSO_LOGIN_URL,
                        "token": args.credential_token,
                        "credentials": credentials,
                    }
                )
            )

            return True

        def _on_connected(self):
            self._reconnect_timer.stop()
            queued = self._queue
            self._queue = []
            for message in queued:
                self._socket.sendTextMessage(message)
            if self._has_connected:
                self.commandReceived.emit("bridge-reconnected", {})

            self._has_connected = True

        def _on_disconnected(self):
            if not self._closing:
                self._reconnect_timer.start()

        def _on_message(self, raw):
            try:
                message = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                return
            if message.get("type") == "service-login-result":
                self.commandReceived.emit("service-login-result", message)
                return

            if (
                message.get("type") != "event"
                or message.get("event") != "qgis:webview-command"
            ):
                return

            payload = message.get("payload") or {}
            command = payload.get("command")

            if isinstance(command, str):
                self.commandReceived.emit(command, payload)

    return CookieSocket
