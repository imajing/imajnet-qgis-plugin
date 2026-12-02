import base64
import binascii
import hashlib
import json
import math
import re
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from qgis.core import (
    Qgis,
    QgsCategorizedSymbolRenderer,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsDataSourceUri,
    QgsEditorWidgetSetup,
    QgsFeature,
    QgsField,
    QgsFillSymbol,
    QgsGeometry,
    QgsLineSymbol,
    QgsMapLayerLegend,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsPointXY,
    QgsProjectDirtyBlocker,
    QgsRasterLayer,
    QgsRectangle,
    QgsRendererCategory,
    QgsSingleSymbolRenderer,
    QgsTextBackgroundSettings,
    QgsTextFormat,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
    QgsVectorTileLayer,
)
from qgis.gui import QgsMapCanvasItem, QgsRubberBand, QgsVertexMarker
from qgis.PyQt import sip
from qgis.PyQt.QtCore import (
    QObject,
    QRectF,
    QSizeF,
    Qt,
    QTimer,
    QVariant,
)
from qgis.PyQt.QtGui import QColor, QFont, QImage, QTransform

from ..layer_tree.sdk_layer_tree_sync import SdkLayerTreeSyncMixin
from ..layer_tree.survey_legend import SurveyLegend
from ..layer_tree.toc_facade import (
    FACADE_SURVEYS,
    TocFacadeController,
    facade_for_sdk_layer_id,
    hide_private_layers_in_toc,
    set_layer_flags,
    set_layer_private,
)
from ..utils.crs_utils import transformed_bounds, transformed_geometry
from ..utils.imajnet_log import ImajnetLog
from ..utils.layer_utils import getProject
from .mvt_tile_proxy import MvtTileProxy
from .sdk_vector_tiles import create_vector_tile_layer
from .tile_map_scale_levels import TileMapScaleLevels


class _SdkImageOverlay(QgsMapCanvasItem):
    def __init__(self, canvas, point, image, size, anchor, rotate_with_view=False):
        super().__init__(canvas)
        self._canvas = canvas
        self._point = point
        self._image = image
        self._width = float(size[0])
        self._height = float(size[1])
        self._anchor_x = float(anchor[0])
        self._anchor_y = float(anchor[1])
        self._rotate_with_view = bool(rotate_with_view)
        self.updatePosition()

    def updatePosition(self):
        self.prepareGeometryChange()
        self.setPos(self.toCanvasCoordinates(self._point))

    def boundingRect(self):
        rect = QRectF(-self._anchor_x, -self._anchor_y, self._width, self._height)
        if not self._rotate_with_view:
            return rect
        return QTransform().rotate(self._canvas.rotation()).mapRect(rect)

    def paint(self, painter, _option, _widget=None):
        rect = QRectF(-self._anchor_x, -self._anchor_y, self._width, self._height)
        painter.save()
        if self._rotate_with_view:
            painter.rotate(self._canvas.rotation())
        painter.drawImage(rect, self._image)
        painter.restore()


class LayerManager(SdkLayerTreeSyncMixin, QObject):
    IMAJNET_WMS_LAYER_ID = "surveys"
    IMAJNET_WMS_CRS = "EPSG:3857"

    def _release_dirty_blocker_later(self, blocker):
        self._pending_dirty_blockers.append(blocker)

        def release():
            try:
                self._pending_dirty_blockers.remove(blocker)
            except ValueError:
                pass

        # QGIS finalizes layer-tree node changes from a queued callback.
        # Keep the native blocker alive for that single event-loop turn.
        QTimer.singleShot(0, release)

    def __init__(self, pyImajnet, iface):
        super().__init__()
        self._imajnetTilesLayer = None
        self._sdkLayers = {}
        self._sdkLayerDescriptors = {}
        self._pendingAuthenticatedLayers = {}
        self._sdkCookieSyncRequired = False
        self._sdkCookieReady = True
        self._sdkLoginReady = False
        self._sdkShutdownPending = False
        self._sdkLocalOverlayItems = []
        self._mvt_proxy = None
        self._sdk_structure_guard = False
        self._sdkLayerVisibility = {}
        self._object_labels_visible = False
        self._render_order_connected = False
        self._render_order_guard = False
        self._pending_dirty_blockers = []
        self._projectSaveLayers = []
        self._sdkTreeSnapshot = []
        self._sdkRestoredFacades = set()
        self.identify_handler = None
        self._PyImajnet = pyImajnet
        self.iface = iface
        self._toc_facades = TocFacadeController(self, iface)
        self._remove_stale_sdk_layers()
        self.initialize_sdk_tree_layout()
        canvas = self.iface.mapCanvas()
        canvas.extentsChanged.connect(self._update_mvt_cache_view)
        canvas.destinationCrsChanged.connect(self._update_mvt_cache_view)
        canvas.renderStarting.connect(self._update_mvt_cache_view)
        canvas.rotationChanged.connect(self._update_sdk_local_overlay_positions)

    def _ensure_mvt_proxy(self):
        if self._mvt_proxy is not None:
            return self._mvt_proxy
        bridge = getattr(self._PyImajnet, "_socket_bridge", None)
        request_mvt_tile = getattr(bridge, "request_mvt_tile", None) if bridge else None
        if not callable(request_mvt_tile):
            return None
        try:
            self._mvt_proxy = MvtTileProxy(request_mvt_tile, parent=self)
        except RuntimeError:
            return None
        return self._mvt_proxy

    def _prepare_mvt_descriptor(self, descriptor):
        layer_id = str(descriptor.get("id") or "")
        if not layer_id:
            return None

        proxy = self._ensure_mvt_proxy()
        if proxy is None:
            return None

        params = (descriptor.get("source") or {}).get("params") or {}
        filter_param = params.get("filter") or None
        proxy.register_layer(
            layer_id,
            descriptor.get("layerName") or layer_id,
            key=descriptor.get("key"),
            filter_param=filter_param,
        )
        source = {
            **(descriptor.get("source") or {}),
            "url": proxy.proxy_url_template(layer_id),
        }
        return {**descriptor, "source": source}

    def _refresh_mvt_layer(self, layer, descriptor):
        layer_id = str(descriptor.get("id") or "")
        source_url = (descriptor.get("source") or {}).get("url") or ""
        if self._mvt_proxy is not None and "127.0.0.1" in source_url:
            self._mvt_proxy.bump_generation(layer_id)
            descriptor = {
                **descriptor,
                "source": {
                    **(descriptor.get("source") or {}),
                    "url": self._mvt_proxy.proxy_url_template(layer_id),
                },
            }

        replacement = create_vector_tile_layer(
            descriptor,
            self._symbol_from_sdk_paint,
            self._set_sdk_badge_labeling,
            self._apply_sdk_object_labeling_to_vector_tile,
        )
        if replacement is not None and replacement.isValid():
            try:
                layer.setDataSource(
                    replacement.source(),
                    layer.name(),
                    layer.providerType() or "vectortile",
                )
                layer.setRenderer(replacement.renderer().clone())
                if replacement.labeling() is not None:
                    layer.setLabeling(replacement.labeling().clone())
                    layer_id = str(descriptor.get("id") or "")
                    if layer_id == "pr":
                        enabled = True
                    elif descriptor.get("objectType") or layer.customProperty(
                        "imajnet.objectType", None
                    ):
                        enabled = self._object_labels_visible
                    else:
                        enabled = replacement.labelsEnabled()
                    layer.setLabelsEnabled(enabled)
                self._apply_sdk_layer_opacity(
                    layer, (descriptor.get("source") or {}).get("paint")
                )
            except RuntimeError:
                pass

        try:
            layer.renderer().cache.clear()
        except (AttributeError, RuntimeError):
            pass
        provider = layer.dataProvider()
        if provider is not None and hasattr(provider, "reloadData"):
            provider.reloadData()
        layer.triggerRepaint()
        return descriptor

    def _update_mvt_cache_view(self):
        canvas = self.iface.mapCanvas()
        map_crs = canvas.mapSettings().destinationCrs()
        for layer in self._sdkLayers.values():
            if not isinstance(layer, QgsVectorTileLayer) or sip.isdeleted(layer):
                continue

            extent = canvas.extent()
            area = transformed_bounds(
                extent.center(),
                extent,
                QgsCoordinateTransform(map_crs, layer.crs(), getProject()),
                failure_context=(
                    "mvt-view-skipped",
                    "MVT Cache",
                    "MVT hit cache reset",
                ),
            )
            if area is None:
                # Do not retain features for an unusable viewport.
                layer.renderer().cache.set_view(None, layer.crs(), 0)
                continue

            _point, bounds = area
            layer.renderer().cache.set_view(
                bounds, layer.crs(), canvas.mapUnitsPerPixel()
            )

    def _remove_stale_sdk_layers(self):
        def _cleanup():
            project = getProject()
            stale_ids = [
                layer.id()
                for layer in project.mapLayers().values()
                if layer.customProperty("imajnet.sdkLayerId", None)
                or layer.customProperty("imajnet.tocFacade", None)
            ]

            if stale_ids:
                project.removeMapLayers(stale_ids)
                self._refresh_canvas_after_cleanup()

        self._with_sdk_structure_guard(_cleanup)

    def _refresh_canvas_after_cleanup(self):
        canvas = self.iface.mapCanvas()
        scene = canvas.scene()

        if scene is not None:
            scene.update()

        canvas.clearCache()
        canvas.refresh()

    def _with_sdk_structure_guard(self, callback):
        dirty_blocker = QgsProjectDirtyBlocker(getProject())
        previous = self._sdk_structure_guard
        self._sdk_structure_guard = True
        try:
            return callback()
        finally:
            self._sdk_structure_guard = previous
            self._release_dirty_blocker_later(dirty_blocker)

    def _lock_sdk_map_layer(self, layer, descriptor):
        layer_id = str(
            descriptor.get("id") or layer.customProperty("imajnet.sdkLayerId") or ""
        )
        is_surveys_toc = layer_id == self.IMAJNET_WMS_LAYER_ID
        # Name is set once at creation — never rename here.
        layer.setCustomProperty(
            "imajnet.managedName",
            layer.name() or str(descriptor.get("layerName") or layer_id),
        )

        set_layer_private(layer, not is_surveys_toc)
        set_layer_flags(
            layer,
            removable=False,
            searchable=False,
            identifiable=False,
        )

        if isinstance(layer, QgsVectorLayer):
            try:
                layer.setReadOnly(True)
            except (AttributeError, RuntimeError):
                pass

        layer.setScaleBasedVisibility(False)

    def _sdk_wms_uri(self, descriptor):
        """Build fixed-size GetMap requests on QGIS's Web Mercator XYZ grid."""
        # Default in gecko
        tile_size = 256
        source = descriptor.get("source") or {}
        endpoint = source.get("url")
        if not endpoint:
            return None
        if source.get("tileSize", tile_size) != tile_size:
            ImajnetLog.warning(
                "[WMS] The WMS Web Mercator grid requires 256-pixel tiles"
            )
            return None
        try:
            min_zoom = int(descriptor.get("minZoom", 0))
            max_zoom = int(descriptor.get("maxZoom", 24))
        except (TypeError, ValueError, OverflowError):
            ImajnetLog.warning("[WMS] Invalid layer zoom range")
            return None
        if min_zoom < 0 or max_zoom < min_zoom:
            ImajnetLog.warning("[WMS] Invalid layer zoom range")
            return None

        parts = urlsplit(endpoint)
        params = dict(parse_qsl(parts.query, keep_blank_values=True))
        supplied = source.get("params") or {}
        # Replace query parameters case-insensitively, preserving auth parameter names.
        updates = {
            **supplied,
            "SERVICE": "WMS",
            "REQUEST": "GetMap",
            "CRS": self.IMAJNET_WMS_CRS,
            "WIDTH": tile_size,
            "HEIGHT": tile_size,
            "TILED": True,
            "BBOX": "{bbox-epsg-3857}",
        }
        updates.setdefault("VERSION", "1.3.0")
        updates.setdefault("FORMAT", "image/png")
        updates.setdefault("STYLES", "")
        updates.setdefault("TRANSPARENT", True)
        replaced = {name.upper() for name in updates} | {
            "SRS",
            "DPI",
            "MAP_RESOLUTION",
            "FORMAT_OPTIONS",
        }
        params = {
            name: value
            for name, value in params.items()
            if name.upper() not in replaced
        }
        params.update(
            {
                name: (
                    ",".join(str(item) for item in value)
                    if isinstance(value, (list, tuple))
                    else str(value).lower()
                    if isinstance(value, bool)
                    else str(value)
                )
                for name, value in updates.items()
                if value is not None
            }
        )
        # Keep the placeholder literal so the XYZ provider can substitute each tile.
        query = urlencode(params).replace("%7Bbbox-epsg-3857%7D", "{bbox-epsg-3857}")
        uri = QgsDataSourceUri()
        uri.setParam("type", "xyz")
        uri.setParam("url", urlunsplit(parts._replace(query=query)))
        uri.setParam("zmin", str(min_zoom))
        uri.setParam("zmax", str(max_zoom))
        uri.setParam("tilePixelRatio", "0")
        return bytes(uri.encodedUri()).decode("utf-8")

    def _sdk_wms_display_name(self, descriptor):
        layer_id = str(descriptor.get("id") or "")
        if layer_id == self.IMAJNET_WMS_LAYER_ID:
            return "Imajnet - Surveys"

        return str(descriptor.get("layerName") or layer_id or "wms")

    def _sdk_wms_layer(self, descriptor):
        encoded_uri = self._sdk_wms_uri(descriptor)
        if encoded_uri is None:
            return None

        layer = QgsRasterLayer(
            encoded_uri, self._sdk_wms_display_name(descriptor), "wms"
        )
        self._configure_sdk_wms_legend(layer, descriptor.get("id"), descriptor)
        return layer

    def _configure_sdk_wms_legend(self, layer, layer_id, descriptor):
        # Objects are hidden layers; only Surveys needs a remote WMS legend.
        if str(layer_id or "") != self.IMAJNET_WMS_LAYER_ID:
            layer.setLegend(None)
        elif not (descriptor.get("legend") or {}).get("params"):
            if isinstance(layer.legend(), SurveyLegend) or layer.legend() is None:
                layer.setLegend(QgsMapLayerLegend.defaultRasterLegend(layer))
        elif not isinstance(layer.legend(), SurveyLegend):
            layer.setLegend(SurveyLegend(layer, descriptor, self.iface.layerTreeView()))
        else:
            layer.legend().configure(descriptor)

    def _sdk_vector_layer(self, descriptor):
        geometry_by_id = {
            "roads": ("LineString", Qgis.GeometryType.Line),
            "pr": ("Point", Qgis.GeometryType.Point),
            "PolygonLike": ("Polygon", Qgis.GeometryType.Polygon),
            "PolygonLike_private": ("Polygon", Qgis.GeometryType.Polygon),
            "LineLike": ("LineString", Qgis.GeometryType.Line),
            "LineLike_private": ("LineString", Qgis.GeometryType.Line),
            "PointLike": ("Point", Qgis.GeometryType.Point),
            "PointLike_private": ("Point", Qgis.GeometryType.Point),
        }
        geometry_info = geometry_by_id.get(descriptor.get("id"))

        if geometry_info is None:
            return None

        geometry, geometry_type = geometry_info
        layer = QgsVectorLayer(
            f"{geometry}?crs=EPSG:4326", descriptor["layerName"], "memory"
        )
        layer.setCustomProperty("skipMemoryLayersCheck", 1)
        paint = (descriptor.get("source") or {}).get("paint") or {}
        symbol = self._symbol_from_sdk_paint(paint, geometry_type)
        layer.setRenderer(QgsSingleSymbolRenderer(symbol))
        self._apply_sdk_layer_opacity(layer, paint)

        return layer

    def _detach_layer_tree_node(self, layer):
        """Remove a layer from the TOC without deleting it from the project."""
        if layer is None or sip.isdeleted(layer):
            return

        root = getProject().layerTreeRoot()
        node = root.findLayer(layer.id())
        if node is None:
            return

        project = getProject()
        bridge = project.layerTreeRegistryBridge()
        was_enabled = True
        try:
            was_enabled = bridge.isEnabled()
        except (AttributeError, RuntimeError):
            pass
        try:
            bridge.setEnabled(False)
        except (AttributeError, RuntimeError):
            pass
        try:
            parent = node.parent()
            if parent is not None:
                parent.removeChildNode(node)
        finally:
            try:
                bridge.setEnabled(was_enabled)
            except (AttributeError, RuntimeError):
                pass

    def is_sdk_layer_visible(self, layer_id):
        return bool(self._sdkLayerVisibility.get(str(layer_id), True))

    def is_sdk_layer_effectively_visible(self, layer_id):
        if not self.is_sdk_layer_visible(layer_id):
            return False

        return bool(self._toc_facades.preferred_sdk_visibility(layer_id, True))

    def _sdk_z_index(self, layer):
        try:
            return float(layer.customProperty("imajnet.sdkZIndex", 0) or 0)
        except (TypeError, ValueError):
            return 0.0

    def _layers_for_facade(self, facade_id):
        layers = [
            layer
            for layer_id, layer in self._sdkLayers.items()
            if layer is not None
            and not sip.isdeleted(layer)
            and facade_for_sdk_layer_id(layer_id) == facade_id
        ]
        layers.sort(key=self._sdk_z_index, reverse=True)
        return layers

    def _ensure_private_sdk_in_tree(self, layer, visible=True):
        if layer is None or sip.isdeleted(layer):
            return

        set_layer_private(layer, True)
        root = getProject().layerTreeRoot()
        node = root.findLayer(layer.id())
        if node is None:
            node = root.addLayer(layer)

        if node is not None:
            node.setItemVisibilityChecked(bool(visible))
            node.setExpanded(False)

    def _build_custom_layer_order(self, root):
        ordered = []
        emitted = set()

        handler = self.identify_handler
        if handler is not None:
            for proxy in handler.proxy_layers_top_to_bottom():
                if proxy.id() in emitted:
                    continue
                ordered.append(proxy)
                emitted.add(proxy.id())

        def emit_facade(facade_id):
            for layer in self._layers_for_facade(str(facade_id)):
                if layer.id() in emitted:
                    continue
                ordered.append(layer)
                emitted.add(layer.id())

        def visit(layer):
            if layer is None or sip.isdeleted(layer):
                return
            try:
                facade_id = layer.customProperty("imajnet.tocFacade", None)
                sdk_id = layer.customProperty("imajnet.sdkLayerId", None)
            except RuntimeError:
                return
            if layer.customProperty("imajnet.identifyProxy", None):
                return
            if facade_id or str(sdk_id or "") == self.IMAJNET_WMS_LAYER_ID:
                emit_facade(facade_id or FACADE_SURVEYS)
            elif not sdk_id and layer.id() not in emitted:
                ordered.append(layer)
                emitted.add(layer.id())

        for child in root.children():
            layer = child.layer() if hasattr(child, "layer") else None
            if layer is not None and not sip.isdeleted(layer):
                visit(layer)
            elif hasattr(child, "findLayers"):
                for nested in child.findLayers():
                    visit(nested.layer())

        for layer in self._sdkLayers.values():
            if layer is None or sip.isdeleted(layer) or layer.id() in emitted:
                continue

            ordered.append(layer)

        return ordered

    def _schedule_sdk_render_order(self, *args):
        if not self._sdkLoginReady or self._render_order_guard:
            return

        QTimer.singleShot(0, self._sync_sdk_render_order)

    def _sync_sdk_render_order(self):
        if not self._sdkLoginReady or self._render_order_guard:
            return

        project = getProject()
        dirty_blocker = QgsProjectDirtyBlocker(project)
        self._render_order_guard = True
        try:
            hide_private_layers_in_toc(self.iface)
            root = project.layerTreeRoot()

            for layer_id, layer in list(self._sdkLayers.items()):
                if layer_id == self.IMAJNET_WMS_LAYER_ID:
                    continue
                if layer is None or sip.isdeleted(layer):
                    continue
                self._ensure_private_sdk_in_tree(
                    layer, visible=self.is_sdk_layer_effectively_visible(layer_id)
                )

            root.setHasCustomLayerOrder(True)
            root.setCustomLayerOrder(self._build_custom_layer_order(root))
        finally:
            self._render_order_guard = False
            self._release_dirty_blocker_later(dirty_blocker)

    def _connect_render_order_guard(self):
        if self._render_order_connected:
            return

        root = getProject().layerTreeRoot()
        root.layerOrderChanged.connect(self._schedule_sdk_render_order)
        root.addedChildren.connect(self._schedule_sdk_render_order)
        root.removedChildren.connect(self._schedule_sdk_render_order)
        project = getProject()
        project.aboutToBeCleared.connect(self.salvage_sdk_layers_before_project_clear)
        project.cleared.connect(self.restore_sdk_layers_after_project_save)
        self._render_order_connected = True

    def _disconnect_render_order_guard(self):
        if not self._render_order_connected:
            return
        project = getProject()
        for signal, slot in (
            (project.aboutToBeCleared, self.salvage_sdk_layers_before_project_clear),
            (project.cleared, self.restore_sdk_layers_after_project_save),
        ):
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        try:
            root = project.layerTreeRoot()
        except RuntimeError:
            root = None
        if root is not None and not sip.isdeleted(root):
            for signal in (
                root.layerOrderChanged,
                root.addedChildren,
                root.removedChildren,
            ):
                try:
                    signal.disconnect(self._schedule_sdk_render_order)
                except (TypeError, RuntimeError):
                    pass
        self._render_order_connected = False

    def _add_sdk_layer_to_project(self, layer, descriptor):
        layer_id = str(descriptor.get("id") or "")
        layer.setCustomProperty(
            "imajnet.sdkZIndex", float(descriptor.get("zIndex") or 0)
        )
        object_type = descriptor.get("objectType")
        if object_type:
            layer.setCustomProperty("imajnet.objectType", str(object_type))
        else:
            layer.removeCustomProperty("imajnet.objectType")

        def _insert():
            project = getProject()
            project.addMapLayer(layer, False)
            self._lock_sdk_map_layer(layer, descriptor)

            if layer_id == self.IMAJNET_WMS_LAYER_ID:
                try:
                    insert_at = self._toc_facades._desired_insert_index(FACADE_SURVEYS)
                except (AttributeError, RuntimeError):
                    insert_at = 0

                node = self.insert_sdk_facade_node(layer, FACADE_SURVEYS, insert_at)
                node.setExpanded(False)
                node.setItemVisibilityChecked(True)
            else:
                self._ensure_private_sdk_in_tree(layer, visible=True)

            self._sdkLayerVisibility[layer_id] = True
            hide_private_layers_in_toc(self.iface)
            self._sync_sdk_render_order()

        self._with_sdk_structure_guard(_insert)

    @staticmethod
    def _geometry_from_geojson(data):
        if not isinstance(data, dict):
            return None
        geometry_type = data.get("type")
        coordinates = data.get("coordinates")

        def point(value):
            return QgsPointXY(float(value[0]), float(value[1]))

        try:
            if geometry_type == "Point":
                return QgsGeometry.fromPointXY(point(coordinates))

            if geometry_type == "MultiPoint":
                return QgsGeometry.fromMultiPointXY(
                    [point(value) for value in coordinates]
                )

            if geometry_type == "LineString":
                return QgsGeometry.fromPolylineXY(
                    [point(value) for value in coordinates]
                )

            if geometry_type == "MultiLineString":
                return QgsGeometry.fromMultiPolylineXY(
                    [[point(value) for value in line] for line in coordinates]
                )

            if geometry_type == "Polygon":
                return QgsGeometry.fromPolygonXY(
                    [[point(value) for value in ring] for ring in coordinates]
                )

            if geometry_type == "MultiPolygon":
                return QgsGeometry.fromMultiPolygonXY(
                    [
                        [[point(value) for value in ring] for ring in polygon]
                        for polygon in coordinates
                    ]
                )

            if geometry_type == "GeometryCollection":
                geometries = [
                    LayerManager._geometry_from_geojson(item)
                    for item in data.get("geometries", [])
                ]
                return QgsGeometry.collectGeometry(
                    [geometry for geometry in geometries if geometry is not None]
                )

        except (TypeError, ValueError, IndexError) as exc:
            ImajnetLog.warning(f"Invalid SDK GeoJSON geometry: {exc}")

        return None

    def add_sdk_layer(self, descriptor):
        if not self._sdkLoginReady:
            return None

        layer_id = descriptor.get("id")
        if not layer_id:
            return None
        existing_layer = self._sdkLayers.get(layer_id)
        if existing_layer is not None:
            try:
                is_valid = existing_layer.isValid()
            except RuntimeError:
                is_valid = False
            if is_valid:
                return existing_layer
            self.remove_sdk_layer(layer_id)

        source_kind = (descriptor.get("source") or {}).get("kind")
        if (
            source_kind in ("mvt", "wms")
            and self._sdkCookieSyncRequired
            and not self._sdkCookieReady
        ):
            self._pendingAuthenticatedLayers[layer_id] = dict(descriptor)
            return None

        if source_kind == "mvt":
            prepared = self._prepare_mvt_descriptor(descriptor)
            if prepared is None:
                return None
            descriptor = prepared
            layer = create_vector_tile_layer(
                descriptor,
                self._symbol_from_sdk_paint,
                self._set_sdk_badge_labeling,
                self._apply_sdk_object_labeling_to_vector_tile,
            )
        elif source_kind == "wms":
            layer = self._sdk_wms_layer(descriptor)
        elif source_kind == "wfs":
            # The SDK fetches WFS data and pushes GeoJSON through setLayerFeatures.
            layer = self._sdk_vector_layer(descriptor)
        else:
            return None

        if layer is None or not layer.isValid():
            error = layer.error().summary() if layer is not None else "missing source"
            ImajnetLog.error(
                f"[Layers] Unable to create SDK map layer {layer_id}: {error}"
            )
            if source_kind == "mvt" and self._mvt_proxy is not None:
                self._mvt_proxy.unregister_layer(layer_id)

            return None

        layer.setCustomProperty("imajnet.sdkLayerId", layer_id)
        self._apply_sdk_layer_opacity(
            layer, (descriptor.get("source") or {}).get("paint")
        )
        self._sdkLayers[layer_id] = layer
        self._sdkLayerDescriptors[layer_id] = dict(descriptor)
        layer.destroyed.connect(
            lambda _object=None, key=layer_id, tracked=layer: (
                self._forget_deleted_sdk_layer(key, tracked)
            )
        )
        if layer_id == self.IMAJNET_WMS_LAYER_ID:
            self._imajnetTilesLayer = layer
            layer.setCustomProperty("imajnet.tocFacade", FACADE_SURVEYS)

        self._add_sdk_layer_to_project(layer, descriptor)

        if isinstance(layer, QgsVectorTileLayer):
            self._update_mvt_cache_view()

        descriptor_visible = descriptor.get("visible")
        sdk_visible = True if descriptor_visible is None else bool(descriptor_visible)
        self.set_sdk_layer_visibility(layer_id, sdk_visible)
        if layer_id == self.IMAJNET_WMS_LAYER_ID:
            self._toc_facades.adopt_surveys_layer(layer)
            self._toc_facades._ensure_facade_order()

        return layer

    def _forget_deleted_sdk_layer(self, layer_id, layer):
        # A delayed destruction must not remove a replacement layer.
        if self._sdkLayers.get(layer_id) is not layer:
            return

        self._sdkLayers.pop(layer_id, None)
        if self._imajnetTilesLayer is layer:
            self._imajnetTilesLayer = None

        if self._mvt_proxy is not None:
            self._mvt_proxy.unregister_layer(layer_id)

    def set_sdk_cookie_sync_required(self, required):
        self._sdkCookieSyncRequired = bool(required)
        self._sdkCookieReady = not self._sdkCookieSyncRequired
        if self._sdkCookieReady:
            self._create_pending_authenticated_layers()

    def queue_authenticated_sdk_layer(self, descriptor):
        if not self._sdkLoginReady:
            # Discard late SDK updates after logout, rather than queueing them.
            return True

        # Both WebView cookie synchronization and SDK activation must be ready
        # before creating authenticated provider layers.
        if self._sdkCookieReady and self._sdkLoginReady:
            return False

        layer_id = descriptor.get("id")
        if not layer_id:
            return False

        self._pendingAuthenticatedLayers[layer_id] = dict(descriptor)

        return True

    def set_sdk_cookie_ready(self, ready):
        self._sdkCookieReady = bool(ready)
        if self._sdkCookieReady and self._sdkLoginReady:
            self._refresh_authenticated_layers()
            self._create_pending_authenticated_layers()

    def set_sdk_login_ready(self, ready):
        if self._sdkShutdownPending:
            self._sdkLoginReady = False
            return
        dirty_blocker = QgsProjectDirtyBlocker(getProject())
        try:
            changed = self._sdkLoginReady != bool(ready)
            self._sdkLoginReady = bool(ready)
            if changed:
                ImajnetLog.info(
                    f"[Layers] SDK map layers {'activated' if self._sdkLoginReady else 'deactivated'}"
                )

            if not self._sdkLoginReady:
                self.remove_all_sdk_layers()
                return

            self._toc_facades.ensure_facades()
            if self._sdkCookieReady and self._sdkLoginReady:
                self._refresh_authenticated_layers()
                self._create_pending_authenticated_layers()

            self._toc_facades.apply_default_visibility()
            self._sync_sdk_render_order()
            self._connect_render_order_guard()
        finally:
            self._release_dirty_blocker_later(dirty_blocker)

    def _refresh_authenticated_layers(self):
        # Retry failed providers after login; request cookies are applied at send time.
        for layer_id, layer in tuple(self._sdkLayers.items()):
            descriptor = self._sdkLayerDescriptors.get(layer_id)
            if descriptor is None:
                continue

            if (descriptor.get("source") or {}).get("kind") not in ("wms", "mvt"):
                continue

            try:
                layer.isValid()
            except RuntimeError:
                self.remove_sdk_layer(layer_id)
                self.add_sdk_layer(descriptor)
                continue

            self.update_sdk_map_layer(descriptor)

            if isinstance(layer.legend(), SurveyLegend):
                layer.legend().retry()

    def _create_pending_authenticated_layers(self):
        if not self._sdkLoginReady:
            return

        pending = list(self._pendingAuthenticatedLayers.values())
        self._pendingAuthenticatedLayers.clear()
        for descriptor in pending:
            self.add_sdk_layer(descriptor)

    @staticmethod
    def _apply_sdk_layer_opacity(layer, paint):
        opacity = (paint or {}).get("opacity")
        if opacity is None:
            return
        try:
            layer.setOpacity(max(0.0, min(1.0, float(opacity))))
        except (TypeError, ValueError):
            pass

    @staticmethod
    def _symbol_from_sdk_paint(paint, geometry_type):
        mode = (paint or {}).get("mode")
        if geometry_type == Qgis.GeometryType.Point:
            if mode == "circle":
                point = paint.get("point") or {}
                symbol = QgsMarkerSymbol.createSimple(
                    {
                        "name": "circle",
                        "color": LayerManager._qgis_color_string(
                            point.get("fill"), "#ff8a00", point.get("fillOpacity")
                        ),
                        "outline_color": LayerManager._qgis_color_string(
                            point.get("stroke") or point.get("fill"), "#ff8a00"
                        ),
                        "outline_width": str(point.get("strokeWidth") or 0),
                    }
                )
                symbol.setSize(float(point.get("radius") or 5) * 2)
            else:
                marker = paint.get("marker") or {}
                marker_kind = marker.get("kind")
                if marker_kind == "badge":
                    symbol = QgsMarkerSymbol.createSimple(
                        {
                            "name": "circle",
                            "color": "0,0,0,0",
                            "outline_style": "no",
                            "size": "0",
                        }
                    )
                    symbol.setOutputUnit(Qgis.RenderUnit.Pixels)

                    return symbol
                symbol = QgsMarkerSymbol.createSimple(
                    {
                        "name": "star" if marker_kind == "star" else "circle",
                        "color": LayerManager._qgis_color_string(
                            marker.get("color") or marker.get("fill"), "#ff8a00"
                        ),
                        "outline_color": LayerManager._qgis_color_string(
                            marker.get("stroke"), "#ffffff"
                        ),
                        "outline_width": str(marker.get("borderWidth") or 1),
                    }
                )
                radius = marker.get("radius")
                symbol.setSize(float(radius) * 2 if radius is not None else 18)
            symbol.setOutputUnit(Qgis.RenderUnit.Pixels)

            return symbol

        path = (paint or {}).get("path") or {}
        if geometry_type == Qgis.GeometryType.Line:
            symbol = QgsLineSymbol.createSimple(
                {
                    "line_color": LayerManager._qgis_color_string(
                        path.get("stroke"), "#ff8a00"
                    ),
                    "line_width": str(path.get("strokeWidth") or 2),
                }
            )
        else:
            symbol = QgsFillSymbol.createSimple(
                {
                    "color": LayerManager._qgis_color_string(
                        path.get("fill"), "transparent", path.get("fillOpacity")
                    ),
                    "outline_color": LayerManager._qgis_color_string(
                        path.get("stroke"), "#ffffff"
                    ),
                    "outline_width": str(path.get("strokeWidth") or 1),
                }
            )
        symbol.setOutputUnit(Qgis.RenderUnit.Pixels)

        return symbol

    def _object_label_settings(self, geometry_type, field_name, *, expression=False):
        settings = QgsPalLayerSettings()
        settings.fieldName = field_name
        settings.isExpression = expression
        if geometry_type == Qgis.GeometryType.Line:
            settings.placement = Qgis.LabelPlacement.Line
        elif geometry_type == Qgis.GeometryType.Polygon:
            settings.placement = getattr(
                Qgis.LabelPlacement, "AroundCentroid", Qgis.LabelPlacement.OverPoint
            )
        else:
            settings.placement = Qgis.LabelPlacement.OverPoint
            try:
                settings.yOffset = -11
                settings.offsetUnits = Qgis.RenderUnit.Pixels
            except (AttributeError, TypeError):
                pass
        text_format = QgsTextFormat()
        text_format.setFont(QFont("Open Sans", 12, QFont.Weight.Bold))
        text_format.setSize(12)
        text_format.setSizeUnit(Qgis.RenderUnit.Pixels)
        text_format.setColor(QColor("#000000"))
        try:
            buffer_settings = text_format.buffer()
            buffer_settings.setEnabled(True)
            buffer_settings.setSize(1.5)
            buffer_settings.setSizeUnit(Qgis.RenderUnit.Pixels)
            buffer_settings.setColor(QColor("#ffffff"))
            text_format.setBuffer(buffer_settings)
        except (AttributeError, RuntimeError, TypeError):
            pass
        settings.setFormat(text_format)
        return settings

    def _apply_sdk_object_labeling_to_vector_tile(self, layer, geometry_type):
        from qgis.core import QgsVectorTileBasicLabeling, QgsVectorTileBasicLabelingStyle

        settings = self._object_label_settings(
            geometry_type,
            'coalesce(nullif(trim(to_string("label")), \'\'), '
            'nullif(trim(to_string("category")), \'\'))',
            expression=True,
        )
        label_style = QgsVectorTileBasicLabelingStyle()
        label_style.setStyleName("Objects")
        label_style.setGeometryType(geometry_type)
        label_style.setLabelSettings(settings)
        labeling = QgsVectorTileBasicLabeling()
        labeling.setStyles([label_style])
        layer.setLabeling(labeling)
        layer.setLabelsEnabled(self._object_labels_visible)

    def _apply_sdk_object_labeling_to_vector_layer(self, layer):
        settings = self._object_label_settings(layer.geometryType(), "__sdkLabel")
        layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
        layer.setLabelsEnabled(self._object_labels_visible)

    @property
    def object_labels_visible(self):
        return bool(self._object_labels_visible)

    def set_object_labels_visible(self, visible):
        self._object_labels_visible = bool(visible)
        for layer in tuple(self._sdkLayers.values()):
            if layer is None or sip.isdeleted(layer):
                continue
            try:
                if not layer.customProperty("imajnet.objectType", None):
                    continue
                if layer.labeling() is None and isinstance(layer, QgsVectorLayer):
                    self._apply_sdk_object_labeling_to_vector_layer(layer)
                layer.setLabelsEnabled(self._object_labels_visible)
                layer.triggerRepaint()
            except RuntimeError:
                pass

    @staticmethod
    def _set_sdk_badge_labeling(layer, marker):
        text_format = QgsTextFormat()
        text_format.setFont(QFont("Open Sans", 12, QFont.Weight.Bold))
        text_format.setSize(12)
        text_format.setSizeUnit(Qgis.RenderUnit.Pixels)
        text_format.setColor(
            LayerManager._overlay_color(marker.get("textColor"), "#000000")
        )

        background = QgsTextBackgroundSettings()
        background.setEnabled(True)
        background.setType(QgsTextBackgroundSettings.ShapeType.ShapeRectangle)
        background.setFillColor(
            LayerManager._overlay_color(marker.get("fill"), "#00ff7f")
        )
        background.setStrokeColor(
            LayerManager._overlay_color(marker.get("stroke"), "#ffffff")
        )
        background.setStrokeWidth(float(marker.get("borderWidth") or 2))
        background.setStrokeWidthUnit(Qgis.RenderUnit.Pixels)
        padding = marker.get("padding") or [1, 3]
        pad_y = float(padding[0] if len(padding) > 0 else 1)
        pad_x = float(padding[1] if len(padding) > 1 else 3)
        background.setSizeType(QgsTextBackgroundSettings.SizeType.SizeBuffer)
        background.setSize(QSizeF(pad_x, pad_y))
        background.setSizeUnit(Qgis.RenderUnit.Pixels)
        text_format.setBackground(background)

        settings = QgsPalLayerSettings()
        settings.fieldName = "__sdkLabel"
        settings.placement = Qgis.LabelPlacement.OverPoint
        settings.setFormat(text_format)
        layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
        layer.setLabelsEnabled(True)

    def set_sdk_layer_features(self, layer_id, geojson):
        if not self._sdkLoginReady:
            return

        layer = self._sdkLayers.get(layer_id)
        if layer is None or not isinstance(layer, QgsVectorLayer):
            return

        provider = layer.dataProvider()
        style_field = "__sdkStyle"
        label_field = "__sdkLabel"
        feature_field = "__sdkFeature"
        supports_object_labels = bool(
            layer.customProperty("imajnet.objectType", None)
        )

        if layer.fields().indexOf(style_field) < 0:
            provider.addAttributes([QgsField(style_field, QVariant.String)])
            layer.updateFields()

        if layer.fields().indexOf(label_field) < 0:
            provider.addAttributes([QgsField(label_field, QVariant.String)])
            layer.updateFields()

        if layer.fields().indexOf(feature_field) < 0:
            provider.addAttributes([QgsField(feature_field, QVariant.String)])
            layer.updateFields()

        self._hide_sdk_internal_fields(layer)

        existing_ids = [feature.id() for feature in layer.getFeatures()]

        features = []
        paints = {}
        badge_marker = None

        for item in (geojson or {}).get("features", []):
            geometry_data = item.get("geometry")

            if not geometry_data:
                continue

            geometry = self._geometry_from_geojson(geometry_data)

            if geometry is None or geometry.isNull():
                continue

            feature = QgsFeature(layer.fields())
            feature.setGeometry(geometry)
            properties = item.get("properties") or {}
            paint = properties.get("__sdkPaint") or {}
            paint_json = json.dumps(paint, sort_keys=True, separators=(",", ":"))
            style_key = hashlib.sha1(paint_json.encode("utf-8")).hexdigest()[:16]
            feature.setAttribute(style_field, style_key)
            feature.setAttribute(
                feature_field,
                json.dumps(
                    {
                        "type": "Feature",
                        "id": item.get("id"),
                        "properties": self._compact_properties(properties),
                    },
                    separators=(",", ":"),
                ),
            )
            marker = paint.get("marker") or {}

            if paint.get("mode") == "marker" and marker.get("kind") == "badge":
                feature.setAttribute(label_field, str(marker.get("text") or ""))
                badge_marker = badge_marker or marker
            elif supports_object_labels:
                feature.setAttribute(
                    label_field,
                    str(properties.get("label") or properties.get("category") or ""),
                )

            paints[style_key] = paint
            features.append(feature)

        if features:
            provider.addFeatures(features)

        if existing_ids:
            provider.deleteFeatures(existing_ids)

        categories = [
            QgsRendererCategory(
                style_key,
                self._symbol_from_sdk_paint(paint, layer.geometryType()),
                style_key,
            )
            for style_key, paint in paints.items()
        ]

        if categories:
            layer.setRenderer(QgsCategorizedSymbolRenderer(style_field, categories))

        if badge_marker is not None:
            self._set_sdk_badge_labeling(layer, badge_marker)
        elif supports_object_labels:
            self._apply_sdk_object_labeling_to_vector_layer(layer)
        else:
            layer.setLabelsEnabled(False)

        descriptor = self._sdkLayerDescriptors.get(layer_id) or {
            "id": layer_id,
            "layerName": layer.name(),
        }
        self._lock_sdk_map_layer(layer, descriptor)

        layer.updateExtents()
        layer.triggerRepaint()

    @staticmethod
    def _hide_sdk_internal_fields(layer):
        hidden = QgsEditorWidgetSetup("Hidden", {})
        for field_name in ("__sdkStyle", "__sdkFeature"):
            index = layer.fields().indexOf(field_name)
            if index < 0:
                continue
            try:
                layer.setEditorWidgetSetup(index, hidden)
            except (AttributeError, RuntimeError, TypeError):
                pass

    @staticmethod
    def _compact_properties(properties, *, max_chars=120):
        compact = {}
        for key, value in (properties or {}).items():
            if str(key).startswith("__sdk"):
                continue
            if value is None:
                continue
            if isinstance(value, (dict, list)):
                text = json.dumps(value, separators=(",", ":"), default=str)
            else:
                text = value if isinstance(value, str) else str(value)
            if len(text) > max_chars:
                text = f"{text[:max_chars]}…"
            compact[str(key)] = text
        return compact

    def sdk_vector_layers(self):
        root = getProject().layerTreeRoot()
        layers = []
        stale_layer_ids = []
        for insertion_index, (layer_id, layer) in enumerate(
            tuple(self._sdkLayers.items())
        ):
            try:
                if (
                    not isinstance(layer, (QgsVectorLayer, QgsVectorTileLayer))
                    or not layer.isValid()
                ):
                    continue

                qgis_layer_id = layer.id()
            except RuntimeError:
                stale_layer_ids.append(layer_id)
                continue

            descriptor = self._sdkLayerDescriptors.get(layer_id, {})
            if not descriptor.get("interactive", False):
                continue

            node = root.findLayer(qgis_layer_id)
            if node is not None and node.isVisible():
                layers.append(
                    (
                        float(descriptor.get("zIndex") or 0),
                        insertion_index,
                        layer,
                    )
                )

        for layer_id in stale_layer_ids:
            self.remove_sdk_layer(layer_id)
        # Match the SDK rendering stack: greater z-index is on top and, for
        # equal z-index values, the layer added later is checked first.
        layers.sort(key=lambda item: (item[0], item[1]), reverse=True)

        return [layer for _, _, layer in layers]

    def gis_object_layers(self):
        layers = []
        for layer in self.sdk_vector_layers():
            object_type = str(layer.customProperty("imajnet.objectType") or "")
            layer_id = str(layer.customProperty("imajnet.sdkLayerId") or "")
            if object_type in ("PointLike", "LineLike", "PolygonLike") or layer_id.startswith(
                ("PointLike", "LineLike", "PolygonLike")
            ):
                layers.append(layer)
        return layers

    def sdk_hover_payload(self, layer, feature):
        if isinstance(layer, QgsVectorTileLayer):
            layer_id = str(layer.customProperty("imajnet.sdkLayerId") or "")
            properties = {
                field.name(): feature.attribute(field.name())
                for field in feature.fields()
            }
            properties = json.loads(json.dumps(properties, default=lambda _value: None))
            if layer_id == "roads" and properties.get("roadname"):
                feature_id = f"road:{properties['roadname']}"
            else:
                feature_id = properties.get("uid")
                if feature_id is None:
                    feature_id = properties.get("fid")
                if feature_id is None:
                    feature_id = properties.get("id")
                if feature_id is None:
                    feature_id = feature.id()

            cache = getattr(self, "_sdkHoverPayloadCache", None)
            if cache is None:
                cache = {}
                self._sdkHoverPayloadCache = cache

            cache_key = (layer_id, str(feature_id))
            source_geometry = QgsGeometry(feature.geometry())
            cached = cache.get(cache_key)

            if cached is not None and (
                cached[0].isExactlyEqual(source_geometry)
                if hasattr(cached[0], "isExactlyEqual")
                else cached[0].equals(source_geometry)
            ):
                return layer_id, cached[1]

            try:
                geometry = transformed_geometry(
                    source_geometry,
                    QgsCoordinateTransform(
                        layer.crs(),
                        QgsCoordinateReferenceSystem("EPSG:4326"),
                        getProject(),
                    ),
                )
            except QgsCsException as error:
                ImajnetLog.critical_throttled(
                    "hover-payload-transform",
                    f"[Hover Payload] [CRS] SDK hover payload skipped for {layer_id}: "
                    f"{layer.crs().authid()} -> EPSG:4326: {error}",
                )

                return None

            payload = {
                "type": "Feature",
                "id": feature_id,
                "properties": properties,
                "geometry": json.loads(geometry.asJson()),
            }
            if len(cache) > 64:
                cache.clear()

            cache[cache_key] = (source_geometry, payload)
            return layer_id, payload

        field_index = feature.fields().indexOf("__sdkFeature")
        if field_index < 0:
            return None

        layer_id = layer.customProperty("imajnet.sdkLayerId", None)
        if not layer_id:
            return None

        try:
            payload = json.loads(feature.attribute(field_index) or "")
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None

        try:
            geometry = transformed_geometry(
                QgsGeometry(feature.geometry()),
                QgsCoordinateTransform(
                    layer.crs(),
                    QgsCoordinateReferenceSystem("EPSG:4326"),
                    getProject(),
                ),
            )
        except QgsCsException as error:
            ImajnetLog.critical_throttled(
                "hover-payload-transform",
                f"[Hover Payload] [CRS] SDK hover payload skipped for {layer_id}: "
                f"{layer.crs().authid()} -> EPSG:4326: {error}",
            )
            return None

        return str(layer_id), {
            **payload,
            "geometry": json.loads(geometry.asJson()),
        }

    def sdk_view_extent(self):
        canvas = self.iface.mapCanvas()
        destination = QgsCoordinateReferenceSystem("EPSG:3857")
        transform = QgsCoordinateTransform(
            canvas.mapSettings().destinationCrs(), destination, getProject()
        )
        try:
            if not transform.isValid() or not canvas.extent().isFinite():
                raise QgsCsException("Invalid viewport CRS or bounds")
            extent = transform.transformBoundingBox(canvas.extent())
            if not extent.isFinite():
                raise QgsCsException("Viewport transform produced non-finite bounds")

        except QgsCsException as error:
            ImajnetLog.critical_throttled(
                "sdk-viewport-transform",
                f"[Viewport] [CRS] SDK viewport unavailable: "
                f"{transform.sourceCrs().authid()} -> EPSG:3857: {error}",
            )
            # No usable viewport: loading resumes after a valid extent update.
            return None

        return [
            extent.xMinimum(),
            extent.yMinimum(),
            extent.xMaximum(),
            extent.yMaximum(),
        ]

    def sdk_view_size(self):
        size = self.iface.mapCanvas().size()
        return [size.width(), size.height()]

    def fit_sdk_map_extent(self, extent_wgs84, options=None):
        if not isinstance(extent_wgs84, (list, tuple)) or len(extent_wgs84) != 4:
            return

        options = options or {}
        canvas = self.iface.mapCanvas()
        if not all(
            isinstance(value, (int, float)) and math.isfinite(value)
            for value in extent_wgs84
        ):
            return

        source_extent = QgsRectangle(*extent_wgs84)
        if not (
            -180 <= source_extent.xMinimum() <= source_extent.xMaximum() <= 180
            and -90 <= source_extent.yMinimum() <= source_extent.yMaximum() <= 90
        ):
            return

        try:
            fitted = self._calculate_sdk_fit(source_extent, options, use_mercator=True)
        except QgsCsException as error:
            ImajnetLog.critical_throttled(
                "fit-fallback", f"[Map Fit] [CRS] Trying canvas-CRS fallback: {error}"
            )

            try:
                fitted = self._calculate_sdk_fit(
                    source_extent, options, use_mercator=False
                )
            except QgsCsException as error:
                ImajnetLog.critical_throttled(
                    "fit-skipped", f"[Map Fit] [CRS] Fallback failed: {error}"
                )
                return

        if fitted is None:
            return

        if options.get("skipIfApplied", options.get("skipIfFramed", True)):
            current = canvas.extent()
            tolerance = max(fitted.width(), fitted.height()) * 1e-9
            if all(
                abs(a - b) <= tolerance
                for a, b in zip(
                    (
                        current.xMinimum(),
                        current.yMinimum(),
                        current.xMaximum(),
                        current.yMaximum(),
                    ),
                    (
                        fitted.xMinimum(),
                        fitted.yMinimum(),
                        fitted.xMaximum(),
                        fitted.yMaximum(),
                    ),
                )
            ):
                return

        canvas.setExtent(fitted)
        canvas.refresh()

    def _calculate_sdk_fit(self, source_extent, options, *, use_mercator):
        canvas = self.iface.mapCanvas()
        canvas_crs = canvas.mapSettings().destinationCrs()
        if not canvas_crs.isValid():
            return None

        # Match gecko: calculate the fit in Web Mercator, where SDK zoom
        # levels have a fixed ground resolution, then convert to the QGIS CRS.
        mercator = QgsCoordinateReferenceSystem("EPSG:3857")
        fitting_crs = mercator if use_mercator else canvas_crs
        if use_mercator and not mercator.bounds().contains(source_extent):
            raise QgsCsException("Extent is outside Web Mercator's area of use")

        transform = QgsCoordinateTransform(
            QgsCoordinateReferenceSystem("EPSG:4326"),
            fitting_crs,
            getProject(),
        )
        target_extent = transform.transformBoundingBox(source_extent)
        if not target_extent.isFinite():
            raise QgsCsException("Non-finite fitted extent")

        to_canvas = QgsCoordinateTransform(fitting_crs, canvas_crs, getProject())

        if options.get("onlyIfNotVisible") and canvas.extent().contains(
            to_canvas.transformBoundingBox(target_extent)
        ):
            return

        padding = options.get("padding", [25, 25, 25, 25])
        if not isinstance(padding, (list, tuple)) or len(padding) != 4:
            padding = [25, 25, 25, 25]

        try:
            top, right, bottom, left = (float(value or 0) for value in padding)
            max_zoom = options.get("maxZoom")
            max_zoom = float(max_zoom) if max_zoom is not None else 31
        except (TypeError, ValueError, OverflowError):
            return None

        if not all(
            math.isfinite(value) for value in (top, right, bottom, left, max_zoom)
        ):
            return None

        viewport = canvas.size()
        width, height = max(1, viewport.width()), max(1, viewport.height())
        resolution = max(
            target_extent.width() / max(1, width - left - right),
            target_extent.height() / max(1, height - top - bottom),
        )
        # A point has zero-sized bounds. OpenLayers fit() uses maxZoom in that
        # case rather than keeping the old scale, as canvas.setExtent() does.
        zoom_zero_resolution = TileMapScaleLevels.maxScalePerPixel
        if not use_mercator:
            # Use the same resolution/scale/DPI fallback as SDK zoom controls.
            metric_resolution = TileMapScaleLevels._resolution(canvas)
            map_resolution = canvas.mapUnitsPerPixel()
            if not all(
                math.isfinite(value) and value > 0
                for value in (metric_resolution, map_resolution)
            ):
                return None

            zoom_zero_resolution *= map_resolution / metric_resolution
        if not math.isfinite(zoom_zero_resolution) or zoom_zero_resolution <= 0:
            return None

        try:
            resolution = max(resolution, zoom_zero_resolution / 2**max_zoom)
        except (OverflowError, ZeroDivisionError) as error:
            ImajnetLog.critical_throttled(
                "fit-zoom-arithmetic", f"[Map Fit] Unusable maxZoom: {error}"
            )
            return None
        if not math.isfinite(resolution) or resolution <= 0:
            return None

        # Snap fitted extents to whole zoom levels, without
        # zooming in so far that part of the geometry would be clipped.
        try:
            zoom = max(
                0, math.floor(math.log2(zoom_zero_resolution / resolution) + 1e-10)
            )
            resolution = zoom_zero_resolution / 2**zoom
        except (OverflowError, ZeroDivisionError, ValueError) as error:
            ImajnetLog.critical_throttled(
                "fit-resolution-arithmetic",
                f"[Map Fit] Unusable zoom resolution: {error}",
            )
            return None
        center = target_extent.center()
        center.setX(center.x() + (right - left) * resolution / 2)
        center.setY(center.y() + (top - bottom) * resolution / 2)
        fitted = to_canvas.transformBoundingBox(
            QgsRectangle(
                center.x() - width * resolution / 2,
                center.y() - height * resolution / 2,
                center.x() + width * resolution / 2,
                center.y() + height * resolution / 2,
            )
        )

        if not fitted.isFinite():
            raise QgsCsException("Non-finite canvas extent")

        return fitted

    @staticmethod
    def _overlay_color(value, fallback, opacity=None):
        raw_value = str(value or fallback).strip()
        rgba_match = re.fullmatch(
            r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)"
            r"(?:\s*,\s*([\d.]+))?\s*\)",
            raw_value,
            re.IGNORECASE,
        )
        if rgba_match:
            color = QColor(
                int(float(rgba_match.group(1))),
                int(float(rgba_match.group(2))),
                int(float(rgba_match.group(3))),
            )

            if rgba_match.group(4) is not None:
                color.setAlphaF(max(0.0, min(1.0, float(rgba_match.group(4)))))
        else:
            color = QColor(raw_value)

        if not color.isValid():
            color = QColor(fallback)

        if opacity is not None:
            color.setAlphaF(color.alphaF() * max(0.0, min(1.0, float(opacity))))

        return color

    @staticmethod
    def _qgis_color_string(value, fallback, opacity=None):
        color = LayerManager._overlay_color(value, fallback, opacity)

        return f"{color.red()},{color.green()},{color.blue()},{color.alpha()}"

    def _update_sdk_local_overlay_positions(self, *_args):
        for item in self._sdkLocalOverlayItems:
            item.updatePosition()

    def clear_sdk_local_overlays(self):
        scene = self.iface.mapCanvas().scene()
        for item in self._sdkLocalOverlayItems:
            item.hide()
            if scene is not None:
                scene.removeItem(item)

            if hasattr(item, "deleteLater"):
                item.deleteLater()

        self._sdkLocalOverlayItems = []

    @staticmethod
    def _disable_overlay_item_input(item):
        try:
            item.setAcceptHoverEvents(False)
            item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        except (AttributeError, RuntimeError, TypeError):
            pass

    @staticmethod
    def _overlay_image(data_url):
        if not isinstance(data_url, str) or not data_url.startswith("data:"):
            return None

        try:
            header, payload = data_url.split(",", 1)
            data = (
                base64.b64decode(payload)
                if ";base64" in header
                else unquote(payload).encode("utf-8")
            )
            image = QImage.fromData(data)

            return None if image.isNull() else image

        except (ValueError, binascii.Error) as exc:
            ImajnetLog.warning(
                f"[Local Overlays] Unable to decode SDK overlay image: {exc}"
            )
            return None

    def set_sdk_local_overlays(self, parts):
        if not self._sdkLoginReady:
            return

        self.clear_sdk_local_overlays()
        canvas = self.iface.mapCanvas()
        transform = QgsCoordinateTransform(
            QgsCoordinateReferenceSystem("EPSG:4326"),
            canvas.mapSettings().destinationCrs(),
            getProject(),
        )

        for part in parts or []:
            geometry_data = part.get("geometry") or {}
            geometry = self._geometry_from_geojson(geometry_data)
            if geometry is None or geometry.isNull():
                continue

            try:
                geometry = transformed_geometry(geometry, transform)
            except QgsCsException as error:
                ImajnetLog.critical_throttled(
                    "overlay-transform",
                    f"[Local Overlays] [CRS] SDK {part.get('type')} overlay skipped: "
                    f"EPSG:4326 -> {transform.destinationCrs().authid()}: {error}",
                )
                continue

            stack_order = float(part.get("stackOrder") or 0)

            if part.get("type") == "image":
                point = geometry.asPoint()
                image_spec = part.get("image") or {}
                image = self._overlay_image(image_spec.get("dataUrl"))
                if image is None:
                    continue

                size = image_spec.get("size") or [image.width(), image.height()]
                anchor = image_spec.get("anchor") or [size[0] / 2, size[1] / 2]
                image_item = _SdkImageOverlay(
                    canvas, point, image, size, anchor, image_spec.get("rotateWithView")
                )
                image_item.setZValue(stack_order)
                self._disable_overlay_item_input(image_item)
                self._sdkLocalOverlayItems.append(image_item)

                continue

            if part.get("type") == "circle":
                point = geometry.asPoint()
                paint = part.get("circle") or {}
                marker = QgsVertexMarker(canvas)
                marker.setCenter(point)
                marker.setIconType(QgsVertexMarker.IconType.ICON_CIRCLE)
                marker.setIconSize(max(2, int(float(paint.get("radius") or 7) * 2)))
                marker.setPenWidth(max(1, int(float(paint.get("strokeWidth") or 1))))
                marker.setColor(
                    self._overlay_color(
                        paint.get("stroke"), paint.get("fill") or "#ffffff"
                    )
                )
                marker.setFillColor(
                    self._overlay_color(
                        paint.get("fill"), "#ffffff", paint.get("fillOpacity", 1)
                    )
                )
                marker.setZValue(stack_order)
                self._disable_overlay_item_input(marker)
                self._sdkLocalOverlayItems.append(marker)

                continue

            if part.get("type") == "path":
                paint = part.get("path") or {}
                geometry_type = geometry.type()
                if geometry_type not in (
                    Qgis.GeometryType.Line,
                    Qgis.GeometryType.Polygon,
                ):
                    continue

                rubber_band = QgsRubberBand(canvas, geometry_type)
                rubber_band.setToGeometry(geometry, None)
                rubber_band.setStrokeColor(
                    self._overlay_color(paint.get("stroke"), "#ffffff")
                )
                rubber_band.setFillColor(
                    self._overlay_color(
                        paint.get("fill"), "#000000", paint.get("fillOpacity", 0)
                    )
                )
                rubber_band.setWidth(max(1, int(float(paint.get("strokeWidth") or 1))))
                rubber_band.setZValue(stack_order)
                self._disable_overlay_item_input(rubber_band)
                self._sdkLocalOverlayItems.append(rubber_band)

    def begin_sdk_shutdown(self):
        # Wait until the webview stops before removing QGIS layers
        self._with_sdk_structure_guard(self.save_sdk_tree_layout)
        self._sdkShutdownPending = True
        self._sdkLoginReady = False

    def remove_sdk_layer(self, layer_id):
        if self._sdkShutdownPending:
            return

        def _remove():
            self._pendingAuthenticatedLayers.pop(layer_id, None)
            self._sdkLayerDescriptors.pop(layer_id, None)
            layer = self._sdkLayers.pop(layer_id, None)
            if self._mvt_proxy is not None:
                self._mvt_proxy.unregister_layer(layer_id)
            if layer is None:
                return

            if layer is self._imajnetTilesLayer:
                self._imajnetTilesLayer = None

            try:
                qgis_layer_id = layer.id()
            except RuntimeError:
                # QGIS may already have deleted the C++ layer while the Python
                # wrapper remains in our registry.
                return

            getProject().removeMapLayer(qgis_layer_id)

        self._with_sdk_structure_guard(_remove)

    def remove_all_sdk_layers(self, *, force=False):
        if self._sdkShutdownPending and not force:
            self._sdkLoginReady = False
            return

        self._sdkShutdownPending = False
        self.restore_sdk_layers_after_project_save()
        self._sdkLoginReady = False
        self._disconnect_render_order_guard()

        def _remove_all():
            self._toc_facades.remove_facades()
            self._pendingAuthenticatedLayers.clear()
            self._sdkLayerVisibility.clear()
            layer_ids = list(self._sdkLayers)
            for layer_id in layer_ids:
                self._pendingAuthenticatedLayers.pop(layer_id, None)
                self._sdkLayerDescriptors.pop(layer_id, None)
                layer = self._sdkLayers.pop(layer_id, None)
                if self._mvt_proxy is not None:
                    self._mvt_proxy.unregister_layer(layer_id)
                if layer is None:
                    continue
                if layer is self._imajnetTilesLayer:
                    self._imajnetTilesLayer = None
                try:
                    getProject().removeMapLayer(layer.id())
                except RuntimeError:
                    pass

            # Also remove tagged layers that are no longer represented by a valid
            # Python wrapper. This can happen while QGIS is closing a provider or
            # when the page and plugin teardown overlap.
            project = getProject()
            stale_ids = [
                layer.id()
                for layer in project.mapLayers().values()
                if layer.customProperty("imajnet.sdkLayerId", None)
                or layer.customProperty("imajnet.tocFacade", None)
            ]
            if stale_ids:
                project.removeMapLayers(stale_ids)

            self._sdkLayers.clear()
            self._sdkLayerDescriptors.clear()
            self._imajnetTilesLayer = None
            if self._mvt_proxy is not None:
                self._mvt_proxy.stop()
                self._mvt_proxy = None
            self.clear_sdk_local_overlays()
            handler = self.identify_handler
            if handler is not None:
                handler.remove_proxy_layers()
            try:
                project.layerTreeRoot().setHasCustomLayerOrder(False)
            except (AttributeError, RuntimeError):
                pass
            self._refresh_canvas_after_cleanup()

        self._with_sdk_structure_guard(_remove_all)

    def update_sdk_map_layer(self, descriptor):
        # Updates arrive separately from initial insertion (for example after
        # cookies synchronize), so protect their provider and metadata changes too.
        return self._with_sdk_structure_guard(
            lambda: self._update_sdk_map_layer(descriptor)
        )

    def _update_sdk_map_layer(self, descriptor):
        if not self._sdkLoginReady:
            return False

        layer_id = descriptor.get("id")
        if layer_id in self._pendingAuthenticatedLayers:
            self._pendingAuthenticatedLayers[layer_id] = dict(descriptor)
            return True

        layer = self._sdkLayers.get(layer_id)
        if layer is not None and sip.isdeleted(layer):
            self._forget_deleted_sdk_layer(layer_id, layer)
            layer = None

        if layer is None:
            previous = self._sdkLayerDescriptors.get(layer_id)
            if previous is None:
                return False

            restored = {**previous, **descriptor}
            restored["source"] = {
                **(previous.get("source") or {}),
                **(descriptor.get("source") or {}),
            }

            return self.add_sdk_layer(restored) is not None
        source = descriptor.get("source") or {}
        if source.get("kind") == "mvt" and isinstance(layer, QgsVectorTileLayer):
            prepared = self._prepare_mvt_descriptor(descriptor)
            if prepared is None:
                return False
            updated = self._refresh_mvt_layer(layer, prepared)
            self._sdkLayerDescriptors[layer_id] = dict(updated)
            layer.setCustomProperty(
                "imajnet.sdkZIndex", float(updated.get("zIndex") or 0)
            )
            self._update_mvt_cache_view()
            if "visible" in descriptor:
                self.set_sdk_layer_visibility(layer_id, descriptor.get("visible"))
            self._sync_sdk_render_order()
            return True

        if layer is None or not isinstance(layer, QgsRasterLayer):
            return False

        if source.get("kind") != "wms":
            return False

        previous = self._sdkLayerDescriptors.get(layer_id, {})
        self._sdkLayerDescriptors[layer_id] = dict(descriptor)
        layer.setCustomProperty(
            "imajnet.sdkZIndex", float(descriptor.get("zIndex") or 0)
        )
        if source == previous.get("source") and descriptor.get(
            "legend"
        ) != previous.get("legend"):
            self._configure_sdk_wms_legend(layer, layer_id, descriptor)
            self._sync_sdk_render_order()
            return True

        replacement = self._sdk_wms_layer(descriptor)
        if replacement is None:
            return False

        if not replacement.isValid():
            error = replacement.error().summary()

            ImajnetLog.error(
                f"[WMS] Unable to update SDK WMS layer {layer_id}: {error}"
            )

            return False

        previous_source = layer.source()
        previous_name = layer.name()
        # Keep the existing layer title — never rename on WMS refresh.
        layer.setDataSource(replacement.source(), previous_name, "wms")
        self._configure_sdk_wms_legend(layer, layer_id, descriptor)
        if not layer.isValid():
            # Keep the existing visible layer usable if QGIS rejects the new
            # provider configuration after the standalone validation.
            layer.setDataSource(previous_source, previous_name, "wms")
            self._configure_sdk_wms_legend(layer, layer_id, previous)
            ImajnetLog.error(f"[WMS] Unable to update SDK WMS layer {layer_id}")

            return False

        if layer_id == self.IMAJNET_WMS_LAYER_ID:
            self._toc_facades.adopt_surveys_layer(layer)

        self._sync_sdk_render_order()
        return True

    def refresh_sdk_map_layer(self, layer_id):
        if not self._sdkLoginReady:
            return False

        if layer_id in self._pendingAuthenticatedLayers:
            return True

        layer = self._sdkLayers.get(layer_id)
        if layer is None:
            return False

        if isinstance(layer, QgsVectorTileLayer):
            descriptor = self._sdkLayerDescriptors.get(layer_id)
            if descriptor is None:
                return False
            self._sdkLayerDescriptors[layer_id] = self._refresh_mvt_layer(
                layer, descriptor
            )
            self.iface.mapCanvas().refresh()
            return True

        provider = layer.dataProvider()
        if provider is not None and hasattr(provider, "reloadData"):
            provider.reloadData()
        layer.triggerRepaint()
        self.iface.mapCanvas().refresh()

        return True

    def set_sdk_layer_visibility(
        self, layer_id, visible, from_toc=False, reason="state"
    ):
        # TOC checkbox changes are already protected in toc_facade.
        if from_toc:
            return self._set_sdk_layer_visibility(layer_id, visible, from_toc, reason)
        # Protect SDK-driven facade changes before render-order synchronization.
        return self._with_sdk_structure_guard(
            lambda: self._set_sdk_layer_visibility(layer_id, visible, from_toc, reason)
        )

    def _set_sdk_layer_visibility(
        self, layer_id, visible, from_toc=False, reason="state"
    ):
        if not self._sdkLoginReady:
            return False

        visible = bool(visible)
        layer_key = str(layer_id)

        pending = self._pendingAuthenticatedLayers.get(layer_id)
        if pending is not None:
            if not from_toc:
                pending["visible"] = visible
            return True

        layer = self._sdkLayers.get(layer_id)
        if layer is None:
            return False

        if from_toc:
            effective = bool(visible and self._sdkLayerVisibility.get(layer_key, True))
        else:
            self._sdkLayerVisibility[layer_key] = visible
            if reason != "zoom" and visible:
                self._toc_facades.clear_user_hidden(layer_id)

            self._toc_facades.sync_facade_from_layer(layer_id)
            effective = bool(
                visible and self._toc_facades.preferred_sdk_visibility(layer_id, True)
            )

        node = getProject().layerTreeRoot().findLayer(layer.id())
        previous = self._sdk_structure_guard
        self._sdk_structure_guard = True
        try:
            if node is not None:
                node.setItemVisibilityChecked(effective)
            self._sync_sdk_render_order()
        finally:
            self._sdk_structure_guard = previous

        if effective:
            layer.triggerRepaint()
            self.iface.mapCanvas().refresh()

        return True

    def imajnetLayerWillBeDeleted(self):
        self._imajnetTilesLayer = None

    def canvasCrs(self):
        mapCanvas = self.iface.mapCanvas()
        crs = mapCanvas.mapSettings().destinationCrs()
        return crs

    def setMapCrs(self, coordRefSys):
        mapCanvas = self.iface.mapCanvas()
        # On the fly
        canvasCrs = self.canvasCrs()
        if canvasCrs != coordRefSys:
            # try:
            # coordTrans = QgsCoordinateTransform(canvasCrs, coordRefSys,
            #                                    getProject())
            # extMap = mapCanvas.extent()
            # extMap = coordTrans.transform(
            #    extMap, QgsCoordinateTransform.ForwardTransform)
            mapCanvas.setDestinationCrs(coordRefSys)
            mapCanvas.freeze(False)
            # mapCanvas.setExtent(extMap)
            # except Exception:
            # pass

    def _native_imajnet_crs(self):
        coord_ref_sys = QgsCoordinateReferenceSystem()
        if not coord_ref_sys.createFromOgcWmsCrs("EPSG:3857"):
            coord_ref_sys.createFromOgcWmsCrs("EPSG:900913")
        return coord_ref_sys

    def remove_imajnet_tiles_layer(self):
        if self._imajnetTilesLayer is None:
            return

        self.remove_sdk_layer(self.IMAJNET_WMS_LAYER_ID)
        self._imajnetTilesLayer = None
