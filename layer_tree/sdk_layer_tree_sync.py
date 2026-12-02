"""Per-project facade placement and SDK layer exclusion during project saves."""

import json
from collections import Counter

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QTimer

from ..utils.imajnet_log import ImajnetLog
from ..utils.layer_utils import getProject


class SdkLayerTreeSyncMixin:
    def initialize_sdk_tree_layout(self):
        # Load placement hints only. The SDK creates layers when it activates.
        if self._projectSaveLayers:
            self.restore_sdk_layers_after_project_save()
        self._sdkTreeSnapshot = []
        self._projectSaveLayers = []
        self._sdkRestoredFacades = set()
        raw, _ok = getProject().readEntry("imajnet", "sdkTreeSnapshot", "")

        try:
            layout = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            return

        if not isinstance(layout, dict) or layout.get("version") != 1:
            return

        tree = layout.get("tree")
        if self._valid_sdk_snapshot(tree):
            self._sdkTreeSnapshot = tree

    @classmethod
    def _valid_sdk_snapshot(cls, nodes, depth=0):
        if not isinstance(nodes, list) or depth > 100:
            return False

        for node in nodes:
            if not isinstance(node, dict) or not isinstance(node.get("key"), str):
                return False

            key = node["key"]
            if key.startswith("group:"):
                if not cls._valid_sdk_snapshot(node.get("children"), depth + 1):
                    return False
            elif not key.startswith(("layer:", "facade:")) or "children" in node:
                return False

        return True

    @staticmethod
    def _sdk_tree_key(node):
        if hasattr(node, "layer"):
            layer = node.layer()
            facade = layer.customProperty("imajnet.tocFacade", "") if layer else ""
            return "facade:" + str(facade) if facade else "layer:" + node.layerId()

        return "group:" + node.name()

    def _snapshot_sdk_tree(self, parent):
        nodes = []
        for child in parent.children():
            if not hasattr(child, "layer"):
                nodes.append(
                    {
                        "key": self._sdk_tree_key(child),
                        "children": self._snapshot_sdk_tree(child),
                    }
                )
                continue

            layer = child.layer()
            # Ignore hidden imajnet layers as they are implementation details, not UI positions.
            if (
                layer is not None
                and layer.customProperty("imajnet.sdkLayerId", "")
                and not layer.customProperty("imajnet.tocFacade", "")
            ):
                continue

            nodes.append({"key": self._sdk_tree_key(child)})

        return nodes

    def _find_sdk_facade_position(self, facade_id):
        def find(nodes, parents):
            for node in nodes:
                if node["key"] == "facade:" + facade_id:
                    return {
                        "parents": parents,
                        "siblings": [item["key"] for item in nodes],
                    }
                if node["key"].startswith("group:"):
                    entry = find(
                        node["children"], [*parents, {"name": node["key"][6:]}]
                    )
                    if entry is not None:
                        return entry

            return None

        return find(self._sdkTreeSnapshot, [])

    def save_sdk_tree_layout(self):
        if self._projectSaveLayers:
            return

        root = getProject().layerTreeRoot()
        # Called on project save or plugin close, not on individual layer updates.
        # When the SDK is off, preserve the last snapshot containing imajnet layers.
        if not any(
            node.layer() is not None
            and node.layer().customProperty("imajnet.tocFacade", "")
            for node in root.findLayers()
        ):
            return

        self._sdkTreeSnapshot = self._snapshot_sdk_tree(root)
        serialized = json.dumps({"version": 1, "tree": self._sdkTreeSnapshot})
        previous, _ok = getProject().readEntry("imajnet", "sdkTreeSnapshot", "")
        if serialized != previous:
            getProject().writeEntry("imajnet", "sdkTreeSnapshot", serialized)
            ImajnetLog.debug(
                "[Layer Layout] Saved updated Imajnet layer placement in project metadata"
            )
        getProject().removeEntry("imajnet", "sdkFacadeLayout")

    def _sdk_anchor_index(self, parent, saved, facade_id):
        keys = [self._sdk_tree_key(node) for node in parent.children()]
        counts = Counter(keys)
        rank = {key: index for index, key in enumerate(saved)}
        own_rank = rank.get("facade:" + facade_id, 0)
        anchors = {
            key
            for key in keys
            if not key.startswith("facade:") and key in rank and counts[key] == 1
        }
        before = next(
            (key for key in reversed(saved[:own_rank]) if key in anchors), None
        )
        after = next((key for key in saved[own_rank + 1 :] if key in anchors), None)
        if before is not None:
            index = keys.index(before) + 1
            # Keep imajnet layers in their saved order within the same gap.
            # E.g. User layer A > Imajnet Objects > Imajnet LRS > User layer B
            while (
                index < len(keys)
                and keys[index].startswith("facade:")
                and rank.get(keys[index], len(saved)) < own_rank
            ):
                index += 1
        elif after is not None:
            index = keys.index(after)
            while (
                index > 0
                and keys[index - 1].startswith("facade:")
                and rank.get(keys[index - 1], -1) > own_rank
            ):
                index -= 1
        else:
            index = 0
            while (
                index < len(keys)
                and keys[index].startswith("facade:")
                and rank.get(keys[index], len(saved)) < own_rank
            ):
                index += 1

        return index, before is not None or after is not None

    def _saved_sdk_facade_position(self, facade_id):
        # Restore each facade once as its layer is added.
        if facade_id in self._sdkRestoredFacades:
            return None

        self._sdkRestoredFacades.add(facade_id)
        entry = self._find_sdk_facade_position(facade_id)
        if entry is None:
            return None

        parent = getProject().layerTreeRoot()
        for saved in entry["parents"]:
            groups = [
                child
                for child in parent.children()
                if not hasattr(child, "layer") and child.name() == saved["name"]
            ]
            if len(groups) != 1:
                # Missing/ambiguous groups fall back to the plugin default.
                ImajnetLog.info(
                    f"[Layer Layout] Layer placement for {facade_id}: saved group missing or ambiguous; "
                    "using plugin default position"
                )
                return None

            parent = groups[0]

        index, _anchored = self._sdk_anchor_index(parent, entry["siblings"], facade_id)
        return parent, index

    def insert_sdk_facade_node(self, layer, facade_id, default_index):
        # Resolve before inserting: don't show the layer at a temporary position.
        position = self._saved_sdk_facade_position(facade_id)
        parent, index = (
            position
            if position is not None
            else (getProject().layerTreeRoot(), default_index)
        )
        node = parent.insertLayer(index, layer)
        node.setProperty("_imajnetFacadePositioned", True)
        ImajnetLog.debug(
            f"[Layer Layout] Layer placement for {facade_id}: "
            f"{'saved' if position is not None else 'default'} position, "
            f"parent={parent.name() or 'project root'}, index={index}"
        )

        return node

    def restore_sdk_facade_position(self, facade_id, node):
        position = self._saved_sdk_facade_position(facade_id)
        if position is None:
            return False

        parent, index = position
        # Ignore our current node when computing its destination.
        old_index = parent.children().index(node) if node.parent() is parent else None
        if old_index is not None and old_index < index:
            index -= 1
        self._move_sdk_facade_node(node, parent, index)

        return True

    def _move_sdk_facade_node(self, node, parent, index):
        old_parent = node.parent()
        old_index = old_parent.children().index(node)
        if old_parent is parent and old_index == index:
            node.setProperty("_imajnetFacadePositioned", True)
            return node

        layer = node.layer()
        replacement = node.clone()
        # Keep a tree reference throughout the move. Detaching first queues
        # deletion of the actual layer through QgsLayerTreeRegistryBridge.
        insert_at = index + int(old_parent is parent and old_index < index)
        parent.insertChildNode(insert_at, replacement)
        old_parent.removeChildNode(node)
        replacement.setProperty("_imajnetFacadePositioned", True)
        replacement.setProperty("_imajnetFacadeVisBound", None)
        self._toc_facades._bind_facade_visibility(
            str(layer.customProperty("imajnet.tocFacade", "")), layer
        )

        return replacement

    def _sdk_layers_in_project(self):
        return [
            layer
            for layer in getProject().mapLayers().values()
            if layer.customProperty("imajnet.sdkLayerId", "")
            or layer.customProperty("imajnet.tocFacade", "")
        ]

    def _snapshot_sdk_layers_for_take(self, layers):
        root = getProject().layerTreeRoot()
        return [
            (
                layer,
                [
                    (node.parent(), node.parent().children().index(node), node.clone())
                    for node in root.findLayers()
                    if node.layerId() == layer.id()
                ],
            )
            for layer in layers
        ]

    def _take_sdk_layers(self, snapshot):
        project = getProject()
        previous = self._render_order_guard
        facade_guard = self._toc_facades._guard
        self._render_order_guard = self._toc_facades._guard = True
        taken = []
        try:
            for layer, nodes in snapshot:
                owned = project.takeMapLayer(layer)
                taken.append((owned or layer, nodes))
        finally:
            self._render_order_guard = previous
            self._toc_facades._guard = facade_guard
        return taken

    def prepare_sdk_project_save(self, project_document):
        if self._projectSaveLayers:
            return

        self.save_sdk_tree_layout()
        layers = self._sdk_layers_in_project()
        if not layers:
            return

        ids = {layer.id() for layer in layers}
        self._projectSaveLayers = self._snapshot_sdk_layers_for_take(layers)
        try:
            self._projectSaveLayers = self._take_sdk_layers(self._projectSaveLayers)
            for tag in ("layer-tree-layer", "maplayer"):
                nodes = project_document.elementsByTagName(tag)
                for index in reversed(range(nodes.count())):
                    node = nodes.at(index)
                    element = node.toElement()
                    layer_id = (
                        element.attribute("id")
                        if tag == "layer-tree-layer"
                        else element.firstChildElement("id").text()
                    )
                    if layer_id in ids:
                        node.parentNode().removeChild(node)

            elements = []
            pending = [project_document.documentElement()]
            while pending:
                node = pending.pop()
                elements.append(node)
                children = node.childNodes()
                pending.extend(children.at(index) for index in range(children.count()))
            for node in reversed(elements):
                element = node.toElement()
                if element.attribute("id") in ids or (
                    element.tagName() == "item"
                    and element.parentNode().nodeName() == "custom-order"
                    and element.text() in ids
                ):
                    node.parentNode().removeChild(node)
        finally:
            QTimer.singleShot(0, self.restore_sdk_layers_after_project_save)

    def salvage_sdk_layers_before_project_clear(self):
        if (
            self._projectSaveLayers
            or not self._sdkLoginReady
            or self._sdk_structure_guard
        ):
            return False

        layers = self._sdk_layers_in_project()
        if not layers:
            return False

        self._projectSaveLayers = self._snapshot_sdk_layers_for_take(layers)
        self._projectSaveLayers = self._take_sdk_layers(self._projectSaveLayers)
        return True

    def restore_sdk_layers_after_project_save(self):
        saved = self._projectSaveLayers
        if not saved:
            return

        project = getProject()
        dirty = project.isDirty()
        previous = self._render_order_guard
        facade_guard = self._toc_facades._guard
        self._render_order_guard = self._toc_facades._guard = True
        try:
            for layer, _nodes in saved:
                if not sip.isdeleted(layer):
                    project.addMapLayer(layer, False)
            nodes = [
                (layer, parent, index, node)
                for layer, entries in saved
                for parent, index, node in entries
            ]
            root = project.layerTreeRoot()
            for layer, parent, index, node in sorted(nodes, key=lambda item: item[2]):
                if sip.isdeleted(layer) or sip.isdeleted(node):
                    continue
                insert_parent = parent if not sip.isdeleted(parent) else root
                insert_parent.insertChildNode(
                    min(index, len(insert_parent.children())), node
                )
                facade = layer.customProperty("imajnet.tocFacade", "")
                if facade:
                    node.setProperty("_imajnetFacadePositioned", True)
                    node.setProperty("_imajnetFacadeVisBound", None)
                    self._toc_facades._facades[str(facade)] = layer
                    self._toc_facades._bind_facade_visibility(str(facade), layer)
        finally:
            self._projectSaveLayers = []
            self._render_order_guard = previous
            self._toc_facades._guard = facade_guard
            self._reconnect_sdk_tree_signals()
            self._sync_sdk_render_order()
            project.setDirty(dirty)

    def _reconnect_sdk_tree_signals(self):
        if not self._sdkLoginReady:
            return

        try:
            self._disconnect_render_order_guard()
        except (TypeError, RuntimeError):
            self._render_order_connected = False
        self._connect_render_order_guard()

        facades = self._toc_facades
        try:
            facades._disconnect_signals()
        except (TypeError, RuntimeError):
            facades._signals_connected = False
        facades._connect_signals()
