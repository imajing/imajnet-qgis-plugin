"""Launch one isolated Chromium app and stop it when its QGIS parent disappears."""

import argparse
import http.client
import json
import os
import queue
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from browser_discovery import _browser_candidates, _browser_kind, browser_display_name


def configure_brave_shields(profile, app_url):
    """Disable Shields only for Imajnet and this app in its dedicated profile."""
    preferences = profile / "Default" / "Preferences"
    data = (
        json.loads(preferences.read_text(encoding="utf-8"))
        if preferences.exists()
        else {}
    )
    shields = (
        data.setdefault("profile", {})
        .setdefault("content_settings", {})
        .setdefault("exceptions", {})
        .setdefault("braveShields", {})
    )
    origin = urlsplit(app_url)
    patterns = ["https://[*.]imajnet.net,*"]
    if origin.scheme in ("http", "https") and origin.hostname in (
        "localhost",
        "127.0.0.1",
    ):
        patterns.append(f"{origin.scheme}://{origin.hostname}:*,*")
    changed = False
    for pattern in patterns:
        entry = shields.setdefault(pattern, {})
        if entry.get("setting") != 2:
            # BRAVE_SHIELDS uses BLOCK (2) to mean Shields are disabled.
            entry["setting"] = 2
            changed = True
    if not changed:
        return
    preferences.parent.mkdir(parents=True, exist_ok=True)
    backup = preferences.with_name("Preferences.before-imajnet-shields")
    if preferences.exists() and not backup.exists():
        shutil.copy2(preferences, backup)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=preferences.parent, delete=False
        ) as output:
            temporary = Path(output.name)
            json.dump(data, output)
        os.replace(temporary, preferences)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _parent_alive(pid):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x00100000, False, pid)
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_commands(commands):
    for line in sys.stdin:
        commands.put(line.strip().lower())
    commands.put("quit")


def _stop_process(process):
    if os.name == "nt":
        process.close()
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--parent-pid", type=int, required=True)
    parser.add_argument("--browser", default="")
    parser.add_argument("--preference", default="")
    parser.add_argument("--startup-timeout", type=float, required=True)
    parser.add_argument("--width", type=int, required=True)
    parser.add_argument("--height", type=int, required=True)
    parser.add_argument("--left", type=int)
    parser.add_argument("--top", type=int)
    parser.add_argument("--start-maximized", action="store_true")
    parser.add_argument("--extra-flag", action="append", default=[])
    parser.add_argument("--show-devtools", action="store_true")
    args = parser.parse_args()

    browsers = _browser_candidates(
        args.browser,
        tuple(item for item in args.preference.split(",") if item),
    )
    if not browsers:
        print("ERROR=Unable to find an installed Chromium browser", flush=True)
        return 2

    commands = queue.Queue()
    threading.Thread(target=_read_commands, args=(commands,), daemon=True).start()
    for browser in browsers:
        if not commands.empty() and commands.get_nowait() == "quit":
            return 0
        if not _parent_alive(args.parent_pid):
            return 0
        try:
            _run_browser(args, browser, commands)
        except (OSError, RuntimeError) as error:
            print(f"BROWSER_ERROR={browser_display_name(browser)}: {error}", flush=True)
        else:
            return 0
    print("ERROR=All installed Chromium browsers failed to start", flush=True)
    return 2


def _debugging_endpoint_ready(port):
    if not 0 < port < 65536:
        return False

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=0.25)
    try:
        connection.request("GET", "/json/version")
        response = connection.getresponse()
        if response.status != 200:
            return False

        version = json.loads(response.read())
        if not isinstance(version, dict) or not version.get("webSocketDebuggerUrl"):
            return False

        connection.request("GET", "/json/list")
        response = connection.getresponse()
        if response.status != 200:
            return False

        pages = json.loads(response.read())
        return isinstance(pages, list) and any(
            isinstance(page, dict)
            and page.get("type") == "page"
            and page.get("id")
            and not str(page.get("url") or "").startswith("devtools://")
            for page in pages
        )
    except (OSError, http.client.HTTPException, ValueError):
        return False
    finally:
        connection.close()


def _run_browser(args, browser, commands):
    print(f"BROWSER_KIND={_browser_kind(browser)}", flush=True)

    # Keep browser-specific cookies, preferences, and caches isolated.
    profile = Path(args.profile) / _browser_kind(browser)
    profile.mkdir(parents=True, exist_ok=True)
    if _browser_kind(browser) == "brave":
        try:
            configure_brave_shields(profile, args.url)
        except (OSError, ValueError, TypeError, AttributeError) as error:
            print(
                f"WARNING=Unable to configure Brave site exceptions: {error}",
                flush=True,
            )
    active_port = profile / "DevToolsActivePort"
    try:
        active_port.unlink()
    except FileNotFoundError:
        pass

    command = [
        browser,
        f"--app={args.url}",
        f"--user-data-dir={profile}",
        "--remote-debugging-port=0",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-mode",
    ]
    if args.start_maximized:
        command.append("--start-maximized")
    else:
        command.append(f"--window-size={args.width},{args.height}")
        if args.left is not None and args.top is not None:
            command.append(f"--window-position={args.left},{args.top}")
    command.extend(args.extra_flag)
    if args.show_devtools:
        command.append("--auto-open-devtools-for-tabs")

    if os.name == "nt":
        from windows_process import WindowsBrowserProcess

        process = WindowsBrowserProcess(command)
    else:
        process = subprocess.Popen(command, start_new_session=True)
    announced = False
    port = None
    exited_at = None
    startup_deadline = time.monotonic() + args.startup_timeout
    try:
        while _parent_alive(args.parent_pid):
            if not announced and active_port.is_file():
                try:
                    port = int(active_port.read_text(encoding="utf-8").splitlines()[0])
                except (OSError, ValueError, IndexError):
                    pass
                else:
                    if _debugging_endpoint_ready(port):
                        print(f"DEVTOOLS_PORT={port}", flush=True)
                        announced = True
            if not announced and time.monotonic() >= startup_deadline:
                raise RuntimeError("Chromium did not provide a debugging endpoint")

            exit_code = process.poll()
            if (
                exit_code is not None
                and not announced
                and not (
                    os.name == "nt"
                    and exit_code == 0
                    and process.has_running_children()
                )
            ):
                if exited_at is None:
                    exited_at = time.monotonic()
                # Successful Linux wrappers can exit before their browser is ready.
                if exit_code == 0 and sys.platform.startswith("linux"):
                    try:
                        os.killpg(process.pid, 0)
                    except ProcessLookupError:
                        pass
                    else:
                        exited_at = time.monotonic()
                if (
                    exit_code != 0
                    or not sys.platform.startswith("linux")
                    or time.monotonic() - exited_at >= 2
                ):
                    raise RuntimeError(
                        f"Browser exited before remote debugging was ready ({exit_code})"
                    )

            if exit_code is not None and announced:
                # Linux wrappers can exit while the browser keeps running.
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                        pass
                except OSError:
                    break

            try:
                if commands.get(timeout=0.1) == "quit":
                    break
            except queue.Empty:
                pass
    finally:
        _stop_process(process)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
