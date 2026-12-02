"""Stream authenticated downloads and save files independently of the plugin UI."""

import json
import re
from email.message import Message
from pathlib import Path
from urllib.parse import unquote

from qgis.PyQt import sip
from qgis.PyQt.QtCore import (
    QCoreApplication,
    QIODevice,
    QObject,
    QSaveFile,
    QUrl,
)
from qgis.PyQt.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from qgis.PyQt.QtWidgets import QFileDialog

from ..utils.imajnet_log import ImajnetLog


def image_download_name(url, suggested_name=None):
    name = unquote(suggested_name or QUrl(url).fileName())
    try:
        metadata = json.loads(name)
    except (TypeError, ValueError):
        metadata = None
    image_uid = metadata.get("imageUId") if isinstance(metadata, dict) else None
    if image_uid:
        return Path(f"{image_uid}.jpg".replace("\\", "/")).name
    if "position" in name:
        match = re.search(r'"id"\s*:\s*"([^"\n]+)"', name)
        if match:
            return Path(f"{match.group(1)}.jpg".replace("\\", "/")).name
    return suggested_name


def response_content_type(reply):
    return (
        bytes(reply.rawHeader(b"Content-Type"))
        .decode("ascii", "replace")
        .split(";", 1)[0]
        .strip()
        .lower()
    )


def download_filename(reply, suggested_name=None):
    header = Message()
    header["Content-Disposition"] = bytes(
        reply.rawHeader(b"Content-Disposition")
    ).decode("utf-8", "replace")
    filename = header.get_filename() or suggested_name
    if not filename:
        url_name = unquote(reply.url().fileName())
        filename = url_name if Path(url_name).suffix else "imajnet-download"

    filename = Path(filename.replace("\\", "/")).name
    if filename in ("", ".", ".."):
        filename = "imajnet-download"

    if not Path(filename).suffix:
        content_type = response_content_type(reply)
        # If the filename has no extension, use the server's Content-Type.
        extension = {
            "application/zip": ".zip",
            "application/x-zip-compressed": ".zip",
            "application/geopackage+sqlite3": ".gpkg",
            "application/vnd.google-earth.kml+xml": ".kml",
            "application/vnd.google-earth.kmz": ".kmz",
            "text/csv": ".csv",
            "image/jpeg": ".jpg",
            "image/png": ".png",
            "image/webp": ".webp",
        }.get(content_type, "")
        filename += extension

    return filename


class FileDownloader(QObject):
    def __init__(self, manager, iface, parent=None):
        super().__init__(parent)
        self._source_manager = manager
        self._manager = QNetworkAccessManager(self)
        self._iface = iface
        self._downloads = {}
        self._closed = False
        self._detached = False
        self._active_operations = 0
        QCoreApplication.instance().aboutToQuit.connect(self.close)

    def download(self, url, suggested_name=None, *, on_saved=None):
        if self._closed:
            return

        parsed = QUrl(url)
        if not parsed.isValid() or parsed.scheme() not in ("http", "https"):
            raise ValueError("Invalid download URL")

        # Keep this transfer independent of the plugin's cookie/request cleanup.
        cookies = self._source_manager.cookieJar().cookiesForUrl(parsed)
        self._manager.cookieJar().setCookiesFromUrl(cookies, parsed)
        reply = self._manager.get(QNetworkRequest(parsed))
        reply.setReadBufferSize(1024 * 1024)
        self._downloads[reply] = {
            "destination": None,
            "prompted": False,
            "suggested_name": suggested_name,
            "on_saved": on_saved,
        }
        reply.metaDataChanged.connect(
            lambda: self._callback(reply, self._metadata_received)
        )
        reply.readyRead.connect(lambda: self._callback(reply, self._read))
        reply.finished.connect(lambda: self._callback(reply, self._finished))

    def _callback(self, reply, operation):
        if reply not in self._downloads:
            return
        self._active_operations += 1
        try:
            operation(reply)
        except (OSError, RuntimeError, TypeError, ValueError) as error:
            self._fail(reply, error)
        finally:
            self._active_operations -= 1
            self._release_if_idle()

    def _metadata_received(self, reply):
        download = self._downloads.get(reply)
        if download is None or download["prompted"] or self._closed:
            return

        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if status != 200:
            return

        if response_content_type(reply) in ("text/html", "application/xhtml+xml"):
            raise OSError(
                "The server returned a web page instead of a downloadable file"
            )

        download["prompted"] = True
        filename = download_filename(reply, download["suggested_name"])
        download["choosing"] = True
        try:
            path, _ = QFileDialog.getSaveFileName(
                self._iface.mainWindow(),
                self.tr("Save file"),
                str(Path.home() / filename),
                self.tr("All files (*)"),
            )
        finally:
            download["choosing"] = False
        if reply not in self._downloads:
            return
        if not path or self._closed:
            self._cleanup(reply, abort=True)
            return

        destination = QSaveFile(path, self)
        download["destination"] = destination
        if not destination.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(f"Unable to save file to {path}: {destination.errorString()}")

        self._read(reply)
        if reply.isFinished():
            self._finished(reply)

    def _read(self, reply):
        download = self._downloads.get(reply)
        destination = download["destination"] if download is not None else None
        if destination is not None:
            data = reply.readAll()
            if destination.write(data) != data.size():
                raise OSError("Unable to write downloaded file")

    def _finished(self, reply):
        download = self._downloads.get(reply)
        if download is None:
            return
        if download.get("choosing") or download.get("finishing"):
            return

        download["finishing"] = True
        destination = download["destination"]
        try:
            if self._closed:
                return

            if download["prompted"] and destination is None:
                return

            if reply.error() != QNetworkReply.NetworkError.NoError:
                raise OSError(f"Download failed: {reply.errorString()}")
            if destination is None:
                raise OSError("Response did not provide a downloadable file")

            self._read(reply)

            if reply.error() != QNetworkReply.NetworkError.NoError:
                raise OSError(f"Download failed: {reply.errorString()}")

            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            if status != 200:
                raise OSError(f"Download returned HTTP {status}")

            path = destination.fileName()
            if not destination.commit():
                raise OSError(
                    f"Unable to save file to {path}: {destination.errorString()}"
                )
            if download["on_saved"] is not None:
                download["on_saved"](path)
        except (OSError, RuntimeError, TypeError, ValueError) as error:
            self._fail(reply, error)
        finally:
            self._cleanup(reply)

    def _fail(self, reply, error):
        if reply not in self._downloads:
            return
        self._cleanup(reply, abort=True)
        ImajnetLog.error(str(error))
        if not self._closed:
            try:
                self._iface.messageBar().pushWarning(
                    self.tr("Imajnet download"), str(error)
                )
            except RuntimeError:
                # The QGIS UI may already be deleted during application shutdown.
                return

    def _cleanup(self, reply, *, abort=False):
        download = self._downloads.pop(reply, None)
        if download is None:
            return

        # Remove first: abort() can synchronously emit finished again.
        if not sip.isdeleted(reply):
            if abort and reply.isRunning():
                reply.abort()
            if not sip.isdeleted(reply):
                reply.deleteLater()
        destination = download["destination"]
        if destination is not None and not sip.isdeleted(destination):
            if destination.isOpen():
                destination.cancelWriting()
            destination.deleteLater()
        self._release_if_idle()

    def save_data(self, suggested_name, data):
        if self._closed:
            return False
        self._active_operations += 1
        destination = None
        try:
            filename = (
                Path(suggested_name.replace("\\", "/")).name or "imajnet-download"
            )
            path, _ = QFileDialog.getSaveFileName(
                self._iface.mainWindow(),
                self.tr("Save file"),
                str(Path.home() / filename),
                self.tr("All files (*)"),
            )
            if not path or self._closed:
                return False

            destination = QSaveFile(path, self)
            if not destination.open(QIODevice.OpenModeFlag.WriteOnly):
                raise OSError(destination.errorString())
            if destination.write(data) != len(data):
                raise OSError("Unable to write downloaded file")
            if not destination.commit():
                raise OSError(destination.errorString())

            return True
        finally:
            if destination is not None:
                if destination.isOpen():
                    destination.cancelWriting()
                destination.deleteLater()
            self._active_operations -= 1
            self._release_if_idle()

    def detach(self):
        self._detached = True
        self._release_if_idle()

    def _release_if_idle(self):
        if self._detached and not self._downloads and not self._active_operations:
            self.deleteLater()

    def close(self):
        self._closed = True
        for reply in list(self._downloads):
            self._cleanup(reply, abort=True)
