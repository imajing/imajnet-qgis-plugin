from qgis.PyQt import sip
from qgis.PyQt.QtCore import QObject

from .map.identify_handler import IdentifyHandler
from .projection.projection_change_watcher import ProjectionChangeWatcher
from .ui.message_bar_filter import MessageBarFilter
from .utils.imajnet_log import ImajnetLog
from .utils.layer_utils import getProject


class LifecycleManager(QObject):
    def __init__(self, pyImajnet, view, plugin, iface):
        super().__init__()
        self._view = view
        self.iface = iface
        self._plugin = plugin
        self.pyImajnet = pyImajnet
        ImajnetLog.debug(f"[Map Zoom] Initial: {self.pyImajnet.getCurrentZoomLevel()}")
        self._closed = False
        self._message_bar_filter = MessageBarFilter(self.iface.messageBar(), self)
        self._projectionChanges = ProjectionChangeWatcher(
            self.iface.mapCanvas(), self.pyImajnet.getProjectedLayers, self
        )
        self._projectionChanges.changed.connect(self.onProjectionsChange)
        self._identify_handler = IdentifyHandler(
            self.iface, layer_manager=self.pyImajnet.layerManager, parent=self
        )
        self._connect_project_signals()

    def _emit_socket_event(self, event_name, payload=None):
        if self._closed:
            return
        socket_bridge = getattr(self.pyImajnet, "_socket_bridge", None)
        if socket_bridge is None:
            return
        if sip.isdeleted(socket_bridge):
            self.pyImajnet._socket_bridge = None
            return
        socket_bridge.emit(event_name, payload or {})

    def _socket_map_state(self):
        return {
            "zoom": self.pyImajnet.getCurrentZoomLevel(),
            "extent": self.pyImajnet.getSdkMapViewExtent(),
            "viewSize": self.pyImajnet.getSdkMapViewSize(),
        }

    def _connect_project_signals(self):
        canvas = self.iface.mapCanvas()
        project = getProject()

        canvas.scaleChanged.connect(self.mapScaleChanged)
        canvas.extentsChanged.connect(self.mapExtentChanged)
        project.writeProject.connect(self.onProjectSaving)
        project.projectSaved.connect(
            self.pyImajnet.layerManager.restore_sdk_layers_after_project_save
        )
        project.readProject.connect(self.onProjectOpened)
        project.aboutToBeCleared.connect(self._on_project_loading)
        self.iface.projectRead.connect(self._on_project_loaded)
        self.iface.newProjectCreated.connect(self._on_project_loaded)
        self.pyImajnet.creationManager.editabilityChanged.connect(
            self._on_layer_editability_changed
        )
        self.pyImajnet.creationManager.start()

    def _disconnect_project_signals(self):
        canvas = self.iface.mapCanvas()
        project = getProject()

        self._message_bar_filter.close()
        if self._identify_handler is not None:
            self._identify_handler.close()
            self._identify_handler = None
        canvas.scaleChanged.disconnect(self.mapScaleChanged)
        canvas.extentsChanged.disconnect(self.mapExtentChanged)
        self._projectionChanges.close()
        project.writeProject.disconnect(self.onProjectSaving)
        project.projectSaved.disconnect(
            self.pyImajnet.layerManager.restore_sdk_layers_after_project_save
        )
        project.readProject.disconnect(self.onProjectOpened)
        project.aboutToBeCleared.disconnect(self._on_project_loading)
        self.iface.projectRead.disconnect(self._on_project_loaded)
        self.iface.newProjectCreated.disconnect(self._on_project_loaded)
        self.pyImajnet.creationManager.stop()
        self.pyImajnet.creationManager.editabilityChanged.disconnect(
            self._on_layer_editability_changed
        )

    def _on_layer_editability_changed(self):
        self.onProjectionsChange()

    def _on_project_loading(self):
        # Pending browser requests must not see the temporarily empty project.
        self.pyImajnet._project_loading_layers = self.pyImajnet.getProjectedLayers()

    def _on_project_loaded(self):
        self.pyImajnet._project_loading_layers = None
        self.onProjectionsChange()

    def onProjectOpened(self):
        self.pyImajnet.cancelSpatialPolygon()
        ImajnetLog.info(
            "[Layer Layout] Project opened: loading saved Imajnet layer placement"
        )
        self.pyImajnet.layerManager.initialize_sdk_tree_layout()
        disconnect_action = getattr(self._plugin, "_disconnectAction", None)
        if disconnect_action is not None and disconnect_action.isEnabled():
            self._emit_socket_event("qgis:logout", {"keepSettings": True})
            return
        self._emit_socket_event("qgis:project-opened")
        self._view.reload()

    def onProjectSaving(self, project_document):
        self.pyImajnet.layerManager.prepare_sdk_project_save(project_document)
        self._emit_socket_event("qgis:project-saving")

    def onProjectionsChange(self):
        if self.pyImajnet._project_loading_layers is not None:
            return
        map_tool = self._plugin.imajnetMapTool
        if map_tool is not None:
            map_tool.invalidate_projection_hit_cache()
        self._emit_socket_event("qgis:projections-changed")

    def mapScaleChanged(self):
        zoom = self.pyImajnet.getCurrentZoomLevel()
        ImajnetLog.debug(f"[Map Zoom]: {zoom}")
        self._emit_socket_event(
            "qgis:map-zoom-changed",
            {"zoom": zoom},
        )

    def mapExtentChanged(self):
        self._emit_socket_event("qgis:map-view-changed", self._socket_map_state())

    def deactivateImajnet(self, isUserAction=False):
        self._plugin.disableImajnetActions()
        stop = getattr(self._view, "stop", None)
        if callable(stop):
            stop()

    def onPluginClose(self, isUserAction=False):
        if self._closed:
            return

        self._closed = True
        self.pyImajnet._clear_feature_highlight()
        self.pyImajnet._spatial_filter_tool.close()
        self.pyImajnet.downloadManager.detach()
        self._disconnect_project_signals()
        self.deactivateImajnet(isUserAction)
        self.pyImajnet.layerManager.remove_all_sdk_layers(force=True)

        if self.pyImajnet._view is not None:
            self.pyImajnet._view.close()
            self.pyImajnet._view.deleteLater()
            self.pyImajnet._view = None
        ImajnetLog.info("[Lifecycle] Cleanup completed: SDK layers removed")
