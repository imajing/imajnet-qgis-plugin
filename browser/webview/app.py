import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app_scheme import register_app_scheme
from cookie_store import create_browser_cookie_sync_class
from imajnet_config import APP_URL
from parent_process import watch_parent_process
from socket_client import create_cookie_socket_class
from window import create_preview_window_class

APP_DIRECTORY = os.path.dirname(os.path.abspath(__file__))
_GPU_FLAGS_TO_DROP = {
    "--disable-gpu",
    "--disable-gpu-compositing",
    "--disable-webgl",
    "--disable-webgl2",
}


def _prepare_chromium_flags():
    key = "QTWEBENGINE_CHROMIUM_FLAGS"
    kept = [
        part
        for part in os.environ.get(key, "").split()
        if part not in _GPU_FLAGS_TO_DROP
    ]
    if "--ignore-gpu-blocklist" not in kept:
        kept.append("--ignore-gpu-blocklist")
    os.environ[key] = " ".join(kept)
    if os.environ.get("LIBGL_ALWAYS_SOFTWARE"):
        os.environ.pop("LIBGL_ALWAYS_SOFTWARE", None)
    if os.environ.get("QT_OPENGL", "").lower() == "software":
        os.environ.pop("QT_OPENGL", None)


def _load_qt_modules(*names):
    errors = []
    for package in ("PyQt6", "PySide6"):
        try:
            return tuple(
                __import__(f"{package}.{name}", fromlist=[name]) for name in names
            )
        except ImportError as exc:
            errors.append(f"{package}: {exc}")

    raise ImportError(
        "Imajnet view needs Qt WebEngine Python bindings. "
        "On OSGeo4W/QGIS Windows install package python3-pyqt6-webengine "
        "(Advanced Install). Do not pip-install PyQt6-WebEngine into QGIS. "
        "Tried: " + "; ".join(errors)
    )


def _separate_taskbar_app():
    if os.name != "nt":
        return
    import ctypes

    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("imajnet.qgis.view")


def _show_on_taskbar(window):
    if os.name != "nt":
        return

    import ctypes

    hwnd = int(window.winId())
    user32 = ctypes.windll.user32
    pointer = ctypes.sizeof(ctypes.c_void_p) == 8
    get_long = user32.GetWindowLongPtrW if pointer else user32.GetWindowLongW
    set_long = user32.SetWindowLongPtrW if pointer else user32.SetWindowLongW
    get_long.restype = ctypes.c_ssize_t
    set_long.restype = ctypes.c_ssize_t
    style = get_long(hwnd, -20)
    set_long(hwnd, -20, (style | 0x00040000) & ~0x00000080)
    set_long(hwnd, -8, 0)
    user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0027)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--socket-url", required=True)
    parser.add_argument("--profile-settings")
    parser.add_argument("--parent-pid", type=int, default=None)
    parser.add_argument("--show-devtools", action="store_true")
    parser.add_argument("--credential-token", default="")
    parser.add_argument("--vite-proxy", action="store_true")
    args = parser.parse_args()

    if args.parent_pid is not None and args.parent_pid <= 0:
        parser.error("--parent-pid must be positive")

    _prepare_chromium_flags()
    _separate_taskbar_app()
    QtCore, QtGui, QtNetwork, QtWidgets, QtWebSockets = _load_qt_modules(
        "QtCore", "QtGui", "QtNetwork", "QtWidgets", "QtWebSockets"
    )
    QtWebEngineCore, QtWebEngineWidgets = _load_qt_modules(
        "QtWebEngineCore", "QtWebEngineWidgets"
    )
    (QtWebChannel,) = _load_qt_modules("QtWebChannel")
    args.webapp_directory = None
    if args.vite_proxy or QtCore.QUrl(args.url).isLocalFile():
        args.webapp_directory = str(Path(QtCore.QUrl(args.url).toLocalFile()).parent)
        register_app_scheme(QtWebEngineCore)
        args.url = APP_URL

    QtCore.QCoreApplication.setAttribute(
        QtCore.Qt.ApplicationAttribute.AA_ShareOpenGLContexts
    )
    application = QtWidgets.QApplication([sys.argv[0]])
    application.setApplicationName("imajnet-webview")
    application.setOrganizationName("imajnet")
    # Closing a window must not bypass persistent-profile destruction.
    application.setQuitOnLastWindowClosed(False)

    CookieSocket = create_cookie_socket_class(QtCore, QtNetwork, QtWebSockets, args)
    BrowserCookieSync = create_browser_cookie_sync_class(QtCore)
    PreviewWindow = create_preview_window_class(
        QtCore,
        QtWidgets,
        QtWebEngineCore,
        QtWebEngineWidgets,
        QtWebChannel,
        args,
        application,
        CookieSocket,
        BrowserCookieSync,
        QtNetwork,
        QtGui,
    )

    icon_path = os.path.normpath(
        os.path.join(APP_DIRECTORY, "..", "..", "resources", "img", "ImajnetLogo.svg")
    )
    icon = QtGui.QIcon(icon_path) if os.path.isfile(icon_path) else QtGui.QIcon()
    application.setWindowIcon(icon)
    window = PreviewWindow()
    window.setWindowIcon(icon)
    try:
        watch_parent_process(
            QtCore, application, args.parent_pid, window._close_without_host
        )
    except OSError as error:
        print(f"Unable to monitor QGIS process: {error}", flush=True)

    window.show()
    _show_on_taskbar(window)

    if args.show_devtools:
        QtCore.QTimer.singleShot(0, window._show_devtools)

    sys.exit(application.exec())


if __name__ == "__main__":
    main()
