# pylint: disable=import-error,no-name-in-module
# pyright: reportMissingImports=false

from __future__ import annotations

from qgis.core import (
    Qgis,
    QgsCoordinateTransform,
    QgsCsException,
    QgsFeatureRequest,
    QgsGeometry,
    QgsPointXY,
    QgsRectangle,
    QgsVectorTileLayer,
)
from qgis.gui import QgsRubberBand

from ..utils.crs_utils import transformed_bounds, transformed_geometry
from ..utils.layer_utils import getProject

CLICK_HIT_LIMIT = 25
ZONE_HIT_LIMIT = 100
CLICK_PER_LAYER_LIMIT = 8
ZONE_PER_LAYER_LIMIT = 50
CLICK_TOLERANCE_PX = 8
CLICK_DRAG_THRESHOLD_PX = 6


def rubber_band_geometry(canvas):
    scene = canvas.scene() if canvas is not None else None
    if scene is None:
        return None

    best = None
    best_vertices = 0
    for item in scene.items():
        if not isinstance(item, QgsRubberBand):
            continue
        try:
            count = int(item.numberOfVertices())
        except (AttributeError, RuntimeError, TypeError):
            continue
        if count < 3 or count <= best_vertices:
            continue
        best_vertices = count
        best = item

    if best is None:
        return None
    try:
        geometry = best.asGeometry()
    except (AttributeError, RuntimeError):
        return None
    if geometry is None or geometry.isEmpty():
        return None
    return geometry


def zone_geometry(canvas):
    geometry = rubber_band_geometry(canvas)
    if geometry is None or geometry.isEmpty():
        return None
    if geometry.type() == Qgis.GeometryType.Point:
        return None

    bbox = geometry.boundingBox()
    if bbox is None or not bbox.isFinite() or bbox.isEmpty():
        return None

    resolution = max(canvas.mapUnitsPerPixel(), 1e-9)
    if max(bbox.width(), bbox.height()) < resolution * 2:
        return None
    return geometry


def probe_geometry(canvas, press_pos, release_pos):
    transform = canvas.getCoordinateTransform()
    if max(
        abs(release_pos.x() - press_pos.x()),
        abs(release_pos.y() - press_pos.y()),
    ) <= CLICK_DRAG_THRESHOLD_PX:
        point = transform.toMapCoordinates(release_pos.x(), release_pos.y())
        return QgsGeometry.fromPointXY(QgsPointXY(point))

    rect = QgsRectangle(
        transform.toMapCoordinates(press_pos.x(), press_pos.y()),
        transform.toMapCoordinates(release_pos.x(), release_pos.y()),
    )
    rect.normalize()
    return QgsGeometry.fromRect(rect)


def identify_probe_geometry(canvas, press_pos=None, release_pos=None):
    geometry = zone_geometry(canvas)
    if geometry is not None:
        return geometry
    if press_pos is None or release_pos is None:
        return None
    return probe_geometry(canvas, press_pos, release_pos)


def collect_identify_hits(canvas, layer_manager, map_geometry, *, limit=None):
    if layer_manager is None or map_geometry is None or map_geometry.isEmpty():
        return []

    map_crs = canvas.mapSettings().destinationCrs()
    project = getProject()
    resolution = canvas.mapUnitsPerPixel()
    is_click = map_geometry.type() == Qgis.GeometryType.Point
    if limit is None:
        limit = CLICK_HIT_LIMIT if is_click else ZONE_HIT_LIMIT
    per_layer_limit = CLICK_PER_LAYER_LIMIT if is_click else ZONE_PER_LAYER_LIMIT
    tolerance = max(resolution * CLICK_TOLERANCE_PX, 1e-9)

    if is_click:
        click = map_geometry.asPoint()
        map_rect = QgsRectangle(
            click.x() - tolerance,
            click.y() - tolerance,
            click.x() + tolerance,
            click.y() + tolerance,
        )
    else:
        click = map_geometry.boundingBox().center()
        map_rect = map_geometry.boundingBox()

    hits = []
    for layer in layer_manager.gis_object_layers():
        if len(hits) >= limit:
            break

        to_layer = QgsCoordinateTransform(map_crs, layer.crs(), project)
        area = transformed_bounds(
            click,
            map_rect,
            to_layer,
            failure_context=(
                "identify-hit-skipped",
                "Identify",
                "Identify hit skipped",
            ),
        )
        if area is None:
            continue
        point_in_layer, layer_rect = area

        search = None
        if not is_click:
            try:
                search = transformed_geometry(map_geometry, to_layer)
            except QgsCsException:
                continue
            if search is None or search.isEmpty():
                continue

        if isinstance(layer, QgsVectorTileLayer):
            _collect_mvt_hits(
                hits,
                layer,
                layer_rect,
                resolution,
                search=search,
                is_click=is_click,
                limit=limit,
            )
            continue

        point_geom = QgsGeometry.fromPointXY(point_in_layer)
        max_dist = max(layer_rect.width(), layer_rect.height())
        layer_hits = 0
        for feature in layer.getFeatures(
            QgsFeatureRequest().setFilterRect(layer_rect)
        ):
            geometry = feature.geometry()
            if geometry is None or geometry.isEmpty():
                continue
            if is_click:
                try:
                    if geometry.distance(point_geom) > max_dist:
                        continue
                except (AttributeError, TypeError, RuntimeError):
                    continue
            else:
                try:
                    if not geometry.intersects(search):
                        continue
                except (AttributeError, TypeError, RuntimeError):
                    continue
            hits.append((layer, feature))
            layer_hits += 1
            if layer_hits >= per_layer_limit or len(hits) >= limit:
                break
    return hits


def _collect_mvt_hits(hits, layer, layer_rect, resolution, *, search, is_click, limit):
    cache = getattr(layer.renderer(), "cache", None)
    if cache is None:
        return

    if is_click:
        find = getattr(cache, "find", None)
        if find is None:
            return
        feature = find(
            layer_rect,
            layer.crs(),
            resolution,
            prefer_roadname=False,
            merge_related=False,
        )
        if feature is not None:
            hits.append((layer, feature))
        return

    find_all = getattr(cache, "find_all", None)
    if find_all is None or search is None:
        return
    for feature in find_all(
        layer_rect,
        layer.crs(),
        resolution,
        prefer_roadname=False,
        limit=max(1, limit - len(hits)),
    ):
        geometry = feature.geometry()
        if geometry is None or geometry.isEmpty():
            continue
        try:
            if not geometry.intersects(search):
                continue
        except (AttributeError, TypeError, RuntimeError):
            continue
        hits.append((layer, feature))
        if len(hits) >= limit:
            break
