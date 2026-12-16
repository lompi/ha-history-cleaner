"""Track HA's configured writers without probing the network."""

import hashlib
import json

from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED
from homeassistant.core import callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .config_flow import DOMAIN, binding

ISSUE = "configure_influx"


def detect(hass, scope):
    configured = hass.config_entries.async_entries("influxdb")
    supported = {e.entry_id: e for e in configured if str(e.data.get("api_version", "1")) == "1"}
    if not supported:
        return ("unsupported" if configured else "absent", None)
    selected = supported.get(scope.get("entry"))
    if selected and binding(selected) == scope.get("binding"):
        if scope.get("mode") == "off":
            return "skipped", selected
        return ("ready" if selected.state.value == "loaded" else "unavailable", selected)
    if any(e.state.value == "loaded" for e in supported.values()):
        return "setup", None
    return "waiting", None


def fingerprint(entry, scope):
    # The modification timestamp invalidates a successful check on credential changes.
    return hashlib.sha256(
        json.dumps([entry.entry_id, str(entry.modified_at), scope], sort_keys=True).encode()
    ).hexdigest()


def watch(cleaner, entry):
    hass = cleaner.hass
    previous = None

    @callback
    def refresh(change=None, updated=None):
        nonlocal previous
        if updated and updated.domain != "influxdb":
            return
        scope = cleaner.settings["scope"]
        state, selected = detect(hass, scope)
        signature = (state, fingerprint(selected, scope) if selected else None)
        if previous == signature:
            return
        if state == "setup":
            ir.async_create_issue(
                hass,
                DOMAIN,
                ISSUE,
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE,
                config_entry_id=entry.entry_id,
            )
        elif state != "waiting":
            ir.async_delete_issue(hass, DOMAIN, ISSUE)
        if cleaner.settings.get("verified") and (
            state in ("absent", "setup", "skipped", "unsupported")
            or (selected and cleaner.settings["verified"] != signature[1])
        ):
            cleaner.settings.pop("verified", None)
            cleaner.store.async_delay_save(lambda: cleaner.settings, 1)
        cleaner.writes.clear()
        if state == "ready" and cleaner.settings.get("verified") == signature[1]:
            cleaner.writes.add(selected.entry_id)
        cleaner.availability = state
        cleaner.fingerprint = signature[1]
        if previous is not None:
            # An in-flight job holds its own reference to the old view.
            # Stop it at the next guard after a source change.
            if getattr(cleaner, "owner", None):
                cleaner.cancel = True
            cleaner.views.clear()
            hass.bus.async_fire("history_cleaner_sources_changed")
        previous = signature

    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, refresh))
    refresh()
