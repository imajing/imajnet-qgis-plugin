# pylint: disable=import-error,no-name-in-module
# pyright: reportMissingImports=false

from __future__ import annotations

from qgis.core import (
    Qgis,
    QgsCoordinateTransform,
    QgsCsException,
    QgsFeature,
    QgsFillSymbol,
    QgsGeometry,
    QgsPointXY,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)
from qgis.gui import QgsMapToolIdentify
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QEvent, QObject, QPoint, Qt

from ..layer_tree.toc_facade import layer_has_flag, set_layer_flags, set_layer_private
from ..utils.crs_utils import transformed_geometry
from ..utils.identify_fields import (
    configure_identify_layer,
    identify_feature_values,
    identify_memory_fields_uri,
)
from ..utils.layer_utils import getProject
from .identify_hits import collect_identify_hits, identify_probe_geometry
from .imajnet_map_tool import ImajnetMapTool


class IdentifyHandler(QObject):
    def __init__(self, iface, layer_manager=None, parent=None):
        super().__init__(parent)
        self.iface = iface
        self._layer_manager = layer_manager
        self._canvas = iface.mapCanvas()
        self._viewport = None
        self._press_pos = None
        self._active = False
        self._proxy_layer = None
        if layer_manager is not None:
            layer_manager.identify_handler = self
        self._canvas.mapToolSet.connect(self._on_map_tool_set)
        self._on_map_tool_set(self._canvas.mapTool(), None)

    def close(self):
        try:
            self._canvas.mapToolSet.disconnect(self._on_map_tool_set)
        except (TypeError, RuntimeError):
            pass
        self._set_watching(False)
        self.remove_proxy_layers()
        if self._layer_manager is not None:
            self._layer_manager.identify_handler = None

    def proxy_layers_top_to_bottom(self):
        if self._proxy_layer is None or sip.isdeleted(self._proxy_layer):
            return []
        return [self._proxy_layer]

    def remove_proxy_layers(self):
        proxy = self._proxy_layer
        self._proxy_layer = None
        if proxy is None or sip.isdeleted(proxy):
            return
        try:
            getProject().removeMapLayer(proxy.id())
        except RuntimeError:
            pass

    def _on_map_tool_set(self, new_tool, _old_tool=None):
        watching = isinstance(new_tool, QgsMapToolIdentify) and not isinstance(
            new_tool, ImajnetMapTool
        )
        self._set_watching(watching)
        if watching:
            self._clear_sdk_identifiable()
        else:
            self._truncate_proxy()

    def _set_watching(self, watching):
        if watching == self._active:
            return
        self._active = watching
        if watching:
            self._viewport = self._canvas.viewport()
            if self._viewport is not None:
                self._viewport.installEventFilter(self)
            return
        if self._viewport is not None:
            try:
                self._viewport.removeEventFilter(self)
            except RuntimeError:
                pass
        self._viewport = None
        self._press_pos = None

    def eventFilter(self, watched, event):
        if not self._active or watched is not self._viewport:
            return super().eventFilter(watched, event)
        if event.type() == QEvent.Type.MouseButtonPress:
            if event.button() == Qt.MouseButton.LeftButton:
                self._press_pos = QPoint(event.pos())
                self._clear_sdk_identifiable()
            elif event.button() == Qt.MouseButton.RightButton:
                try:
                    self._stage_proxies(identify_probe_geometry(self._canvas))
                except Exception:
                    pass
        elif (
            event.type() == QEvent.Type.MouseButtonRelease
            and event.button() == Qt.MouseButton.LeftButton
            and self._press_pos is not None
        ):
            try:
                self._stage_proxies(
                    identify_probe_geometry(
                        self._canvas,
                        press_pos=self._press_pos,
                        release_pos=QPoint(event.pos()),
                    )
                )
            except Exception:
                pass
            self._press_pos = None
        return super().eventFilter(watched, event)

    def _clear_sdk_identifiable(self):
        manager = self._layer_manager
        if manager is None:
            return
        for layer in manager._sdkLayers.values():
            if layer is None or sip.isdeleted(layer):
                continue
            if layer_has_flag(layer, "Identifiable"):
                set_layer_flags(layer, identifiable=False)

    def _stage_proxies(self, map_geometry):
        if map_geometry is None or map_geometry.isEmpty():
            return
        self._load_proxies(
            collect_identify_hits(self._canvas, self._layer_manager, map_geometry)
        )

    def _truncate_proxy(self):
        proxy = self._proxy_layer
        if proxy is None or sip.isdeleted(proxy):
            return
        try:
            provider = proxy.dataProvider()
            if hasattr(provider, "truncate"):
                provider.truncate()
            else:
                provider.deleteFeatures([f.id() for f in proxy.getFeatures()])
            proxy.updateExtents()
            proxy.triggerRepaint()
        except (AttributeError, RuntimeError):
            pass

    def _ensure_proxy_layer(self):
        proxy = self._proxy_layer
        if proxy is not None and not sip.isdeleted(proxy) and proxy.isValid():
            configure_identify_layer(proxy)
            return proxy

        fields = identify_memory_fields_uri()
        uri = f"Polygon?crs=EPSG:4326&field={fields}" if fields else "Polygon?crs=EPSG:4326"
        proxy = QgsVectorLayer(uri, "Imajnet Identify", "memory")
        proxy.setCustomProperty("skipMemoryLayersCheck", 1)
        proxy.setCustomProperty("imajnet.identifyProxy", 1)
        proxy.setRenderer(
            QgsSingleSymbolRenderer(
                QgsFillSymbol.createSimple(
                    {"color": "0,0,0,0", "outline_style": "no", "style": "no"}
                )
            )
        )
        set_layer_private(proxy, True)
        set_layer_flags(
            proxy, private=True, removable=False, searchable=False, identifiable=True
        )
        configure_identify_layer(proxy)
        getProject().addMapLayer(proxy, False)
        node = getProject().layerTreeRoot().insertLayer(0, proxy)
        if node is not None:
            node.setItemVisibilityChecked(True)
        self._proxy_layer = proxy
        return proxy

    def _sync_proxy_canvas(self):
        manager = self._layer_manager
        proxy = self._ensure_proxy_layer()
        root = getProject().layerTreeRoot()
        if root.findLayer(proxy.id()) is None:
            node = root.insertLayer(0, proxy)
            if node is not None:
                node.setItemVisibilityChecked(True)
        set_layer_flags(
            proxy, private=True, removable=False, searchable=False, identifiable=True
        )
        if manager is None:
            return
        previous = manager._render_order_guard
        manager._render_order_guard = True
        try:
            order = manager._build_custom_layer_order(root)
            root.setHasCustomLayerOrder(True)
            root.setCustomLayerOrder(order)
            visible = []
            for layer in order:
                if layer is None or sip.isdeleted(layer):
                    continue
                node = root.findLayer(layer.id())
                if node is not None and node.isVisible():
                    visible.append(layer)
            self._canvas.setLayers(visible)
        finally:
            manager._render_order_guard = previous

    def _load_proxies(self, hits):
        self._clear_sdk_identifiable()
        self._truncate_proxy()
        proxy = self._ensure_proxy_layer()
        project = getProject()
        resolution = self._canvas.mapUnitsPerPixel()
        center = self._canvas.extent().center()
        try:
            to_proxy = QgsCoordinateTransform(
                self._canvas.mapSettings().destinationCrs(), proxy.crs(), project
            )
            p0 = to_proxy.transform(center)
            p1 = to_proxy.transform(QgsPointXY(center.x() + resolution, center.y()))
            radius = max(
                ((p1.x() - p0.x()) ** 2 + (p1.y() - p0.y()) ** 2) ** 0.5 * 4, 1e-9
            )
        except QgsCsException:
            radius = 1e-5

        features = []
        for source_layer, feature in hits:
            geometry = feature.geometry()
            if geometry is None or geometry.isEmpty():
                continue
            try:
                geometry = transformed_geometry(
                    geometry,
                    QgsCoordinateTransform(source_layer.crs(), proxy.crs(), project),
                )
            except QgsCsException:
                continue
            if geometry.type() == Qgis.GeometryType.Point:
                proxy_geometry = geometry.buffer(radius, 4)
            else:
                proxy_geometry = QgsGeometry.fromRect(geometry.boundingBox())
            if proxy_geometry is None or proxy_geometry.isEmpty():
                continue
            proxy_feature = QgsFeature(proxy.fields())
            proxy_feature.setGeometry(proxy_geometry)
            for name, value in identify_feature_values(
                feature, geometry_type=feature.geometry().type()
            ).items():
                index = proxy_feature.fields().indexOf(name)
                if index >= 0:
                    proxy_feature.setAttribute(index, value)
            features.append(proxy_feature)

        if features:
            proxy.dataProvider().addFeatures(features)
            proxy.updateExtents()
            proxy.triggerRepaint()
        self._sync_proxy_canvas()
