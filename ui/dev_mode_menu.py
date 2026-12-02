from qgis.core import Qgis
from qgis.PyQt.QtCore import QCoreApplication, QSettings
from qgis.PyQt.QtGui import QIcon, QKeySequence
from qgis.PyQt.QtWidgets import QAction, QActionGroup, QMenu

SERVER_ENV_SETTING = "imajnet/serverEnv"
SERVER_ENV_DEFAULT = "test"
SERVER_ENV_CHOICES = (
    ("test", "Test"),
    ("prod", "Production"),
)


class ImajnetDevModeMenu:
    """Dev Mode submenu: DevTools and server-environment selection.

    The menu is only registered for Imajnet users while Dev Mode is on.
    """

    autoInitDevTools = False

    def __init__(self, plugin):
        self._plugin = plugin
        self._menu = None
        self._menu_action = None
        self._open_dev_tools_action = None
        self._env_action_group = None
        self._env_actions = {}
        self._registered = False
        self._user_logged_in = False
        self._imajnet_user = False

    def init(self):
        plugin = self._plugin
        parent = plugin.iface.mainWindow()
        self._menu = QMenu(
            QCoreApplication.translate("@QGisImajnetPlugin", "Dev Mode"), parent
        )
        self._menu_action = self._menu.menuAction()

        self._open_dev_tools_action = QAction(
            QIcon(":/plugins/imajnet-qgis-plugin/resources/img/debug.png"),
            QCoreApplication.translate("@QGisImajnetPlugin", "Open Dev Tools"),
            parent,
        )
        self._open_dev_tools_action.triggered.connect(self.on_dev_tools_click)
        self._open_dev_tools_action.setShortcut(QKeySequence("Ctrl+I"))
        self._open_dev_tools_action.setEnabled(False)
        self._menu.addAction(self._open_dev_tools_action)

        self._menu.addSection(
            QCoreApplication.translate("@QGisImajnetPlugin", "Environment")
        )
        self._env_action_group = QActionGroup(parent)
        self._env_action_group.setExclusive(True)
        self._env_actions = {}
        current_env = self.getServerEnv()
        for key, label in SERVER_ENV_CHOICES:
            action = QAction(
                QCoreApplication.translate("@QGisImajnetPlugin", label), parent
            )
            action.setCheckable(True)
            action.setData(key)
            action.setChecked(key == current_env)
            action.triggered.connect(
                lambda checked, env_key=key: self._on_server_env_action(
                    checked, env_key
                )
            )
            self._env_action_group.addAction(action)
            self._menu.addAction(action)
            self._env_actions[key] = action

        plugin.actions.append(self._menu_action)

    def is_user_logged_in(self):
        return self._user_logged_in and self._imajnet_user

    def set_imajnet_user(self, enabled):
        self._imajnet_user = bool(enabled)
        self._sync_menu_registration()

    def set_user_logged_in(self, logged_in):
        self._user_logged_in = logged_in
        if not logged_in:
            self._imajnet_user = False
        self._sync_menu_registration()

    def _sync_menu_registration(self):
        should_register = self.is_user_logged_in() and self.isDevMode()
        if should_register:
            self._register_menu()
        else:
            self._unregister_menu()

    def browser_dev_tools_allowed(self):
        dockwidget = self._plugin.dockwidget
        view = dockwidget.m_view if dockwidget is not None else None
        return bool(
            self.isDevMode() and getattr(view, "supports_browser_dev_tools", False)
        )

    def _register_menu(self):
        if self._registered or self._menu_action is None:
            return

        plugin = self._plugin
        plugin.iface.addPluginToWebMenu(plugin.menu, self._menu_action)
        self._registered = True

    def _unregister_menu(self):
        if not self._registered or self._menu_action is None:
            return

        plugin = self._plugin
        plugin.iface.removePluginWebMenu(plugin.menu, self._menu_action)
        self._registered = False

    def set_open_dev_tools_enabled(self, enabled):
        if self._open_dev_tools_action is not None:
            self._open_dev_tools_action.setEnabled(enabled)

    def showOrHideDevTools(self):
        """Shows the imajnet Dev Tools window"""
        dockwidget = self._plugin.dockwidget
        if dockwidget is not None and dockwidget.m_view is not None:
            show_dev_tools = getattr(dockwidget.m_view, "showDevTools", None)
            if callable(show_dev_tools):
                show_dev_tools()

    def on_dev_tools_click(self):
        self.showOrHideDevTools()

    def isDevMode(self):
        return QSettings().value("imajnet/devMode", False, type=bool)

    def getServerEnv(self):
        value = QSettings().value(SERVER_ENV_SETTING, SERVER_ENV_DEFAULT, type=str)
        return value or SERVER_ENV_DEFAULT

    def setServerEnv(self, env_key):
        plugin = self._plugin
        if not env_key or env_key == self.getServerEnv():
            return

        QSettings().setValue(SERVER_ENV_SETTING, env_key)
        for key, action in self._env_actions.items():
            action.setChecked(key == env_key)

        if plugin.pluginIsActive:
            plugin.onClosePlugin(True, force_logout=True)
            plugin.run()

    def _on_server_env_action(self, checked, env_key):
        if checked:
            self.setServerEnv(env_key)

    def toggleDevMode(self):
        if not self.is_user_logged_in():
            return

        plugin = self._plugin
        QSettings().setValue("imajnet/devMode", not self.isDevMode())
        self._sync_menu_registration()
        if self.isDevMode():
            plugin.iface.messageBar().pushMessage(
                "Imajnet", "Dev mode ON", level=Qgis.MessageLevel.Info, duration=3
            )
        else:
            plugin.iface.messageBar().pushMessage(
                "Imajnet", "Dev mode OFF", level=Qgis.MessageLevel.Info, duration=3
            )
