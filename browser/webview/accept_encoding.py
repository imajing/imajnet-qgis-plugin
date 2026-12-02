"""Add Accept-Encoding on WebEngine http(s) requests (omitted by default in Qt)."""


def install_accept_encoding_interceptor(profile, QtWebEngineCore, QtCore):
    QWebEngineUrlRequestInterceptor = getattr(
        QtWebEngineCore, "QWebEngineUrlRequestInterceptor", None
    )
    if QWebEngineUrlRequestInterceptor is None or profile is None:
        return None

    class AcceptEncodingInterceptor(QWebEngineUrlRequestInterceptor):
        def interceptRequest(self, info):
            try:
                if info.requestUrl().scheme() not in ("http", "https"):
                    return
                info.setHttpHeader(
                    QtCore.QByteArray(b"Accept-Encoding"),
                    QtCore.QByteArray(b"gzip, deflate, br"),
                )
            except Exception:  # noqa: BLE001
                pass

    interceptor = AcceptEncodingInterceptor(profile)
    profile.setUrlRequestInterceptor(interceptor)
    return interceptor
