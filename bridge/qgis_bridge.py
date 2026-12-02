import base64
import json
import math
from functools import partial

from qgis.core import (
    Qgis,
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsPointXY,
)
from qgis.gui import QgsHighlight
from qgis.PyQt import sip
from qgis.PyQt.QtCore import (
    QSettings,
    Qt,
    pyqtSlot,
)
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QWidget

from ..creation.creation_manager import CreationManager
from ..lifecycle_manager import LifecycleManager
from ..map.layer_manager import LayerManager
from ..map.spatial_filter_tool import SpatialFilterTool
from ..map.tile_map_scale_levels import TileMapScaleLevels
from ..projection.projection_manager import (
    clip_geometry_to_rect,
    projected_features,
    projected_layers,
)
from ..qgis_imajnet_plugin_version import QgisImajnetPluginVersion
from ..utils.crs_utils import transformed_bounds, transformed_point
from ..utils.imajnet_log import ImajnetLog
from ..utils.imajnet_utils import ImajnetUtils
from ..utils.layer_utils import (
    getFeatureFromLayer,
    getProject,
    isLayerReadable,
)
from ..utils.report_metadata import additional_metadata
from .export_download import select_export_layers
from .file_download import FileDownloader, image_download_name


class PyImajnet(QWidget):
    def __init__(self, view, plugin, iface, manager):
        super().__init__()
        self._view = view
        self._tileMapScaleLevels = TileMapScaleLevels()
        self.iface = iface
        self._plugin = plugin
        self.networkAccessManager = manager
        self.downloadManager = FileDownloader(manager, iface, iface.mainWindow())
        self.layerManager = LayerManager(self, self.iface)
        self.creationManager = CreationManager(self.iface, self)
        self._project_loading_layers = None
        self.lifecycleManager = LifecycleManager(self, view, plugin, self.iface)
        self._spatial_filter_tool = SpatialFilterTool(
            iface.mapCanvas(), self.lifecycleManager._emit_socket_event
        )
        self._feature_highlight = None
        self._feature_highlight_key = None
        self._feature_forms = {}

    @pyqtSlot(str)
    def requestSpatialPolygon(self, request_id):
        self._spatial_filter_tool.start(request_id)

    @pyqtSlot()
    def cancelSpatialPolygon(self):
        self._spatial_filter_tool.stop()

    @pyqtSlot(str)
    def downloadExport(self, url):
        self.downloadManager.download(
            url, on_saved=partial(select_export_layers, self.iface)
        )

    @pyqtSlot(str)
    @pyqtSlot(str, str)
    def downloadFile(self, url, suggested_name=None):
        self.downloadManager.download(url, image_download_name(url, suggested_name))

    @pyqtSlot(str, str, result=bool)
    def saveBlobDownload(self, suggested_name, encoded_data):
        return self.downloadManager.save_data(
            suggested_name, base64.b64decode(encoded_data, validate=True)
        )

    @pyqtSlot("QVariantMap", "QVariant", result=str)
    def centerMapToPosition(self, position, onlyIfNotVisible):
        lon, lat = position.get("lon"), position.get("lat")
        if not (
            all(
                isinstance(value, (int, float)) and math.isfinite(value)
                for value in (lon, lat)
            )
            and -90 <= lat <= 90
        ):
            ImajnetLog.critical_throttled(
                "center-invalid-position",
                "[Map Center] [CRS] SDK map centering skipped: invalid longitude/latitude",
            )
            return

        mapCanvas = self.iface.mapCanvas()
        canvas_crs = mapCanvas.mapSettings().destinationCrs()
        if not canvas_crs.isValid():
            ImajnetLog.critical_throttled(
                "center-invalid-crs",
                "[Map Center] [CRS] SDK map centering skipped: invalid canvas CRS",
            )
            return

        try:
            center = transformed_point(
                QgsPointXY(lon, lat),
                QgsCoordinateTransform(
                    ImajnetUtils.imajnetProj, canvas_crs, getProject()
                ),
            )
        except QgsCsException as error:
            ImajnetLog.critical_throttled(
                "center-transform",
                f"[Map Center] [CRS] SDK map centering skipped: EPSG:4326 -> {canvas_crs.authid()}: {error}",
            )
            return

        if (onlyIfNotVisible is False) or not (mapCanvas.extent().contains(center)):
            mapCanvas.setCenter(center)
            ImajnetLog.debug(
                f"[Map Center] Map center applied: [{lon}, {lat}], onlyIfNotVisible: {onlyIfNotVisible}"
            )

            if self.layerManager._imajnetTilesLayer is not None:
                self.layerManager._imajnetTilesLayer.triggerRepaint()

    @pyqtSlot(result="QVariant")
    def getMapCenter(self):
        mapCanvas = self.iface.mapCanvas()
        center = ImajnetUtils.transformQgisMapCoordToImajnetCoord(
            mapCanvas, mapCanvas.center(), operation="Map Center"
        )

        return json.loads(center) if center is not None else None

    @pyqtSlot("QVariantMap", result=bool)
    def addSdkMapLayer(self, descriptor):
        source = descriptor.get("source") or {}
        source_kind = source.get("kind") or "<missing>"

        if source_kind in (
            "wms",
            "mvt",
        ) and self.layerManager.queue_authenticated_sdk_layer(descriptor):
            return True

        return self.layerManager.add_sdk_layer(descriptor) is not None

    @pyqtSlot(str)
    def removeSdkMapLayer(self, layer_id):
        self.layerManager.remove_sdk_layer(layer_id)

    @pyqtSlot("QVariantMap", result=bool)
    def updateSdkMapLayer(self, descriptor):
        return self.layerManager.update_sdk_map_layer(descriptor)

    @pyqtSlot(str, result=bool)
    def refreshSdkMapLayer(self, layer_id):
        return self.layerManager.refresh_sdk_map_layer(layer_id)

    @pyqtSlot(str, bool, str, result=bool)
    def setSdkMapLayerVisibility(self, layer_id, visible, reason="state"):
        return self.layerManager.set_sdk_layer_visibility(
            layer_id, visible, reason=reason
        )

    @pyqtSlot(str, "QVariantMap")
    def setSdkMapLayerFeatures(self, layer_id, geojson):
        self.layerManager.set_sdk_layer_features(layer_id, geojson)

    @pyqtSlot(result="QVariant")
    def getSdkMapViewExtent(self):
        return self.layerManager.sdk_view_extent()

    @pyqtSlot(result="QVariantList")
    def getSdkMapViewSize(self):
        return self.layerManager.sdk_view_size()

    @pyqtSlot("QVariantList", "QVariantMap")
    def fitSdkMapExtent(self, extent_wgs84, options):
        self.layerManager.fit_sdk_map_extent(extent_wgs84, options)

    @pyqtSlot("QVariantList")
    def setSdkLocalOverlays(self, parts):
        self.layerManager.set_sdk_local_overlays(parts)

    @pyqtSlot(result=float)
    def getCurrentZoomLevel(self):
        zoom = self._tileMapScaleLevels.getZoomlevel(self.iface.mapCanvas())
        return zoom

    @pyqtSlot(float)
    def setMapZoomLevel(self, zoomLevel):
        self._tileMapScaleLevels.setZoomlevel(self.iface.mapCanvas(), zoomLevel)

    @pyqtSlot("QVariantMap")
    def onFeatureClick(self, featureWrapper):
        feature = getFeatureFromLayer(
            featureWrapper["layer"],
            ImajnetUtils.valueAsFloat(featureWrapper["feature"]),
        )

        if feature is None:
            return
        layer = getProject().mapLayer(featureWrapper["layer"])
        if layer is None or not isLayerReadable(layer):
            return

        key = (layer.id(), int(feature.id()))
        dialog = self._feature_forms.get(key)
        if dialog is not None and not sip.isdeleted(dialog):
            self._present_feature_form(dialog)
            return
        if dialog is not None:
            self._feature_forms.pop(key, None)

        dialog = self.iface.getFeatureForm(layer, feature)
        if dialog is None:
            return

        dialog.setObjectName(f"featureactiondlg:{layer.id()}:{int(feature.id())}")
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        self._feature_forms[key] = dialog

        def _on_finished(_result=None, form_key=key, form=dialog):
            if self._feature_forms.get(form_key) is form:
                self._feature_forms.pop(form_key, None)

        dialog.finished.connect(_on_finished)
        self._present_feature_form(dialog)

    def _present_feature_form(self, dialog):
        if dialog.isVisible():
            dialog.raise_()
            dialog.activateWindow()
            return

        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        dialog.show()

    def _clear_feature_highlight(self):
        highlight = self._feature_highlight
        self._feature_highlight = None
        self._feature_highlight_key = None
        if highlight is None:
            return
        try:
            if sip.isdeleted(highlight):
                return
            highlight.hide()
            scene = self.iface.mapCanvas().scene()
            if scene is not None:
                scene.removeItem(highlight)
        except RuntimeError:
            pass

    def _highlight_vector_feature(self, layer, feature_id):
        key = (layer.id(), int(feature_id))
        existing = self._feature_highlight
        if (
            self._feature_highlight_key == key
            and existing is not None
            and not sip.isdeleted(existing)
        ):
            return

        canvas = self.iface.mapCanvas()
        project = getProject()
        map_crs = canvas.mapSettings().destinationCrs()
        view_extent = canvas.extent()
        area = transformed_bounds(
            view_extent.center(),
            view_extent,
            QgsCoordinateTransform(map_crs, layer.crs(), project),
            failure_context=(
                "highlight-bounds-skipped",
                "Highlight",
                "Feature highlight cleared",
            ),
        )
        if area is None:
            self._clear_feature_highlight()
            return

        _, view_in_layer = area
        view_key = (
            view_extent.xMinimum(),
            view_extent.yMinimum(),
            view_extent.xMaximum(),
            view_extent.yMaximum(),
        )
        cache = getattr(self, "_highlight_geom_cache", None)
        if cache is None:
            cache = {}
            self._highlight_geom_cache = cache
        cached = cache.get(key)
        if cached is not None and cached[0] == view_key:
            clipped = cached[1]
        else:
            feature = layer.getFeature(int(feature_id))
            if feature is None or not feature.isValid():
                self._clear_feature_highlight()
                return
            geometry = feature.geometry()
            if geometry is None or geometry.isEmpty():
                self._clear_feature_highlight()
                return
            clipped = clip_geometry_to_rect(geometry, view_in_layer)
            if clipped.isEmpty():
                self._clear_feature_highlight()
                return
            cache[key] = (view_key, QgsGeometry(clipped))
            if len(cache) > 64:
                cache.pop(next(iter(cache)))

        self._clear_feature_highlight()
        highlight = QgsHighlight(canvas, clipped, layer)
        color = canvas.mapSettings().selectionColor()
        if not color.isValid():
            color = QColor(0, 0, 255, 255)
        highlight.setColor(color)
        fill = QColor(color)
        fill.setAlpha(64)
        highlight.setFillColor(fill)
        highlight.setWidth(3)
        highlight.setAcceptHoverEvents(False)
        highlight.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        highlight.setEnabled(False)
        highlight.show()
        self._feature_highlight = highlight
        self._feature_highlight_key = key

    @pyqtSlot("QVariantMap")
    def highlightFeature(self, featureWrapper):
        ImajnetLog.info(f"highlightFeature - {featureWrapper}")
        layerName = featureWrapper["layer"]

        layer = getProject().mapLayer(ImajnetUtils.valueAsString(layerName))
        if layer is None:
            return
        self._highlight_vector_feature(layer, featureWrapper["feature"])

    @pyqtSlot("QVariantMap")
    def unHighlightFeature(self, featureWrapper):
        ImajnetLog.info(f"unHighlightFeature - {featureWrapper}")
        self._clear_feature_highlight()

    @pyqtSlot(result="QVariantMap")
    def loadSettings(self):
        ImajnetLog.debug("loadSettings")
        s = QSettings()
        proj = getProject()

        settings = {}

        settings["imajnetLoginSettings"] = proj.readEntry(
            "imajnet",
            "imajnetLoginSettings",
            s.value("imajnet/imajnetLoginSettings", "{}"),
        )[0]
        settings["imajnetProjectSettings"] = proj.readEntry(
            "imajnet", "imajnetProjectSettings", "{}"
        )[0]
        settings["imajnetGlobalSettings"] = s.value(
            "imajnet/imajnetGlobalSettings", "{}"
        )

        return settings

    @pyqtSlot("QString", "QString", "QString")
    def saveSettings(
        self, imajnetLoginSettings, imajnetProjectSettings, imajnetGlobalSettings
    ):
        s = QSettings()
        proj = getProject()

        if imajnetLoginSettings is not None and len(imajnetLoginSettings) > 2:
            proj.writeEntry("imajnet", "imajnetLoginSettings", imajnetLoginSettings)
            s.setValue("imajnet/imajnetLoginSettings", imajnetLoginSettings)

        # todo: write them separately (also read)
        if imajnetProjectSettings is not None and len(imajnetProjectSettings) > 2:
            proj.writeEntry("imajnet", "imajnetProjectSettings", imajnetProjectSettings)

        # todo: write them separately (also read)
        if imajnetGlobalSettings is not None and len(imajnetGlobalSettings) > 2:
            s.setValue("imajnet/imajnetGlobalSettings", imajnetGlobalSettings)

    @pyqtSlot(result=str)
    def getLocale(self):
        return QSettings().value("locale/userLocale")[0:2]

    def _sync_qgis_locale(self):
        settings = QSettings()
        locale = self.getLocale()
        previous = settings.value("imajnet/lastSdkQgisLocale", "", type=str)
        settings.setValue("imajnet/lastSdkQgisLocale", locale)
        if previous and previous != locale:
            self._socket_bridge.emit("qgis:locale-changed", locale)

    @pyqtSlot("QVariantMap", "QString", "QVariantMap", result=bool)
    def createSdkObject(self, feature, layerId, options):
        return self.creationManager.create_object(feature, layerId, options)

    @pyqtSlot(result="QVariantList")
    def getProjectedLayers(self):
        if self._project_loading_layers is not None:
            return self._project_loading_layers
        return projected_layers()

    @pyqtSlot("QVariantMap", "QVariantList", result="QVariantList")
    def getProjectedFeatures(self, context, layers):
        self._projected_layer_ids = {
            layer["id"] for layer in layers if layer.get("project") is not False
        }
        features = projected_features(
            context, layers, self.iface.mapCanvas().mapSettings()
        )
        # IDs only: resolve layers from the current project during map hit testing.
        self._projected_feature_ids = {}

        for feature in features:
            layer_id, fid, _part = json.loads(feature["id"])
            self._projected_feature_ids.setdefault(layer_id, {}).setdefault(
                fid, []
            ).append(feature["id"])

        return features

        # except:
        #   ImajnetLog.error("Unable to add geometry to layer: {}, {}".format(jsLayer,sys.exc_info()[0]))
        #   return False

    @pyqtSlot()
    @pyqtSlot(bool)
    def onImajnetDeactivated(self, logout=True):
        self._clear_feature_highlight()
        self.cancelSpatialPolygon()
        self.layerManager.set_sdk_login_ready(False)
        self._socket_bridge.set_authenticated(False, clear_session=logout)
        self._plugin.disableImajnetActions()

    @pyqtSlot(str)
    def setBrowserLogoutUrl(self, url):
        view = self._plugin.dockwidget.m_view
        setter = getattr(view, "set_logout_url", None)
        if setter is not None:
            setter(url)

    @pyqtSlot()
    def onImajnetActivated(self):
        self._socket_bridge.set_authenticated(True)
        self._sync_qgis_locale()
        self.layerManager.set_sdk_login_ready(True)
        self._plugin.enableImajnetActions()

    @pyqtSlot(bool)
    def setObjectLabelsVisible(self, visible):
        self.layerManager.set_object_labels_visible(bool(visible))

    @pyqtSlot("QVariantMap")
    def imajnetLoginSuccess(self, user):
        if "imajnet-" in user["role"]["name"]:
            self._plugin.enableAdvancedFeatures()
        else:
            self._plugin.disableAdvancedFeatures()

    @pyqtSlot(int, str)
    def log(self, level, msg):
        # methods = ['debug','log','trace','info','warn','error']
        if 0 == level:
            ImajnetLog.debug(f"JS-LOG: {msg}")
        else:
            if 1 == level or 2 == level or 3 == level:
                ImajnetLog.info(f"JS-LOG: {msg}")
            else:
                if 4 == level:
                    ImajnetLog.warning(f"JS-LOG: {msg}")
                else:
                    ImajnetLog.error(f"JS-LOG: {msg}")

    @pyqtSlot(result=str)
    def version(self):
        return f"QGIS ({QgisImajnetPluginVersion.version}) {Qgis.QGIS_VERSION}"

    @pyqtSlot(result="QVariantMap")
    def getAdditionalMetadata(self):
        return additional_metadata(self._plugin, self._view)
