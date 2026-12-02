import os

from qgis.PyQt import QtWidgets, uic
from qgis.PyQt.QtCore import QCoreApplication, Qt
from qgis.PyQt.QtGui import QFont, QPixmap
from qgis.PyQt.QtWidgets import (
    QDialogButtonBox,
    QGridLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
)

from ..qgis_imajnet_plugin_version import QgisImajnetPluginVersion

FORM_CLASS, _ = uic.loadUiType(
    os.path.join(os.path.dirname(__file__), "qgis_imajnet_plugin_about_window.ui")
)


class QGisImajnetPluginAboutWindow(QtWidgets.QDialog, FORM_CLASS):
    def __init__(self, plugin, parent=None):
        """Constructor."""
        super().__init__()
        # Set up the user interface from Designer.
        # After setupUI you can access any designer object by doing
        # self.<objectname>, and you can use autoconnect slots - see
        # http://qt-project.org/doc/qt-4.8/designer-using-a-ui-file.html
        # #widgets-and-dialogs-with-auto-connect
        self.setupUi(self)

        self.dev_mode_clicks = 0
        self.plugin = plugin
        self.setWindowTitle(
            QCoreApplication.translate("@QGisImajnetPlugin", "About Imajnet")
        )

        boldFont = QFont()
        boldFont.setBold(True)

        lblDescription = QLabel()
        lblDescription.setText(
            QCoreApplication.translate(
                "@QGisImajnetPlugin",
                "Imajnet is an interactive web service delivering geospatial data and ground level imagery. Imajnet is available via a web browser, but also in GIS through plugins for solutions like QGis or ArcGis. Imajnet can also be integrated in existing vertical web or desktop applications.",
            )
        )
        lblDescription.setWordWrap(True)
        lblMadeBy = QLabel()
        lblMadeBy.setText(
            QCoreApplication.translate(
                "@QGisImajnetPlugin",
                "Imajnet® is designed and published by imajing s.a.s, France",
            )
        )
        lblMadeBy.setFont(boldFont)
        lblMadeBy.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lblImajingLink = QLabel()
        urlLink = '<a href="http://{}">{}</a>'.format(
            QCoreApplication.translate("@QGisImajnetPlugin", "www.imajing.eu"),
            QCoreApplication.translate("@QGisImajnetPlugin", "www.imajing.eu"),
        )
        lblImajingLink.setText(urlLink)
        lblImajingLink.setOpenExternalLinks(True)
        lblImajingLink.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        lblImajingLink.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lblBuildDate = QLabel()
        lblBuildDate.setText(
            QCoreApplication.translate("@QGisImajnetPlugin", "Build date:")
        )

        lblBuildDateValue = QLabel()
        lblBuildDateValue.setText(f"{QgisImajnetPluginVersion.buildDate}")
        lblBuildDateValue.setFont(boldFont)

        lblVersion = QLabel()
        lblVersion.setText(QCoreApplication.translate("@QGisImajnetPlugin", "Version:"))

        lblVersionValue = QLabel()
        lblVersionValue.setText(
            f"{QgisImajnetPluginVersion.product} {QgisImajnetPluginVersion.version}"
        )
        lblVersionValue.setFont(boldFont)

        hboxVersion = QGridLayout()
        hboxVersion.addWidget(lblVersion, 0, 0)
        # hboxVersion.addStretch()
        hboxVersion.addWidget(lblVersionValue, 0, 1)
        # hboxVersion.addStretch()
        hboxVersion.addWidget(lblBuildDate, 1, 0)
        # hboxVersion.addStretch()
        hboxVersion.addWidget(lblBuildDateValue, 1, 1)
        # hboxVersion.addStretch()

        lblImajnetLogo = QLabel()
        lblImajnetLogo.setPixmap(
            QPixmap(
                ":/plugins/imajnet-qgis-plugin/resources/img/imajnetLogoMediumBlue.png"
            )
        )
        lblImajnetLogo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lblImajnetLogo.mousePressEvent = self.imajnetLogoClick
        lblImajingLogo = QLabel()
        lblImajingLogo.setPixmap(
            QPixmap(":/plugins/imajnet-qgis-plugin/resources/img/imajingLogo.png")
        )
        lblImajingLogo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        vbox = QVBoxLayout()
        vbox.addWidget(lblImajnetLogo)
        vbox.addStretch()
        vbox.addWidget(lblDescription)
        vbox.addStretch()
        vbox.addWidget(lblMadeBy)
        vbox.addStretch()
        vbox.addWidget(lblImajingLogo)
        vbox.addStretch()
        vbox.addWidget(lblImajingLink)
        vbox.addStretch()
        vbox.addLayout(hboxVersion)
        vbox.addStretch()

        buttonbox = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok, self)
        buttonbox.accepted.connect(self.accept)
        vbox.addWidget(buttonbox)

        # l4.linkActivated.connect(clicked)
        # l2.linkHovered.connect(hovered)
        # l1.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.setLayout(vbox)

    def accept(self):
        self.close()

    def imajnetLogoClick(self, ev):
        if not self.plugin.isImajnetUserLoggedIn():
            return

        self.dev_mode_clicks += 1
        if self.dev_mode_clicks >= 10:
            self.dev_mode_clicks = 0
            self.plugin.toggleDevMode()
