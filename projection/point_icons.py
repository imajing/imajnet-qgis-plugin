"""Export QGIS marker symbols as stable data-URL icons for the SDK."""

import base64
import math

from qgis.core import QgsSymbolLayerUtils
from qgis.PyQt.QtCore import QBuffer, QIODevice, QSize, Qt
from qgis.PyQt.QtGui import QPainter, QPixmap

_ICON_CACHE = {}
_ICON_SIZE = QSize(128, 128)
_ICON_PADDING = 2


def _crop_opaque(pixmap, pad=2):
    image = pixmap.toImage()
    width, height = image.width(), image.height()
    min_x, min_y, max_x, max_y = width, height, -1, -1
    for y in range(height):
        for x in range(width):
            if image.pixelColor(x, y).alpha() <= 8:
                continue
            min_x, min_y = min(min_x, x), min(min_y, y)
            max_x, max_y = max(max_x, x), max(max_y, y)
    if max_x < min_x:
        return pixmap
    min_x = max(0, min_x - pad)
    min_y = max(0, min_y - pad)
    max_x = min(width - 1, max_x + pad)
    max_y = min(height - 1, max_y + pad)
    return QPixmap.fromImage(
        image.copy(min_x, min_y, max_x - min_x + 1, max_y - min_y + 1)
    )


def point_icon_data_url(symbols, context):
    expression_context = context.expressionContext()
    if len(symbols) == 1:
        pixmap = QgsSymbolLayerUtils.symbolPreviewPixmap(
            symbols[0], _ICON_SIZE, _ICON_PADDING, None, False, expression_context
        )
    else:
        pixmap = QPixmap(_ICON_SIZE)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        try:
            for symbol in symbols:
                preview = QgsSymbolLayerUtils.symbolPreviewPixmap(
                    symbol, _ICON_SIZE, _ICON_PADDING, None, False, expression_context
                )
                painter.drawPixmap(0, 0, preview)
        finally:
            painter.end()

    pixmap = _crop_opaque(pixmap)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    pixmap.save(buffer, "PNG")
    raw = bytes(buffer.data())
    buffer.close()

    cached = _ICON_CACHE.get(raw)
    if cached is not None:
        return cached
    data_url = f"data:image/png;base64,{base64.b64encode(raw).decode('ascii')}"
    _ICON_CACHE[raw] = data_url
    return data_url


def point_radius(symbol, context):
    try:
        size = context.convertToPainterUnits(symbol.size(), symbol.sizeUnit())
        if math.isfinite(size) and size > 0:
            return max(12, size / 2)
    except (AttributeError, TypeError, ValueError, RuntimeError):
        pass
    return 24
