"""Cache the Surveys legend until its language or QGIS theme changes."""

from qgis.core import (
    QgsImageLegendNode,
    QgsMapLayerLegend,
    QgsNetworkAccessManager,
    QgsSimpleLegendNode,
)
from qgis.PyQt.QtCore import QEvent, QUrl, QUrlQuery
from qgis.PyQt.QtGui import QImage, QPalette
from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest

from ..utils.imajnet_log import ImajnetLog


def legend_request_url(descriptor, palette):
    source = descriptor.get("source") or {}
    legend = descriptor.get("legend")
    if not legend or not source.get("url"):
        return None

    params = {
        "SERVICE": "WMS",
        "REQUEST": "GetLegendGraphic",
        "VERSION": "1.0.0",
        "FORMAT": "image/png",
        "TRANSPARENT": "true",
        "STRICT": "false",
    }
    shared_params = {"IMAJNET-APP-KEY", "PARAM", "VIEWPARAMS"}
    for name, value in (source.get("params") or {}).items():
        if (
            name.upper() in shared_params
            and name.upper() not in params
            and value is not None
        ):
            params[name] = str(value)

    for name, value in legend.get("params", {}).items():
        if value is None:
            continue

        for existing in tuple(params):
            if existing.upper() == name.upper():
                del params[existing]

        params[name] = str(value)
    options_name = next(
        (name for name in params if name.upper() == "LEGEND_OPTIONS"), None
    )
    options_value = params.pop(options_name, "") if options_name is not None else ""
    options = [
        option
        for option in options_value.split(";")
        if option and option.split(":", 1)[0].lower() not in ("fontcolor", "bgcolor")
    ]
    color = palette.color(QPalette.ColorRole.Text).name()[1:]
    options.append(f"fontColor:0x{color}")
    params["LEGEND_OPTIONS"] = ";".join(options)
    url = QUrl(source["url"])
    query = QUrlQuery(url)
    request_names = {name.upper() for name in params}
    for name, _value in query.queryItems():
        normalized_name = name.upper()
        if normalized_name not in shared_params or normalized_name in request_names:
            query.removeAllQueryItems(name)
    for name, value in params.items():
        # QUrlQuery leaves literal '+' unchanged; servers may decode it as a space.
        query.addQueryItem(
            bytes(QUrl.toPercentEncoding(name)).decode("ascii"),
            bytes(QUrl.toPercentEncoding(value)).decode("ascii"),
        )

    url.setQuery(query)
    return url


class SurveyLegend(QgsMapLayerLegend):
    def __init__(self, layer, descriptor, view=None):
        super().__init__(layer)
        self._layer = layer
        self._reply = None
        self._error = None
        self._view = view
        self._descriptor = descriptor
        self._key = self._request_key()
        if view is not None:
            view.installEventFilter(self)

    def _request_url(self):
        palette = self._view.palette() if self._view is not None else QPalette()
        return legend_request_url(self._descriptor, palette)

    def _request_key(self):
        url = self._request_url()
        return url.toString() if url is not None else None

    def configure(self, descriptor):
        self._descriptor = descriptor
        key = self._request_key()
        if key != self._key:
            self._key = key
            self._error = None
            if self._reply is not None:
                reply, self._reply = self._reply, None
                reply.abort()
                reply.deleteLater()

            self.itemsChanged.emit()

    def retry(self):
        if self._error is not None:
            self._error = None
            self.itemsChanged.emit()

    def eventFilter(self, obj, event):
        if event.type() in (
            QEvent.Type.PaletteChange,
            QEvent.Type.ApplicationPaletteChange,
            QEvent.Type.StyleChange,
        ):
            self.configure(self._descriptor)

        return False

    def createLayerTreeModelLegendNodes(self, nodeLayer):
        image = getattr(self._layer, "_imajnet_survey_legend_image", None)
        image_key = getattr(self._layer, "_imajnet_survey_legend_key", None)
        if image is not None and image_key == self._key:
            return [QgsImageLegendNode(nodeLayer, image, parent=self)]
        if self._error is not None:
            return [QgsSimpleLegendNode(nodeLayer, "Legend unavailable", parent=self)]

        if self._reply is None:
            url = self._request_url()
            if url is None:
                return []

            self._reply = QgsNetworkAccessManager.instance().get(QNetworkRequest(url))
            self._reply.setParent(self)
            self._reply.finished.connect(self._reply_finished)
        # Keep nodes alive until the layer-tree model takes ownership.
        return [QgsSimpleLegendNode(nodeLayer, "Loading legend…", parent=self)]

    def _reply_finished(self):
        reply = self.sender()
        if reply is not self._reply:
            return

        self._reply = None
        if reply.error() == QNetworkReply.NetworkError.NoError:
            image = QImage.fromData(bytes(reply.readAll()))
            if not image.isNull():
                self._error = None
                self._layer._imajnet_survey_legend_image = image
                self._layer._imajnet_survey_legend_key = self._key
                self.itemsChanged.emit()
            else:
                self._error = "Invalid legend image"
                self.itemsChanged.emit()
        else:
            self._error = reply.errorString()
            ImajnetLog.warning(
                f"[Surveys Legend] Unable to load legend: {reply.errorString()}"
            )
            self.itemsChanged.emit()
        reply.deleteLater()
