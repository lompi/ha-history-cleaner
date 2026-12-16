"""Use the same explicit database selection and scope as the options flow."""

from homeassistant.components.repairs import RepairsFlow

from .config_flow import DOMAIN, Wizard
from .discovery import ISSUE


class ConfigureInflux(Wizard, RepairsFlow):
    async def async_step_init(self, user_input=None):
        items = self.hass.config_entries.async_entries(DOMAIN)
        if len(items) != 1 or self.issue_id != ISSUE:
            return self.async_abort(reason="changed")
        self.repair_entry = items[0]
        return await self.begin(self.repair_entry.options.get("scope", {}))


async def async_create_fix_flow(hass, issue_id, data):
    return ConfigureInflux()
