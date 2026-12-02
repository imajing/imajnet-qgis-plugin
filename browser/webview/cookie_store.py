"""Forward WebEngine cookie changes to QGIS."""


def create_browser_cookie_sync_class(QtCore):
    class BrowserCookieSync(QtCore.QObject):
        def __init__(self, cookie_socket, profile, parent=None):
            super().__init__(parent)
            self._cookie_socket = cookie_socket
            self._store = profile.cookieStore()
            self._store.cookieAdded.connect(self._on_cookie_added)
            self._store.cookieRemoved.connect(self._on_cookie_removed)
            self._store.loadAllCookies()

        def _on_cookie_added(self, cookie):
            self._cookie_socket.send_cookie("added", cookie)

        def _on_cookie_removed(self, cookie):
            self._cookie_socket.send_cookie("removed", cookie)

    return BrowserCookieSync
