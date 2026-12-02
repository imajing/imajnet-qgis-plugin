from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction

from .qgis_imajnet_plugin_about_window import QGisImajnetPluginAboutWindow


class ImajnetAboutAction:
    """About menu entry and dialog."""

    def __init__(self, plugin):
        self._plugin = plugin
        self._action = None
        self._dialog = None

    def init(self):
        plugin = self._plugin
        self._action = QAction(
            QIcon(":/plugins/imajnet-qgis-plugin/resources/img/about.png"),
            QCoreApplication.translate("@QGisImajnetPlugin", "About"),
            plugin.iface.mainWindow(),
        )
        self._action.triggered.connect(self.on_click)
        plugin.iface.addPluginToWebMenu(plugin.menu, self._action)
        plugin.actions.append(self._action)

    def close_dialog(self):
        if self._dialog is not None:
            self._dialog.close()
            self._dialog = None

    def on_click(self):
        plugin = self._plugin
        if self._dialog is None:
            self._dialog = QGisImajnetPluginAboutWindow(plugin)

        self._dialog.show()
        self._dialog.activateWindow()
