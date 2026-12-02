"""Three root TOC entries for Imajnet (GIS Objects, LRS, Surveys).

Surveys is the real WMS layer (legend from GetLegendGraphic).
LRS / GIS Objects are fake memory layers: checkbox + TOC position only.
Real SDK layers stay Private and draw at the facade index via custom order.
"""

from __future__ import annotations

import os

from qgis.core import (
    QgsMapLayer,
    QgsMarkerSymbol,
    QgsProjectDirtyBlocker,
    QgsRasterMarkerSymbolLayer,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)
from qgis.PyQt import sip
from qgis.PyQt.QtCore import (
    QCoreApplication,
    QEvent,
    QItemSelectionModel,
    QModelIndex,
    QObject,
    QPoint,
    QTimer,
)
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QMenu, QStyledItemDelegate, QStyleOptionViewItem

from ..utils.layer_utils import getProject

FACADE_SURVEYS = "surveys"
FACADE_LRS = "lrs"
FACADE_OBJECTS = "objects"
FACADE_ORDER = (FACADE_OBJECTS, FACADE_LRS, FACADE_SURVEYS)
MEMORY_FACADES = (FACADE_OBJECTS, FACADE_LRS)

FACADE_NAMES = {
    FACADE_SURVEYS: "Imajnet - Surveys",
    FACADE_LRS: "Imajnet - LRS",
    FACADE_OBJECTS: "Imajnet - GIS Objects",
}

PLUGIN_ICON_PATH = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "resources", "img", "icon.png")
)
PLUGIN_ICON_RESOURCE = ":/plugins/imajnet-qgis-plugin/resources/img/icon.png"
SHOW_PRIVATE_LAYERS_ENV = "IMAJNET_SHOW_PRIVATE_LAYERS"


def _plugin_icon():
    if os.path.isfile(PLUGIN_ICON_PATH):
        return QIcon(PLUGIN_ICON_PATH)
    return QIcon(PLUGIN_ICON_RESOURCE)


def show_private_layers_enabled():
    value = str(os.environ.get(SHOW_PRIVATE_LAYERS_ENV, "") or "").strip().lower()
    return value in ("1", "true", "yes", "on")


def facade_for_sdk_layer_id(layer_id):
    layer_id = str(layer_id or "")
    if layer_id == "surveys":
        return FACADE_SURVEYS

    if layer_id in ("roads", "pr"):
        return FACADE_LRS

    if layer_id:
        return FACADE_OBJECTS

    return None


def layer_flag(name):
    flag = getattr(getattr(QgsMapLayer, "LayerFlag", None), name, None)
    if flag is not None:
        return flag
    flag = getattr(QgsMapLayer, name, None)
    if flag is not None:
        return flag
    try:
        from qgis.core import Qgis

        return getattr(getattr(Qgis, "LayerFlag", None), name, None)
    except (ImportError, AttributeError):
        return None


def _private_flag():
    return layer_flag("Private")


def _as_layer_flags(value):
    flags_type = getattr(QgsMapLayer, "LayerFlags", None) or getattr(
        QgsMapLayer, "LayerFlag", None
    )
    if flags_type is None:
        return int(value)
    try:
        return flags_type(int(value))
    except (TypeError, ValueError):
        return int(value)


def layer_has_flag(layer, name):
    flag = layer_flag(name)
    if layer is None or sip.isdeleted(layer) or flag is None:
        return False
    try:
        return bool(int(layer.flags()) & int(flag))
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return False


def set_layer_flags(layer, *, private=None, identifiable=None, searchable=None, removable=None):
    if layer is None or sip.isdeleted(layer):
        return
    try:
        flags = int(layer.flags())
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return

    for name, enabled in (
        ("Private", private),
        ("Identifiable", identifiable),
        ("Searchable", searchable),
        ("Removable", removable),
    ):
        if enabled is None:
            continue
        flag = layer_flag(name)
        if flag is None:
            continue
        bit = int(flag)
        if enabled:
            flags |= bit
        else:
            flags &= ~bit

    try:
        layer.setFlags(_as_layer_flags(flags))
    except (AttributeError, RuntimeError, TypeError, ValueError):
        pass


def set_layer_private(layer, is_private=True):
    set_layer_flags(layer, private=bool(is_private))


def hide_private_layers_in_toc(iface):
    ltv = iface.layerTreeView() if iface is not None else None
    if ltv is None:
        return
    show = show_private_layers_enabled()
    for obj in (ltv, getattr(ltv, "proxyModel", lambda: None)()):
        if obj is None:
            continue

        try:
            if hasattr(obj, "setShowPrivateLayers") and (
                not hasattr(obj, "showPrivateLayers") or obj.showPrivateLayers() != show
            ):
                obj.setShowPrivateLayers(show)
        except (AttributeError, RuntimeError, TypeError):
            pass


def _style_memory_facade(layer):
    symbol = QgsMarkerSymbol()
    if os.path.isfile(PLUGIN_ICON_PATH):
        raster = QgsRasterMarkerSymbolLayer(PLUGIN_ICON_PATH)
        raster.setSize(5)
        symbol.changeSymbolLayer(0, raster)
    else:
        symbol = QgsMarkerSymbol.createSimple(
            {
                "name": "circle",
                "size": "0",
                "color": "0,0,0,0",
                "outline_style": "no",
            }
        )
    layer.setRenderer(QgsSingleSymbolRenderer(symbol))


def _lock_toc_layer(layer, *, draw=True):
    set_layer_flags(
        layer,
        private=False,
        removable=False,
        identifiable=False,
        searchable=False,
    )
    try:
        if isinstance(layer, QgsVectorLayer):
            layer.setReadOnly(True)
    except (AttributeError, RuntimeError):
        pass
    if not draw:
        layer.setOpacity(0.0)

    layer.setScaleBasedVisibility(False)


def _facade_id_for_node(node):
    if node is None:
        return None

    try:
        facade_id = node.customProperty("imajnet.tocFacade", None)
        if facade_id:
            return str(facade_id)
    except (AttributeError, RuntimeError):
        pass

    layer = node.layer() if hasattr(node, "layer") else None
    if layer is None:
        return None

    try:
        facade_id = layer.customProperty("imajnet.tocFacade", None)
        if facade_id:
            return str(facade_id)
    except RuntimeError:
        return None

    return None


def _is_imajnet_toc_node(node):
    if node is None:
        return False

    if _facade_id_for_node(node) is not None:
        return True

    layer = node.layer() if hasattr(node, "layer") else None
    if layer is None:
        return False

    try:
        if layer.customProperty("imajnet.sdkLayerId", None):
            return True

    except RuntimeError:
        return False

    return False


class _FacadeIconDelegate(QStyledItemDelegate):
    def __init__(self, view, layer_manager, parent=None):
        super().__init__(parent)
        self._view = view
        self._layer_manager = layer_manager
        self._icon = _plugin_icon()

    def editorEvent(self, event, model, option, index):
        base_editor_event = super().editorEvent
        try:
            legend_node = self._view.index2legendNode(index)
            node = self._view.index2node(index) if legend_node is None else None
        except (AttributeError, RuntimeError, TypeError):
            node = None

        if node is not None and _is_imajnet_toc_node(node):
            # Guard the checkbox toggle, keep visibility signals running
            # so the facade and SDK layers still synchronize normally.
            blocker = QgsProjectDirtyBlocker(getProject())
            try:
                return base_editor_event(event, model, option, index)
            finally:
                self._layer_manager._release_dirty_blocker_later(blocker)
        return base_editor_event(event, model, option, index)

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if not index.isValid() or index.column() != 0:
            return

        try:
            if (
                hasattr(self._view, "index2legendNode")
                and self._view.index2legendNode(index) is not None
            ):
                return
            node = self._view.index2node(index)
        except (AttributeError, RuntimeError, TypeError):
            return

        if node is None or not _is_imajnet_toc_node(node):
            return

        layer = node.layer() if hasattr(node, "layer") else None
        if layer is None:
            return

        try:
            if not layer.customProperty("imajnet.tocFacade", None):
                return
        except RuntimeError:
            return

        option.icon = self._icon
        try:
            option.features |= QStyleOptionViewItem.ViewItemFeature.HasDecoration
        except AttributeError:
            option.features |= QStyleOptionViewItem.HasDecoration


class _ImajnetTocEventFilter(QObject):
    def __init__(self, view, controller, parent=None):
        super().__init__(parent)
        self._view = view
        self._controller = controller
        try:
            self._viewport = view.viewport()
        except (AttributeError, RuntimeError):
            self._viewport = None

    def _watched(self, obj):
        return obj is self._view or (
            self._viewport is not None and obj is self._viewport
        )

    def _node_at(self, pos, obj):
        try:
            if obj is self._view and self._viewport is not None:
                pos = self._viewport.mapFrom(self._view, pos)
            index = self._view.indexAt(pos)
            node = self._view.index2node(index)
            if node is not None:
                return node

            legend_node = self._view.index2legendNode(index)
            if legend_node is not None and hasattr(legend_node, "layerNode"):
                return legend_node.layerNode()
        except (AttributeError, RuntimeError, TypeError):
            pass
        return None

    def _blocks(self, obj, event):
        node = self._node_at(event.pos(), obj)
        return node is not None and _is_imajnet_toc_node(node)

    def _show_objects_menu(self, obj, event):
        if _facade_id_for_node(self._node_at(event.pos(), obj)) != FACADE_OBJECTS:
            return False
        try:
            global_pos = event.globalPos()
        except AttributeError:
            try:
                global_pos = event.globalPosition().toPoint()
            except AttributeError:
                widget = obj if hasattr(obj, "mapToGlobal") else self._viewport
                global_pos = widget.mapToGlobal(event.pos())
        self._controller.show_objects_labels_menu(global_pos)
        return True

    def eventFilter(self, obj, event):
        if not self._watched(obj):
            return False

        etype = event.type()

        if etype == QEvent.Type.ContextMenu:
            if self._show_objects_menu(obj, event):
                return True
            return self._blocks(obj, event)

        if etype == QEvent.Type.MouseButtonDblClick:
            return self._blocks(obj, event)

        if etype in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
            try:
                from qgis.PyQt.QtCore import Qt

                right = getattr(Qt, "RightButton", None) or Qt.MouseButton.RightButton
                if event.button() != right:
                    return False

            except (AttributeError, RuntimeError, TypeError):
                return False

            if _facade_id_for_node(self._node_at(event.pos(), obj)) == FACADE_OBJECTS:
                return True

            return self._blocks(obj, event)

        if etype == QEvent.Type.KeyPress:
            try:
                from qgis.PyQt.QtCore import Qt

                if event.key() != Qt.Key.Key_F2:
                    return False
                node = self._view.currentNode()
                return node is not None and _is_imajnet_toc_node(node)
            except (AttributeError, RuntimeError, TypeError):
                return False

        return False


class TocFacadeController(QObject):
    def __init__(self, layer_manager, iface):
        super().__init__(layer_manager)
        self._layer_manager = layer_manager
        self.iface = iface
        self._facades = {}
        self._user_hidden_facades = set()
        self._guard = False
        self._menu_filter = None
        self._icon_delegate = None
        self._original_icon_delegate = None
        self._signals_connected = False
        self._toc_filter_scheduled = False

    def ensure_facades(self):
        self._install_menu_provider()
        self._install_icon_delegate()
        self._connect_signals()
        hide_private_layers_in_toc(self.iface)
        self._remove_legacy_facade_groups()
        for facade_id in MEMORY_FACADES:
            if self._facade_layer(facade_id) is None:
                self._create_facade(facade_id)
        surveys = self._layer_manager._sdkLayers.get("surveys")
        if surveys is not None and not sip.isdeleted(surveys):
            self.adopt_surveys_layer(surveys)
        self._ensure_facade_order()
        self.apply_default_visibility()
        self._clear_trailing_indicators()
        return self._facades

    def adopt_surveys_layer(self, layer):
        if layer is None or sip.isdeleted(layer):
            return
        self._facades[FACADE_SURVEYS] = layer
        layer.setCustomProperty("imajnet.tocFacade", FACADE_SURVEYS)
        layer.setCustomProperty("imajnet.managedName", FACADE_NAMES[FACADE_SURVEYS])
        set_layer_private(layer, False)
        _lock_toc_layer(layer, draw=True)
        node = getProject().layerTreeRoot().findLayer(layer.id())
        if node is not None:
            self._bind_facade_visibility(FACADE_SURVEYS, layer)

    def apply_default_visibility(self):
        hide_private_layers_in_toc(self.iface)
        previous = self._guard
        self._guard = True
        try:
            for facade_id in FACADE_ORDER:
                self._sync_facade_checked(facade_id)
                layer = self._facade_layer(facade_id)
                if layer is None:
                    continue

                node = getProject().layerTreeRoot().findLayer(layer.id())
                if node is not None and facade_id != FACADE_SURVEYS:
                    node.setExpanded(False)
                self._bind_facade_visibility(facade_id, layer)
        finally:
            self._guard = previous

    def remove_facades(self):
        self._disconnect_signals()
        # Detach custom UI hooks before QGIS removes their model rows.
        self.uninstall_menu_provider()
        self._uninstall_icon_delegate()
        self._clear_sdk_selection()
        project = getProject()
        for facade_id, layer in list(self._facades.items()):
            if layer is None or sip.isdeleted(layer) or facade_id == FACADE_SURVEYS:
                continue
            try:
                project.removeMapLayer(layer.id())
            except RuntimeError:
                pass
        self._facades.clear()
        self._user_hidden_facades.clear()
        self._remove_legacy_facade_groups()

    def _clear_sdk_selection(self):
        view = self.iface.layerTreeView()
        if view is None or sip.isdeleted(view):
            return

        selection = view.selectionModel()
        if selection is not None:
            for index in selection.selectedRows():
                if _is_imajnet_toc_node(view.index2node(index)):
                    selection.select(
                        index,
                        QItemSelectionModel.SelectionFlag.Deselect
                        | QItemSelectionModel.SelectionFlag.Rows,
                    )
        if _is_imajnet_toc_node(view.currentNode()):
            if selection is not None:
                selection.setCurrentIndex(
                    QModelIndex(), QItemSelectionModel.SelectionFlag.NoUpdate
                )
            else:
                view.setCurrentIndex(QModelIndex())

    def sdk_layer_ids_for_facade(self, facade_id):
        managed = list(self._layer_manager._sdkLayers.keys())
        if facade_id == FACADE_SURVEYS:
            return ["surveys"] if "surveys" in managed else []

        if facade_id == FACADE_LRS:
            return [lid for lid in managed if lid in ("roads", "pr")]

        if facade_id == FACADE_OBJECTS:
            return [lid for lid in managed if lid not in ("surveys", "roads", "pr")]

        return []

    def sync_facade_from_layer(self, layer_id):
        facade_id = facade_for_sdk_layer_id(layer_id)
        if facade_id is None:
            return

        previous = self._guard
        self._guard = True
        try:
            self._sync_facade_checked(facade_id)
        finally:
            self._guard = previous

    def clear_user_hidden(self, layer_id):
        facade_id = facade_for_sdk_layer_id(layer_id)
        if facade_id is not None:
            self._user_hidden_facades.discard(facade_id)

    def _emit_socket_event(self, event_name, payload=None):
        py_imajnet = getattr(self._layer_manager, "_PyImajnet", None)
        socket_bridge = getattr(py_imajnet, "_socket_bridge", None) if py_imajnet else None
        if socket_bridge is None or sip.isdeleted(socket_bridge):
            return
        try:
            socket_bridge.emit(event_name, payload or {})
        except (AttributeError, RuntimeError, TypeError):
            pass

    def _objects_facade_checked(self):
        layer = self._facade_layer(FACADE_OBJECTS)
        if layer is None or sip.isdeleted(layer):
            return False
        node = getProject().layerTreeRoot().findLayer(layer.id())
        if node is None:
            return False
        try:
            return bool(node.itemVisibilityChecked())
        except RuntimeError:
            return False

    def show_objects_labels_menu(self, global_pos):
        menu = QMenu(self.iface.mainWindow() if self.iface else None)
        action = QAction(
            QCoreApplication.translate("@QGisImajnetPlugin", "Show labels"), menu
        )
        action.setCheckable(True)
        action.setChecked(bool(self._layer_manager.object_labels_visible))
        action.setEnabled(self._objects_facade_checked())

        def _on_triggered(checked):
            self._layer_manager.set_object_labels_visible(checked)
            self._emit_socket_event(
                "qgis:map-labels-changed", {"visible": bool(checked)}
            )

        action.triggered.connect(_on_triggered)
        menu.addAction(action)
        pos = global_pos if isinstance(global_pos, QPoint) else QPoint(global_pos)
        try:
            menu.exec(pos)
        except AttributeError:
            menu.exec_(pos)

    def apply_facade_visibility_to_layers(self, facade_id, visible=True):
        visible = bool(visible)
        previous = self._guard
        self._guard = True
        try:
            for layer_id in self.sdk_layer_ids_for_facade(facade_id):
                self._layer_manager.set_sdk_layer_visibility(
                    layer_id, visible, from_toc=True
                )
        finally:
            self._guard = previous

    def preferred_sdk_visibility(self, layer_id, descriptor_visible=None):
        facade_id = facade_for_sdk_layer_id(layer_id)
        if facade_id is None:
            return True if descriptor_visible is None else bool(descriptor_visible)

        layer = self._facade_layer(facade_id)
        if layer is None or sip.isdeleted(layer):
            return True

        node = getProject().layerTreeRoot().findLayer(layer.id())
        if node is None:
            return True

        try:
            return bool(node.itemVisibilityChecked())
        except RuntimeError:
            return True

    def _sync_facade_checked(self, facade_id):
        if facade_id in self._user_hidden_facades:
            return

        ids = self.sdk_layer_ids_for_facade(facade_id)
        if facade_id == FACADE_LRS and "roads" in self._layer_manager._sdkLayers:
            checked = self._layer_manager.is_sdk_layer_visible("roads")
        elif not ids:
            checked = True
        else:
            checked = any(self._layer_manager.is_sdk_layer_visible(i) for i in ids)
        self._set_facade_checked(facade_id, checked)

    def _set_facade_checked(self, facade_id, checked):
        layer = self._facade_layer(facade_id)
        if layer is None or sip.isdeleted(layer):
            return

        node = getProject().layerTreeRoot().findLayer(layer.id())
        if node is None:
            return

        try:
            node.setItemVisibilityChecked(bool(checked))
        except RuntimeError:
            pass

    def _remove_legacy_facade_groups(self):
        root = getProject().layerTreeRoot()
        for child in list(root.children()):
            try:
                facade_id = child.customProperty("imajnet.tocFacade", None)
            except (AttributeError, RuntimeError):
                continue

            if facade_id not in MEMORY_FACADES:
                continue

            if hasattr(child, "layer") and child.layer() is not None:
                continue

            parent = child.parent() or root
            try:
                parent.removeChildNode(child)
            except RuntimeError:
                pass

    def _facade_layer(self, facade_id):
        layer = self._facades.get(facade_id)
        if layer is not None and not sip.isdeleted(layer):
            try:
                if layer.isValid():
                    return layer
            except RuntimeError:
                pass

        self._facades.pop(facade_id, None)
        return None

    def _create_facade(self, facade_id):
        if facade_id not in MEMORY_FACADES:
            return None

        project = getProject()
        crs = project.crs()
        authid = crs.authid() if crs is not None and crs.isValid() else "EPSG:4326"
        layer = QgsVectorLayer(f"Point?crs={authid}", FACADE_NAMES[facade_id], "memory")
        layer.setCustomProperty("skipMemoryLayersCheck", 1)
        layer.setCustomProperty("imajnet.tocFacade", facade_id)
        _style_memory_facade(layer)
        _lock_toc_layer(layer, draw=False)

        previous = self._guard
        self._guard = True
        try:
            project.addMapLayer(layer, False)
            node = self._layer_manager.insert_sdk_facade_node(
                layer, facade_id, self._desired_insert_index(facade_id)
            )
            node.setExpanded(False)
            node.setItemVisibilityChecked(True)
            self._facades[facade_id] = layer
        finally:
            self._guard = previous

        self._bind_facade_visibility(facade_id, layer)
        return layer

    def _clear_trailing_indicators(self):
        ltv = self.iface.layerTreeView()
        if ltv is None or not hasattr(ltv, "indicators"):
            return

        root = getProject().layerTreeRoot()
        for facade_id in FACADE_ORDER:
            layer = self._facade_layer(facade_id)
            if layer is None:
                continue

            node = root.findLayer(layer.id())
            if node is None:
                continue

            try:
                indicators = list(ltv.indicators(node))
            except (AttributeError, RuntimeError, TypeError):
                continue

            for indicator in indicators:
                try:
                    ltv.removeIndicator(node, indicator)
                except (AttributeError, RuntimeError, TypeError):
                    pass

    def _desired_insert_index(self, facade_id):
        root = getProject().layerTreeRoot()
        children = list(root.children())
        ahead = None
        later = None
        seen = False
        for other_id in FACADE_ORDER:
            if other_id == facade_id:
                seen = True
                continue

            other = self._facade_layer(other_id)
            if other is None:
                continue

            node = root.findLayer(other.id())
            if node is None or node.parent() is not root:
                continue

            if not seen:
                ahead = node
            elif later is None:
                later = node

        if ahead is not None:
            return children.index(ahead) + 1

        if later is not None:
            return children.index(later)

        return 0

    def _ensure_facade_order(self):
        root = getProject().layerTreeRoot()
        previous = self._guard
        prev_render = self._layer_manager._render_order_guard
        self._guard = True
        self._layer_manager._render_order_guard = True
        try:
            for target_index, facade_id in enumerate(FACADE_ORDER):
                layer = self._facade_layer(facade_id)
                if layer is None or sip.isdeleted(layer):
                    continue
                node = root.findLayer(layer.id())
                if node is None:
                    continue

                if node.property("_imajnetFacadePositioned"):
                    continue

                if self._layer_manager.restore_sdk_facade_position(facade_id, node):
                    continue

                parent = node.parent()
                if parent is None:
                    continue
                try:
                    current = list(parent.children()).index(node)
                except ValueError:
                    continue

                if parent is root and current == target_index:
                    node.setProperty("_imajnetFacadePositioned", True)
                    continue

                self._layer_manager._move_sdk_facade_node(node, root, target_index)
        finally:
            self._guard = previous
            self._layer_manager._render_order_guard = prev_render

    def _on_layer_will_be_removed(self, qgis_layer_id):
        if (
            self._guard
            or not self._layer_manager._sdkLoginReady
            or self._layer_manager._projectSaveLayers
        ):
            return

        layer = getProject().mapLayer(qgis_layer_id)
        if layer is None:
            return

        facade_id = layer.customProperty("imajnet.tocFacade", None)
        if not facade_id:
            return

        self._facades.pop(str(facade_id), None)
        if str(facade_id) in MEMORY_FACADES:
            QTimer.singleShot(0, self._restore_missing_facades)

    def _restore_missing_facades(self):
        if self._layer_manager._sdkLoginReady:
            self.ensure_facades()

    def _on_tree_changed(self, *args):
        if (
            self._guard
            or not self._layer_manager._sdkLoginReady
            or self._toc_filter_scheduled
        ):
            return

        # Don't invalidate the view's proxy during begin/end row changes.
        self._toc_filter_scheduled = True
        QTimer.singleShot(0, self._refresh_private_layer_filter)

    def _refresh_private_layer_filter(self):
        self._toc_filter_scheduled = False
        if not self._guard and self._layer_manager._sdkLoginReady:
            hide_private_layers_in_toc(self.iface)

    def _connect_signals(self):
        if self._signals_connected:
            return

        root = getProject().layerTreeRoot()
        root.layerOrderChanged.connect(self._on_tree_changed)
        root.addedChildren.connect(self._on_tree_changed)
        getProject().layerWillBeRemoved.connect(self._on_layer_will_be_removed)
        self._signals_connected = True

    def _disconnect_signals(self):
        if not self._signals_connected:
            return
        project = getProject()
        pairs = [(project.layerWillBeRemoved, self._on_layer_will_be_removed)]
        try:
            root = project.layerTreeRoot()
        except RuntimeError:
            root = None
        if root is not None and not sip.isdeleted(root):
            pairs.extend(
                (
                    (root.layerOrderChanged, self._on_tree_changed),
                    (root.addedChildren, self._on_tree_changed),
                )
            )
        for signal, slot in pairs:
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        self._signals_connected = False

    def _install_menu_provider(self):
        if self._menu_filter is not None:
            return
        ltv = self.iface.layerTreeView()
        if ltv is None:
            return
        self._menu_filter = _ImajnetTocEventFilter(ltv, self, parent=self)
        ltv.installEventFilter(self._menu_filter)
        try:
            viewport = ltv.viewport()
        except (AttributeError, RuntimeError):
            viewport = None
        if viewport is not None:
            viewport.installEventFilter(self._menu_filter)

    def _install_icon_delegate(self):
        if self._icon_delegate is not None:
            return
        ltv = self.iface.layerTreeView()
        if ltv is None:
            return
        self._icon_delegate = _FacadeIconDelegate(ltv, self._layer_manager, parent=self)
        try:
            self._original_icon_delegate = ltv.itemDelegateForColumn(0)
            ltv.setItemDelegateForColumn(0, self._icon_delegate)
        except (AttributeError, RuntimeError, TypeError):
            self._icon_delegate.deleteLater()
            self._icon_delegate = None
            self._original_icon_delegate = None

    def _uninstall_icon_delegate(self):
        delegate = self._icon_delegate
        if delegate is None:
            return

        ltv = self.iface.layerTreeView()
        if (
            ltv is not None
            and not sip.isdeleted(ltv)
            and ltv.itemDelegateForColumn(0) is delegate
        ):
            original = self._original_icon_delegate
            if original is not None and sip.isdeleted(original):
                original = None

            ltv.setItemDelegateForColumn(0, original)
        if not sip.isdeleted(delegate):
            delegate.deleteLater()

        self._icon_delegate = None
        self._original_icon_delegate = None

    def uninstall_menu_provider(self):
        if self._menu_filter is None:
            return
        ltv = self.iface.layerTreeView()
        if ltv is not None and not sip.isdeleted(ltv):
            try:
                ltv.removeEventFilter(self._menu_filter)
            except RuntimeError:
                pass
            try:
                viewport = ltv.viewport()
            except (AttributeError, RuntimeError):
                viewport = None
            if viewport is not None:
                try:
                    viewport.removeEventFilter(self._menu_filter)
                except RuntimeError:
                    pass
        if not sip.isdeleted(self._menu_filter):
            self._menu_filter.deleteLater()

        self._menu_filter = None

    def _bind_facade_visibility(self, facade_id, layer):
        if layer is None or sip.isdeleted(layer):
            return

        node = getProject().layerTreeRoot().findLayer(layer.id())
        if node is None:
            return

        if node.property("_imajnetFacadeVisBound") == facade_id:
            return

        node.setProperty("_imajnetFacadeVisBound", facade_id)

        def _on_changed(*_args, fid=facade_id, tracked=layer):
            if self._guard or sip.isdeleted(tracked):
                return

            tree_node = getProject().layerTreeRoot().findLayer(tracked.id())
            if tree_node is None:
                return

            try:
                checked = bool(tree_node.itemVisibilityChecked())
            except RuntimeError:
                return
            if checked:
                self._user_hidden_facades.discard(fid)
            else:
                self._user_hidden_facades.add(fid)
            self.apply_facade_visibility_to_layers(fid, checked)
            self._emit_socket_event(
                "qgis:map-visibility-changed",
                {"facade": fid, "visible": checked},
            )

        try:
            node.visibilityChanged.connect(_on_changed)
        except (AttributeError, RuntimeError, TypeError):
            pass
