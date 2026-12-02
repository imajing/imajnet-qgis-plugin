import math

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsLineString,
    QgsPoint,
    QgsPolygon,
    QgsVectorDataProvider,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import QObject, QTimer, pyqtSignal

from ..utils.crs_utils import transformed_geometry
from ..utils.imajnet_log import ImajnetLog
from ..utils.layer_utils import getProject
from .height_utils import height_defaults


class CreationManager(QObject):
    # Editability changed — webapp refreshes projected layers (editable flag).
    editabilityChanged = pyqtSignal()

    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        self._closed = True
        self._editableLayerSignals = {}
        self._lastEditableLayerIds = None
        self._editableLayersTimer = QTimer(self)
        self._editableLayersTimer.setSingleShot(True)
        self._editableLayersTimer.timeout.connect(self._emit_editability_changed)

    def start(self):
        if not self._closed:
            return

        self._closed = False
        self._lastEditableLayerIds = None
        project = getProject()
        project.layersAdded.connect(self._watch_editable_layers)
        project.layersWillBeRemoved.connect(self._unwatch_editable_layers)
        project.layersRemoved.connect(self._schedule_editable_layers)
        project.layerTreeRoot().layerOrderChanged.connect(
            self._schedule_editable_layers
        )
        project.cleared.connect(self._schedule_editable_layers)
        self._watch_editable_layers(list(project.mapLayers().values()))

    def stop(self):
        if self._closed:
            return

        self._closed = True
        project = getProject()
        project.layersAdded.disconnect(self._watch_editable_layers)
        project.layersWillBeRemoved.disconnect(self._unwatch_editable_layers)
        project.layersRemoved.disconnect(self._schedule_editable_layers)
        project.layerTreeRoot().layerOrderChanged.disconnect(
            self._schedule_editable_layers
        )
        project.cleared.disconnect(self._schedule_editable_layers)
        self._editableLayersTimer.stop()
        self._unwatch_editable_layers(list(self._editableLayerSignals))

    def _watch_editable_layers(self, layers):
        for layer in layers:
            if (
                not isinstance(layer, QgsVectorLayer)
                or layer.id() in self._editableLayerSignals
            ):
                continue

            signals = []

            for name in (
                "editingStarted",
                "editingStopped",
                "nameChanged",
                "readOnlyChanged",
                "supportsEditingChanged",
                "dataSourceChanged",
            ):
                signal = getattr(layer, name, None)
                if signal is not None:
                    signal.connect(self._schedule_editable_layers)
                    signals.append(signal)

            self._editableLayerSignals[layer.id()] = signals

        self._schedule_editable_layers()

    def _unwatch_editable_layers(self, layer_ids):
        for layer_id in layer_ids:
            for signal in self._editableLayerSignals.pop(layer_id, []):
                try:
                    signal.disconnect(self._schedule_editable_layers)
                except (RuntimeError, TypeError):
                    pass

    def _schedule_editable_layers(self, *_args):
        if not self._closed:
            # Combine signals from the same QGIS action into one update.
            self._editableLayersTimer.start(0)

    def _editable_layer_ids(self):
        return [
            layer.id()
            for layer in getProject().layerTreeRoot().layerOrder()
            if self._can_create_sdk_object(layer)
        ]

    def _emit_editability_changed(self):
        layer_ids = self._editable_layer_ids()
        if layer_ids != self._lastEditableLayerIds:
            self._lastEditableLayerIds = layer_ids
            self.editabilityChanged.emit()

    @staticmethod
    def _can_create_sdk_object(layer):
        # Only user layers already in edit mode can accept SDK objects.
        return (
            isinstance(layer, QgsVectorLayer)
            and layer.isValid()
            and not layer.customProperty("imajnet.sdkLayerId", "")
            and not layer.readOnly()
            and layer.isEditable()
            and layer.geometryType()
            in (
                Qgis.GeometryType.Point,
                Qgis.GeometryType.Line,
                Qgis.GeometryType.Polygon,
            )
            and layer.supportsEditing()
            and bool(
                layer.dataProvider().capabilities()
                & QgsVectorDataProvider.Capability.AddFeatures
            )
        )

    def create_object(self, feature, layerId, options):
        layer = getProject().mapLayer(layerId)
        # The layer may have changed since it appeared in the SDK layer selector.
        if not self._can_create_sdk_object(layer):
            raise ValueError("The selected QGIS layer cannot accept new features")

        expected = {
            "Point": Qgis.GeometryType.Point,
            "Line": Qgis.GeometryType.Line,
            "Polygon": Qgis.GeometryType.Polygon,
        }
        kind = feature.get("type")
        if kind not in expected or layer.geometryType() != expected[kind]:
            raise ValueError("Object geometry does not match the selected layer")

        coordinates = feature.get("geometry")
        minimum = {"Point": 1, "Line": 2, "Polygon": 3}[kind]
        if not isinstance(coordinates, list) or len(coordinates) < minimum:
            raise ValueError("Object has insufficient coordinates")

        points = []
        heights = []
        has_z = QgsWkbTypes.hasZ(layer.wkbType())
        for coordinate in coordinates:
            lon, lat = coordinate.get("lon"), coordinate.get("lat")
            height = coordinate.get("height", 0)
            if not isinstance(height, (int, float)) or not math.isfinite(height):
                raise ValueError("Invalid object height")

            heights.append(float(height))
            if not all(
                isinstance(value, (int, float)) and math.isfinite(value)
                for value in (lon, lat)
            ) or not (-180 <= lon <= 180 and -90 <= lat <= 90):
                raise ValueError("Invalid object coordinates")
            if has_z:
                # 3D layers store height directly on each geometry vertex.
                points.append(QgsPoint(lon, lat, height))
            else:
                points.append(QgsPoint(lon, lat))

        if kind == "Point":
            geometry = QgsGeometry(points[0])
        elif kind == "Line":
            geometry = QgsGeometry(QgsLineString(points))
        else:
            ring = QgsLineString(points)
            ring.close()

            if ring.numPoints() > len(heights):
                # The closing polygon vertex repeats the first height.
                heights.append(heights[0])

            polygon = QgsPolygon()
            polygon.setExteriorRing(ring)
            geometry = QgsGeometry(polygon)

        source_crs = QgsCoordinateReferenceSystem("EPSG:4979" if has_z else "EPSG:4326")
        target_crs = layer.crs3D() if has_z else layer.crs()
        transform_z = has_z and target_crs.hasVerticalAxis()
        # A 2D target CRS has no height reference to convert into.
        try:
            geometry = transformed_geometry(
                geometry,
                QgsCoordinateTransform(source_crs, target_crs, getProject()),
                transform_z=transform_z,
            )
        except QgsCsException as error:
            ImajnetLog.critical_throttled(
                "creation-transform",
                f"[Creation] [CRS] SDK creation rejected: {source_crs.authid()} -> {target_crs.authid()}: {error}",
            )
            raise ValueError(
                "Unable to transform object into the selected layer CRS"
            ) from error

        if (
            QgsWkbTypes.isMultiType(layer.wkbType())
            and not geometry.convertToMultiType()
        ):
            raise ValueError("Unable to convert object to multipart geometry")

        defaults = (
            {}
            if has_z
            else height_defaults(layer, heights, options.get("heightAttribute"))
        )
        # QGIS handles the form and unsaved feature.
        result = self.iface.vectorLayerTools().addFeature(layer, defaults, geometry)

        created = result[0] if isinstance(result, tuple) else result
        if created:
            layer.updateExtents()
            layer.triggerRepaint()

        return bool(created)
