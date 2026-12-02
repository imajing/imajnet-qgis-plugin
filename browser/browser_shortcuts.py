"""Keyboard guards injected into browser pages, including authentication pages."""


def browser_shortcut_script(allow_devtools=False):
    return """
(() => {
    if (window.__qgisBrowserShortcuts) return;
    window.__qgisBrowserShortcuts = true;
    window.addEventListener('contextmenu', event => {
        event.preventDefault();
    }, true);
    const navigationKeys = new Set(['e', 'h', 'j', 'k', 'l', 'n', 'o', 's', 't', 'u', 'w']);
    window.addEventListener('keydown', event => {
        const key = event.key.toLowerCase();
        const navigation = (event.ctrlKey || event.metaKey) &&
            (navigationKeys.has(key) || (event.shiftKey && key === 'delete'));
        const history = event.altKey && ['arrowleft', 'arrowright', 'home'].includes(key);
        const devtools = key === 'f12' || (event.ctrlKey && event.shiftKey && key === 'i');
        const openDevTools = __ALLOW_DEVTOOLS__ && devtools &&
            typeof window.qgisOpenDevTools === 'function';
        if (openDevTools || navigation || history || (!__ALLOW_DEVTOOLS__ && devtools)) {
            event.preventDefault();
            event.stopImmediatePropagation();
            if (openDevTools) window.qgisOpenDevTools('');
        }
    }, true);
})();
""".replace("__ALLOW_DEVTOOLS__", "true" if allow_devtools else "false")
