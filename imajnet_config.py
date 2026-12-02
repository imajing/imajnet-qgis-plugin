"""Config file for the Imajnet Plugin"""

# True for local Vite; packaging rewrites this to False.
IMAJNET_USE_VITE_PROXY = True
# Skip logout on plugin/QGIS close when using Vite.
# False allows same behavior as prod/artifact.
VITE_KEEP_SESSION = True
VITE_URL = "http://localhost:3000"
VITE_PROXY_TIMEOUT_MS = 30000

# WEBVIEW: standalone Qt WebEngine process.
# EXTERNAL: system default browser without lifecycle ownership.
# APP: managed Chromium external app served from APP_BROWSER_URL.
IMAJNET_SDK_WINDOW = "APP"

# Maximum wait for logout before closing the app browser or WebView.
BROWSER_LOGOUT_TIMEOUT_MS = 5000

SOCKET_HOST = "127.0.0.1"
SOCKET_PORT = 8765
SOCKET_URL = f"ws://{SOCKET_HOST}:{SOCKET_PORT}"
MAX_SOCKET_MESSAGE_SIZE = 64 * 1024 * 1024  # 64 MB

# How the "file://" URL is aliased for both local and build on Webview.
APP_SCHEME = "imajnet-plugin"
APP_HOST = "qgis"
APP_URL = f"{APP_SCHEME}://{APP_HOST}/index.html"

# Default webview size before user interaction.
WEBVIEW_INITIAL_SIZE = (1024, 768)
# Close the separate WebView if its launching QGIS process exits or crashes.
WEBVIEW_CLOSE_ON_QGIS_EXIT = True

# Local server address for the external Chromium in app mode.
APP_BROWSER_HOST = "127.0.0.1"
APP_BROWSER_PORT = 8766
APP_BROWSER_URL = f"http://{APP_BROWSER_HOST}:{APP_BROWSER_PORT}/"

# If specified will use the browser from that path. Biggest priority
APP_BROWSER_EXECUTABLE = ""
APP_BROWSER_PREFERENCE = ("chrome", "chromium", "edge", "vivaldi", "brave")
# Seconds allowed for each browser attempt to expose a usable DevTools endpoint.
APP_BROWSER_STARTUP_TIMEOUT_SECONDS = 15
APP_BROWSER_INITIAL_SIZE = WEBVIEW_INITIAL_SIZE
APP_BROWSER_START_MAXIMIZED = False
APP_BROWSER_EXTRA_FLAGS = ()
# True: reuse the profile in the QGIS settings directory, retaining cookies, local storage, preferences, and caches.
# False: create a temporary profile and delete it during shutdown.
APP_BROWSER_PERSIST_PROFILE = True

# Used for the credential save & restore mechanism on Webview.
SSO_LOGIN_URL = "https://testsso.imajnet.net/sso/login"
