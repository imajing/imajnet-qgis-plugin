import sys

from .imajnet_log import ImajnetLog


def enable_debugger():
    # Plugin modules can be reloaded, but the listener belongs to the process.
    if getattr(sys, "_imajnet_debugpy_listening", False):
        return

    try:
        import debugpy  # noqa: T100
    except ImportError:
        ImajnetLog.warning("Debugpy package is not installed")
        return

    if not debugpy.is_client_connected():
        try:
            debugpy.listen(("127.0.0.1", 5678))  # noqa: T100
            sys._imajnet_debugpy_listening = True
            ImajnetLog.info("VS Code debugger listening on port 5678")
        except (OSError, RuntimeError) as exc:
            # Another plugin or an earlier version of this helper may already
            # have started debugpy without setting the process-level marker.
            if isinstance(
                exc, RuntimeError
            ) and "debugpy.listen() has already been called" in str(exc):
                sys._imajnet_debugpy_listening = True
                return

            ImajnetLog.warning(f"Unable to start debugger: {exc}")
