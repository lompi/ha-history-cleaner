"""One shared setup wizard for new installations and options."""

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import DOMAIN, ENTRY_VERSION
from .influx import Influx, entries, quote, string


def binding(entry):
    return [entry.data.get(k) for k in ("host", "port", "path", "ssl", "database", "username")]


def select(values):
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=sorted(values), custom_value=True, mode=selector.SelectSelectorMode.DROPDOWN
        )
    )


async def panel_title(hass):
    return (await ui_text(hass))["title"]


async def ui_text(hass):
    import json
    import re
    from pathlib import Path

    def read(language):
        folder = Path(__file__).parent / "ui" / "translations"
        result = {}
        for key in dict.fromkeys(["en", language.split("-")[0], language]):
            if not re.fullmatch(r"[a-z0-9-]+", key):
                continue
            try:
                result.update(json.loads((folder / f"{key}.json").read_bytes()))
            except FileNotFoundError:
                continue
        return result

    return await hass.async_add_executor_job(read, hass.config.language.lower())


class Wizard:
    async def begin(self, previous):
        self.previous = previous
        self.sources = entries(self.hass)
        self.scope = {"mode": "off", "tags": {}, "entry": "", "binding": None}
        if not self.sources:
            if previous.get("entry") or hasattr(self, "repair_entry"):
                return self.async_abort(reason="unavailable")
            return await self.async_step_recorder()
        return await self.async_step_sources()

    async def async_step_recorder(self, user_input=None):
        if user_input is not None:
            return await self.async_step_confirm({})
        return self.async_show_form(step_id="recorder", data_schema=vol.Schema({}))

    async def async_step_sources(self, user_input=None):
        choices = {k: e.title for k, e in self.sources.items()}
        schema = {}
        if choices:
            default = self.previous.get("entry")
            if default not in choices:
                default = next(iter(choices)) if len(choices) == 1 else ""
            schema[vol.Required("entry", default=default)] = vol.In(choices)
        if user_input is None:
            return self.async_show_form(
                step_id="sources",
                data_schema=vol.Schema(schema),
                description_placeholders={
                    "recorder": "✓" if "recorder" in self.hass.config.components else "—",
                    "influx": str(len(choices)),
                },
            )
        if not choices:
            return await self.async_step_confirm()
        self.db_entry = self.sources[user_input["entry"]]
        self.scope.update(entry=self.db_entry.entry_id, binding=binding(self.db_entry))
        self.db = Influx(self.hass, self.db_entry, {}, lambda: None)
        if (
            self.previous.get("binding") != self.scope["binding"]
            or self.previous.get("entry") != self.scope["entry"]
        ):
            self.previous = {}
        return await self.async_step_owner()

    async def async_step_owner(self, user_input=None):
        errors = {}
        if user_input is not None:
            mode = user_input["mode"]
            self.scope.update(mode=mode, tags={})
            if mode == "off":
                return await self.async_step_confirm()
            try:
                await self.db.query(["SHOW RETENTION POLICIES ON " + quote(self.db.db)])
                if mode == "shared":
                    (keys,) = await self.db.query(["SHOW TAG KEYS ON " + quote(self.db.db)])
                    self.keys = {row[0] for s in keys for row in s["values"]} - {
                        "domain",
                        "entity_id",
                        "time",
                    }
                    return await self.async_step_tag()
                return await self.async_step_confirm()
            except Exception:
                errors["base"] = "connection"
        return self.async_show_form(
            step_id="owner",
            errors=errors,
            description_placeholders={"database": self.db.db},
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "mode", default=self.previous.get("mode", "preview")
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=["private", "shared", "preview", "off"],
                            translation_key="mode",
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    async def async_step_tag(self, user_input=None):
        errors = {}
        if user_input is not None:
            key = user_input["key"].strip()
            if key and key not in {"domain", "entity_id", "time"}:
                self.key = key
                try:
                    self.query = (
                        "SHOW TAG VALUES ON " + quote(self.db.db) + " WITH KEY = " + quote(key)
                    )
                    (series,) = await self.db.query([self.query + " LIMIT 100"])
                    self.values = {r[-1] for s in series for r in s["values"]}
                    return await self.async_step_value()
                except Exception:
                    errors["base"] = "connection"
            else:
                errors["base"] = "tag"
        default = next(iter(self.previous.get("tags", {})), vol.UNDEFINED)
        return self.async_show_form(
            step_id="tag",
            errors=errors,
            data_schema=vol.Schema({vol.Required("key", default=default): select(self.keys)}),
        )

    async def async_step_value(self, user_input=None):
        errors = {}
        if user_input is not None:
            value = user_input["value"]
            try:
                (series,) = await self.db.query(
                    [self.query + " WHERE " + quote(self.key) + " = " + string(value)]
                )
                if value and any(r[-1] == value for s in series for r in s["values"]):
                    self.scope["tags"] = {self.key: value}
                    return await self.async_step_confirm()
                errors["base"] = "tag"
            except Exception:
                errors["base"] = "connection"
        default = self.previous.get("tags", {}).get(self.key, vol.UNDEFINED)
        return self.async_show_form(
            step_id="value",
            errors=errors,
            description_placeholders={"key": self.key},
            data_schema=vol.Schema({vol.Required("value", default=default): select(self.values)}),
        )

    async def async_step_confirm(self, user_input=None):
        source = entries(self.hass).get(self.scope["entry"])
        if self.scope["entry"] and (not source or binding(source) != self.scope["binding"]):
            return self.async_abort(reason="changed")
        if user_input is not None:
            if entry := getattr(self, "repair_entry", None):
                if not source or not getattr(entry, "runtime_data", None):
                    return self.async_abort(reason="changed")
                if entry.runtime_data.owner:
                    return self.async_abort(reason="busy")
                self.hass.config_entries.async_update_entry(entry, options={"scope": self.scope})
                return self.async_create_entry(data={})
            if isinstance(self, config_entries.OptionsFlow):
                if getattr(getattr(self.config_entry, "runtime_data", None), "owner", None):
                    return self.async_abort(reason="busy")
                return self.async_create_entry(title="", data={"scope": self.scope})
            title = await panel_title(self.hass)
            return self.async_create_entry(title=title, data={}, options={"scope": self.scope})
        labels = await ui_text(self.hass)
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            description_placeholders={
                "database": source.title if source else "—",
                "scope": {
                    "off": labels["skipScope"],
                    "preview": labels["previewScope"],
                    "shared": " · ".join(f"{k} = {v}" for k, v in self.scope["tags"].items()),
                    "private": labels["privateScope"],
                }[self.scope["mode"]],
            },
        )


class HistoryCleanerFlow(Wizard, config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = ENTRY_VERSION

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return await self.begin({})

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return Options()


class Options(Wizard, config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        return await self.begin(self.config_entry.options.get("scope", {}))
