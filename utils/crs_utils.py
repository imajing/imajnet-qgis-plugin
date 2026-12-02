"""Shared bounds conversion for picking, highlighting and the tile cache."""

import math

from qgis.core import Qgis, QgsCsException, QgsGeometry, QgsPointXY, QgsRectangle

from .imajnet_log import ImajnetLog


def valid_xy(point, crs):
    """Check finite XY coordinates and geographic latitude, without wrapping."""
    return (
        crs.isValid()
        and math.isfinite(point.x())
        and math.isfinite(point.y())
        and (not crs.isGeographic() or -90 <= point.y() <= 90)
    )


def transformed_point(point, transform):
    """Transform a point or raise QgsCsException for unusable coordinates."""
    if not valid_xy(point, transform.sourceCrs()):
        raise QgsCsException("Invalid source point or CRS")

    if not transform.destinationCrs().isValid():
        raise QgsCsException("Invalid destination CRS")

    result = transform.transform(point)
    if not valid_xy(result, transform.destinationCrs()):
        raise QgsCsException("Point transformation produced invalid coordinates")

    return result


def transformed_geometry(geometry, transform, *, transform_z=False):
    """Transform a geometry copy for creation or projection; convert Z only when requested."""
    if (
        geometry.isEmpty()
        or not transform.sourceCrs().isValid()
        or not transform.destinationCrs().isValid()
        or any(
            not valid_xy(vertex, transform.sourceCrs())
            or (transform_z and not math.isfinite(vertex.z()))
            for vertex in geometry.vertices()
        )
    ):
        raise QgsCsException("Invalid source geometry or CRS")

    if transform_z:
        if not transform.hasVerticalComponent():
            raise QgsCsException("Both CRSs must define a vertical axis to transform Z")

        transform.setAllowFallbackTransforms(False)
        transform.setBallparkTransformsAreAppropriate(False)
        details = transform.instantiatedCoordinateOperationDetails()
        if "ballpark" in details.name.lower():
            raise QgsCsException(
                "Only an approximate 3D transformation would be available. Skipping as it would be incorrect."
            )

    result = QgsGeometry(geometry)
    status = result.transform(transform, transformZ=transform_z)
    if (
        status != Qgis.GeometryOperationResult.Success
        or result.isEmpty()
        or any(
            not valid_xy(vertex, transform.destinationCrs())
            or (transform_z and not math.isfinite(vertex.z()))
            for vertex in result.vertices()
        )
    ):
        raise QgsCsException(
            "Geometry transformation failed or produced invalid coordinates"
        )

    return result


def transformed_bounds(
    point,
    bounds,
    transform,
    *,
    failure_context=("bounds", "Bounds", "Bounds unavailable"),
):
    source_crs = transform.sourceCrs()
    key, operation, message = failure_context

    def fail(reason):
        ImajnetLog.critical_throttled(
            key,
            f"[{operation}] [CRS] {message}: {reason} "
            f"({source_crs.authid()} -> {transform.destinationCrs().authid()})",
        )

    if (
        not bounds.isFinite()
        or not source_crs.isValid()
        or not transform.destinationCrs().isValid()
    ):
        return fail("invalid extent or CRS")

    def project(x, y):
        try:
            return transformed_point(QgsPointXY(x, y), transform)
        except QgsCsException:
            return None

    center = project(point.x(), point.y())
    if center is None:
        return fail("center/cursor cannot transform")

    try:
        transformed = transform.transformBoundingBox(bounds)
        if transformed.isFinite():
            return center, transformed
    except QgsCsException:
        pass

    # Keep the usable part of the bounds when their edges cross a projection
    # boundary. The supplied center or cursor must still be transformable.
    samples = [center]
    for x in (bounds.xMinimum(), point.x(), bounds.xMaximum()):
        for y in (bounds.yMinimum(), point.y(), bounds.yMaximum()):
            projected = project(x, y)
            if projected is None:
                low, high = 0.0, 1.0
                for _attempt in range(12):
                    fraction = (low + high) / 2
                    candidate = project(
                        point.x() + (x - point.x()) * fraction,
                        point.y() + (y - point.y()) * fraction,
                    )
                    if candidate is None:
                        high = fraction
                    else:
                        low, projected = fraction, candidate

            if projected is not None:
                samples.append(projected)

    transformed = QgsRectangle(
        min(sample.x() for sample in samples),
        min(sample.y() for sample in samples),
        max(sample.x() for sample in samples),
        max(sample.y() for sample in samples),
    )

    if transformed.width() <= 0 or transformed.height() <= 0:
        return fail("no usable area after bounds recovery")

    ImajnetLog.critical_throttled(
        f"{key}-recovered",
        f"[{operation}] [CRS] Bounds recovered "
        f"({source_crs.authid()} -> {transform.destinationCrs().authid()})",
    )
    return center, transformed
