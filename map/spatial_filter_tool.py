"""Draw a rectangle for the SDK clipboard spatial filter."""

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsProject,
    QgsRectangle,
)
from qgis.gui import QgsMapTool, QgsRubberBand
from qgis.PyQt import sip
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor

from ..utils.imajnet_log import ImajnetLog


class SpatialFilterTool(QgsMapTool):
    def __init__(self, canvas, notify):
        super().__init__(canvas)
        self._canvas = canvas
        self._notify = notify
        self._request_id = None
        self._previous_tool = None
        self._start = None
        self._band = QgsRubberBand(canvas, Qgis.GeometryType.Polygon)
        self._band.setColor(QColor(18, 102, 174, 80))
        self._band.setStrokeColor(QColor(18, 102, 174))
        self._band.setWidth(2)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def start(self, request_id):
        self.stop()
        self._request_id = request_id
        self._previous_tool = self._canvas.mapTool()
        self._canvas.setMapTool(self)

    def stop(self):
        self._request_id = None
        self._reset()
        previous = self._previous_tool
        self._previous_tool = None
        if self._canvas.mapTool() == self:
            if previous is not None and not sip.isdeleted(previous):
                self._canvas.setMapTool(previous)
            else:
                self._canvas.unsetMapTool(self)

    def close(self):
        self.stop()
        self._canvas.scene().removeItem(self._band)
        sip.delete(self._band)
        self.deleteLater()

    def _emit(self, event, **payload):
        if self._request_id is not None:
            self._notify(
                "qgis:spatial-polygon",
                {"requestId": self._request_id, "event": event, **payload},
            )

    def _reset(self):
        self._start = None
        self._band.reset(Qgis.GeometryType.Polygon)

    def _cancel(self):
        self._reset()
        self._emit("cancel")

    def canvasPressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            if self._start is None:
                self._emit("stop")
                self.stop()
            else:
                self._cancel()

        elif event.button() == Qt.MouseButton.LeftButton:
            self._start = self.toMapCoordinates(event.pos())
            self._start_pixel = event.pos()
            self._source_crs = self._canvas.mapSettings().destinationCrs()
            self._emit("start")

    def canvasMoveEvent(self, event):
        if self._start is not None:
            rectangle = QgsRectangle(self._start, self.toMapCoordinates(event.pos()))
            self._band.setToGeometry(QgsGeometry.fromRect(rectangle), None)

    def canvasReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._start is None:
            return

        rectangle = QgsRectangle(self._start, self.toMapCoordinates(event.pos()))
        moved = (event.pos() - self._start_pixel).manhattanLength()
        self._reset()
        if moved < 3 or rectangle.isEmpty():
            return

        geometry = QgsGeometry.fromRect(rectangle)
        try:
            geometry.transform(
                QgsCoordinateTransform(
                    self._source_crs,
                    QgsCoordinateReferenceSystem("EPSG:4326"),
                    QgsProject.instance(),
                )
            )
        except QgsCsException as error:
            ImajnetLog.error(f"Unable to transform spatial filter: {error}")
            self._emit("cancel")
            return

        self._emit("result", wkt=geometry.asWkt())

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()
        else:
            super().keyPressEvent(event)

    def deactivate(self):
        self._reset()
        self._emit("cancel")
        super().deactivate()
