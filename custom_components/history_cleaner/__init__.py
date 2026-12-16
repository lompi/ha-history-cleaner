"""Admin panel and scoped Home Assistant WebSocket commands."""

import hashlib
import logging
from pathlib import Path

import voluptuous as vol
from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv
from homeassistant.loader import async_get_integration

from .config_flow import panel_title
from .const import DOMAIN
from .discovery import watch
from .engine import Cleaner, reason

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PATH = "history-cleaner"
_LOGGER = logging.getLogger(__name__)


def asset_id():
    """Invalidate browser caches even for local rebuilds of the same version."""
    folder = Path(__file__).parent / "ui"
    digest = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(folder).as_posix().encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()[:12]


async def async_setup(hass, config):
    await hass.http.async_register_static_paths(
        [StaticPathConfig("/history_cleaner_files", str(Path(__file__).parent / "ui"), False)]
    )
    websocket_api.async_register_command(hass, command)
    return True


async def async_setup_entry(hass, entry):
    cleaner = Cleaner(hass)
    cleaner.panel_version = str((await async_get_integration(hass, DOMAIN)).version)
    cleaner.panel_version += ".build-" + await hass.async_add_executor_job(asset_id)
    await cleaner.load(entry)
    entry.runtime_data = cleaner
    watch(cleaner, entry)
    title = await panel_title(hass)
    if (
        entry.title in ("Historia encji", "History Cleaner", "Czyszczenie historii")
        and title != entry.title
    ):
        hass.config_entries.async_update_entry(entry, title=title)
    entry.async_on_unload(entry.add_update_listener(reload_options))
    await panel_custom.async_register_panel(
        hass,
        PATH,
        "history-cleaner-panel",
        sidebar_title=title,
        sidebar_icon="mdi:broom",
        module_url=f"/history_cleaner_files/panel.js?v={cleaner.panel_version}",
        require_admin=True,
    )
    hass.bus.async_fire("history_cleaner_sources_changed")
    return True


async def reload_options(hass, entry):
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass, entry):
    if entry.runtime_data.owner:
        return False
    frontend.async_remove_panel(hass, PATH)
    return True


@websocket_api.websocket_command(
    {
        vol.Required("type"): "history_cleaner/command",
        vol.Required("action"): str,
        vol.Optional("body", default=dict): dict,
    }
)
@websocket_api.require_admin
@callback
def command(hass, connection, msg):
    try:
        (entry,) = hass.config_entries.async_entries(DOMAIN)
        if entry.state.value != "loaded":
            raise ValueError("changed")
        cleaner = entry.runtime_data
        user = connection.user.id
        action = msg["action"]
        if action != "state":
            cleaner.start(user, action, msg["body"])
        state = cleaner.state(user, brief=msg["body"].get("brief", False))
        connection.send_result(msg["id"], dict(state, panel_version=cleaner.panel_version))
    except Exception as exc:
        connection.send_error(msg["id"], "history_cleaner", reason(exc))
