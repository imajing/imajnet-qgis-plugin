"""Opt-in service login credentials stored in QGIS's encrypted auth database."""

import json

from qgis.core import QgsApplication, QgsAuthMethodConfig
from qgis.PyQt.QtCore import QSettings

from ..imajnet_config import SSO_LOGIN_URL as LOGIN_URL

SETTINGS = "imajnet/serviceLoginAuthConfigs"
USERNAME_SETTING = "imajnet/serviceLoginUsernames"


def _save_login_settings(settings, *, config_ids=None, usernames=None):
    if config_ids is not None:
        settings.setValue(SETTINGS, json.dumps(config_ids))

    if usernames is not None:
        settings.setValue(USERNAME_SETTING, json.dumps(usernames))

    settings.sync()


def service_login(action, credentials=None):
    manager = QgsApplication.authManager()
    settings = QSettings()
    config_ids = json.loads(settings.value(SETTINGS, "[]", type=str))
    available = set(manager.configIds())
    config_ids = list(
        dict.fromkeys(value for value in config_ids if value in available)
    )
    _save_login_settings(settings, config_ids=config_ids)
    # Usernames are already visible in configuration display names. Cache only
    # these labels so listing accounts doesn't decrypt every saved password.
    usernames = json.loads(settings.value(USERNAME_SETTING, "{}", type=str))
    usernames = {key: value for key, value in usernames.items() if key in config_ids}
    configs = []

    for config_id in config_ids:
        config = QgsAuthMethodConfig()
        if not manager.loadAuthenticationConfig(config_id, config, False):
            raise ValueError("Unable to load saved login")

        if config.method() != "Basic" or config.uri() != LOGIN_URL:
            raise ValueError("Unexpected saved login configuration")

        if config_id not in usernames:
            # One-time migration for entries created before the username index.
            if not manager.loadAuthenticationConfig(config_id, config, True):
                raise ValueError("Unable to unlock saved login")

            usernames[config_id] = config.config("username")

        configs.append(config)

    _save_login_settings(settings, usernames=usernames)

    def unlock(config):
        if not manager.loadAuthenticationConfig(config.id(), config, True):
            raise ValueError("Unable to unlock saved login")

        if config.config("username") != usernames[config.id()]:
            # Respect account edits made directly through Authentication Manager.
            usernames[config.id()] = config.config("username")
            _save_login_settings(settings, usernames=usernames)
            raise ValueError("Saved username changed; reload the login page")

        return config

    def find_account(username):
        return next(
            (item for item in configs if usernames[item.id()] == username), None
        )

    if action == "load":
        return [
            dict(
                username=usernames[config.id()],
                **(
                    {"password": unlock(config).config("password")}
                    if index == 0
                    else {}
                ),
            )
            for index, config in enumerate(configs)
        ]

    if action == "select":
        username = (credentials or {}).get("username")
        config = find_account(username)

        return (
            {"username": username, "password": unlock(config).config("password")}
            if config is not None
            else None
        )

    if action == "compare":
        username = (credentials or {}).get("username")
        config = find_account(username)

        return {
            "exists": config is not None,
            "matches": config is not None
            and unlock(config).config("password")
            == (credentials or {}).get("password"),
        }

    if action == "used":
        username = (credentials or {}).get("username")
        config = find_account(username)
        if config is not None:
            config_ids.remove(config.id())
            config_ids.insert(0, config.id())
            _save_login_settings(settings, config_ids=config_ids)

        return None

    if action != "save":
        raise ValueError("Unsupported login operation")
    username = (credentials or {}).get("username")
    password = (credentials or {}).get("password")

    if (
        not isinstance(username, str)
        or not isinstance(password, str)
        or not username.strip()
        or not password.strip()
    ):
        raise ValueError("Enter a username and password before saving")

    config = find_account(username)
    exists = config is not None
    if config is None:
        config = QgsAuthMethodConfig()
    else:
        unlock(config)

    config.setName(f"Imajnet: {username}")
    config.setMethod("Basic")
    config.setUri(LOGIN_URL)
    config.setConfig("username", username)
    config.setConfig("password", password)
    if exists:
        saved = manager.updateAuthenticationConfig(config)
    else:
        # SIP_INOUT returns the generated configuration along with success.
        result = manager.storeAuthenticationConfig(config)
        if isinstance(result, tuple):
            saved, config = result
        else:
            saved = result

    if not saved:
        raise ValueError(
            "Unable to save login; unlock the QGIS authentication database"
        )

    if config.id() in config_ids:
        config_ids.remove(config.id())

    config_ids.insert(0, config.id())
    usernames[config.id()] = username
    _save_login_settings(settings, config_ids=config_ids, usernames=usernames)

    return None
