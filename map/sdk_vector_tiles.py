"""Draw SDK vector tiles in QGIS and keep their features for hover and clicks."""

from collections import OrderedDict
from threading import Lock
from urllib.parse import quote

from qgis.core import (
    Qgis,
    QgsExpression,
    QgsFeature,
    QgsGeometry,
    QgsProperty,
    QgsRectangle,
    QgsSpatialIndex,
    QgsSymbolLayer,
    QgsVectorLayer,
    QgsVectorTileBasicLabeling,
    QgsVectorTileBasicLabelingStyle,
    QgsVectorTileBasicRenderer,
    QgsVectorTileBasicRendererStyle,
    QgsVectorTileLayer,
    QgsVectorTileMatrixSet,
)


def _apply_feature_colors(symbol, geometry_type):
    """Use each feature's color, with the same checks and fallback as gecko."""

    pattern = r"(?i)^(#[0-9a-f]{3}|#[0-9a-f]{6}|rgba?\(.+\))$"
    # The symbol already has the default color chosen by the SDK.
    fallback = QgsExpression.quotedValue(symbol.color().name())
    color = QgsProperty.fromExpression(
        "with_variable('feature_color', trim(to_string(\"color\")), "
        f"CASE WHEN regexp_match(@feature_color, {QgsExpression.quotedValue(pattern)}) "
        f"THEN @feature_color ELSE {fallback} END)"
    )
    keys = (
        (QgsSymbolLayer.Property.StrokeColor,)
        if geometry_type == Qgis.GeometryType.Line
        else (QgsSymbolLayer.Property.FillColor, QgsSymbolLayer.Property.StrokeColor)
        if geometry_type == Qgis.GeometryType.Point
        else (QgsSymbolLayer.Property.FillColor,)
    )
    for symbol_layer in symbol.symbolLayers():
        for key in keys:
            symbol_layer.setDataDefinedProperty(key, color)


class _RenderedFeatureCache:
    """Keep recent tile features so mouse lookups do not need to load tiles."""

    def __init__(self):
        self.lock = Lock()
        self.epoch = 0
        self.tiles = OrderedDict()
        self.view = None
        self._merged_features = {}

    def _keep(self, snapshot):
        if self.view is None:
            return False
        bounds, crs, resolution = self.view
        _, _, tile_crs, tile_resolution, tile_bounds = snapshot
        return (
            crs == tile_crs
            and abs(resolution - tile_resolution) <= resolution * 1e-6
            and bounds.intersects(tile_bounds)
        )

    def set_view(self, bounds, crs, resolution):
        if bounds is None:
            with self.lock:
                self.view = None
                self.tiles.clear()
                self._merged_features.clear()
            return

        # Keep the visible area plus a small margin for short pans.
        bounds = QgsRectangle(bounds)
        bounds.scale(1.25)
        with self.lock:
            self.view = (bounds, crs, resolution)
            self.tiles = OrderedDict(
                (key, snapshot)
                for key, snapshot in self.tiles.items()
                if self._keep(snapshot)
            )

    def clear(self):
        with self.lock:
            self.epoch += 1
            self.tiles.clear()
            self._merged_features.clear()

    def publish(self, epoch, tiles):
        with self.lock:
            if epoch != self.epoch:
                return
            for key, snapshot in tiles:
                if not self._keep(snapshot):
                    continue
                self.tiles[key] = snapshot
                self.tiles.move_to_end(key)
            self._merged_features.clear()

    @staticmethod
    def _attribute_identity(feature, prefer_roadname=False):
        fields = feature.fields()
        values = {field.name(): feature.attribute(field.name()) for field in fields}
        keys = (
            ("roadname", "uid", "fid", "id")
            if prefer_roadname
            else ("uid", "fid", "id", "roadname")
        )
        for key in keys:
            value = values.get(key)
            if value is None:
                continue
            text = str(value).strip()
            if text:
                return key, text
        return None

    def _matching_features(self, snapshots, crs, resolution, identity):
        key, value = identity
        matched = []
        for (
            _index,
            features,
            rendered_crs,
            rendered_resolution,
            _tile_bounds,
        ) in snapshots:
            if (
                crs != rendered_crs
                or abs(resolution - rendered_resolution) > resolution * 1e-6
            ):
                continue
            for feature in features.values():
                attribute = (
                    feature.attribute(key)
                    if feature.fields().indexOf(key) >= 0
                    else None
                )
                if attribute is None:
                    continue

                if str(attribute).strip() == value:
                    matched.append(feature)

        return matched

    @staticmethod
    def _merge_feature_geometries(features):
        geoms = [
            QgsGeometry(feature.geometry())
            for feature in features
            if feature.geometry() is not None and not feature.geometry().isEmpty()
        ]
        if not geoms:
            return None
        if len(geoms) == 1:
            return geoms[0]
        try:
            merged = QgsGeometry.unaryUnion(geoms)
        except Exception:  # noqa: BLE001
            merged = None
        if merged is not None and not merged.isEmpty():
            return merged
        return QgsGeometry.collectGeometry(geoms)

    def find(self, bounds, crs, resolution, prefer_roadname=False, merge_related=True):
        with self.lock:
            snapshots = list(reversed(self.tiles.values()))
            merged_features = self._merged_features

        center = QgsGeometry.fromPointXY(bounds.center())
        max_dist = max(bounds.width(), bounds.height())
        closest = None
        closest_distance = float("inf")

        for (
            index,
            features,
            rendered_crs,
            rendered_resolution,
            _tile_bounds,
        ) in snapshots:
            if (
                crs != rendered_crs
                or abs(resolution - rendered_resolution) > resolution * 1e-6
            ):
                continue

            for feature_id in index.intersects(bounds):
                feature = features[feature_id]
                geometry = feature.geometry()
                if geometry is None or geometry.isEmpty():
                    continue
                if not geometry.boundingBox().intersects(bounds):
                    continue
                distance = geometry.distance(center)
                if distance > max_dist or distance >= closest_distance:
                    continue
                closest = feature
                closest_distance = distance

        if closest is None:
            return None

        identity = self._attribute_identity(closest, prefer_roadname=prefer_roadname)
        if identity is None or not merge_related:
            return closest

        cache_key = (crs.authid() if hasattr(crs, "authid") else str(crs), identity)
        cached = merged_features.get(cache_key)
        if cached is not None:
            return cached

        related = self._matching_features(snapshots, crs, resolution, identity)
        if len(related) <= 1:
            merged_features[cache_key] = closest
            return closest

        merged_geometry = self._merge_feature_geometries(related)
        if merged_geometry is None or merged_geometry.isEmpty():
            merged_features[cache_key] = closest
            return closest

        combined = QgsFeature(closest)
        combined.setGeometry(merged_geometry)
        merged_features[cache_key] = combined
        return combined

    def find_all(self, bounds, crs, resolution, prefer_roadname=False, limit=100):
        with self.lock:
            snapshots = list(reversed(self.tiles.values()))

        hits = []
        seen = set()
        for (
            index,
            features,
            rendered_crs,
            rendered_resolution,
            _tile_bounds,
        ) in snapshots:
            if (
                crs != rendered_crs
                or abs(resolution - rendered_resolution) > resolution * 1e-6
            ):
                continue

            for feature_id in index.intersects(bounds):
                feature = features[feature_id]
                geometry = feature.geometry()
                if geometry is None or geometry.isEmpty():
                    continue
                if not geometry.boundingBox().intersects(bounds):
                    continue
                identity = self._attribute_identity(
                    feature, prefer_roadname=prefer_roadname
                )
                key = identity or ("__id__", feature.id(), feature_id)
                if key in seen:
                    continue
                seen.add(key)
                hits.append(feature)
                if len(hits) >= limit:
                    return hits
        return hits


class _CachingVectorTileRenderer(QgsVectorTileBasicRenderer):
    """Let QGIS draw the tiles, then copy their features for hover and clicks."""

    def __init__(self, renderer, matrix_set, cache=None):
        super().__init__(renderer)
        # Drawing changes symbol state, so each render job needs its own copy.
        self.setStyles(
            [QgsVectorTileBasicRendererStyle(style) for style in renderer.styles()]
        )
        self.cache = cache if cache is not None else _RenderedFeatureCache()
        self._matrix_set = QgsVectorTileMatrixSet(matrix_set)
        self._epoch = self.cache.epoch

    def clone(self):
        return _CachingVectorTileRenderer(self, self._matrix_set, self.cache)

    def startRender(self, context, tileZoom, tileRange):
        super().startRender(context, tileZoom, tileRange)
        self._tiles = []

    def renderTile(self, tile, context):
        super().renderTile(tile, context)
        features = {}
        index = QgsSpatialIndex()
        # Keep coordinates in the layer's CRS, just like the WFS in-memory layers.
        for layer_name in tile.layers():
            for original in tile.layerFeatures(layer_name):
                if not self.willRenderFeature(
                    original, tile.renderZoomLevel(), layer_name, context
                ):
                    continue

                feature = QgsFeature(original)
                cache_id = len(features)
                features[cache_id] = feature
                indexed_feature = QgsFeature(feature)
                indexed_feature.setId(cache_id)
                index.addFeature(indexed_feature)

        crs = context.coordinateTransform().sourceCrs()
        resolution = context.mapToPixel().mapUnitsPerPixel()
        tile_bounds = self._matrix_set.tileMatrix(tile.id().zoomLevel()).tileExtent(
            tile.id()
        )
        self._tiles.append(
            (
                (crs.toWkt(), resolution, tile.id().toString()),
                (index, features, crs, resolution, tile_bounds),
            )
        )

    def stopRender(self, context):
        super().stopRender(context)

        if context.renderingStopped():
            return

        self.cache.publish(self._epoch, self._tiles)


def create_vector_tile_layer(
    descriptor, symbol_from_paint, badge_labeling, object_labeling=None
):
    config = descriptor.get("source") or {}
    geometry_type = {
        "point": Qgis.GeometryType.Point,
        "line": Qgis.GeometryType.Line,
        "polygon": Qgis.GeometryType.Polygon,
    }.get(config.get("geometryType"))

    if not config.get("url") or geometry_type is None:
        return None

    zmax = max(0, min(24, int(descriptor.get("maxZoom") or 22)))
    encoded_uri = (
        f"type=xyz&url={quote(str(config['url']), safe='')}&zmin=0&zmax={zmax}"
    )
    layer = QgsVectorTileLayer(
        encoded_uri,
        descriptor.get("layerName") or str(descriptor["id"]),
    )

    if not layer.isValid():
        return layer

    layer_id = str(descriptor["id"])
    paint = config.get("paint") or {}
    symbol = symbol_from_paint(paint, geometry_type)

    if layer_id not in ("roads", "pr"):
        _apply_feature_colors(symbol, geometry_type)

    style = QgsVectorTileBasicRendererStyle(layer_id, "", geometry_type)
    fields = config.get("fields") or []
    if fields:
        columns = ", ".join(QgsExpression.quotedColumnRef(field) for field in fields)
        style.setFilterExpression(f"array_length(array({columns})) > 0")
    style.setSymbol(symbol)
    renderer = QgsVectorTileBasicRenderer()
    renderer.setStyles([style])
    layer.setRenderer(_CachingVectorTileRenderer(renderer, layer.tileMatrixSet()))

    opacity = paint.get("opacity")
    if opacity is not None:
        try:
            layer.setOpacity(max(0.0, min(1.0, float(opacity))))
        except (TypeError, ValueError):
            pass

    if layer_id == "pr":
        scratch = QgsVectorLayer("Point?crs=EPSG:3857", "badge style", "memory")
        badge_labeling(scratch, paint.get("marker") or {})
        settings = scratch.labeling().settings()
        settings.fieldName = "number"
        label_style = QgsVectorTileBasicLabelingStyle()
        label_style.setStyleName("Milestones")
        label_style.setGeometryType(Qgis.GeometryType.Point)
        label_style.setLabelSettings(settings)
        labeling = QgsVectorTileBasicLabeling()
        labeling.setStyles([label_style])
        layer.setLabeling(labeling)
        layer.setLabelsEnabled(True)
    elif descriptor.get("objectType") and object_labeling:
        object_labeling(layer, geometry_type)

    return layer
