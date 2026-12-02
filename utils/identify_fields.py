from __future__ import annotations

from qgis.core import Qgis, QgsEditorWidgetSetup


IDENTIFIER_FIELD = "uid"
IDENTIFY_FIELDS = ("uid", "type", "label")

_TYPE_NAME = {
    Qgis.GeometryType.Point: "Point",
    Qgis.GeometryType.Line: "Line",
    Qgis.GeometryType.Polygon: "Polygon",
}


def identify_memory_fields_uri():
    return "&field=".join(f"{name}:string" for name in IDENTIFY_FIELDS)


def identify_feature_values(feature, *, geometry_type=None, max_chars=120):
    values = {}
    for name in IDENTIFY_FIELDS:
        if name == "type":
            values[name] = _TYPE_NAME.get(geometry_type, "Unknown")
            continue
        index = feature.fields().indexOf(name)
        value = feature.attribute(index) if index >= 0 else None
        text = "" if value is None else str(value)
        values[name] = text[:max_chars]
    return values


def configure_identify_layer(layer):
    layer.setDisplayExpression(f'"{IDENTIFIER_FIELD}"')
    if IDENTIFIER_FIELD in IDENTIFY_FIELDS:
        return
    index = layer.fields().indexOf(IDENTIFIER_FIELD)
    if index >= 0:
        layer.setEditorWidgetSetup(index, QgsEditorWidgetSetup("Hidden", {}))
