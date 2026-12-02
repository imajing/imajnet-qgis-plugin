"""Browser selection for the managed Chromium APP backend."""

from pathlib import Path

from qgis.PyQt.QtCore import QCoreApplication, QSettings
from qgis.PyQt.QtWidgets import QActionGroup, QMenu

from ..browser.app_browser.browser_discovery import (
    _browser_kind,
    available_browsers,
    browser_display_name,
    system_default_browser,
    unique_browser_paths,
)
from ..browser.browser_settings import (
    BACKEND_SETTING,
    BROWSER_SETTING,
    current_browser_description,
    saved_browser_executable,
)
from ..imajnet_config import APP_BROWSER_EXECUTABLE, APP_BROWSER_PREFERENCE


class AppBrowserMenu:
    def __init__(self, plugin):
        self._plugin = plugin
        self._menu = QMenu(
            QCoreApplication.translate("@QGisImajnetPlugin", "Browser"),
            plugin.iface.mainWindow(),
        )
        action = self._menu.menuAction()
        action.setVisible(False)
        plugin.iface.addPluginToWebMenu(plugin.menu, action)
        plugin.actions.append(action)
        self._menu.setToolTipsVisible(True)
        self._group = None
        self._logged_in = False
        self._menu.aboutToShow.connect(self._populate)

    def set_user_logged_in(self, logged_in):
        self._logged_in = bool(logged_in)
        self._menu.menuAction().setVisible(self._logged_in)

    def _populate(self):
        self._menu.clear()
        if self._group is not None:
            self._group.deleteLater()

        self._group = QActionGroup(self._menu)
        self._group.setExclusive(True)
        default = system_default_browser()
        label = browser_display_name(default)
        info = self._menu.addAction(
            QCoreApplication.translate("@QGisImajnetPlugin", "System default: ") + label
        )
        info.setEnabled(False)
        if default:
            info.setToolTip(default)

        dockwidget = self._plugin.dockwidget
        view = dockwidget.m_view if dockwidget is not None else None
        if view is not None:
            version = current_browser_description(view)
            info = self._menu.addAction(
                QCoreApplication.translate("@QGisImajnetPlugin", "Current: ") + version
            )
            info.setEnabled(False)

        self._menu.addSeparator()

        settings = QSettings()
        selected = saved_browser_executable()
        paths = available_browsers(default)
        for extra in (selected, APP_BROWSER_EXECUTABLE):
            if extra and Path(extra).is_file() and extra not in paths:
                paths.append(extra)

        paths = unique_browser_paths(paths)
        if selected:
            selected = unique_browser_paths([selected])[0]

        rank = {kind: index for index, kind in enumerate(APP_BROWSER_PREFERENCE)}
        paths.sort(key=lambda path: rank.get(_browser_kind(path), len(rank)))
        if settings.value(BACKEND_SETTING, "", type=str) == "WEBVIEW":
            selected = "WEBVIEW"

        self._add_choice(
            QCoreApplication.translate("@QGisImajnetPlugin", "Automatic (recommended)"),
            "",
            selected,
        )
        for path in paths:
            label = browser_display_name(path)
            self._add_choice(label, path, selected)

        self._menu.addSeparator()
        self._add_choice(
            QCoreApplication.translate("@QGisImajnetPlugin", "Embedded"),
            "WEBVIEW",
            selected,
        )

    def _add_choice(self, label, path, selected):
        action = self._menu.addAction(label)
        action.setCheckable(True)
        action.setChecked(path == selected)
        if path != "WEBVIEW":
            action.setToolTip(path)

        self._group.addAction(action)
        action.triggered.connect(
            lambda checked: self._select(path) if checked else None
        )

    def _select(self, path):
        if not self._logged_in or not self._plugin.pluginIsActive:
            return

        settings = QSettings()
        current = (
            "WEBVIEW"
            if settings.value(BACKEND_SETTING, "", type=str) == "WEBVIEW"
            else settings.value(BROWSER_SETTING, "", type=str)
        )
        if current == path:
            return

        if path == "WEBVIEW":
            settings.setValue(BACKEND_SETTING, "WEBVIEW")
        elif path:
            settings.setValue(BACKEND_SETTING, "APP")
            settings.setValue(BROWSER_SETTING, path)
        else:
            settings.remove(BACKEND_SETTING)
            settings.remove(BROWSER_SETTING)
        settings.sync()
        if self._plugin.pluginIsActive:
            self._plugin.onClosePlugin(True, force_logout=True)
            self._plugin.run()
