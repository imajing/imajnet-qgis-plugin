"""

/***************************************************************************
 *                                                                         *
 *   Map tool used to send events to the imajnet sdk                       *
 *                                                                         *
 ***************************************************************************/
"""

import json

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsFeatureRequest,
    QgsGeometry,
    QgsProject,
    QgsRectangle,
    QgsRenderContext,
    QgsSpatialIndex,
    QgsVectorTileLayer,
)
from qgis.gui import QgsMapTool, QgsMapToolIdentify
from qgis.PyQt.QtCore import QEvent, Qt, QTimer

from ..projection.projection_manager import _projection_renderer
from ..utils.crs_utils import transformed_bounds
from ..utils.imajnet_log import ImajnetLog
from ..utils.imajnet_utils import ImajnetUtils


class ImajnetMapTool(QgsMapToolIdentify, QgsMapTool):
    _imajnetPluginWindow = None
    _clickMode = False
    dragging = False

    def __init__(self, imajnetPlugin):
        QgsMapToolIdentify.__init__(self, imajnetPlugin.iface.mapCanvas())
        self._imajnetPluginWindow = imajnetPlugin.dockwidget
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._imajnetPlugin = imajnetPlugin
        self.dragging = False
        # Optional SDK feature interaction state. To remove map-driven hover,
        # single-click, and double-click behavior, remove this state/timer,
        # the matching feature branches in the canvas event handlers, and the
        # qgis:feature-* listeners in qgisMapInteractions.ts. Map navigation can
        # remain independently through the qgis:navigate event.
        self.currentMarkerLayer = None
        self.currentMarkerId = None
        self.currentHoverFeature = None
        self._currentProjectionIds = []
        self._projection_hover_cell = None
        self._projection_hover_cell_ids = []
        self._sticky_projection = None
        self._hover_cell = None
        self._mvt_point_radius_px = {}
        self._projection_spatial_index = {}
        self._projection_hit_geoms = {}
        self._featureCursorActive = False
        self._pendingSdkClick = None
        self._ignoreNextRelease = False
        self._singleClickTimer = QTimer(self)
        self._singleClickTimer.setSingleShot(True)
        self._singleClickTimer.timeout.connect(self._emit_pending_sdk_click)
        self._hover_move_timer = QTimer(self)
        self._hover_move_timer.setSingleShot(True)
        self._hover_move_timer.timeout.connect(self._process_pending_hover_move)
        self._pending_hover_pos = None
        self._hover_event_targets = ()

    def invalidate_projection_hit_cache(self):
        """Rebuild feature picking after user layers change."""
        self._imajnetPluginWindow._PyImajnet._clear_feature_highlight()
        self._currentProjectionIds = []
        self._projection_spatial_index.clear()
        self._projection_hit_geoms.clear()
        self._projection_hover_cell = None
        self._projection_hover_cell_ids = []
        self._sticky_projection = None
        self._hover_cell = None

    def activate(self):
        """Watch for leave and blur events while this tool is active."""
        super().activate()
        self._hover_event_targets = (
            self.canvas(),
            self.canvas().viewport(),
            self._imajnetPlugin.iface.mainWindow(),
        )
        for target in self._hover_event_targets:
            target.installEventFilter(self)

    def eventFilter(self, watched, event):
        """Clear hover when the pointer leaves or QGIS loses focus."""
        if watched in self._hover_event_targets and event.type() in (
            QEvent.Type.Leave,
            QEvent.Type.WindowDeactivate,
        ):
            self._clear_map_hover()

        return super().eventFilter(watched, event)

    def _clear_map_hover(self):
        """Cancel pending hover updates and clear highlights and popups."""
        self._hover_move_timer.stop()
        self._pending_hover_pos = None
        self._set_projection_hover([])
        self._clear_hover_feature()
        self._sticky_projection = None
        self._hover_cell = None
        self._projection_hover_cell = None
        self._projection_hover_cell_ids = []
        self._set_feature_cursor(False)

    def setClickMode(self, clickMode):
        self._clickMode = clickMode

    def _emit_socket_event(self, event_name, payload):
        socket_bridge = getattr(
            self._imajnetPluginWindow._PyImajnet, "_socket_bridge", None
        )

        if socket_bridge is None:
            return False

        socket_bridge.emit(event_name, payload)
        return True

    def canvasPressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.canvas().setCursor(Qt.CursorShape.ClosedHandCursor)

    def _set_feature_cursor(self, active):
        self._featureCursorActive = bool(active)
        cursor = (
            Qt.CursorShape.PointingHandCursor
            if self._featureCursorActive
            else Qt.CursorShape.OpenHandCursor
        )
        self.canvas().setCursor(cursor)

    def canvasMoveEvent(self, event):
        if event.buttons() == Qt.MouseButton.LeftButton:
            self._hover_move_timer.stop()
            self._pending_hover_pos = None
            self._set_projection_hover([])
            self._clear_hover_feature()
            self._sticky_projection = None
            self._hover_cell = None
            self.dragging = True
            self.canvas().panAction(event)
            return

        self._pending_hover_pos = (event.pos().x(), event.pos().y())
        if not self._hover_move_timer.isActive():
            self._hover_move_timer.start(16)

    def _process_pending_hover_move(self):
        pending = self._pending_hover_pos
        self._pending_hover_pos = None
        if pending is None:
            return
        self._handle_hover_move(pending[0], pending[1])

    def _emit_road_hover_options(self, x, y, map_point):
        point = ImajnetUtils.transformQgisMapCoordToImajnetCoord(
            self.canvas(), map_point
        )
        if point is None:
            return

        coordinate = json.loads(point)
        self._emit_socket_event(
            "qgis:feature-hover-in",
            {
                "feature": self.currentHoverFeature,
                "layerId": self.currentMarkerLayer,
                "options": {
                    "coordinate": [coordinate["lon"], coordinate["lat"]],
                    "x": x,
                    "y": y,
                },
            },
        )

    def _handle_hover_move(self, x, y):
        cell = (int(x) // 4, int(y) // 4)
        map_point = self.canvas().getCoordinateTransform().toMapCoordinates(x, y)

        if cell == self._hover_cell:
            if self.currentMarkerLayer == "roads" and self.currentHoverFeature:
                self._emit_road_hover_options(x, y, map_point)
            return

        self._hover_cell = cell
        def _apply_projection_hover_path(projection_ids):
            self._clear_hover_feature()
            self._set_projection_hover(projection_ids)
            self._set_feature_cursor(bool(projection_ids))

        sdk_hover, projection_hit = self._ordered_feature_at(x, y, merge_related=False)
        if projection_hit:
            _apply_projection_hover_path(projection_hit["ids"])
            return
        if sdk_hover is None:
            _apply_projection_hover_path([])
            return

        self._set_projection_hover([])
        self._sticky_projection = None
        self._set_feature_cursor(True)
        layer_name, feature = sdk_hover
        properties = feature.get("properties") or {}
        feature_id = feature.get("id")
        if feature_id is None:
            feature_id = properties.get("uid")
        if feature_id is None:
            feature_id = properties.get("id")

        point = ImajnetUtils.transformQgisMapCoordToImajnetCoord(
            self.canvas(), map_point
        )
        if point is None:
            self._clear_hover_feature()
            self._set_feature_cursor(False)
            return

        coordinate = json.loads(point)
        options = {
            "coordinate": [coordinate["lon"], coordinate["lat"]],
            "x": x,
            "y": y,
        }

        same_feature = (
            self.currentMarkerLayer == layer_name and self.currentMarkerId == feature_id
        )
        if not same_feature and layer_name == "roads" and properties.get("roadname"):
            merged = self._sdk_feature_at(x, y, include_mvt=True, merge_related=True)
            if merged is not None:
                layer_name, feature = merged
                feature_id = feature.get("id") or feature_id

        self._set_hover_feature(layer_name, feature_id, feature, options)

    def _apply_projection_map_highlight(self, ids):
        bridge = self._imajnetPluginWindow._PyImajnet
        if not ids:
            bridge._clear_feature_highlight()
            return
        try:
            layer_id, feature_id, _part = json.loads(ids[0])
        except (TypeError, ValueError, json.JSONDecodeError):
            bridge._clear_feature_highlight()
            return
        layer = QgsProject.instance().mapLayer(layer_id)
        if layer is None:
            bridge._clear_feature_highlight()
            return
        bridge._highlight_vector_feature(layer, feature_id)

    def _set_projection_hover(self, ids, map_point=None):
        ids = list(ids) if ids else []
        if ids == self._currentProjectionIds:
            return
        self._currentProjectionIds = ids
        self._apply_projection_map_highlight(ids)
        self._emit_socket_event("qgis:projection-hover", {"ids": ids})

    def _projection_at(self, x, y, for_navigation=False):
        cell = (int(x) // 4, int(y) // 4, for_navigation)
        if cell == self._projection_hover_cell:
            return list(self._projection_hover_cell_ids)
        hit = self._projection_hit(x, y, for_navigation=for_navigation)
        ids = hit["ids"] if hit else []
        self._projection_hover_cell = cell
        self._projection_hover_cell_ids = list(ids)
        if hit and hit.get("map_bbox") is not None:
            self._sticky_projection = {"ids": list(ids), "map_bbox": hit["map_bbox"]}
        else:
            self._sticky_projection = None
        return ids

    def _projection_spatial_index_for(self, layer):
        provider = layer.dataProvider()
        extent = layer.extent()
        stamp = (
            provider.featureCount() if provider is not None else -1,
            extent.xMinimum(),
            extent.yMinimum(),
            extent.xMaximum(),
            extent.yMaximum(),
        )
        cached = self._projection_spatial_index.get(layer.id())
        if cached is not None and cached[0] == stamp:
            return cached[1]
        index = QgsSpatialIndex(
            layer.getFeatures(QgsFeatureRequest().setNoAttributes())
        )
        self._projection_hit_geoms[layer.id()] = {}
        self._projection_spatial_index[layer.id()] = (stamp, index)
        return index

    def _projection_hit_geometry(self, layer, fid):
        layer_id = layer.id()
        cache = self._projection_hit_geoms.setdefault(layer_id, {})
        if fid in cache:
            return cache[fid]
        geometry = None
        try:
            request = QgsFeatureRequest().setFilterFid(int(fid)).setNoAttributes()
            feature = next(layer.getFeatures(request), None)
            if feature is not None and feature.isValid():
                geometry = feature.geometry()
        except (RuntimeError, TypeError, ValueError):
            geometry = None
        if geometry is None or geometry.isEmpty():
            cache[fid] = None
            return None
        cache[fid] = geometry
        if len(cache) > 512:
            cache.pop(next(iter(cache)))
        return geometry

    def _projection_hit(self, x, y, for_navigation=False, only_layer=None):
        try:
            return self._projection_hit_impl(
                x, y, for_navigation=for_navigation, only_layer=only_layer
            )
        except (QgsCsException, RuntimeError) as error:
            ImajnetLog.debug(
                f"[Hit Detection] QGIS feature hit test unavailable: {error}"
            )
            return None

    def _projection_hit_impl(self, x, y, for_navigation=False, only_layer=None):
        bridge = self._imajnetPluginWindow._PyImajnet
        projected = getattr(bridge, "_projected_feature_ids", {})
        enabled_layers = getattr(bridge, "_projected_layer_ids", set()) or set()

        if not (enabled_layers if for_navigation else projected):
            return None

        canvas = self.canvas()
        position = canvas.getCoordinateTransform().toMapCoordinates(x, y)
        project = QgsProject.instance()
        map_crs = canvas.mapSettings().destinationCrs()
        to_wgs = QgsCoordinateTransform(
            map_crs,
            QgsCoordinateReferenceSystem("EPSG:4326"),
            project,
        )

        for layer in canvas.layers():
            if only_layer is not None and layer is not only_layer:
                continue

            features = projected.get(layer.id()) or {}
            eligible = (
                layer.id() in enabled_layers if for_navigation else bool(features)
            )
            if not eligible or not layer.isInScaleRange(canvas.scale()):
                continue

            kind = layer.geometryType()
            radius_px = 6 if kind == Qgis.GeometryType.Point else 0
            if kind == Qgis.GeometryType.Line:
                context = QgsRenderContext.fromMapSettings(canvas.mapSettings())
                renderer = layer.renderer()
                radius_px = (
                    max(
                        (
                            context.convertToPainterUnits(
                                symbol.width(),
                                symbol.outputUnit(),
                                symbol.mapUnitScale(),
                            )
                            / 2
                            for symbol in renderer.symbols(context)
                        ),
                        default=0,
                    )
                    if renderer
                    else 0
                )
            tolerance = canvas.mapUnitsPerPixel() * radius_px
            bounds = QgsRectangle(
                position.x() - tolerance,
                position.y() - tolerance,
                position.x() + tolerance,
                position.y() + tolerance,
            )
            to_layer = QgsCoordinateTransform(map_crs, layer.crs(), project)
            area = self._transformed_hit_area(
                position,
                bounds,
                to_layer,
                failure_context=(
                    "projection-hit-skipped",
                    "Hit Detection",
                    "QGIS feature hit test skipped",
                ),
            )
            if area is None:
                continue

            point_in_layer, layer_bounds = area
            point_geom = QgsGeometry.fromPointXY(point_in_layer)
            # Rectangle width is the diameter, not the picking radius.
            max_dist = max(layer_bounds.width(), layer_bounds.height()) / 2
            index = None
            candidate_fids = []
            try:
                index = self._projection_spatial_index_for(layer)
                candidate_fids = list(index.intersects(layer_bounds) or [])
            except RuntimeError:
                request = (
                    QgsFeatureRequest()
                    .setFilterRect(layer_bounds)
                    .setNoAttributes()
                    .setLimit(8)
                )
                candidate_fids = [f.id() for f in layer.getFeatures(request)]

            if not for_navigation:
                candidate_fids = [fid for fid in candidate_fids if fid in features]

            if index is not None and len(candidate_fids) > 1:
                try:
                    near = list(
                        index.nearestNeighbor(point_in_layer, len(candidate_fids)) or []
                    )
                    candidate_set = set(candidate_fids)
                    ordered = [fid for fid in near if fid in candidate_set]
                    for fid in candidate_fids:
                        if fid not in ordered:
                            ordered.append(fid)
                    candidate_fids = ordered
                except RuntimeError:
                    pass

            best_fid = None
            best_dist = max_dist
            for fid in candidate_fids:
                geometry = self._projection_hit_geometry(layer, fid)
                if geometry is None or geometry.isEmpty():
                    continue

                try:
                    dist = geometry.distance(point_geom)
                except RuntimeError:
                    continue
                if dist < 0:
                    continue
                feature_max_dist = max_dist
                if kind == Qgis.GeometryType.Line:
                    feature = layer.getFeature(fid)
                    with _projection_renderer(layer, canvas.mapSettings()) as (
                        renderer,
                        context,
                    ):
                        if renderer is None:
                            continue

                        context.expressionContext().setFeature(feature)
                        symbols = renderer.symbolsForFeature(feature, context)
                        radius = max(
                            (
                                context.convertToPainterUnits(
                                    symbol.width(),
                                    symbol.outputUnit(),
                                    symbol.mapUnitScale(),
                                )
                                / 2
                                for symbol in symbols
                            ),
                            default=0,
                        )

                    feature_max_dist = max_dist * radius / radius_px if radius_px else 0

                if dist <= min(best_dist, feature_max_dist):
                    best_dist = dist
                    best_fid = fid
                    if best_dist == 0:
                        break

            if best_fid is None:
                continue

            fid = best_fid
            ids = features.get(fid, [])
            target = to_wgs.transform(position)
            sticky_bbox = QgsRectangle(bounds)

            return {
                "ids": ids or [json.dumps([layer.id(), fid, 0])],
                "id": json.dumps([layer.id(), fid, 0]),
                "coordinate": {"lon": target.x(), "lat": target.y()},
                "map_bbox": sticky_bbox,
                "map_point": position,
            }

        return None

    def _mvt_hit_radius_px(self, layer):
        layer_key = layer.id()
        cached = self._mvt_point_radius_px.get(layer_key)
        if cached is not None:
            return cached
        radius = max(
            (
                style.symbol().size() / 2
                for style in layer.renderer().styles()
                if style.geometryType() == Qgis.GeometryType.Point
                and style.symbol() is not None
            ),
            default=0,
        )
        self._mvt_point_radius_px[layer_key] = radius
        return radius

    def _ordered_feature_at(self, x, y, merge_related=True):
        bridge = self._imajnetPluginWindow._PyImajnet
        sdk_ids = {layer.id() for layer in bridge.layerManager.sdk_vector_layers()}
        projected_ids = getattr(bridge, "_projected_layer_ids", set()) or set()
        for layer in self.canvas().layers():
            if layer.id() in sdk_ids:
                hit = self._sdk_feature_at(
                    x,
                    y,
                    include_mvt=True,
                    merge_related=merge_related,
                    only_layer=layer,
                )
                if hit is not None:
                    return hit, None

            elif layer.id() in projected_ids:
                hit = self._projection_hit(x, y, for_navigation=True, only_layer=layer)
                if hit is not None:
                    return None, hit

        return None, None

    _transformed_hit_area = staticmethod(transformed_bounds)

    def _sdk_feature_at(
        self, x, y, include_mvt=False, merge_related=True, only_layer=None
    ):
        layer_manager = self._imajnetPluginWindow._PyImajnet.layerManager
        layers = layer_manager.sdk_vector_layers()
        if not layers:
            return None

        map_point = self.canvas().getCoordinateTransform().toMapCoordinates(x, y)
        # Keep hover and click detection close to the visible feature.
        tolerance = self.canvas().mapUnitsPerPixel() * 4
        map_rect = QgsRectangle(
            map_point.x() - tolerance,
            map_point.y() - tolerance,
            map_point.x() + tolerance,
            map_point.y() + tolerance,
        )
        if not map_rect.isFinite():
            return None

        # Look up features already in memory; do not fetch tiles on mouse movement.
        map_crs = self.canvas().mapSettings().destinationCrs()
        project = QgsProject.instance()
        for layer in layers:
            if only_layer is not None and layer is not only_layer:
                continue

            hit_rect = QgsRectangle(map_rect)
            if isinstance(layer, QgsVectorTileLayer):
                radius = self._mvt_hit_radius_px(layer)
                hit_rect.grow(max(0, radius + 2 - 4) * self.canvas().mapUnitsPerPixel())
            to_layer = QgsCoordinateTransform(map_crs, layer.crs(), project)
            area = self._transformed_hit_area(
                map_point,
                hit_rect,
                to_layer,
                failure_context=(
                    "sdk-hit-skipped",
                    "Hit Detection",
                    "SDK feature hit test skipped",
                ),
            )
            if area is None:
                continue

            point_in_layer, layer_rect = area

            if isinstance(layer, QgsVectorTileLayer):
                if include_mvt:
                    layer_id = str(layer.customProperty("imajnet.sdkLayerId") or "")
                    feature = layer.renderer().cache.find(
                        layer_rect,
                        layer.crs(),
                        self.canvas().mapUnitsPerPixel(),
                        prefer_roadname=(layer_id == "roads"),
                        merge_related=merge_related and layer_id == "roads",
                    )
                    if feature is not None:
                        return layer_manager.sdk_hover_payload(layer, feature)

                continue

            point_in_layer = QgsGeometry.fromPointXY(point_in_layer)
            max_dist = max(layer_rect.width(), layer_rect.height())
            candidates = layer.getFeatures(
                QgsFeatureRequest().setFilterRect(layer_rect)
            )
            for feature in candidates:
                geometry = feature.geometry()
                if geometry is None or geometry.isEmpty():
                    continue
                if geometry.distance(point_in_layer) > max_dist:
                    continue
                payload = layer_manager.sdk_hover_payload(layer, feature)
                if payload is not None:
                    return payload

        return None

    def _set_hover_feature(self, layer_name, feature_id, feature, options=None):
        if self.currentMarkerLayer == layer_name and self.currentMarkerId == feature_id:
            if layer_name == "roads" and options:
                self._emit_socket_event(
                    "qgis:feature-hover-in",
                    {
                        "feature": self.currentHoverFeature,
                        "layerId": layer_name,
                        "options": options,
                    },
                )

            return

        self._clear_hover_feature()
        payload = {"feature": feature, "layerId": layer_name}

        if options:
            payload["options"] = options

        self._emit_socket_event("qgis:feature-hover-in", payload)
        self.currentMarkerLayer = layer_name
        self.currentMarkerId = feature_id
        self.currentHoverFeature = feature

    def _clear_hover_feature(self):
        if self.currentMarkerLayer is None:
            return

        self._emit_socket_event(
            "qgis:feature-hover-out",
            {
                "feature": self.currentHoverFeature,
                "layerId": self.currentMarkerLayer,
            },
        )
        self.currentMarkerLayer = None
        self.currentMarkerId = None
        self.currentHoverFeature = None

    def _schedule_sdk_click(self, layer_name, feature):
        self._pendingSdkClick = (layer_name, feature)
        self._singleClickTimer.start(250)

    def _emit_pending_sdk_click(self):
        pending = self._pendingSdkClick
        self._pendingSdkClick = None

        if pending is None:
            return

        layer_name, feature = pending
        self._emit_socket_event(
            "qgis:feature-click",
            {"feature": feature, "layerId": layer_name},
        )

    def canvasDoubleClickEvent(self, event):
        # Optional SDK double-click integration. Removing this handler also lets
        # QGIS handle double-clicks without opening an SDK object popup.
        if event.button() != Qt.MouseButton.LeftButton:
            return

        self._singleClickTimer.stop()
        self._pendingSdkClick = None
        sdk_feature, _projection_hit = self._ordered_feature_at(
            event.pos().x(), event.pos().y()
        )

        if sdk_feature is None or sdk_feature[0] == "roads":
            return

        layer_name, feature = sdk_feature
        self._ignoreNextRelease = True
        self._emit_socket_event(
            "qgis:feature-double-click",
            {"feature": feature, "layerId": layer_name},
        )
        event.accept()

    def canvasReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._ignoreNextRelease:
                self._ignoreNextRelease = False
                self._set_feature_cursor(self._featureCursorActive)
                return

            if self.dragging == True:
                self.dragging = False
                self.canvas().panActionEnd(event.pos())

            else:
                x = event.pos().x()
                y = event.pos().y()
                sdk_feature, projection_hit = self._ordered_feature_at(x, y)

                if sdk_feature is not None and sdk_feature[0] != "roads":
                    layer_name, feature = sdk_feature
                    self._schedule_sdk_click(layer_name, feature)
                    self._set_feature_cursor(True)
                    return

                if projection_hit:
                    self._emit_socket_event("qgis:projection-click", projection_hit)
                    self._set_feature_cursor(True)
                    return

                point = (
                    self.canvas().getCoordinateTransform().toMapCoordinates(x, y)
                )
                imajnetCoord = ImajnetUtils.transformQgisMapCoordToImajnetCoord(
                    self.canvas(), (point)
                )
                if imajnetCoord is None:
                    self._set_feature_cursor(False)
                    return

                position = json.loads(imajnetCoord)
                self._emit_socket_event(
                    "qgis:navigate",
                    {
                        "lon": position["lon"],
                        "lat": position["lat"],
                        "oriented": bool(self._clickMode),
                    },
                )

        self._set_feature_cursor(self._featureCursorActive)

    def deactivate(self):
        """Stop watching events and clear pending hover and click actions."""
        for target in self._hover_event_targets:
            target.removeEventFilter(self)
        self._hover_event_targets = ()
        self._clear_map_hover()
        self._singleClickTimer.stop()
        self._pendingSdkClick = None
        self._ignoreNextRelease = False
        self._imajnetPlugin.uncheckImajnetActions()
