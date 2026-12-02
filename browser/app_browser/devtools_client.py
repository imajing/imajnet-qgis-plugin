import json

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QObject, QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtNetwork import (
    QAbstractSocket,
    QNetworkAccessManager,
    QNetworkRequest,
)
from qgis.utils import iface

from ...utils.imajnet_log import ImajnetLog
from ..browser_shortcuts import browser_shortcut_script
from ..logout_completion import is_logout_complete_url
from .external_navigation import EXTERNAL_LINK_BINDING, EXTERNAL_LINK_SCRIPT
from .hidden_logout import HiddenLogout
from .window_geometry import (
    load_window_bounds,
    restore_window_bounds,
    save_window_bounds,
)

DEVTOOLS_LAYOUT_SETTING = "imajnet/appBrowser/devToolsLayout"

try:
    from qgis.PyQt.QtWebSockets import QWebSocket
except ModuleNotFoundError as error:
    if error.name != "qgis.PyQt.QtWebSockets":
        raise
    from PyQt6.QtWebSockets import QWebSocket


class DevToolsClient(QObject):
    """Manage the app browser through the Chromium DevTools Protocol."""

    cookie_changed = pyqtSignal(str, bytes)
    window_bounds_received = pyqtSignal(dict)
    logout_completed = pyqtSignal(str)
    browser_version_received = pyqtSignal(str)
    close_requested = pyqtSignal()
    SESSION_COOKIE = "IMAJNET_SESSIONID"

    def __init__(self, parent=None, *, allow_devtools=False):
        super().__init__(parent)
        self._allow_devtools = bool(allow_devtools)
        self._page_script = (
            browser_shortcut_script(allow_devtools) + EXTERNAL_LINK_SCRIPT
        )
        self._network = QNetworkAccessManager(self)
        self._socket = QWebSocket()
        self._socket.setParent(self)
        self._socket.connected.connect(self._on_connected)
        self._socket.textMessageReceived.connect(self._on_message)
        self._socket.disconnected.connect(self._schedule_discovery)
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._poll)
        self._port = None
        self.browser_version = ""
        self._page_session = None
        self._frame_sessions = set()
        self._page_attaching = False
        self._next_id = 0
        self._pending = {}
        self._cookie = None
        self._target_id = None
        self._app_window_id = None
        self._devtools_window_id = None
        self._devtools_bounds = load_window_bounds(DEVTOOLS_LAYOUT_SETTING)
        self._open_devtools_requested = False
        self._reload_requested = False
        self._reload_ignore_cache = False
        self._stop_requested = False
        self._stopping = False
        self._hidden_logout = HiddenLogout(self)

    def set_logout_url(self, url):
        self._hidden_logout.set_logout_url(url)

    def _on_connected(self):
        self._hidden_logout.start()
        self._poll()

    @property
    def target_id(self):
        return self._target_id

    def start(self, port, target_id=None):
        self._port = int(port)
        self._target_id = target_id
        self._stopping = False
        self._discover()

    def stop(self, *, close_socket=True):
        self._stopping = True
        if not sip.isdeleted(self._hidden_logout):
            self._hidden_logout.stop()

        self._pending.clear()
        self._port = None
        # Qt may delete the timer and socket while shutdown waits for the browser to close.
        if not sip.isdeleted(self._timer):
            self._timer.stop()
        if close_socket and not sip.isdeleted(self._socket):
            self._socket.close()

    def close_browser(self):
        if not sip.isdeleted(self._hidden_logout):
            self._hidden_logout.stop()
        if self._connected():
            self._send("Browser.close")
        # Prevent polling/reconnect during the host's shutdown wait, but leave
        # the socket open so Chromium can receive the close request.
        self.stop(close_socket=False)

    def request_window_bounds(self):
        if not self._connected() or not self._target_id:
            return False
        request_id = self._send(
            "Browser.getWindowForTarget", {"targetId": self._target_id}
        )
        self._pending[request_id] = "window"
        return True

    def open_dev_tools(self):
        self._open_devtools_requested = True
        self._open_requested_dev_tools()

    def reload_page(self, ignore_cache=False):
        """Reload the app page once its DevTools target is available."""
        self._reload_requested = True
        self._reload_ignore_cache = bool(ignore_cache)
        self._reload_requested_page()

    def stop_page(self):
        """Stop the current app page load once its target is available."""
        self._stop_requested = True
        self._stop_requested_page()

    def _connected(self):
        return (
            not self._stopping
            and not sip.isdeleted(self._socket)
            and self._socket.state() == QAbstractSocket.SocketState.ConnectedState
        )

    def _discover(self):
        if self._stopping or self._port is None:
            return
        reply = self._network.get(
            QNetworkRequest(QUrl(f"http://127.0.0.1:{self._port}/json/list"))
        )
        reply.finished.connect(lambda: self._on_discovered(reply))

    def _on_discovered(self, reply):
        try:
            if self._stopping:
                return
            payload = json.loads(bytes(reply.readAll()).decode("utf-8"))
            page = next(
                item
                for item in payload
                if item.get("type") == "page"
                and (
                    item.get("id") == self._target_id
                    if self._target_id is not None
                    else QUrl(str(item.get("url") or "")).scheme() in ("http", "https")
                )
            )
            self._target_id = page["id"]
        except (KeyError, StopIteration, TypeError, ValueError, UnicodeDecodeError):
            QTimer.singleShot(250, self._discover)
        else:
            version_reply = self._network.get(
                QNetworkRequest(QUrl(f"http://127.0.0.1:{self._port}/json/version"))
            )
            version_reply.finished.connect(
                lambda: self._on_browser_discovered(version_reply)
            )
        finally:
            reply.deleteLater()

    def _on_browser_discovered(self, reply):
        try:
            if self._stopping:
                return
            payload = json.loads(bytes(reply.readAll()).decode("utf-8"))
            debugger_url = payload["webSocketDebuggerUrl"]
            version = str(payload.get("Browser") or "")
            if version != self.browser_version:
                self.browser_version = version
                self.browser_version_received.emit(version)
        except (KeyError, TypeError, ValueError, UnicodeDecodeError):
            QTimer.singleShot(250, self._discover)
        else:
            self._socket.open(QUrl(debugger_url))
            self._timer.start()
        finally:
            reply.deleteLater()

    def _schedule_discovery(self):
        if self._stopping or sip.isdeleted(self):
            return

        self._hidden_logout.stop()
        self._timer.stop()
        self._pending.clear()
        self._page_session = None
        self._frame_sessions.clear()
        self._page_attaching = False
        if not self._stopping:
            QTimer.singleShot(250, self._discover)

    def _send(self, method, params=None, session_id=None):
        self._next_id += 1
        message = {
            "id": self._next_id,
            "method": method,
            "params": params or {},
        }
        if session_id is not None:
            message["sessionId"] = session_id
        self._socket.sendTextMessage(json.dumps(message))
        return self._next_id

    def _poll(self):
        if self._hidden_logout.closing:
            return

        if self._connected():
            self._open_requested_dev_tools()
            self._reload_requested_page()
            self._stop_requested_page()
            self._send("Storage.getCookies")
            self.request_window_bounds()
            if self._devtools_window_id is not None:
                request_id = self._send(
                    "Browser.getWindowBounds", {"windowId": self._devtools_window_id}
                )
                self._pending[request_id] = "devtools-bounds"
            if self._target_id and not self._page_session and not self._page_attaching:
                self._page_attaching = True
                request_id = self._send(
                    "Target.attachToTarget",
                    {"targetId": self._target_id, "flatten": True},
                )
                self._pending[request_id] = "page-attach"

    def _open_requested_dev_tools(self):
        if (
            not self._open_devtools_requested
            or not self._connected()
            or not self._target_id
        ):
            return
        self._open_devtools_requested = False
        request_id = self._send("Target.openDevTools", {"targetId": self._target_id})
        self._pending[request_id] = "devtools-open"

    def _reload_requested_page(self):
        if (
            not self._reload_requested
            or not self._connected()
            or not self._page_session
        ):
            return
        self._reload_requested = False
        self._send(
            "Page.reload",
            {"ignoreCache": self._reload_ignore_cache},
            self._page_session,
        )

    def _stop_requested_page(self):
        if not self._stop_requested or not self._connected() or not self._page_session:
            return
        self._stop_requested = False
        self._send("Page.stopLoading", session_id=self._page_session)

    def _install_external_navigation(self, session_id):
        self._send("Page.enable", session_id=session_id)
        self._send("Runtime.enable", session_id=session_id)
        # Cross-origin frames have their own targets and execution contexts.
        self._send(
            "Target.setAutoAttach",
            {
                "autoAttach": True,
                "waitForDebuggerOnStart": True,
                "flatten": True,
                "filter": [{"type": "iframe"}, {"exclude": True}],
            },
            session_id,
        )
        if self._allow_devtools:
            self._send("Runtime.addBinding", {"name": "qgisOpenDevTools"}, session_id)
        request_id = self._send(
            "Runtime.addBinding",
            {"name": EXTERNAL_LINK_BINDING},
            session_id,
        )
        self._pending[request_id] = ("external-binding", session_id)

    def _on_message(self, text):
        try:
            message = json.loads(text)
        except (AttributeError, ValueError):
            return

        method = message.get("method")
        session_id = message.get("sessionId")
        if self._hidden_logout.handle(message):
            return

        if method == "Target.attachedToTarget" and (
            session_id == self._page_session or session_id in self._frame_sessions
        ):
            params = message["params"]
            if params.get("targetInfo", {}).get("type") == "iframe":
                frame_session = params["sessionId"]
                self._frame_sessions.add(frame_session)
                self._install_external_navigation(frame_session)
            return

        if method == "Target.detachedFromTarget":
            detached_session = message.get("params", {}).get("sessionId")
            self._frame_sessions.discard(detached_session)
            if detached_session == self._page_session:
                self._page_session = None
            return

        if method == "Runtime.bindingCalled" and (
            session_id == self._page_session or session_id in self._frame_sessions
        ):
            params = message.get("params", {})
            if params.get("name") == "qgisOpenDevTools":
                if self._allow_devtools:
                    self.open_dev_tools()
                return

            if params.get("name") == EXTERNAL_LINK_BINDING:
                url = QUrl(params.get("payload", ""))
                if url.isValid() and url.scheme() in ("http", "https", "mailto"):
                    window = iface.mainWindow()
                    window.raise_()
                    window.activateWindow()
                    if not QDesktopServices.openUrl(url):
                        ImajnetLog.warning(
                            "Unable to open external link with the system handler"
                        )
            return

        if (
            message.get("sessionId") == self._page_session
            and method == "Network.requestWillBeSent"
        ):
            params = message.get("params", {})
            url = params.get("request", {}).get("url", "")
            if params.get("type") == "Document" and is_logout_complete_url(url):
                self._hidden_logout.set_logout_url("")
                self.logout_completed.emit(url)
            return

        pending = self._pending.pop(message.get("id"), None)
        if pending == "page-attach":
            self._page_attaching = False
            self._page_session = message.get("result", {}).get("sessionId")
            if self._page_session:
                self._send(
                    "Emulation.setFocusEmulationEnabled",
                    {"enabled": True},
                    self._page_session,
                )
                self._send("Network.enable", session_id=self._page_session)
                self._install_external_navigation(self._page_session)
                self._stop_requested_page()
            return
        if isinstance(pending, tuple) and pending[0] == "external-binding":
            session_id = pending[1]
            if "error" in message:
                ImajnetLog.error(
                    f"Unable to route app browser links: {message['error']}"
                )
                self._send("Runtime.runIfWaitingForDebugger", session_id=session_id)
            else:
                request_id = self._send(
                    "Page.addScriptToEvaluateOnNewDocument",
                    {"source": self._page_script, "runImmediately": True},
                    session_id,
                )
                self._pending[request_id] = ("external-script", session_id)
            return

        if isinstance(pending, tuple) and pending[0] == "external-script":
            if "error" in message:
                ImajnetLog.error(
                    f"Unable to install external link handling: {message['error']}"
                )
            self._send("Runtime.runIfWaitingForDebugger", session_id=pending[1])
            if pending[1] == self._page_session:
                self._reload_requested_page()
            return

        if pending == "devtools-open":
            target_id = message.get("result", {}).get("targetId")
            if target_id:
                request_id = self._send(
                    "Browser.getWindowForTarget", {"targetId": target_id}
                )
                self._pending[request_id] = "devtools-window"
            return

        if pending == "devtools-window":
            result = message.get("result", {})
            window_id = result.get("windowId")
            if (
                window_id is not None
                and self._app_window_id is not None
                and window_id != self._app_window_id
                and result.get("bounds", {}).get("windowState") == "normal"
            ):
                self._devtools_window_id = window_id
                bounds = restore_window_bounds(self._devtools_bounds)
                self._send(
                    "Browser.setWindowBounds",
                    {
                        "windowId": window_id,
                        "bounds": {
                            "width": bounds.get("width", 900),
                            "height": bounds.get("height", 600),
                            **{
                                key: bounds[key]
                                for key in ("left", "top")
                                if key in bounds
                            },
                        },
                    },
                )
            return

        if pending == "devtools-bounds":
            if "error" in message:
                self._devtools_window_id = None
                return

            bounds = message.get("result", {}).get("bounds")
            if isinstance(bounds, dict) and bounds.get("windowState") == "normal":
                self._devtools_bounds = save_window_bounds(
                    bounds, self._devtools_bounds, setting_key=DEVTOOLS_LAYOUT_SETTING
                )
            return

        if pending == "window":
            self._app_window_id = message.get("result", {}).get("windowId")
            bounds = message.get("result", {}).get("bounds")
            if isinstance(bounds, dict):
                self.window_bounds_received.emit(bounds)
            return

        cookies = message.get("result", {}).get("cookies")
        if not isinstance(cookies, list):
            return

        current = next(
            (
                cookie
                for cookie in cookies
                if cookie.get("name") == self.SESSION_COOKIE
                and self._is_imajnet_domain(cookie.get("domain"))
            ),
            None,
        )
        signature = self._signature(current)
        if signature == self._cookie:
            return

        previous = self._cookie
        self._cookie = signature
        if signature is not None:
            # Add the new cookie before removing the old one so QGIS stays
            # authenticated. CookieSync ignores removal of the replaced cookie.
            self.cookie_changed.emit("added", self._raw_cookie(signature))
        if previous is not None:
            self.cookie_changed.emit("removed", self._raw_cookie(previous))

    @staticmethod
    def _is_imajnet_domain(domain):
        domain = str(domain or "").lstrip(".").lower()
        return domain == "imajnet.net" or domain.endswith(".imajnet.net")

    @staticmethod
    def _signature(cookie):
        if cookie is None:
            return None
        return (
            str(cookie.get("name") or ""),
            str(cookie.get("value") or ""),
            str(cookie.get("domain") or ""),
            str(cookie.get("path") or "/"),
            bool(cookie.get("secure")),
            bool(cookie.get("httpOnly")),
        )

    @staticmethod
    def _raw_cookie(cookie):
        name, value, domain, path, secure, http_only = cookie
        parts = [f"{name}={value}", f"Domain={domain}", f"Path={path}"]
        if secure:
            parts.append("Secure")
        if http_only:
            parts.append("HttpOnly")

        return "; ".join(parts).encode("latin-1")
