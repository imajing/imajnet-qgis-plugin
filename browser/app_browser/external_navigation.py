"""Route new-window and explicitly marked app links to the system browser."""

EXTERNAL_LINK_BINDING = "qgisOpenExternal"

EXTERNAL_LINK_SCRIPT = """
(() => {
    if (window.__qgisExternalLinks) return;
    window.__qgisExternalLinks = true;
    const nativeOpen = window.open;
    const resolveUrl = (value) => {
        try {
            return new URL(String(value), document.baseURI);
        } catch {
            return null;
        }
    };
    const staysInApp = (target) => {
        const name = String(target ?? '');
        return ['_self', '_parent', '_top'].includes(name.toLowerCase()) ||
            [...document.querySelectorAll('iframe[name], frame[name]')]
                .some((frame) => frame.name === name);
    };
    window.open = (...args) => {
        const url = args[0] ? resolveUrl(args[0]) : null;
        if (url && (url.protocol === 'mailto:' ||
            (['http:', 'https:'].includes(url.protocol) && !staysInApp(args[1])))) {
            window.qgisOpenExternal(url.href);
            return null;
        }
        return nativeOpen.apply(window, args);
    };
    const handleLink = (event) => {
        if (event.button !== (event.type === 'auxclick' ? 1 : 0)) return;
        const link = event.target instanceof Element
            ? event.target.closest('a[href], area[href]') : null;
        if (!link) return;
        const url = resolveUrl(link.getAttribute('href'));
        if (!url || !['http:', 'https:', 'mailto:'].includes(url.protocol)) return;
        const target = (link.getAttribute('target') ||
            document.querySelector('base[target]')?.getAttribute('target') || '');
        const externalHint = link.getAttribute('data-navigation-hint') === 'defaultBrowser';
        if (externalHint || url.protocol === 'mailto:' || (target && !staysInApp(target)) ||
            event.ctrlKey || event.metaKey || event.shiftKey || event.button === 1) {
            event.preventDefault();
            event.stopImmediatePropagation();
            window.qgisOpenExternal(url.href);
        }
    };
    window.addEventListener('click', handleLink, true);
    window.addEventListener('auxclick', handleLink, true);
})();
"""
