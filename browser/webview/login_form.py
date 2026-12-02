"""Exact-origin login-page scripts; never submit the form automatically."""

import json
from urllib.parse import urlsplit

from imajnet_config import SSO_LOGIN_URL

_LOGIN = urlsplit(SSO_LOGIN_URL)


def is_login_url(url):
    return (
        url.scheme() == _LOGIN.scheme
        and url.host() == _LOGIN.hostname
        and url.port(443) == (_LOGIN.port or 443)
        and url.path() == _LOGIN.path
    )


FORM_FIELDS = """
    if (location.origin !== __LOGIN_ORIGIN__ || location.pathname !== __LOGIN_PATH__) return null;
    const password = document.querySelector('input[type="password"]');
    const form = password?.form;
    const username = form?.querySelector('input[name="username"], input#username, input[autocomplete="username"], input[type="email"], input[type="text"]');
    if (!username || !password) return null;
"""

OBSERVE_LOGIN = """
(() => {
    window.imajnetLoginObserver = new Promise(resolve => {
      new QWebChannel(qt.webChannelTransport, channel => {
        resolve(channel.objects.loginObserver);
        if (location.origin !== __LOGIN_ORIGIN__ || location.pathname !== __LOGIN_PATH__) return;
        document.addEventListener('submit', event => {
            const form = event.target;
            const password = form.querySelector('input[type="password"]');
            const username = form.querySelector('input[name="username"], input#username, input[autocomplete="username"], input[type="email"], input[type="text"]');
            if (username && password) {
                channel.objects.loginObserver.submitted(username.value, password.value);
            }
        }, true);
      });
    });
    window.addEventListener('message', event => {
        if (event.source !== window || event.data?.type !== 'qgis-open-external' ||
            typeof event.data.url !== 'string') return;
        window.imajnetLoginObserver.then(observer => observer.openExternal(event.data.url));
    });
})();
"""


FORM_FIELDS = FORM_FIELDS.replace(
    "__LOGIN_ORIGIN__", json.dumps(f"{_LOGIN.scheme}://{_LOGIN.netloc}")
).replace("__LOGIN_PATH__", json.dumps(_LOGIN.path))
OBSERVE_LOGIN = OBSERVE_LOGIN.replace(
    "__LOGIN_ORIGIN__", json.dumps(f"{_LOGIN.scheme}://{_LOGIN.netloc}")
).replace("__LOGIN_PATH__", json.dumps(_LOGIN.path))


def has_login_credentials(submitted):
    if not submitted:
        return False
    username, password = submitted.get("username"), submitted.get("password")

    return not (
        not isinstance(username, str)
        or not username.strip()
        or not isinstance(password, str)
        or not password.strip()
    )


def install_login_observer(
    page,
    on_submit,
    QtCore,
    QtWebChannel,
    QtWebEngineCore,
    on_select=None,
    on_manage=None,
    on_external=None,
):
    slot = getattr(QtCore, "pyqtSlot", None) or QtCore.Slot

    class LoginObserver(QtCore.QObject):
        @slot(str)
        def openExternal(self, url):
            if on_external is not None:
                on_external(url)

        @slot(str, str)
        def submitted(self, username, password):
            on_submit({"username": username, "password": password})

        @slot(str)
        def selected(self, username):
            if on_select is not None:
                on_select(username)

        @slot()
        def manage(self):
            if on_manage is not None:
                on_manage()

    channel = QtWebChannel.QWebChannel(page)
    observer = LoginObserver(channel)
    channel.registerObject("loginObserver", observer)
    # Keep this transport isolated from the service page's JavaScript.
    page.setWebChannel(channel, 1)
    library = QtCore.QFile(":/qtwebchannel/qwebchannel.js")
    if not library.open(QtCore.QIODevice.OpenModeFlag.ReadOnly):
        raise RuntimeError("Qt WebChannel JavaScript resource is unavailable")
    source = bytes(library.readAll()).decode("utf-8")
    library.close()
    script = QtWebEngineCore.QWebEngineScript()
    script.setName("Imajnet login submission observer")
    script.setWorldId(1)
    script.setRunsOnSubFrames(True)
    script.setInjectionPoint(
        QtWebEngineCore.QWebEngineScript.InjectionPoint.DocumentReady
    )
    script.setSourceCode(source + "\n" + OBSERVE_LOGIN)
    page.scripts().insert(script)
    return channel, observer


def fill_login(credentials, force=False):
    return (
        "(() => {"
        + FORM_FIELDS
        + "const saved = "
        + json.dumps(credentials)
        + "; const force = "
        + json.dumps(force)
        + """;
        if (!force && username.value && username.value !== saved.username) return false;
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
        for (const [input, value] of [[username, saved.username], [password, saved.password]]) {
            if (!force && input.value) continue;
            setter.call(input, value);
            input.dispatchEvent(new Event('input', {bubbles: true}));
            input.dispatchEvent(new Event('change', {bubbles: true}));
        }
        return true;
    })()"""
    )


def login_suggestions(usernames):
    return (
        "(() => {"
        + FORM_FIELDS
        + "let accounts = "
        + json.dumps(usernames)
        + """;
        if (username.imajnetUpdateAccounts) {
            username.imajnetUpdateAccounts(accounts);
            return;
        }
        const menu = document.createElement('div');
        menu.setAttribute('role', 'listbox');
        Object.assign(menu.style, {position: 'fixed', zIndex: '2147483647', background: '#111',
            color: '#fff', border: '1px solid #333', borderRadius: '7px',
            boxShadow: '0 8px 28px rgba(0, 0, 0, .18)', padding: '6px',
            boxSizing: 'border-box', fontFamily: 'system-ui, sans-serif', fontSize: '14px',
            lineHeight: '20px', maxHeight: '220px', overflowY: 'auto', display: 'none'});
        document.body.append(menu);
        const caret = document.createElement('div');
        Object.assign(caret.style, {position: 'fixed', zIndex: '2147483647',
            width: '10px', height: '10px', background: '#111',
            borderTop: '1px solid #333', borderLeft: '1px solid #333',
            transform: 'rotate(45deg)', display: 'none', pointerEvents: 'none'});
        document.body.append(caret);
        const rows = document.createElement('div');
        const footer = document.createElement('div');
        menu.append(rows, footer);
        let active = -1;
        let matches = [];
        const options = () => [...rows.children, footer];
        const highlight = index => {
            active = index;
            options().forEach((row, i) => {
                row.style.background = i === active ? '#333' : 'transparent';
                row.setAttribute('aria-selected', String(i === active));
            });
        };
        const hide = () => {
            menu.style.display = 'none'; caret.style.display = 'none'; active = -1;
        };
        const choose = name => {
            window.imajnetLoginObserver.then(observer => observer.selected(name));
            hide();
        };
        const manage = () => {
            hide();
            window.imajnetLoginObserver.then(observer => observer.manage());
        };
        const wireRow = (row, action) => {
            row.setAttribute('role', 'option');
            row.setAttribute('aria-selected', 'false');
            row.style.cursor = 'pointer';
            row.style.borderRadius = '7px';
            row.onmouseenter = () => highlight(options().indexOf(row));
            row.onmouseleave = () => highlight(-1);
            row.onmousedown = event => { event.preventDefault(); action(); };
            return row;
        };
        footer.textContent = 'Manage saved passwords…';
        footer.style.cssText = 'padding:8px 10px;margin-top:4px;font-size:12px;border-top:1px solid #333;';
        wireRow(footer, manage);
        const draw = () => {
            const value = username.value.toLocaleLowerCase();
            if (password.value && accounts.includes(username.value)) {
                hide();
                return;
            }
            matches = accounts.filter(name => name.toLocaleLowerCase().startsWith(value));
            if (!matches.length) {
                hide();
                return;
            }
            rows.replaceChildren(); highlight(-1);
            const rect = username.getBoundingClientRect();
            const inset = 64;
            Object.assign(menu.style, {left: (rect.left + inset) + 'px', top: (rect.bottom + 10) + 'px',
                width: (rect.width - inset * 2) + 'px', display: 'block'});
            Object.assign(caret.style, {left: (rect.left + rect.width / 2 - 5) + 'px',
                top: (rect.bottom + 5) + 'px', display: 'block'});
            for (const name of matches) {
                const row = document.createElement('div');
                row.style.cssText = 'padding:6px 10px;display:flex;align-items:center;gap:10px;';
                wireRow(row, () => choose(name));
                const icon = document.createElement('img');
                const favicon = document.querySelector('link[rel~="icon"]');
                icon.src = favicon?.href || new URL('/favicon.ico', location.origin).href;
                icon.alt = '';
                icon.setAttribute('aria-hidden', 'true');
                icon.style.cssText = 'width:16px;height:16px;object-fit:contain;flex-shrink:0;';
                icon.onerror = () => { icon.style.visibility = 'hidden'; };
                const label = document.createElement('span');
                label.textContent = name;
                label.style.cssText = 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:500;';
                row.append(icon, label);
                rows.append(row);
            }
        };
        username.imajnetUpdateAccounts = updated => {
            accounts = updated;
            if (document.activeElement === username) draw();
        };
        username.addEventListener('focus', draw);
        username.addEventListener('click', draw);
        username.addEventListener('input', draw);
        password.addEventListener('input', hide);
        username.addEventListener('keydown', event => {
            if (event.key === 'Escape') { hide(); return; }
            if (menu.style.display === 'none') return;
            if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                event.preventDefault();
                const count = options().length;
                const down = event.key === 'ArrowDown';
                const next = active < 0
                    ? (down ? 0 : count - 1)
                    : (active + (down ? 1 : -1) + count) % count;
                highlight(next);
                options()[active]?.scrollIntoView({block: 'nearest'});
            } else if (event.key === 'Enter' && active >= 0) {
                event.preventDefault();
                if (active === matches.length) manage(); else choose(matches[active]);
            }
        });
        document.addEventListener('mousedown', event => {
            if (event.target !== username && !menu.contains(event.target)) hide();
        });
        username.addEventListener('blur', hide);
        window.addEventListener('resize', hide);
        document.addEventListener('scroll', event => {
            if (!menu.contains(event.target)) hide();
        }, true);
    })()"""
    )
