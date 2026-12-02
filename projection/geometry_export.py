"""Clip / thin geometries and remap per-vertex heights for projection export."""

import json
import math

from qgis.core import Qgis, QgsGeometry, QgsMultiPoint

# Match sdk panoramic MAX_VERTICES_PER_OBJECT.
MAX_PART_VERTICES = 2500


def geometry_parts(geojson):
    kind = geojson["type"]
    coords = geojson.get("coordinates", [])
    if kind == "Point":
        return [[coords]]
    if kind == "MultiPoint":
        return [[point] for point in coords]
    if kind == "LineString":
        return [coords]
    if kind == "MultiLineString":
        return coords
    if kind == "Polygon":
        return coords[:1]
    if kind == "MultiPolygon":
        return [polygon[0] for polygon in coords if polygon]
    return []


def geometry_has_finite_z(geometry):
    try:
        return any(
            point.is3D() and math.isfinite(point.z()) for point in geometry.vertices()
        )
    except (AttributeError, TypeError, RuntimeError):
        return False


def clip_geometry_to_rect(geometry, rect):
    if geometry is None or geometry.isEmpty() or not rect.isFinite():
        return QgsGeometry()

    # Clipping ZM points can drop Z; keep the original points inside the bounds.
    if geometry.type() == Qgis.GeometryType.Point:
        if not geometry.isMultipart():
            return (
                QgsGeometry(geometry)
                if rect.contains(geometry.asPoint())
                else QgsGeometry()
            )

        points = QgsMultiPoint()
        for point in geometry.constGet():
            if rect.contains(point.x(), point.y()):
                points.addGeometry(point.clone())

        return QgsGeometry(points)

    clipped = (
        geometry.clipped(rect)
        if hasattr(geometry, "clipped")
        else geometry.intersection(QgsGeometry.fromRect(rect))
    )
    return clipped if clipped and not clipped.isEmpty() else QgsGeometry()


def downsample_ring(points, max_vertices=MAX_PART_VERTICES):
    if len(points) <= max_vertices:
        return points
    closed = len(points) > 1 and points[0] == points[-1]
    body = points[:-1] if closed else points
    if len(body) <= 2:
        return points
    step = (len(body) - 1) / (max_vertices - (2 if closed else 1))
    sampled = [body[0]]
    index = 0.0
    while len(sampled) < max_vertices - (1 if closed else 0):
        index += step
        next_index = min(round(index), len(body) - 1)
        if body[next_index] != sampled[-1]:
            sampled.append(body[next_index])
        if next_index >= len(body) - 1:
            break
    if sampled[-1] != body[-1]:
        sampled.append(body[-1])
    if closed:
        sampled.append(sampled[0])
    return sampled


def simplify_if_dense(geometry, rect, max_vertices=MAX_PART_VERTICES):
    """Douglas-Peucker only when over the projection budget. GEOS simplify drops Z."""
    if geometry is None or geometry.isEmpty() or not rect.isFinite():
        return geometry

    # Points need no simplification; it can drop their Z.
    if geometry.type() == Qgis.GeometryType.Point:
        return geometry

    try:
        count = sum(1 for _ in geometry.vertices())
    except (AttributeError, TypeError, RuntimeError):
        return geometry
    if count <= max_vertices:
        return geometry

    tolerance = max(abs(rect.width()), abs(rect.height())) * 0.002
    if tolerance <= 0:
        return geometry
    try:
        simplified = geometry.simplify(tolerance)
    except Exception:  # noqa: BLE001
        return geometry
    return simplified if simplified and not simplified.isEmpty() else geometry


def parse_heights(value, export_attribute_value):
    exported = export_attribute_value(value)
    if exported is None:
        return []
    if isinstance(exported, (int, float)):
        return [exported] if math.isfinite(exported) else []
    if isinstance(exported, str):
        values = []
        for part in exported.split(","):
            try:
                number = float(part.strip())
            except ValueError:
                continue
            if math.isfinite(number):
                values.append(number)
        return values
    if isinstance(exported, list):
        values = []
        for item in exported:
            values.extend(parse_heights(item, export_attribute_value))
        return values
    return []


def vertices_with_heights(geometry, height_values):
    try:
        parts = geometry_parts(json.loads(geometry.asJson()))
    except (TypeError, ValueError, json.JSONDecodeError):
        return []

    vertices = []
    index = 0
    for part in parts:
        for point in part:
            if not isinstance(point, (list, tuple)) or len(point) < 2:
                continue
            if len(height_values) == 1:
                height = height_values[0]
            elif index < len(height_values):
                height = height_values[index]
            else:
                height = None
            vertices.append((point[0], point[1], height))
            index += 1
    return vertices


def nearest_height(point, sources):
    best_height = None
    best_dist = float("inf")
    for x, y, height in sources:
        dist = (x - point[0]) ** 2 + (y - point[1]) ** 2
        if dist < best_dist:
            best_dist = dist
            best_height = height
    return best_height
