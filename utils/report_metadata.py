"""Environment details shared by qgis and SDK Report a problem functionality."""

import platform

from qgis.core import Qgis
from qgis.PyQt.QtCore import QSettings, qVersion

from ..browser.browser_settings import current_browser_description


def additional_metadata(plugin, view=None):
    settings = QSettings()
    details = {
        "qgisVersion": Qgis.QGIS_VERSION,
        "qtVersion": qVersion(),
        "pythonVersion": platform.python_version(),
        "os": platform.platform(),
        "platform": platform.machine(),
        "environment": plugin.getServerEnv(),
        "browser": current_browser_description(view),
        "qgisLanguage": settings.value("locale/userLocale", "en", type=str),
    }
    return details
