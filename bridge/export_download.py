"""Open a saved object export in QGIS's native layer selector."""

from pathlib import Path

from qgis.core import QgsProject, QgsProviderRegistry, QgsProviderSublayerDetails
from qgis.gui import QgsProviderSublayersDialog
from qgis.PyQt.QtWidgets import QDialog

from ..utils.imajnet_log import ImajnetLog


def select_export_layers(iface, path):
    details = QgsProviderRegistry.instance().querySublayers(path)
    if not details:
        raise OSError("No supported layers found in the downloaded export")
    dialog = QgsProviderSublayersDialog(
        path, "", path, details, parent=iface.mainWindow()
    )
    dialog.setGroupName(Path(path).stem)
    try:
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        project = QgsProject.instance()
        options = QgsProviderSublayerDetails.LayerOptions(project.transformContext())
        layers = []
        for details in dialog.selectedLayers():
            layer = details.toLayer(options)
            if layer is not None and layer.isValid():
                layers.append(layer)
            else:
                if layer is not None:
                    layer.deleteLater()
                ImajnetLog.warning(f"Unable to open exported layer: {details.name()}")
        if not layers:
            return
        group_name = dialog.groupName()
        project.addMapLayers(layers, not bool(group_name))
        if group_name:
            group = project.layerTreeRoot().addGroup(group_name)
            for layer in layers:
                group.addLayer(layer)

        iface.setActiveLayer(layers[0])
    finally:
        dialog.deleteLater()
