"""Save and restore the chromium app-mode window within the available screens."""

import json

from qgis.core import QgsSettings
from qgis.PyQt import QtCore
from qgis.PyQt.QtGui import QGuiApplication

from ...imajnet_config import APP_BROWSER_INITIAL_SIZE

LAYOUT_SETTING = "imajnet/appBrowser/layout"


def load_window_bounds(setting_key=LAYOUT_SETTING):
    raw = QgsSettings().value(setting_key, "", type=str)
    try:
        bounds = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return bounds if isinstance(bounds, dict) else {}


def restore_window_bounds(bounds):
    if not bounds:
        return {}

    screens = QGuiApplication.screens()
    if not screens:
        return bounds

    width = max(1, int(bounds.get("width", APP_BROWSER_INITIAL_SIZE[0])))
    height = max(1, int(bounds.get("height", APP_BROWSER_INITIAL_SIZE[1])))
    has_position = "left" in bounds and "top" in bounds
    saved_rect = QtCore.QRect(
        int(bounds.get("left", 0)),
        int(bounds.get("top", 0)),
        width,
        height,
    )

    screen = None
    if has_position:
        screen = max(
            screens,
            key=lambda item: (
                saved_rect.intersected(item.availableGeometry()).width()
                * saved_rect.intersected(item.availableGeometry()).height()
            ),
        )
        if not saved_rect.intersects(screen.availableGeometry()):
            screen = None

    if screen is None:
        screen = QGuiApplication.primaryScreen() or screens[0]

    available = screen.availableGeometry()
    width = min(width, available.width())
    height = min(height, available.height())
    restored = dict(bounds)
    restored["width"] = width
    restored["height"] = height

    if has_position and saved_rect.intersects(available):
        restored["left"] = min(
            max(saved_rect.left(), available.left()),
            available.right() - width + 1,
        )
        restored["top"] = min(
            max(saved_rect.top(), available.top()),
            available.bottom() - height + 1,
        )
    else:
        restored["left"] = available.left() + (available.width() - width) // 2
        restored["top"] = available.top() + (available.height() - height) // 2

    return restored


def save_window_bounds(bounds, previous=None, *, setting_key=LAYOUT_SETTING):
    allowed = {
        key: bounds[key]
        for key in ("left", "top", "width", "height", "windowState")
        if key in bounds
    }
    if allowed != previous:
        settings = QgsSettings()
        settings.setValue(setting_key, json.dumps(allowed))
        settings.sync()
    return allowed
