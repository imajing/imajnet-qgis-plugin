from qgis.core import (
    QgsMapLayer,
    QgsProject,
)

from .imajnet_log import ImajnetLog


def getProject():
    return QgsProject.instance()


def isLayerReadable(layer):
    if layer.type() != QgsMapLayer.LayerType.VectorLayer:
        ImajnetLog.info(f"Ignoring layer<{layer.name()}>, not a vector layer")
        return False
    if layer.geometryType() > 2:
        ImajnetLog.info(f"Ignoring layer<{layer.name()}>, bad geometry type")
        return False
    if not layer.isValid():
        ImajnetLog.info(f"Ignoring layer<{layer.name()}>, not valid")
        return False
    return True


def getFeatureFromLayer(layerId, featureId):
    layer = getProject().mapLayer(layerId)
    if layer is None:
        return None
    try:
        feature = layer.getFeature(int(featureId))
    except (TypeError, ValueError):
        return None
    return feature if feature.isValid() else None
