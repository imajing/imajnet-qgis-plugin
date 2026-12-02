"""Find installed browsers and order the app-mode candidates."""

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

BROWSER_LABELS = {
    "chrome": "Chrome",
    "chromium": "Chromium",
    "edge": "Edge",
    "brave": "Brave",
    "vivaldi": "Vivaldi",
}


def _is_chromium(path):
    return bool(path and _browser_kind(path))


def _browser_kind(path):
    name = Path(path or "").name.lower()
    if (
        name in ("edg", "edge")
        or "msedge" in name
        or "microsoft edge" in name
        or "com.microsoft.edge" in name
    ):
        return "edge"
    if "chromium" in name:
        return "chromium"
    if "chrome" in name:
        return "chrome"
    if "brave" in name:
        return "brave"
    if "vivaldi" in name:
        return "vivaldi"
    return ""


def browser_display_name(path):
    return BROWSER_LABELS.get(
        _browser_kind(path), Path(path).stem if path else "Unknown"
    )


def unique_browser_paths(paths):
    """Deduplicate executable paths, including Windows slash/case variants."""
    unique = {}
    for path in paths:
        if path:
            normalized = os.path.normpath(os.path.abspath(path))
            unique.setdefault(os.path.normcase(normalized), normalized)
    return list(unique.values())


def format_browser_version(version, actual_kind=""):
    product, separator, number = version.partition("/")
    kind = _browser_kind(product)
    if separator and actual_kind in BROWSER_LABELS:
        return f"{BROWSER_LABELS[actual_kind]} v{number}"
    return f"{BROWSER_LABELS[kind]} v{number}" if kind and separator else version


def _windows_default_browser():
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\Shell\Associations"
            r"\UrlAssociations\http\UserChoice",
        ) as key:
            prog_id = winreg.QueryValueEx(key, "ProgId")[0]
        with winreg.OpenKey(
            winreg.HKEY_CLASSES_ROOT, rf"{prog_id}\shell\open\command"
        ) as key:
            command = winreg.QueryValueEx(key, None)[0]
        match = re.match(r'^"([^"]+)"|^([^ ]+)', command)
        return (match.group(1) or match.group(2)) if match else None
    except (OSError, ImportError):
        return None


def _windows_app_paths():
    try:
        import winreg
    except ImportError:
        return []

    paths = []
    key_path = r"Software\Microsoft\Windows\CurrentVersion\App Paths"
    for executable in (
        "chrome.exe",
        "chromium.exe",
        "msedge.exe",
        "brave.exe",
        "vivaldi.exe",
    ):
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, rf"{key_path}\{executable}") as key:
                    path = winreg.QueryValueEx(key, None)[0]
            except OSError:
                continue
            if path:
                paths.append(os.path.expandvars(path.strip('"')))
    return paths


def _linux_default_browser():
    try:
        desktop = subprocess.check_output(
            ["xdg-settings", "get", "default-web-browser"],
            text=True,
            timeout=2,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    for root in (
        Path.home() / ".local/share/applications",
        Path.home() / ".local/share/flatpak/exports/share/applications",
        Path("/var/lib/flatpak/exports/share/applications"),
        Path("/usr/local/share/applications"),
        Path("/usr/share/applications"),
    ):
        path = root / desktop
        if not path.is_file():
            continue
        try:
            line = next(
                item
                for item in path.read_text(errors="replace").splitlines()
                if item.startswith("Exec=")
            )
            parts = shlex.split(line[5:])
            if not parts:
                continue
            if Path(parts[0]).name == "env":
                parts = parts[1:]
                while parts and ("=" in parts[0] or parts[0].startswith("-")):
                    parts = parts[1:]
            if not parts:
                continue
            executable = parts[0]
            return shutil.which(executable) or executable
        except (OSError, StopIteration, ValueError):
            return None
    return None


def _mac_default_browser():
    script = 'id of app (path to default application for URL "http://example.com")'
    try:
        bundle_id = subprocess.check_output(
            ["osascript", "-e", script], text=True, timeout=2
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None

    return {
        "com.apple.Safari": "/Applications/Safari.app/Contents/MacOS/Safari",
        "org.mozilla.firefox": "/Applications/Firefox.app/Contents/MacOS/firefox",
        "com.google.Chrome": (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        ),
        "com.microsoft.edgemac": (
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
        ),
        "org.chromium.Chromium": ("/Applications/Chromium.app/Contents/MacOS/Chromium"),
        "com.brave.Browser": (
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"
        ),
        "com.vivaldi.Vivaldi": ("/Applications/Vivaldi.app/Contents/MacOS/Vivaldi"),
    }.get(bundle_id)


def system_default_browser():
    if os.name == "nt":
        return _windows_default_browser()
    if sys.platform.startswith("linux"):
        return _linux_default_browser()
    if sys.platform == "darwin":
        return _mac_default_browser()
    return None


def available_browsers(default_browser=None):
    """Return detected Chromium executable paths without launching a browser."""
    candidates = []
    if default_browser:
        candidates.append(default_browser)
    if os.name == "nt":
        candidates.extend(_windows_app_paths())
    candidates.extend(
        shutil.which(name)
        for name in (
            "google-chrome",
            "google-chrome-stable",
            "chrome",
            "chromium",
            "chromium-browser",
            "msedge",
            "brave-browser",
            "vivaldi",
        )
    )
    if os.name == "nt":
        roots = tuple(
            root
            for root in (
                os.environ.get("PROGRAMFILES(X86)"),
                os.environ.get("PROGRAMFILES"),
                os.environ.get("LOCALAPPDATA"),
            )
            if root
        )
        candidates.extend(
            os.path.join(root, "Google", "Chrome", "Application", "chrome.exe")
            for root in roots
        )
        candidates.extend(
            os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe")
            for root in roots
        )
        candidates.extend(
            os.path.join(
                root,
                "BraveSoftware",
                "Brave-Browser",
                "Application",
                "brave.exe",
            )
            for root in roots
        )
    elif sys.platform == "darwin":
        candidates.extend(
            (
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                "/Applications/Chromium.app/Contents/MacOS/Chromium",
                "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
                "/Applications/Vivaldi.app/Contents/MacOS/Vivaldi",
            )
        )
        candidates.extend(
            str(Path.home() / "Applications" / Path(path).relative_to("/Applications"))
            for path in tuple(candidates)
            if path and path.startswith("/Applications/")
        )
    elif sys.platform.startswith("linux"):
        for root in (
            Path.home() / ".local/share/flatpak/exports/bin",
            Path("/var/lib/flatpak/exports/bin"),
        ):
            candidates.extend(
                str(root / app)
                for app in (
                    "com.google.Chrome",
                    "org.chromium.Chromium",
                    "com.brave.Browser",
                    "com.microsoft.Edge",
                    "com.vivaldi.Vivaldi",
                )
            )
    return unique_browser_paths(
        path for path in candidates if _is_chromium(path) and os.path.isfile(path)
    )


def _browser_candidates(configured="", preference=()):
    candidates = []
    override = configured or os.environ.get("IMAJNET_CHROMIUM_PATH")
    if override and _is_chromium(override) and os.path.isfile(override):
        candidates.append(override)

    available = available_browsers(system_default_browser())
    for kind in preference:
        candidates.extend(path for path in available if _browser_kind(path) == kind)
    return unique_browser_paths([*candidates, *available])
