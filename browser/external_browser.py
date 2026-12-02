from qgis.PyQt import QtCore
from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import QWidget

from ..utils.imajnet_log import ImajnetLog


class ExternalBrowserView(QWidget):
    """Imajnet view adapter that opens the application in the default browser."""

    closed = QtCore.pyqtSignal()

    def __init__(self, parent=None, show_dev_tools=False):
        super().__init__(parent)
        self._url = None
        self.hide()

    def load(self, url):
        self._url = url if isinstance(url, QUrl) else QUrl(str(url))

        if not self._url.isValid():
            ImajnetLog.error("Unable to open invalid Imajnet browser URL")
            return

        ImajnetLog.info("Opening Imajnet in the default browser")

        if not QDesktopServices.openUrl(self._url):
            ImajnetLog.error("Unable to open Imajnet in the default browser")

    def reload(self):
        """We don't have reload on external browsers so it just re-opens the page"""
        if self._url is not None:
            QDesktopServices.openUrl(self._url)
