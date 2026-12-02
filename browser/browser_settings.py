"""Saved browser selection shared by the chromium app-browser launcher host and dev menu."""

from pathlib import Path

from qgis.PyQt.QtCore import QSettings

from ..imajnet_config import IMAJNET_SDK_WINDOW
from .app_browser.browser_discovery import format_browser_version
BROWSER_SETTING = "imajnet/appBrowser/executable"
BACKEND_SETTING = "imajnet/appBrowser/backend"


def current_browser_description(view=None):
    if view is not None:
        view = getattr(view, "_fallback", None) or view
        kind = getattr(view, "browser_kind", "")
        version = getattr(view, "browser_version", "")
        if version:
            return format_browser_version(version, kind)
        return kind or {
            "ExternalBrowserView": "External",
            "ChromiumAppView": "Browser",
            "EmbeddedWebView": "Embedded",
        }.get(type(view).__name__, "Unknown")
    mode = QSettings().value(BACKEND_SETTING, "", type=str) or IMAJNET_SDK_WINDOW
    return {"APP": "Browser", "WEBVIEW": "Embedded", "EXTERNAL": "External"}.get(
        mode, "Unknown"
    )


def saved_browser_executable():
    settings = QSettings()
    executable = settings.value(BROWSER_SETTING, "", type=str)
    if executable and not Path(executable).is_file():
        settings.remove(BROWSER_SETTING)
        # If the saved browser is gone, reset the browser and backend to Automatic.
        if settings.value(BACKEND_SETTING, "", type=str) == "APP":
            settings.remove(BACKEND_SETTING)
        settings.sync()
        return ""
    return executable
