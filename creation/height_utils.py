"""Convert SDK vertex heights to QGIS attribute values."""

from osgeo import gdal
from qgis.core import QgsField
from qgis.PyQt.QtCore import QMetaType

from ..utils.imajnet_log import ImajnetLog

_INTEGER_TYPES = {
    QMetaType.Type.Int,
    QMetaType.Type.UInt,
    QMetaType.Type.LongLong,
    QMetaType.Type.ULongLong,
    QMetaType.Type.Short,
    QMetaType.Type.UShort,
    QMetaType.Type.Long,
    QMetaType.Type.ULong,
}
_NUMERIC_TYPES = _INTEGER_TYPES | {QMetaType.Type.Double, QMetaType.Type.Float}


def _numeric_length_rules(layer):
    """Check whether numeric length includes the decimal point and sign."""
    if layer.providerType() in {"postgres", "mssql", "oracle", "hana"}:
        return False, False

    if layer.providerType() != "ogr":
        return None

    driver = gdal.GetDriverByName(layer.storageType())
    if driver is None:
        return None

    separator = driver.GetMetadataItem(
        "DMD_NUMERIC_FIELD_WIDTH_INCLUDES_DECIMAL_SEPARATOR"
    )
    sign = driver.GetMetadataItem("DMD_NUMERIC_FIELD_WIDTH_INCLUDES_SIGN")
    if separator is None or sign is None:
        return None

    return separator == "YES", sign == "YES"


def _fits_numeric_length(field, value, rules):
    """Check if the number fits the field's length, counting the decimal point and sign when required."""
    if field.length() <= 0 or rules is None:
        return True

    precision = 0 if field.type() in _INTEGER_TYPES else max(0, field.precision())
    text = str(value) if field.type() in _INTEGER_TYPES else f"{value:.{precision}f}"
    includes_separator, includes_sign = rules
    negative = text.startswith("-")
    unsigned = text.lstrip("-")
    if includes_separator:
        length = len(unsigned)
    else:
        whole, _, fraction = unsigned.partition(".")
        length = max(1, len(whole.lstrip("0")) + len(fraction))
    if negative and includes_sign:
        length += 1

    return length <= field.length()


def _format_height(height):
    """Round text heights and remove trailing zeros."""
    text = f"{height:.2f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")

    return "0" if text == "-0" else text


def _text_height_value(field, heights):
    """Fit all heights at two decimal places, or skip the field."""
    value = ",".join(_format_height(height) for height in heights)
    if field.length() > 0 and len(value) > field.length():
        raise ValueError("all vertex heights cannot fit in the text field")

    return value


def _numeric_height_value(field, height, rules):
    """Round heights to fit the field's precision, using at most two decimals."""
    if field.type() in _INTEGER_TYPES:
        candidate = round(height)
    else:
        precision = field.precision()
        decimals = min(2, precision) if precision > 0 else 2
        if rules is not None and field.length() > 0 and precision == 0:
            decimals = 0
        candidate = round(height, decimals)

    converted = field.convertCompatible(candidate)
    # Count the field's decimal places, even if the value was rounded.
    if not _fits_numeric_length(field, converted, rules):
        raise ValueError("height cannot fit the numeric field's limits")

    return converted


def _height_value(field, heights, layer):
    """Choose the height representation for the target field type."""
    kind = field.type()
    if kind == QMetaType.Type.QString:
        value = _text_height_value(field, heights)
    elif kind == QMetaType.Type.QStringList:
        value = [_format_height(height) for height in heights]
    elif kind == QMetaType.Type.QVariantList:
        subtype = field.subType()
        if subtype in _NUMERIC_TYPES:
            # Validate each element's type, range, length and precision.
            element_field = QgsField(field)
            element_field.setType(subtype)
            rules = _numeric_length_rules(layer)
            value = [
                _numeric_height_value(element_field, height, rules)
                for height in heights
            ]
        elif subtype == QMetaType.Type.QString:
            value = [_format_height(height) for height in heights]
        else:
            raise ValueError("unsupported height array type")
    elif kind in _NUMERIC_TYPES:
        # A single-value field can only hold one vertex height.
        return _numeric_height_value(field, heights[0], _numeric_length_rules(layer))
    else:
        raise ValueError("unsupported height field type")

    return field.convertCompatible(value)


def height_defaults(layer, heights, attribute):
    """Return height defaults, or log and skip an unusable field."""
    if not attribute:
        return {}

    try:
        index = layer.fields().indexFromName(attribute)
        if index < 0:
            raise ValueError("selected height field no longer exists")

        field = layer.fields().at(index)
        return {index: _height_value(field, heights, layer)}
    except (
        AttributeError,
        IndexError,
        OverflowError,
        RuntimeError,
        TypeError,
        ValueError,
    ) as error:
        ImajnetLog.error(
            f"[Creation] Height field {attribute!r} on {layer.name()!r} skipped: {error}. "
            "Continuing without a height attribute."
        )

        return {}
