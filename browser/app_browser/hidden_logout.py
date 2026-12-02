"""Experimental CAS redirect logout after the visible Chromium target closes."""

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QObject, QTimer

from ...imajnet_config import (
    BROWSER_LOGOUT_TIMEOUT_MS,
    IMAJNET_USE_VITE_PROXY,
    VITE_KEEP_SESSION,
)
from ...utils.imajnet_log import ImajnetLog
from ..logout_completion import is_logout_complete_url


class HiddenLogout(QObject):
    def __init__(self, client):
        super().__init__(client)
        self._client = client
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(BROWSER_LOGOUT_TIMEOUT_MS)
        self._timer.timeout.connect(self._on_timeout)
        self._pending = {}
        self._session = None
        self._ready = False
        self._url = ""
        self.closing = False
        self._finished = False

    def _send(self, tag, method, params=None, session=None):
        request_id = self._client._send(method, params, session)
        self._pending[request_id] = tag

    def start(self):
        self._pending.clear()
        self._session = None
        self._ready = False
        self.closing = False
        self._finished = False
        self._send("discover", "Target.setDiscoverTargets", {"discover": True})
        if not (IMAJNET_USE_VITE_PROXY and VITE_KEEP_SESSION):
            self._send(
                "context", "Target.getTargetInfo", {"targetId": self._client.target_id}
            )

    def stop(self):
        self._finished = True
        if not sip.isdeleted(self._timer):
            self._timer.stop()
        self._pending.clear()

    def set_logout_url(self, url):
        self._url = url

    def _navigate(self):
        self._send("navigate", "Page.navigate", {"url": self._url}, self._session)

    def handle(self, message):
        method = message.get("method")
        params = message.get("params", {})
        if (
            method == "Target.targetDestroyed"
            and params.get("targetId") == self._client.target_id
        ):
            if not self.closing and not self._finished:
                self.closing = True
                if (IMAJNET_USE_VITE_PROXY and VITE_KEEP_SESSION) or not self._url:
                    self._finish()
                else:
                    self._timer.start()
                    if self._ready:
                        self._navigate()
            return True

        if (
            method is not None
            and message.get("sessionId") == self._session
            and self._session is not None
        ):
            if method == "Network.requestWillBeSent" and self.closing:
                url = params.get("request", {}).get("url", "")
                if params.get("type") == "Document" and is_logout_complete_url(url):
                    self._client.logout_completed.emit(url)
                    self._finish()
            return True

        tag = self._pending.pop(message.get("id"), None)
        if tag is None:
            return False
        if self._finished:
            return True

        if "error" in message:
            ImajnetLog.warning(
                f"Hidden browser logout failed ({tag}): {message['error'].get('message', 'CDP error')}"
            )
            if self.closing:
                self._finish()
            return True

        result = message.get("result", {})
        if tag == "context":
            params = {"url": "about:blank", "hidden": True, "background": True}
            context_id = result.get("targetInfo", {}).get("browserContextId")
            if context_id:
                params["browserContextId"] = context_id
            self._send("create", "Target.createTarget", params)
        elif tag == "create":
            self._send(
                "attach",
                "Target.attachToTarget",
                {"targetId": result["targetId"], "flatten": True},
            )
        elif tag == "attach":
            self._session = result["sessionId"]
            self._send("network", "Network.enable", session=self._session)
        elif tag == "network":
            self._ready = True
            if self.closing:
                self._navigate()

        return True

    def _on_timeout(self):
        ImajnetLog.warning(
            f"Hidden browser logout did not reach auth/leave within {BROWSER_LOGOUT_TIMEOUT_MS} ms"
        )
        self._finish()

    def _finish(self):
        if self._finished:
            return

        self._finished = True
        self._timer.stop()
        # Let the CDP callback return before native cleanup closes its socket.
        QTimer.singleShot(0, self._client.close_requested.emit)
