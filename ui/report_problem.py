"""Send a problem report without requiring to run the plugin or a logged-in user."""

import json
from datetime import datetime, timezone
from email.utils import format_datetime
from urllib.parse import urlencode

from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtGui import QDesktopServices

from ..qgis_imajnet_plugin_version import QgisImajnetPluginVersion
from ..utils.report_metadata import additional_metadata


def report_problem(plugin):
    dockwidget = plugin.dockwidget
    view = dockwidget.m_view if dockwidget is not None else None
    details = additional_metadata(plugin, view)
    version = QgisImajnetPluginVersion
    metadata = {
        "versionInformation": {
            "product": version.product,
            "version": version.version,
            "buildDate": version.buildDate,
            "branch": getattr(version, "branch", "unknown"),
        },
        **details,
        "locale": details["qgisLanguage"],
        "date": format_datetime(datetime.now(timezone.utc), usegmt=True),
    }
    host = (
        "manager.imajnet.net"
        if details["environment"] == "prod"
        else "testmanager.imajnet.net"
    )
    url = QUrl(f"https://{host}/manager/app/bugreport")
    url.setQuery(urlencode({"metadata": json.dumps(metadata)}))
    QDesktopServices.openUrl(url)
