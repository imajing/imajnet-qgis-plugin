from qgis.core import Qgis
from qgis.PyQt.QtCore import QCoreApplication, QUrl
from qgis.PyQt.QtGui import QDesktopServices, QIcon
from qgis.PyQt.QtWidgets import QAction, QMenu

from ..utils.imajnet_log import ImajnetLog


class ImajnetLogMenu:
    LOG_LEVEL_NAMES = ("OFF", "ERROR", "WARNING", "INFO", "DEBUG")

    def __init__(self, plugin):
        self._plugin = plugin
        self._menu = None
        self._menu_action = None
        self._current_level_action = None
        self._current_retention_action = None
        self._reset_level_action = None

    def init(self):
        plugin = self._plugin
        parent = plugin.iface.mainWindow()
        self._menu = QMenu(
            QCoreApplication.translate("@QGisImajnetPlugin", "Logs"), parent
        )
        self._menu_action = self._menu.menuAction()
        self._menu.aboutToShow.connect(self.sync_actions)

        self._current_level_action = QAction(parent)
        self._current_level_action.setEnabled(False)
        self._menu.addAction(self._current_level_action)
        self._current_retention_action = QAction(parent)
        self._current_retention_action.setEnabled(False)
        self._menu.addAction(self._current_retention_action)
        self._menu.addSeparator()

        open_folder = QAction(
            QIcon(":/plugins/imajnet-qgis-plugin/resources/img/icon.png"),
            QCoreApplication.translate("@QGisImajnetPlugin", "Open logs folder"),
            parent,
        )
        open_folder.triggered.connect(self.open_log_folder)
        self._menu.addAction(open_folder)

        self._reset_level_action = QAction(
            QCoreApplication.translate("@QGisImajnetPlugin", "Reset log level"), parent
        )
        self._reset_level_action.triggered.connect(self.reset_log_level)
        self._menu.addAction(self._reset_level_action)

        plugin.iface.addPluginToWebMenu(plugin.menu, self._menu_action)
        plugin.actions.append(self._menu_action)
        self.sync_actions()

    def sync_actions(self):
        if (
            self._current_level_action is None
            or self._current_retention_action is None
            or self._reset_level_action is None
        ):
            return
        level_name = self.LOG_LEVEL_NAMES[ImajnetLog.get_level()]
        retention_days = ImajnetLog.get_retention_days()
        self._current_level_action.setText(
            QCoreApplication.translate("@QGisImajnetPlugin", "Level: ") + level_name
        )
        self._current_retention_action.setText(
            QCoreApplication.translate("@QGisImajnetPlugin", "Retention: ")
            + str(retention_days)
            + " "
            + (
                QCoreApplication.translate("@QGisImajnetPlugin", "days")
                if retention_days != 1
                else QCoreApplication.translate("@QGisImajnetPlugin", "day")
            )
        )
        self._reset_level_action.setVisible(ImajnetLog.is_level_overridden())

    def open_log_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(ImajnetLog.log_dir()))

    def reset_log_level(self):
        ImajnetLog.reset_level()
        self.sync_actions()
        self._plugin.iface.messageBar().pushMessage(
            "Imajnet",
            QCoreApplication.translate("@QGisImajnetPlugin", "Log level reset"),
            level=Qgis.MessageLevel.Info,
            duration=3,
        )
