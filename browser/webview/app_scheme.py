"""Experimental WebView-only origin for the bundled application files."""

import mimetypes
from pathlib import Path

from imajnet_config import APP_HOST, APP_SCHEME, VITE_PROXY_TIMEOUT_MS, VITE_URL

SCHEME = APP_SCHEME.encode("ascii")


def register_app_scheme(QtWebEngineCore):
    scheme_type = QtWebEngineCore.QWebEngineUrlScheme
    scheme = scheme_type(SCHEME)
    scheme.setSyntax(scheme_type.Syntax.Host)
    flags = scheme_type.Flag.SecureScheme | scheme_type.Flag.CorsEnabled
    if hasattr(scheme_type.Flag, "FetchApiAllowed"):
        flags |= scheme_type.Flag.FetchApiAllowed

    scheme.setFlags(flags)
    scheme_type.registerScheme(scheme)


def resolve_asset(root, url_path):
    target = (root / url_path.lstrip("/")).resolve()
    if not target.is_relative_to(root):
        return None

    return target if target.is_file() else None


def install_app_scheme(
    profile, root, QtCore, QtWebEngineCore, *, QtNetwork=None, vite_proxy=False
):
    root = Path(root).resolve()
    origin = QtCore.QUrl(VITE_URL)

    class AppSchemeHandler(QtWebEngineCore.QWebEngineUrlSchemeHandler):
        def __init__(self, parent):
            super().__init__(parent)
            self._network = (
                QtNetwork.QNetworkAccessManager(self) if vite_proxy else None
            )

        def _proxy(self, job):
            # Preserve encoded path/query, but never take the destination host
            # from page content. The only upstream is the local Vite server.
            upstream = QtCore.QUrl(job.requestUrl())
            upstream.setScheme(origin.scheme())
            upstream.setHost(origin.host())
            upstream.setPort(origin.port())
            upstream.setFragment("")
            request = QtNetwork.QNetworkRequest(upstream)
            request.setTransferTimeout(VITE_PROXY_TIMEOUT_MS)
            reply = self._network.get(request)
            alive = [True]

            def cancel():
                alive[0] = False
                if reply.isRunning():
                    reply.abort()

            def finished():
                if alive[0]:
                    if reply.error() != QtNetwork.QNetworkReply.NetworkError.NoError:
                        job.fail(
                            QtWebEngineCore.QWebEngineUrlRequestJob.Error.RequestFailed
                        )
                    else:
                        stream = QtCore.QBuffer(job)
                        stream.setData(reply.readAll())
                        stream.open(QtCore.QIODevice.OpenModeFlag.ReadOnly)
                        mime = bytes(reply.rawHeader(b"Content-Type")).split(b";", 1)[0]
                        job.reply(mime or b"application/octet-stream", stream)

                    job.destroyed.disconnect(cancel)

                reply.deleteLater()

            job.destroyed.connect(cancel)
            reply.finished.connect(finished)

        def requestStarted(self, job):
            error = QtWebEngineCore.QWebEngineUrlRequestJob.Error
            if (
                job.requestUrl().host() != APP_HOST
                or bytes(job.requestMethod()) != b"GET"
            ):
                job.fail(error.RequestDenied)
                return

            # Vite development: fetch assets from the configured Vite server in imajnet_config.py.
            if vite_proxy:
                self._proxy(job)
                return

            # Bundled build: serve local files directly through the app scheme.
            target = resolve_asset(root, job.requestUrl().path())
            if target is None:
                job.fail(error.UrlNotFound)
                return

            stream = QtCore.QFile(str(target), job)
            if not stream.open(QtCore.QIODevice.OpenModeFlag.ReadOnly):
                job.fail(error.RequestFailed)
                return

            mime = (
                "text/javascript"
                if target.suffix in (".js", ".mjs")
                else (
                    mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                )
            )
            job.reply(mime.encode("ascii"), stream)

    handler = AppSchemeHandler(profile)
    profile.installUrlSchemeHandler(SCHEME, handler)

    return handler
