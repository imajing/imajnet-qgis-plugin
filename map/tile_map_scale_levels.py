"""Translate between SDK zoom levels and the QGIS canvas.

For EPSG:3857 (Web Mercator), use canvas meters per logical pixel directly.
For any other valid CRS, transform two adjacent pixels near the map center to
EPSG:3857 and use their distance as a local resolution estimate. This matches
Web Mercator zoom locally, not necessarily across the whole viewport.
If the CRS or transform is invalid, transformation fails, or the resulting
resolution is non-finite or non-positive, fall back to QGIS scale and the
canvas's actual output DPI. That fallback approximates ground resolution,
not Web Mercator resolution. If it is invalid too, return no zoom/do not zoom.
Reading and setting zoom use the same calculation.
"""

import math

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsProject,
)


class TileMapScaleLevels:
    earthRadius = 6378137  # Web Mercator radius in meters.
    tileSize = 256  # Logical pixels across the world at zoom 0.
    maxScalePerPixel = 2 * math.pi * earthRadius / tileSize

    def __init__(self, maxZoomlevel=31, minZoomlevel=0):
        self.maximum_zoom = maxZoomlevel
        self.minimum_zoom = minZoomlevel

    def _clamp(self, zoom):
        # OpenLayers view snaps to whole zoom levels. QGIS allows
        # arbitrary scales, so round the equivalent SDK zoom at this boundary.
        return int(
            max(self.minimum_zoom, min(self.maximum_zoom, math.floor(zoom + 0.5)))
        )

    @classmethod
    def _resolution(cls, canvas):
        try:
            resolution = cls._mercator_resolution(canvas)
            if math.isfinite(resolution) and resolution > 0:
                return resolution
        except QgsCsException:
            pass

        # A CRS may have no usable Web Mercator transform. Keep zoom usable
        # with an approximate ground resolution, using the canvas's actual DPI.
        dpi = canvas.mapSettings().outputDpi()
        scale = canvas.scale()
        if not math.isfinite(dpi) or dpi <= 0 or not math.isfinite(scale) or scale <= 0:
            return math.nan
        return scale * 0.0254 / dpi

    @staticmethod
    def _mercator_resolution(canvas):
        settings = canvas.mapSettings()
        if not settings.destinationCrs().isValid():
            return math.nan
        if settings.destinationCrs() == QgsCoordinateReferenceSystem("EPSG:3857"):
            return canvas.mapUnitsPerPixel()

        # Other projections may use degrees or local meters. Measure one logical
        # pixel near the center in Web Mercator, not in those map units.
        size = settings.outputSize()
        x, y = size.width() / 2, size.height() / 2
        to_map = settings.mapToPixel()
        transform = QgsCoordinateTransform(
            settings.destinationCrs(),
            QgsCoordinateReferenceSystem("EPSG:3857"),
            QgsProject.instance(),
        )
        if not transform.isValid():
            return math.nan
        start = transform.transform(to_map.toMapCoordinates(int(x), int(y)))
        end = transform.transform(to_map.toMapCoordinates(int(x) + 1, int(y)))
        return math.hypot(end.x() - start.x(), end.y() - start.y())

    def getZoomlevel(self, canvas):
        resolution = self._resolution(canvas)
        if not math.isfinite(resolution) or resolution <= 0:
            return None

        return self._clamp(math.log2(self.maxScalePerPixel / resolution))

    def setZoomlevel(self, canvas, zoom):
        # WebSocket calls bypass Qt slot argument conversion. URL/navigation
        # zoom values can arrive as strings.
        try:
            zoom = float(zoom)
        except (TypeError, ValueError, OverflowError):
            return

        if not math.isfinite(zoom):
            return

        resolution = self._resolution(canvas)
        if not math.isfinite(resolution) or resolution <= 0:
            return

        target = self.maxScalePerPixel / 2 ** self._clamp(zoom)
        canvas.zoomByFactor(target / resolution)
