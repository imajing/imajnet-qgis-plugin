"""WebView window, login coordination, and ordered shutdown."""

from app_scheme import install_app_scheme
from browser.app_browser.external_navigation import EXTERNAL_LINK_SCRIPT
from browser.browser_shortcuts import browser_shortcut_script
from browser.logout_completion import is_logout_complete_url
from imajnet_config import BROWSER_LOGOUT_TIMEOUT_MS, WEBVIEW_INITIAL_SIZE
from login_form import (
    fill_login,
    has_login_credentials,
    install_login_observer,
    is_login_url,
    login_suggestions,
)


def _set_web_attribute(settings, web_attribute, name, value):
    attribute = getattr(web_attribute, name, None)
    if attribute is not None:
        settings.setAttribute(attribute, value)


def create_preview_window_class(
    QtCore,
    QtWidgets,
    QtWebEngineCore,
    QtWebEngineWidgets,
    QtWebChannel,
    args,
    application,
    CookieSocket,
    BrowserCookieSync,
    QtNetwork,
    QtGui,
):
    QWebEnginePage = QtWebEngineCore.QWebEnginePage
    QWebEngineProfile = QtWebEngineCore.QWebEngineProfile
    QWebEngineSettings = QtWebEngineCore.QWebEngineSettings
    QWebEngineView = QtWebEngineWidgets.QWebEngineView

    class PreviewPage(QWebEnginePage):
        logout_navigation = (getattr(QtCore, "pyqtSignal", None) or QtCore.Signal)(str)

        def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
            """Watch top-level navigation for the final CAS logout URL.

            When /auth/leave is requested, notify QGIS so it can clear
            cookies and finish browser shutdown without waiting for the timeout.
            Navigation is still allowed. this detects the request, not the
            response or confirmation that the server session has been cleared.
            """
            if is_main_frame and is_logout_complete_url(url.toString()):
                destination = url.toString()
                # Send the notification after this callback returns, so browser
                # cleanup does not run while Qt is handling the navigation request.
                QtCore.QTimer.singleShot(
                    0, lambda: self.logout_navigation.emit(destination)
                )
            return super().acceptNavigationRequest(url, navigation_type, is_main_frame)

    class PreviewView(QWebEngineView):
        def contextMenuEvent(self, event):
            event.ignore()

    class PreviewWindow(QtWidgets.QWidget):
        def __init__(self):
            super().__init__()
            self._close_requested = False
            self._allow_close = False
            self._tearing_down = False
            self._dev_reconnecting = False
            self._login_generation = 0
            self._login_request = None
            self._login_request_counter = 0
            self._submitted_login = None
            self._saved_login = None
            self._saved_login_known = False
            self._devtools = None
            self._cookie_socket = CookieSocket(args.socket_url, self)
            self._cookie_socket.commandReceived.connect(self._on_command)
            self.setWindowFlags(QtCore.Qt.WindowType.Window)
            self.setWindowTitle("Imajnet")
            self.setMinimumSize(400, 300)
            self.resize(*WEBVIEW_INITIAL_SIZE)
            self._window_settings = (
                QtCore.QSettings(
                    args.profile_settings, QtCore.QSettings.Format.IniFormat
                )
                if args.profile_settings
                else None
            )
            geometry = (
                self._window_settings.value("imajnet/webview/layout")
                if self._window_settings is not None
                else None
            )
            if isinstance(geometry, QtCore.QByteArray):
                self.restoreGeometry(geometry)

            self.view = PreviewView(self)
            self.profile = QWebEngineProfile("Imajnet", self)
            self.profile.setPersistentCookiesPolicy(
                QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
            )

            self._app_scheme_handler = None
            if args.webapp_directory:
                self._app_scheme_handler = install_app_scheme(
                    self.profile,
                    args.webapp_directory,
                    QtCore,
                    QtWebEngineCore,
                    QtNetwork=QtNetwork,
                    vite_proxy=args.vite_proxy,
                )

            self.page = PreviewPage(self.profile, self.view)
            shortcuts = QtWebEngineCore.QWebEngineScript()
            shortcuts.setName("qgis-browser-shortcuts")
            shortcuts.setInjectionPoint(
                QtWebEngineCore.QWebEngineScript.InjectionPoint.DocumentCreation
            )
            shortcuts.setWorldId(
                QtWebEngineCore.QWebEngineScript.ScriptWorldId.ApplicationWorld
            )
            shortcuts.setRunsOnSubFrames(True)
            shortcuts.setSourceCode(
                browser_shortcut_script(
                    self._window_settings is not None
                    and self._window_settings.value("imajnet/devMode", False, type=bool)
                )
            )
            self.page.scripts().insert(shortcuts)
            self.view.setPage(self.page)
            self.page.logout_navigation.connect(
                self._cookie_socket.notify_logout_completed
            )
            self._login_observer = install_login_observer(
                self.page,
                self._capture_login,
                QtCore,
                QtWebChannel,
                QtWebEngineCore,
                on_select=self._select_login,
                on_manage=self._manage_logins,
                on_external=self._open_external,
            )
            external_links = QtWebEngineCore.QWebEngineScript()
            external_links.setName("qgis-external-links")
            external_links.setWorldId(0)
            external_links.setRunsOnSubFrames(True)
            external_links.setInjectionPoint(
                QtWebEngineCore.QWebEngineScript.InjectionPoint.DocumentReady
            )
            external_links.setSourceCode(
                "window.qgisOpenExternal = url => window.postMessage("
                "{type: 'qgis-open-external', url}, '*');\n" + EXTERNAL_LINK_SCRIPT
            )
            self.page.scripts().insert(external_links)
            # Mirror cookie changes throughout login, logout, and app navigation.
            self._cookie_sync = BrowserCookieSync(
                self._cookie_socket, self.profile, self
            )
            settings = self.view.settings()
            attribute = QWebEngineSettings.WebAttribute
            for name, value in (
                ("JavascriptEnabled", True),
                ("LocalStorageEnabled", True),
                ("LocalContentCanAccessRemoteUrls", True),
                ("LocalContentCanAccessFileUrls", True),
                ("JavascriptCanOpenWindows", True),
                ("JavascriptCanAccessClipboard", True),
                ("PluginsEnabled", False),
                ("Accelerated2dCanvasEnabled", True),
                ("WebGLEnabled", True),
            ):
                _set_web_attribute(settings, attribute, name, value)

            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)
            layout.addWidget(self.view)
            self.page.loadStarted.connect(self._login_navigation_started)
            self.page.loadFinished.connect(self._login_page_loaded)

            self.view.load(QtCore.QUrl(args.url))

        def _login_navigation_started(self):
            self._login_generation += 1
            self._login_request = None

        def _login_page_loaded(self, ok):
            trusted = (
                bool(ok)
                and is_login_url(self.page.url())
                and bool(args.credential_token)
            )
            if trusted:
                self._submitted_login = None
                self._saved_login_known = False
                self._request_login("load")
            elif ok and self._is_app_page():
                self._offer_to_save_login()
            elif ok:
                self._submitted_login = None

        def _is_app_page(self):
            actual, expected = self.page.url(), QtCore.QUrl(args.url)
            return (
                actual.scheme(),
                actual.host(),
                actual.port(),
                actual.path() or "/",
            ) == (
                expected.scheme(),
                expected.host(),
                expected.port(),
                expected.path() or "/",
            )

        def _capture_login(self, credentials):
            # Kept only in this native process until return to the app and consent.
            self._submitted_login = credentials

        def _manage_logins(self):
            if is_login_url(self.page.url()) or self._is_app_page():
                self._request_login("manage")

        def _select_login(self, username):
            if not is_login_url(self.page.url()):
                return
            selected = next(
                (
                    item
                    for item in (self._saved_login or [])
                    if item.get("username") == username
                ),
                None,
            )

            if selected is not None:
                self._request_login("select", {"username": username})

        def _request_login(self, action, credentials=None):
            if not is_login_url(self.page.url()) and not (
                action in ("save", "compare", "manage") and self._is_app_page()
            ):
                return

            self._login_request_counter += 1
            request_id = (
                f"{self._login_generation}:{action}:{self._login_request_counter}"
            )
            self._login_request = (request_id, action, self._login_generation)

            if (
                not self._cookie_socket.service_login(request_id, action, credentials)
                and action == "save"
            ):
                QtWidgets.QMessageBox.warning(
                    self,
                    QtCore.QCoreApplication.translate(
                        "@QGisImajnetPlugin", "Remember Imajnet login"
                    ),
                    QtCore.QCoreApplication.translate(
                        "@QGisImajnetPlugin", "QGIS connection unavailable"
                    ),
                )

        def _offer_to_save_login(self, comparison=None):
            if comparison is None:
                if (
                    self._saved_login_known
                    and not self._close_requested
                    and has_login_credentials(self._submitted_login)
                ):
                    self._request_login("compare", self._submitted_login)
                else:
                    self._submitted_login = None
                    self._saved_login = None
                return

            credentials, self._submitted_login = self._submitted_login, None
            if credentials and credentials.get("username"):
                self._cookie_socket.service_login(
                    f"{self._login_generation}:used",
                    "used",
                    {"username": credentials["username"]},
                )

            if (
                not self._saved_login_known
                or self._close_requested
                or not credentials
                or comparison.get("matches")
            ):
                self._saved_login = None
                return

            self._show_save_login_prompt(credentials, comparison.get("exists", False))
            self._saved_login = None

        def _show_save_login_prompt(self, credentials, same_user):
            question = (
                QtCore.QCoreApplication.translate(
                    "@QGisImajnetPlugin",
                    "Update the saved password for this user in QGIS Authentication Manager?",
                )
                if same_user
                else QtCore.QCoreApplication.translate(
                    "@QGisImajnetPlugin",
                    "Save this login in QGIS Authentication Manager for next time?",
                )
            )
            prompt = QtWidgets.QMessageBox(self)
            prompt.setWindowTitle(
                QtCore.QCoreApplication.translate(
                    "@QGisImajnetPlugin", "Update saved password"
                )
                if same_user
                else QtCore.QCoreApplication.translate(
                    "@QGisImajnetPlugin", "Remember Imajnet login"
                )
            )
            prompt.setIcon(QtWidgets.QMessageBox.Icon.Question)
            prompt.setTextFormat(QtCore.Qt.TextFormat.PlainText)
            prompt.setText(
                question
                + "\n\n"
                + QtCore.QCoreApplication.translate(
                    "@QGisImajnetPlugin",
                    'You can remove it, in QGIS, under Settings > Options > Authentication > Delete "Imajnet: %1".',
                ).replace("%1", credentials["username"])
            )
            prompt.setStandardButtons(
                QtWidgets.QMessageBox.StandardButton.Yes
                | QtWidgets.QMessageBox.StandardButton.No
            )
            prompt.setDefaultButton(QtWidgets.QMessageBox.StandardButton.No)
            prompt.setEscapeButton(QtWidgets.QMessageBox.StandardButton.No)
            manage_button = prompt.addButton(
                QtCore.QCoreApplication.translate(
                    "@QGisImajnetPlugin", "Manage passwords…"
                ),
                QtWidgets.QMessageBox.ButtonRole.ActionRole,
            )
            answer = prompt.exec()
            if prompt.clickedButton() is manage_button:
                self._manage_logins()
            elif (
                answer == QtWidgets.QMessageBox.StandardButton.Yes
                and self._is_app_page()
            ):
                self._request_login("save", credentials)

        def _login_result(self, payload):
            pending = self._login_request
            if (
                pending is None
                or payload.get("requestId") != pending[0]
                or pending[2] != self._login_generation
                or not (
                    is_login_url(self.page.url())
                    or (
                        pending[1] in ("save", "compare", "manage")
                        and self._is_app_page()
                    )
                )
            ):
                return

            self._login_request = None
            if not payload.get("ok"):
                if pending[1] == "save":
                    QtWidgets.QMessageBox.warning(
                        self,
                        QtCore.QCoreApplication.translate(
                            "@QGisImajnetPlugin", "Remember Imajnet login"
                        ),
                        payload.get("error")
                        or QtCore.QCoreApplication.translate(
                            "@QGisImajnetPlugin", "Unable to save login"
                        ),
                    )
                return

            if pending[1] == "compare":
                result = payload.get("credentials")
                if isinstance(result, dict):
                    self._offer_to_save_login(result)
                return

            if pending[1] == "select":
                selected = payload.get("credentials")
                if isinstance(selected, dict):
                    self.page.runJavaScript(fill_login(selected, force=True))
                return

            if pending[1] == "manage":
                if is_login_url(self.page.url()):
                    self._request_login("load")
                return

            if pending[1] == "load":
                credentials = payload.get("credentials")
                self._saved_login_known = True
                self._saved_login = credentials if isinstance(credentials, list) else []
                if self._saved_login:
                    self.page.runJavaScript(fill_login(self._saved_login[0]))
                self.page.runJavaScript(
                    login_suggestions([item["username"] for item in self._saved_login]),
                    1,
                )

        def _on_command(self, command, payload):
            if command == "prepare-dev-reload":
                self._dev_reconnecting = True
            elif command == "bridge-reconnected":
                if self._dev_reconnecting:
                    self._dev_reconnecting = False
                    self.profile.cookieStore().loadAllCookies()
                    self.view.reload()
            elif command == "service-login-result":
                self._login_result(payload)
            elif command == "reload":
                self.view.reload()
            elif command == "stop":
                self.view.stop()
            elif command == "devtools":
                self._show_devtools()
            elif command == "quit":
                self._finish_close()

        def _finish_close(self):
            self._submitted_login = None
            self._saved_login = None
            self._allow_close = True
            self.close()

        def _close_without_host(self):
            if self._allow_close:
                return
            # A window close without QGIS is not an application-exit logout.
            self._finish_close()

        def _open_external(self, destination):
            url = QtCore.QUrl(destination)
            if (
                url.isValid()
                and url.scheme() in ("http", "https", "mailto")
                and not QtGui.QDesktopServices.openUrl(url)
            ):
                print(
                    "Unable to open external link with the system handler", flush=True
                )

        def _show_devtools(self):
            if self._devtools is None:
                dialog = QtWidgets.QDialog(self)
                dialog.setWindowTitle("Imajnet Developer Tools")
                dialog.resize(900, 600)
                layout = QtWidgets.QVBoxLayout(dialog)
                layout.setContentsMargins(0, 0, 0, 0)
                tools = QWebEngineView(dialog)
                self.page.setDevToolsPage(tools.page())
                layout.addWidget(tools)
                self._devtools = dialog

            self._devtools.show()
            self._devtools.raise_()
            self._devtools.activateWindow()

        def closeEvent(self, event):
            if not self._allow_close:
                event.ignore()
                if not self._close_requested:
                    self._close_requested = True
                    self._cookie_socket.request_window_close()
                    # Still allow local cleanup/closing if QGIS has disconnected.
                    QtCore.QTimer.singleShot(
                        BROWSER_LOGOUT_TIMEOUT_MS, self._close_without_host
                    )

                return

            if self._window_settings is not None:
                self._window_settings.setValue(
                    "imajnet/webview/layout", self.saveGeometry()
                )
                self._window_settings.sync()

            self._cookie_socket.close()
            if self._devtools is not None:
                self._devtools.close()

            event.accept()

            if not self._tearing_down:
                self._tearing_down = True
                # Persistent profiles must outlive their pages and be destroyed
                # before process exit so Chromium can flush cookies to disk.
                self.page.destroyed.connect(self.profile.deleteLater)
                self.profile.destroyed.connect(application.quit)
                self.page.deleteLater()

    return PreviewWindow
