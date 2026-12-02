from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsPoint,
    QgsPointXY,
)

from .crs_utils import transformed_point
from .imajnet_log import ImajnetLog
from .layer_utils import getProject


class ImajnetUtils:
    imajnetProj = QgsCoordinateReferenceSystem("EPSG:4326")

    @staticmethod
    def _iter_js_points(pointsArray):
        if pointsArray is None:
            return []

        if isinstance(pointsArray, list):
            return pointsArray

        if isinstance(pointsArray, dict):
            ordered_points = []
            for index in range(len(pointsArray)):
                ordered_points.append(pointsArray.get(f"{index}"))
            return ordered_points

        return pointsArray

    @staticmethod
    def first_js_point(pointsArray):
        for point in ImajnetUtils._iter_js_points(pointsArray):
            if point is not None:
                return point
        return None

    # @staticmethod
    # def transformImajnetCoordToQgisMapCoord(position):
    #    return ImajnetUtils.transformImajnetCoordToQgisMapCoord(iface.mapCanvas(), position)

    @staticmethod
    def transformImajnetXYPointToQgisMapCoord(
        mapCanvas, position, destinatonCrs=None, ignoreZ=False
    ):
        return ImajnetUtils.transformImajnetXYToQgisMapCoord(
            mapCanvas,
            ImajnetUtils.getFloatPropertyFromJsObject(position, "x"),
            ImajnetUtils.getFloatPropertyFromJsObject(position, "y"),
            ImajnetUtils.getFloatPropertyFromJsObject(position, "z"),
            destinatonCrs,
            ignoreZ,
        )

    @staticmethod
    def transformImajnetCoordToQgisMapCoord(mapCanvas, position):
        return ImajnetUtils.transformImajnetXYToQgisMapCoord(
            mapCanvas,
            ImajnetUtils.getFloatPropertyFromJsObject(position, "lon"),
            ImajnetUtils.getFloatPropertyFromJsObject(position, "lat"),
        )

    @staticmethod
    def transformImajnetXYToQgisMapCoord(
        mapCanvas, imajnetX, imajnetY, imajnetZ=None, destinatonCrs=None, ignoreZ=False
    ):
        if destinatonCrs is None:
            # qgisProj = getProject().crs()
            destinatonCrs = mapCanvas.mapSettings().destinationCrs()
            # ImajnetLog.debug('qgis proj:{}'.format( qgisProj.srsid()) )

        mapPoint = None
        if destinatonCrs.srsid() != ImajnetUtils.imajnetProj.srsid():
            transform = QgsCoordinateTransform(
                ImajnetUtils.imajnetProj, destinatonCrs, getProject()
            )
            if imajnetZ is not None and not ignoreZ:
                mapPoint = QgsPoint(imajnetX, imajnetY, imajnetZ)
                mapPoint.transform(transform)
            else:
                mapPoint = transform.transform(imajnetX, imajnetY)
                mapPoint = QgsPoint(mapPoint)
                # mapPoint.dropZValue();

        else:
            if ignoreZ:
                mapPoint = QgsPoint(imajnetX, imajnetY)
                mapPoint.dropZValue()
            else:
                mapPoint = QgsPoint(imajnetX, imajnetY, imajnetZ)

        # ImajnetLog.debug("qgis coord : {}".format(mapPoint))
        return mapPoint

    @staticmethod
    def transformQgisMapCoordToImajnetCoord(
        mapCanvas, point, *, operation="Mouse Coordinates"
    ):
        qgisProj = mapCanvas.mapSettings().destinationCrs()
        try:
            imajnetPoint = transformed_point(
                point,
                QgsCoordinateTransform(
                    qgisProj, ImajnetUtils.imajnetProj, getProject()
                ),
            )
        except QgsCsException as error:
            ImajnetLog.critical_throttled(
                f"{operation}-transform",
                f"[{operation}] [CRS] SDK coordinate unavailable: {qgisProj.authid()} -> EPSG:4326: {error}",
            )
            return None

        jsPosition = f'{{"lon":{imajnetPoint.x()},"lat":{imajnetPoint.y()}}}'
        # ImajnetLog.debug(jsPosition)
        return jsPosition

    @staticmethod
    def transformQgisGeomToImajnetCrs(geom, geomCrs):
        # ImajnetLog.debug('geomCrs:{}'.format( geomCrs.srsid()) )
        imajnetGeom = None
        if geomCrs.srsid() != ImajnetUtils.imajnetProj.srsid():
            # ImajnetLog.debug('transforming')
            transform = QgsCoordinateTransform(
                geomCrs, ImajnetUtils.imajnetProj, getProject()
            )
            imajnetGeom = transform.transform(geom)
        else:
            imajnetGeom = geom
        return imajnetGeom

    @staticmethod
    def convertJsPointsArrayToPolygon(
        mapCanvas, pointsArray, ignoreZ=False, destinatonCrs=None
    ):
        points = []
        for jsPoint in ImajnetUtils._iter_js_points(pointsArray):
            if jsPoint != None:
                point = ImajnetUtils.transformImajnetXYToQgisMapCoord(
                    mapCanvas,
                    ImajnetUtils.getFloatPropertyFromJsObject(jsPoint, "x"),
                    ImajnetUtils.getFloatPropertyFromJsObject(jsPoint, "y"),
                    ImajnetUtils.getFloatPropertyFromJsObject(jsPoint, "z"),
                    destinatonCrs,
                )
                if ignoreZ:
                    points.append(QgsPointXY(point))
                else:
                    points.append(point)
        if len(points) > 0:
            points.append(points[0])
        if ignoreZ:
            ppoints = []
            ppoints.append(points)
            geom = QgsGeometry.fromPolygonXY(ppoints)
        else:
            geom = QgsGeometry.fromPolyline(points)
        return geom

    @staticmethod
    def convertJsPointsArrayToPolyline(
        mapCanvas, pointsArray, ignoreZ=False, destinatonCrs=None
    ):
        points = []
        for jsPoint in ImajnetUtils._iter_js_points(pointsArray):
            if jsPoint != None:
                point = ImajnetUtils.transformImajnetXYToQgisMapCoord(
                    mapCanvas,
                    ImajnetUtils.getFloatPropertyFromJsObject(jsPoint, "x"),
                    ImajnetUtils.getFloatPropertyFromJsObject(jsPoint, "y"),
                    ImajnetUtils.getFloatPropertyFromJsObject(jsPoint, "z"),
                    destinatonCrs,
                )
                if ignoreZ:
                    points.append(QgsPointXY(point))
                else:
                    points.append(point)
        if ignoreZ:
            geom = QgsGeometry.fromPolylineXY(points)
        else:
            geom = QgsGeometry.fromPolyline(points)
        return geom

    @staticmethod
    def getPropertyFromJsObject(jsObject, propertyName):
        if propertyName in jsObject:
            return jsObject[propertyName]
        else:
            return None

    @staticmethod
    def getFloatPropertyFromJsObject(jsObject, propertyName):
        if propertyName in jsObject:
            return float(jsObject[propertyName])
        else:
            return None

    @staticmethod
    def convertQgisGeometryToImajnetGeometry(geometry, layerCrs, geometryType):
        # imajnetGeom = ImajnetUtils.transformQgisGeomToImajnetCrs(geometry, layerCrs)
        imajnetGeom = geometry
        if layerCrs.srsid() != ImajnetUtils.imajnetProj.srsid():
            transform = QgsCoordinateTransform(
                layerCrs, ImajnetUtils.imajnetProj, getProject()
            )
            imajnetGeom.transform(transform)

        return imajnetGeom.asWkt().replace(" Z ", "Z")

    @staticmethod
    def valueAsString(value):
        return value if isinstance(value, str) else str(value)

    @staticmethod
    def valueAsFloat(value):
        if value is None:
            return None

        string_value = ImajnetUtils.valueAsString(value).strip()
        if string_value == "" or string_value.upper() == "NULL":
            return None

        try:
            return float(string_value)
        except (TypeError, ValueError):
            ImajnetLog.warning(f"Unable to convert value to float: {value}")
            return None
