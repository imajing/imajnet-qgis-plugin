"""Notify projection changes without reacting to internal SDK layers."""

from qgis.core import QgsVectorLayer
from qgis.PyQt.QtCore import QObject, QTimer, pyqtSignal

from ..utils.imajnet_log import ImajnetLog
from ..utils.layer_utils import getProject


class ProjectionChangeWatcher(QObject):
    changed = pyqtSignal()

    def __init__(self, canvas, get_layers, parent=None):
        super().__init__(parent)
        self._canvas = canvas
        self._get_layers = get_layers
        self._signals = {}
        self._content_changed = False
        self._closed = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._flush)
        self._snapshot = self._state()
        project = getProject()
        project.layersAdded.connect(self._watch)
        project.layersWillBeRemoved.connect(self._unwatch)
        project.layersRemoved.connect(self._schedule)
        project.cleared.connect(self._schedule)
        project.layerTreeRoot().layerOrderChanged.connect(self._schedule)
        canvas.layersChanged.connect(self._schedule)
        self._watch(list(project.mapLayers().values()))

    def _state(self):
        layers = self._get_layers()
        ids = {layer["id"] for layer in layers}
        visible = [layer.id() for layer in self._canvas.layers() if layer.id() in ids]
        return layers, visible

    def _watch(self, layers):
        for layer in layers:
            if (
                not isinstance(layer, QgsVectorLayer)
                or layer.id() in self._signals
                or layer.customProperty("imajnet.sdkLayerId", "")
                or layer.customProperty("imajnet.tocFacade", "")
            ):
                continue

            signals = []
            for name in (
                "dataChanged",
                "featureAdded",
                "featureDeleted",
                "geometryChanged",
                "attributeValueChanged",
                "updatedFields",
                "rendererChanged",
                "labelingChanged",
                "styleChanged",
                "crsChanged",
                "nameChanged",
                "dataSourceChanged",
                "subsetStringChanged",
                "repaintRequested",
            ):
                signal = getattr(layer, name, None)
                if signal is not None:
                    signal.connect(self._on_content_changed)
                    signals.append(signal)
            self._signals[layer.id()] = signals
        self._schedule()

    def _unwatch(self, layer_ids):
        for layer_id in layer_ids:
            for signal in self._signals.pop(layer_id, []):
                try:
                    signal.disconnect(self._on_content_changed)
                except (RuntimeError, TypeError):
                    pass

    def _on_content_changed(self, *_args):
        # Feature/style changes matter even when the layer descriptor is identical.
        self._content_changed = True
        self._schedule()

    def _schedule(self, *_args):
        if not self._closed:
            self._timer.start(0)

    def _flush(self):
        if self._closed:
            return

        snapshot = self._state()
        reasons = []
        if snapshot != self._snapshot:
            reasons.append("user-layer list, metadata, order or visibility changed")
        if self._content_changed:
            reasons.append("user-layer content or style changed")
        self._snapshot = snapshot
        self._content_changed = False
        if reasons:
            ImajnetLog.debug(f"[Projection] Refresh requested: {'; '.join(reasons)}")
            self.changed.emit()

    def close(self):
        self._closed = True
        self._timer.stop()
        project = getProject()
        project.layersAdded.disconnect(self._watch)
        project.layersWillBeRemoved.disconnect(self._unwatch)
        project.layersRemoved.disconnect(self._schedule)
        project.cleared.disconnect(self._schedule)
        project.layerTreeRoot().layerOrderChanged.disconnect(self._schedule)
        self._canvas.layersChanged.disconnect(self._schedule)
        self._unwatch(list(self._signals))
