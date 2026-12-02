"""Dismiss selected QGIS banners while retaining their diagnostic logs."""

from qgis.gui import QgsMessageBarItem
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QObject

from ..utils.imajnet_log import ImajnetLog

# Exact titles and case-insensitive message fragments to suppress.
SUPPRESSED_MESSAGES = ((("Imajnet - Surveys", "Imajnet Surveys"), "access denied"),)


class MessageBarFilter(QObject):
    def __init__(self, message_bar, parent=None):
        super().__init__(parent)
        self._message_bar = message_bar
        message_bar.widgetAdded.connect(self._on_message_added)

    def close(self):
        message_bar = self._message_bar
        self._message_bar = None
        if message_bar is not None and not sip.isdeleted(message_bar):
            message_bar.widgetAdded.disconnect(self._on_message_added)

    def _on_message_added(self, item):
        if self._message_bar is None or item is None or sip.isdeleted(item):
            return
        if not isinstance(item, QgsMessageBarItem):
            # Some Qt bindings expose the signal argument as a QWidget wrapper.
            if not item.inherits("QgsMessageBarItem"):
                return
            item = sip.cast(item, QgsMessageBarItem)
        title = item.title().strip().rstrip(":").strip()
        text = item.text()
        # if "Network request to 127.0.0.1 timed out" in f"{title} {text}":
        #     # QGIS keeps the request URL and timeout in its Network log.
        #     self._message_bar.popWidget(item)
        #     return
        if any(
            title in titles and fragment in text.casefold()
            for titles, fragment in SUPPRESSED_MESSAGES
        ):
            ImajnetLog.warning(f"{title}: {text}")
            self._message_bar.popWidget(item)
