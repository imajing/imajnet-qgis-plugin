from ..utils.imajnet_log import ImajnetLog

BRIDGE_METHOD_NAMES = frozenset(
    {
        "addSdkMapLayer",
        "centerMapToPosition",
        "fitSdkMapExtent",
        "getCurrentZoomLevel",
        "getSdkMapViewExtent",
        "getSdkMapViewSize",
        "removeSdkMapLayer",
        "refreshSdkMapLayer",
        "setMapZoomLevel",
        "setSdkMapLayerVisibility",
        "setSdkMapLayerFeatures",
        "setSdkLocalOverlays",
        "updateSdkMapLayer",
        "onImajnetActivated",
        "onImajnetDeactivated",
        "setBrowserLogoutUrl",
        "downloadFile",
        "downloadExport",
        "saveBlobDownload",
        "getLocale",
        "imajnetLoginSuccess",
        "saveSettings",
        "loadSettings",
        "version",
        "highlightFeature",
        "unHighlightFeature",
        "getMapCenter",
        "createSdkObject",
        "getProjectedLayers",
        "getProjectedFeatures",
        "onFeatureClick",
        "getAdditionalMetadata",
        "requestSpatialPolygon",
        "cancelSpatialPolygon",
        "setObjectLabelsVisible",
        "log",
    }
)


def bridge_json_value(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, dict):
        return {key: bridge_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [bridge_json_value(item) for item in value]

    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        pass
    return str(value)


class BridgeDispatcher:
    def __init__(self, bridge):
        self._bridge = bridge

    def dispatch(self, request):
        request_id = request.get("id")

        try:
            method_name = request.get("method")
            args = request.get("args", [])

            if not isinstance(request_id, str) or not request_id:
                raise ValueError("Bridge request requires an id")
            if method_name not in BRIDGE_METHOD_NAMES or not isinstance(args, list):
                raise ValueError("Invalid bridge method or args")
            if self._bridge is None:
                raise RuntimeError("PyImajnet bridge unavailable")

            result = getattr(self._bridge, method_name)(*args)
            return {
                "type": "response",
                "id": request_id,
                "ok": True,
                "result": bridge_json_value(result),
            }
        # RPC failures must be returned regardless of which bridge method or
        # QGIS API raised them.
        except Exception as exc:  # noqa: BLE001
            ImajnetLog.error(f"WebSocket bridge call failed: {exc}")

            return {
                "type": "response",
                "id": request_id,
                "ok": False,
                "error": {"code": "METHOD_FAILED", "message": str(exc)},
            }

    def clear(self):
        self._bridge = None
