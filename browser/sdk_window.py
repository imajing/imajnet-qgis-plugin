from qgis.core import QgsSettings

from ..imajnet_config import IMAJNET_SDK_WINDOW
from .browser_settings import BACKEND_SETTING, saved_browser_executable
from .external_browser import ExternalBrowserView

# WEBVIEW: standalone Qt WebEngine process.
# EXTERNAL: open the application directly in the system's default browser.
# APP: serve the build locally and own a Chromium app process.
SDK_WINDOW_MODES = {"WEBVIEW", "EXTERNAL", "APP"}

if IMAJNET_SDK_WINDOW not in SDK_WINDOW_MODES:
    raise ValueError(
        f"Unsupported IMAJNET_SDK_WINDOW mode {IMAJNET_SDK_WINDOW!r}; "
        "expected WEBVIEW, EXTERNAL, or APP"
    )


def ImajnetWebView(parent=None, show_dev_tools=False):
    """Resolve the saved browser choice each time the plugin starts."""
    saved_browser_executable()
    mode = QgsSettings().value(BACKEND_SETTING, "", type=str)
    if mode not in SDK_WINDOW_MODES:
        mode = IMAJNET_SDK_WINDOW
    if mode == "EXTERNAL":
        return ExternalBrowserView(parent, show_dev_tools=show_dev_tools)
    if mode == "APP":
        from .app_browser.host import ChromiumAppView

        view_class = ChromiumAppView
    elif mode == "WEBVIEW":
        try:
            from .webview.host import EmbeddedWebView

            view_class = EmbeddedWebView
        except ImportError as error:
            from ..utils.imajnet_log import ImajnetLog

            ImajnetLog.error(f"WebView is unavailable: {error}")
            raise
    return view_class(parent, show_dev_tools=show_dev_tools)
