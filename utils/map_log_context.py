"""Collect map coordinates for error logs without invoking other loggers."""

import math

from qgis import utils as qgis_utils
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsProject,
)

from ..map.tile_map_scale_levels import TileMapScaleLevels


def _read(value):
    try:
        return value()
    except (
        AttributeError,
        RuntimeError,
        TypeError,
        ValueError,
        OverflowError,
        QgsCsException,
    ):
        return None


def _number(value):
    return value if math.isfinite(value) else str(value)


def map_log_context(canvas=None):
    if canvas is None:
        iface = getattr(qgis_utils, "iface", None)
        canvas = _read(lambda: iface.mapCanvas())
    if canvas is None:
        return {"mapContext": "unavailable"}

    crs = _read(lambda: canvas.mapSettings().destinationCrs())
    center = _read(lambda: canvas.center())

    def lon_lat():
        if crs is None or not crs.isValid() or center is None:
            return None
        point = QgsCoordinateTransform(
            crs, QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance()
        ).transform(center)
        if not (
            math.isfinite(point.x())
            and math.isfinite(point.y())
            and -90 <= point.y() <= 90
        ):
            return None
        return [point.x(), point.y()]

    def bounds():
        extent = canvas.extent()
        return [
            _number(value)
            for value in (
                extent.xMinimum(),
                extent.yMinimum(),
                extent.xMaximum(),
                extent.yMaximum(),
            )
        ]

    return {
        "sdkZoom": _read(lambda: TileMapScaleLevels().getZoomlevel(canvas)),
        "canvasCrs": _read(lambda: crs.authid() or crs.toWkt()),
        "canvasCenter": _read(lambda: [_number(center.x()), _number(center.y())]),
        "canvasExtent": _read(bounds),
        "centerLonLat": _read(lon_lat),
    }
