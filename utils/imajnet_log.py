import json
import os
import tempfile
import time
from datetime import datetime, timezone
from time import monotonic
from typing import ClassVar

from qgis.core import Qgis, QgsApplication
from qgis.PyQt.QtCore import QSettings

from .map_log_context import map_log_context

LOG_LEVEL_SETTING = "imajnet/logLevel"
DEFAULT_LOG_LEVEL = 4  # 0=off .. 4=debug

LOG_RETENTION_DAYS_SETTING = "imajnet/logRetentionDays"
DEFAULT_LOG_RETENTION_DAYS = 7


def _is_writable_dir(path):
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".write_test")
        with open(probe, "w", encoding="utf-8") as handle:
            handle.write("")
        os.remove(probe)
        return True
    except OSError:
        return False


def _resolve_log_dir():
    profile_dir = os.path.join(QgsApplication.qgisSettingsDirPath(), "imajnet", "logs")
    if _is_writable_dir(profile_dir):
        return profile_dir
    fallback = os.path.join(tempfile.gettempdir(), "imajnet", "logs")
    os.makedirs(fallback, exist_ok=True)
    return fallback


class ImajnetLog:
    logger = None
    _initialized = False
    _log_dir = None
    imajnettag = "imajnet"
    level = DEFAULT_LOG_LEVEL
    _diagnostic_times: ClassVar[dict[str, float]] = {}

    @staticmethod
    def get_level():
        settings = QSettings()
        if not settings.contains(LOG_LEVEL_SETTING):
            return DEFAULT_LOG_LEVEL
        try:
            return max(0, min(4, int(settings.value(LOG_LEVEL_SETTING, DEFAULT_LOG_LEVEL))))
        except (TypeError, ValueError):
            return DEFAULT_LOG_LEVEL

    @staticmethod
    def reset_level():
        QSettings().remove(LOG_LEVEL_SETTING)
        ImajnetLog.level = DEFAULT_LOG_LEVEL

    @staticmethod
    def is_level_overridden():
        return QSettings().contains(LOG_LEVEL_SETTING)

    @staticmethod
    def get_retention_days():
        settings = QSettings()
        if not settings.contains(LOG_RETENTION_DAYS_SETTING):
            return DEFAULT_LOG_RETENTION_DAYS
        try:
            return max(1, int(settings.value(LOG_RETENTION_DAYS_SETTING, DEFAULT_LOG_RETENTION_DAYS)))
        except (TypeError, ValueError):
            return DEFAULT_LOG_RETENTION_DAYS

    @staticmethod
    def log_dir():
        if ImajnetLog._log_dir is None:
            ImajnetLog._log_dir = _resolve_log_dir()
        return ImajnetLog._log_dir

    @staticmethod
    def log_file_path():
        day = datetime.now(timezone.utc).date().isoformat()
        return os.path.join(ImajnetLog.log_dir(), f"imajnet_{day}.log")

    @staticmethod
    def _purge_old_logs():
        log_dir = ImajnetLog.log_dir()
        cutoff = time.time() - ImajnetLog.get_retention_days() * 86400
        for name in os.listdir(log_dir):
            if not name.startswith("imajnet_") or not name.endswith(".log"):
                continue
            path = os.path.join(log_dir, name)
            try:
                if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                    os.remove(path)
            except OSError:
                pass

    @staticmethod
    def critical_throttled(key, message):
        now = monotonic()
        previous = ImajnetLog._diagnostic_times.get(key)
        if previous is not None and now - previous < 5:
            return

        ImajnetLog._diagnostic_times[key] = now
        ImajnetLog.error(message)

    @staticmethod
    def writelogmessage(message, tag, level):
        if message is None:
            return
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            with open(ImajnetLog.log_file_path(), "a", encoding="utf-8") as logfile:
                logfile.write(f"{stamp} {tag}({level}): {message}\n")
        except OSError:
            pass

    @staticmethod
    def init():
        if ImajnetLog._initialized:
            return
        ImajnetLog.logger = QgsApplication.messageLog()
        ImajnetLog.level = ImajnetLog.get_level()
        ImajnetLog._log_dir = _resolve_log_dir()
        ImajnetLog._purge_old_logs()
        ImajnetLog._initialized = True

    @staticmethod
    def debug(message):
        if ImajnetLog.get_level() >= 4:
            ImajnetLog.writelogmessage(
                message, ImajnetLog.imajnettag, Qgis.MessageLevel.Info
            )
            ImajnetLog.logger.logMessage(
                message, ImajnetLog.imajnettag, Qgis.MessageLevel.Info, False
            )

    @staticmethod
    def info(message):
        if ImajnetLog.get_level() >= 3:
            ImajnetLog.writelogmessage(
                message, ImajnetLog.imajnettag, Qgis.MessageLevel.Info
            )
            ImajnetLog.logger.logMessage(
                message, ImajnetLog.imajnettag, Qgis.MessageLevel.Info, False
            )

    @staticmethod
    def warning(message):
        if ImajnetLog.get_level() >= 2:
            ImajnetLog.writelogmessage(
                message, ImajnetLog.imajnettag, Qgis.MessageLevel.Warning
            )
            ImajnetLog.logger.logMessage(
                message, ImajnetLog.imajnettag, Qgis.MessageLevel.Warning, False
            )

    @staticmethod
    def error(message):
        if ImajnetLog.get_level() >= 1:
            context = json.dumps(map_log_context(), ensure_ascii=False, allow_nan=False)
            message = f"{message} | map={context}"
            ImajnetLog.writelogmessage(
                message, ImajnetLog.imajnettag, Qgis.MessageLevel.Critical
            )
            ImajnetLog.logger.logMessage(
                message, ImajnetLog.imajnettag, Qgis.MessageLevel.Critical, False
            )
