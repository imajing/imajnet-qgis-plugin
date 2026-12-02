import base64

from qgis.core import QgsNetworkAccessManager
from qgis.PyQt.QtCore import QDateTime, QObject, QSettings, QTimer, pyqtSignal
from qgis.PyQt.QtNetwork import QNetworkCookie, QNetworkRequest


class CookieSync(QObject):
    cancel_requests = pyqtSignal()
    REQUEST_GENERATION = QNetworkRequest.Attribute(
        QNetworkRequest.Attribute.User.value + 734
    )
    SESSION_COOKIE_NAME = b"IMAJNET_SESSIONID"
    SESSION_COOKIE_SETTING = "imajnet/sessionCookie"

    def __init__(self, network_access_manager):
        super().__init__()
        previous = getattr(network_access_manager, "_imajnet_cookie_sync", None)
        if previous is not None:
            previous.clear()

        self._network_access_manager = network_access_manager
        if network_access_manager is not None:
            network_access_manager._imajnet_cookie_sync = self

        self._session_cookie_ready = False
        self._session_cookie_value = None
        self._synced_cookies = {}
        self._authenticated = False
        self._generation = 0
        self._request_processor = QgsNetworkAccessManager.setRequestPreprocessor(
            self._prepare_request
        )
        self._reply_processor = QgsNetworkAccessManager.setReplyPreprocessor(
            self._prepare_reply
        )
        self._restore_session_cookie()

    def _cookie_jar(self):
        if self._network_access_manager is None:
            return None

        return self._network_access_manager.cookieJar()

    @property
    def session_cookie_ready(self):
        return self._session_cookie_ready

    @property
    def authenticated(self):
        return self._authenticated

    def set_authenticated(self, authenticated):
        self._authenticated = bool(authenticated)
        if not self._authenticated:
            self._generation += 1
            self.cancel_requests.emit()

    def _prepare_reply(self, request, reply):
        generation = request.attribute(self.REQUEST_GENERATION)
        if generation is None:
            return ""

        # Connect to the reply's Qt slot so worker-thread replies are aborted
        # in their own thread when logout occurs.
        self.cancel_requests.connect(reply.abort)

        def disconnect_abort():
            try:
                self.cancel_requests.disconnect(reply.abort)
            except (TypeError, RuntimeError):
                pass

        reply.finished.connect(disconnect_abort)
        if not self._authenticated or generation != self._generation:
            QTimer.singleShot(0, reply.abort)

        return ""

    def _prepare_request(self, request):
        host = request.url().host().lower()
        if host != "imajnet.net" and not host.endswith(".imajnet.net"):
            return ""

        request.setAttribute(self.REQUEST_GENERATION, self._generation)
        # Provider worker requests may use a different jar. Attach cookies from
        # the WebEngine-synchronized jar and prevent Qt from replacing them.
        cookie_jar = self._cookie_jar()
        cookies = (
            cookie_jar.cookiesForUrl(request.url()) if cookie_jar is not None else []
        )
        request.setRawHeader(
            b"Cookie",
            b"; ".join(
                bytes(cookie.name()) + b"=" + bytes(cookie.value())
                for cookie in cookies
            ),
        )
        request.setAttribute(
            QNetworkRequest.Attribute.CookieLoadControlAttribute,
            QNetworkRequest.LoadControl.Manual,
        )
        request.setAttribute(
            QNetworkRequest.Attribute.CookieSaveControlAttribute,
            QNetworkRequest.LoadControl.Manual,
        )

        return ""

    @staticmethod
    def _cookie_key(cookie):
        return (bytes(cookie.name()), cookie.domain(), cookie.path())

    def _save_session_cookie(self, cookie):
        settings = QSettings()
        if cookie is None:
            settings.remove(self.SESSION_COOKIE_SETTING)
        else:
            settings.setValue(
                self.SESSION_COOKIE_SETTING,
                base64.b64encode(bytes(cookie.toRawForm())).decode("ascii"),
            )
        settings.sync()

    def _restore_session_cookie(self):
        # WebView may reopen authenticated without emitting existing cookies.
        cookie_jar = self._cookie_jar()
        if cookie_jar is None:
            return
        encoded = QSettings().value(self.SESSION_COOKIE_SETTING, "", type=str)
        if not encoded:
            return
        try:
            raw = base64.b64decode(encoded, validate=True)
            cookie = next(
                (
                    item
                    for item in QNetworkCookie.parseCookies(raw)
                    if bytes(item.name()) == self.SESSION_COOKIE_NAME
                ),
                None,
            )
        except (ValueError, TypeError):
            cookie = None
        if cookie is None or (
            cookie.expirationDate().isValid()
            and cookie.expirationDate() <= QDateTime.currentDateTimeUtc()
        ):
            self._save_session_cookie(None)
            return

        cookie_jar.insertCookie(cookie)
        self._synced_cookies[self._cookie_key(cookie)] = QNetworkCookie(cookie)
        self._session_cookie_value = bytes(cookie.value())
        self._session_cookie_ready = True

    def handle(self, message):
        cookie_jar = self._cookie_jar()
        if cookie_jar is None:
            return None

        action = message.get("action")
        if action not in ("added", "removed"):
            raise ValueError("Invalid cookie action")

        try:
            raw = base64.b64decode(message.get("raw") or "", validate=True)
        except (ValueError, TypeError) as exc:
            raise ValueError("Invalid cookie payload") from exc
        cookies = QNetworkCookie.parseCookies(raw)

        if not cookies:
            raise ValueError("Cookie payload did not contain a cookie")

        for cookie in cookies:
            is_session_cookie = bytes(cookie.name()) == self.SESSION_COOKIE_NAME
            previous_value = self._session_cookie_value

            if action == "added":
                cookie_jar.insertCookie(cookie)
                self._synced_cookies[self._cookie_key(cookie)] = QNetworkCookie(cookie)

                if is_session_cookie:
                    self._session_cookie_ready = True
                    self._session_cookie_value = bytes(cookie.value())
                    self._save_session_cookie(cookie)
            else:
                if is_session_cookie and self._session_cookie_value != bytes(
                    cookie.value()
                ):
                    # WebEngine may report removal of the replaced session after
                    # it has already emitted the new value. Deleting by cookie key
                    # here could also remove the replacement from the QGIS jar.
                    return None
                cookie_jar.deleteCookie(cookie)
                self._synced_cookies.pop(self._cookie_key(cookie), None)

                if is_session_cookie:
                    self._session_cookie_ready = False
                    self._session_cookie_value = None
                    self._save_session_cookie(None)

            if is_session_cookie:
                if previous_value == self._session_cookie_value:
                    return None
                return self._session_cookie_ready

        return None

    def clear_session(self):
        """Forget plugin-synchronized cookies on logout, not unrelated QGIS cookies."""
        self.set_authenticated(False)
        cookie_jar = self._cookie_jar()
        if cookie_jar is not None:
            for cookie in self._synced_cookies.values():
                cookie_jar.deleteCookie(cookie)

        self._synced_cookies = {}
        self._session_cookie_ready = False
        self._session_cookie_value = None

        self._save_session_cookie(None)

    def clear(self):
        # Closing the window preserves the WebView's persistent session.
        self.set_authenticated(False)
        if self._reply_processor is not None:
            QgsNetworkAccessManager.removeReplyPreprocessor(self._reply_processor)
            self._reply_processor = None

        if self._request_processor is not None:
            QgsNetworkAccessManager.removeRequestPreprocessor(self._request_processor)
            self._request_processor = None

        cookie_jar = self._cookie_jar()
        if cookie_jar is not None:
            for cookie in self._synced_cookies.values():
                cookie_jar.deleteCookie(cookie)

        if (
            self._network_access_manager is not None
            and getattr(self._network_access_manager, "_imajnet_cookie_sync", None)
            is self
        ):
            del self._network_access_manager._imajnet_cookie_sync
        self._synced_cookies = {}
        self._network_access_manager = None
        self._session_cookie_ready = False
        self._session_cookie_value = None
