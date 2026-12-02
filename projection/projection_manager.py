"""Export user vector layers as integrator projections for the SDK."""

import json
import math
from contextlib import contextmanager

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsExpression,
    QgsExpressionContextUtils,
    QgsFeatureRequest,
    QgsGeometry,
    QgsRectangle,
    QgsRenderContext,
    QgsRuleBasedLabeling,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import QDate, QDateTime, Qt, QTime

from ..creation.creation_manager import CreationManager
from ..utils.crs_utils import transformed_geometry
from ..utils.imajnet_log import ImajnetLog
from ..utils.layer_utils import getProject, isLayerReadable
from .geometry_export import (
    clip_geometry_to_rect,
    downsample_ring,
    geometry_has_finite_z,
    geometry_parts,
    nearest_height,
    parse_heights,
    simplify_if_dense,
    vertices_with_heights,
)
from .point_icons import point_icon_data_url, point_radius

# Re-export for existing callers (map tools / bridge).
__all__ = [
    "clip_geometry_to_rect",
    "projected_features",
    "projected_layers",
]


@contextmanager
def _projection_renderer(layer, map_settings):
    context = QgsRenderContext.fromMapSettings(map_settings)
    context.expressionContext().appendScope(QgsExpressionContextUtils.layerScope(layer))
    renderer = layer.renderer().clone() if layer.renderer() else None
    if renderer:
        renderer.startRender(context, layer.fields())
    try:
        yield renderer, context
    finally:
        if renderer:
            renderer.stopRender(context)


def _rgba(color, opacity=1):
    return (
        f"rgba({color.red()},{color.green()},{color.blue()},{color.alphaF() * opacity})"
    )


def _feature_label(layer, feature, context):
    if layer.labeling() is None:
        return None

    expression_context = context.expressionContext()
    expression_context.setFeature(feature)
    labeling = layer.labeling()
    if isinstance(labeling, QgsRuleBasedLabeling):
        labels = [
            text
            for settings in _matching_label_settings(labeling.rootRule(), context)
            if (text := _label_text(settings, layer, feature, expression_context))
        ]
        return list(dict.fromkeys(labels)) or None

    return _label_text(labeling.settings(), layer, feature, expression_context)


def _matching_label_settings(rule, context):
    if not rule.active():
        return []

    if rule.filterExpression() and not rule.isElse():
        expression = QgsExpression(rule.filterExpression())
        if not _export_attribute_value(
            expression.evaluate(context.expressionContext())
        ):
            return []

    result = [rule.settings()] if rule.settings() is not None else []
    matched = False
    for child in rule.children():
        if child.isElse():
            continue

        settings = _matching_label_settings(child, context)
        matched = matched or bool(settings)
        result.extend(settings)
    if not matched:
        for child in rule.children():
            if child.isElse():
                result.extend(_matching_label_settings(child, context))

    return result


def _label_text(settings, layer, feature, expression_context):
    if not settings.fieldName:
        return None

    if settings.isExpression:
        value = QgsExpression(settings.fieldName).evaluate(expression_context)
    elif settings.fieldName in layer.fields().names():
        value = feature[settings.fieldName]
    else:
        return None

    value = _export_attribute_value(value)
    return str(value) if value is not None else None


def _feature_appearance(renderer, feature, context, geometry_type):
    if renderer is None:
        return {}

    context.expressionContext().setFeature(feature)
    symbols = [
        symbol for symbol in renderer.symbolsForFeature(feature, context) if symbol
    ]
    if not symbols:
        return {}

    symbol = symbols[0]
    color = _rgba(symbol.color(), symbol.opacity())
    style = {"fill": color, "stroke": color, "strokeWidth": 2, "dash": []}
    selection_color = _rgba(context.selectionColor())
    hover_style = {"fill": selection_color, "stroke": selection_color}

    if geometry_type == 0:
        radius = point_radius(symbol, context)
        style["radius"] = radius
        hover_style["radius"] = radius * 1.125
        return {
            "style": style,
            "icon": point_icon_data_url(symbols, context),
            "hoverStyle": hover_style,
        }
    if geometry_type == 1:
        style["fill"] = "transparent"
        style["strokeWidth"] = context.convertToPainterUnits(
            symbol.width(), symbol.outputUnit()
        )
    else:
        symbol_layer = symbol.symbolLayer(0)
        if symbol_layer is not None and hasattr(symbol_layer, "strokeColor"):
            style["stroke"] = _rgba(symbol_layer.strokeColor(), symbol.opacity())
        if symbol_layer is not None and hasattr(symbol_layer, "strokeWidth"):
            style["strokeWidth"] = context.convertToPainterUnits(
                symbol_layer.strokeWidth(), symbol_layer.strokeWidthUnit()
            )

    return {"style": style, "hoverStyle": hover_style}


def _safe_feature_appearance(renderer, feature, context, layer):
    try:
        return _feature_appearance(
            renderer, feature, context, int(layer.geometryType())
        )
    except (AttributeError, TypeError, ValueError, RuntimeError) as exc:
        ImajnetLog.warning(
            f"Unable to export projection style for {layer.name()}/{feature.id()}: {exc}; "
            "using SDK default style"
        )
        return {}


# Keys reserved by the SDK ProjectedLayer contract (not attribute schema entries).
_PROJECTED_LAYER_KEYS = {
    "id",
    "label",
    "displayName",
    "type",
    "project",
    "editable",
    "showLabels",
    "zIndex",
    "height",
    "groundOffset",
    "scale",
    "heightAttribute",
    "labelAttribute",
    "attributes",
    "features",
    "onProjectChange",
}


def _attribute_type(field):
    """Expose text and numeric fields usable by the SDK layer panel."""
    type_name = str(field.typeName() or "").lower()
    if "[]" in type_name or type_name.endswith("list"):
        if any(token in type_name for token in ("string", "text", "varchar")):
            return "string[]"

        if any(
            token in type_name
            for token in ("int", "long", "double", "real", "float", "numeric")
        ):
            return "number[]"

        return None
    try:
        if field.isNumeric():
            return "number"
    except (AttributeError, RuntimeError):
        pass

    if type_name in ("string", "text", "varchar", "char") or "string" in type_name:
        return "string"

    try:
        from qgis.PyQt.QtCore import QVariant

        if field.type() == QVariant.String:
            return "string"
    except (AttributeError, ImportError, RuntimeError, TypeError):
        pass

    return None


def _layer_attributes(layer):
    attributes = []
    for field in layer.fields():
        name = field.name()
        if not name or name in _PROJECTED_LAYER_KEYS:
            continue
        attr_type = _attribute_type(field)
        if attr_type is None:
            continue
        attributes.append({"name": name, "type": attr_type})

    return attributes


def _export_attribute_value(value):
    """Make values JSON-safe without dropping or parsing array entries."""
    if value is None:
        return None
    if isinstance(value, (QDate, QDateTime, QTime)):
        return value.toString(Qt.DateFormat.ISODate) if value.isValid() else None
    if isinstance(value, (list, tuple)):
        return [_export_attribute_value(item) for item in value]
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    try:
        text = str(value).strip()
    except (TypeError, ValueError):
        return None
    return text or None


def projected_layers():
    result = []
    for layer in getProject().layerTreeRoot().layerOrder():
        if not isinstance(layer, QgsVectorLayer) or not isLayerReadable(layer):
            continue

        if layer.customProperty("imajnet.sdkLayerId", ""):
            continue
        if layer.customProperty("imajnet.tocFacade", ""):
            continue

        descriptor = {
            "id": layer.id(),
            "displayName": layer.name(),
            "type": ("Point", "Line", "Polygon")[int(layer.geometryType())],
            # Users opt in through the SDK projected-layers panel.
            "project": False,
            "editable": CreationManager._can_create_sdk_object(layer),
            "attributes": _layer_attributes(layer),
        }

        # 2D layers default to ground projection; Z layers use vertex heights.
        if not QgsWkbTypes.hasZ(layer.wkbType()):
            descriptor["groundOffset"] = 0

        result.append(descriptor)

    return result


def projected_features(context, layers, map_settings):
    project = getProject()
    extent = context.get("extent") or {}
    bounds = [extent.get(key) for key in ("minX", "minY", "maxX", "maxY")]
    if not all(
        isinstance(value, (int, float)) and math.isfinite(value) for value in bounds
    ):
        return []

    result = []
    for descriptor in layers:
        layer = project.mapLayer(descriptor.get("id", ""))
        if not isinstance(layer, QgsVectorLayer) or not isLayerReadable(layer):
            continue
        if (
            layer.customProperty("imajnet.sdkLayerId", "")
            or layer.customProperty("imajnet.tocFacade", "")
            or descriptor.get("project") is False
        ):
            continue
        try:
            search = QgsCoordinateTransform(
                QgsCoordinateReferenceSystem("EPSG:3857"), layer.crs(), project
            ).transformBoundingBox(QgsRectangle(*bounds))
            has_z = QgsWkbTypes.hasZ(layer.wkbType())
            source_crs = layer.crs3D() if has_z else layer.crs()
            transform_z = has_z and source_crs.hasVerticalAxis()
            to_wgs84 = QgsCoordinateTransform(
                source_crs,
                # EPSG:4979 keeps ellipsoid height; 4326 does not.
                QgsCoordinateReferenceSystem("EPSG:4979" if has_z else "EPSG:4326"),
                project,
            )
            request = QgsFeatureRequest().setFilterRect(search)
            with _projection_renderer(layer, map_settings) as (
                renderer,
                render_context,
            ):
                layer_features = [
                    (
                        feature,
                        _safe_feature_appearance(
                            renderer, feature, render_context, layer
                        ),
                        _feature_label(layer, feature, render_context),
                    )
                    for feature in layer.getFeatures(request)
                ]
            for feature, appearance, label in layer_features:
                field_names = layer.fields().names()
                height_attribute = descriptor.get("heightAttribute")
                height_values = (
                    parse_heights(feature[height_attribute], _export_attribute_value)
                    if height_attribute and height_attribute in field_names
                    else []
                )

                source_geometry = QgsGeometry(feature.geometry())
                source_has_finite_z = geometry_has_finite_z(source_geometry)
                geometry = clip_geometry_to_rect(source_geometry, search)
                if geometry.isEmpty():
                    continue

                geometry = simplify_if_dense(geometry, search)
                if geometry.isEmpty():
                    continue

                if has_z:
                    geometry = transformed_geometry(
                        geometry, to_wgs84, transform_z=transform_z
                    )
                else:
                    geometry.transform(to_wgs84)

                height_sources = []
                if height_values:
                    sample = QgsGeometry(feature.geometry())
                    if has_z:
                        sample = transformed_geometry(
                            sample, to_wgs84, transform_z=transform_z
                        )
                    else:
                        sample.transform(to_wgs84)
                    height_sources = vertices_with_heights(sample, height_values)

                for part_index, part in enumerate(
                    geometry_parts(json.loads(geometry.asJson()))
                ):
                    part = downsample_ring(part)
                    coordinates = []
                    for point in part:
                        coordinate = {"lon": point[0], "lat": point[1]}
                        if height_sources:
                            height = nearest_height(point, height_sources)
                            if height is not None and math.isfinite(height):
                                coordinate["height"] = height
                        elif (
                            source_has_finite_z
                            and len(point) > 2
                            and math.isfinite(point[2])
                        ):
                            coordinate["height"] = point[2]
                        coordinates.append(coordinate)

                    if not coordinates:
                        continue

                    attrs = {}
                    for attribute in (
                        height_attribute,
                        descriptor.get("labelAttribute"),
                    ):
                        if not attribute or attribute not in field_names:
                            continue
                        exported = _export_attribute_value(feature[attribute])
                        if exported is None:
                            continue
                        attrs[attribute] = exported

                    result.append(
                        {
                            "id": json.dumps([layer.id(), feature.id(), part_index]),
                            "groupId": json.dumps([layer.id(), feature.id()]),
                            "layerId": layer.id(),
                            "type": ("Point", "Line", "Polygon")[
                                int(layer.geometryType())
                            ],
                            "geometry": coordinates,
                            "attrs": attrs,
                            "label": label,
                            **appearance,
                        }
                    )
        except QgsCsException as error:
            ImajnetLog.critical_throttled(
                f"projection-transform-{layer.id()}",
                f"[Projection] [CRS] Layer {layer.name()!r} skipped: {error}",
            )
            continue

    return result
