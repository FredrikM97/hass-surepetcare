"""Config flow for SurePetCare integration."""

import logging
from collections.abc import Mapping
from copy import deepcopy
from typing import Any, cast

import probatio as vol
from aiohttp import ClientError
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, CONF_TOKEN
from homeassistant.data_entry_flow import section
from homeassistant.helpers.device_registry import callback
from homeassistant.helpers.selector import (
    AreaSelector,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from surepcio import Household, SurePetcareClient, get_device_features
from surepcio.enums import ProductId
from surepcio.security.exceptions import ApiError, AuthenticationError

from .const import (
    BATTERY_TYPE,
    BATTERY_TYPE_ALKALINE,
    BATTERY_VOLTAGES,
    CLIENT_DEVICE_ID,
    DOMAIN,
    ENTRY_ID,
    HOUSEHOLD_ID,
    LOCATION_INSIDE,
    LOCATION_OUTSIDE,
    MANUAL_PROPERTIES,
    NAME,
    OPTION_DEVICES,
    OPTION_PROPERTIES,
    OPTION_TIMELINE,
    PRODUCT_ID,
    SCAN_INTERVAL,
    TIMELINE_POLLING_SPEED,
    TOKEN,
)
from .entity import ACTIVITY_PRODUCTS

logger = logging.getLogger(__name__)

MANUAL_PROPERTIES_SCHEMA = {
    vol.Optional(LOCATION_INSIDE): AreaSelector(),
    vol.Optional(LOCATION_OUTSIDE): AreaSelector(),
}
BATTERY_SCHEMA = {
    vol.Optional(BATTERY_TYPE, default=BATTERY_TYPE_ALKALINE): SelectSelector(
        SelectSelectorConfig(
            options=list(BATTERY_VOLTAGES),
            mode=SelectSelectorMode.DROPDOWN,
            translation_key=BATTERY_TYPE,
        )
    )
}
TIMELINE_CONFIG_SCHEMA = {
    vol.Optional(TIMELINE_POLLING_SPEED, default=SCAN_INTERVAL): vol.All(
        int, vol.Range(min=5, max=86400)
    )
}


def device_config_schema(product_id: int | str | None) -> dict[Any, Any]:
    """Offer location labels advertised by PS and the battery type."""
    schema: dict[Any, Any] = {}
    if "location_labels" in get_device_features(product_id):
        schema.update(MANUAL_PROPERTIES_SCHEMA)
    # The battery-powered products are the ones that report activity.
    if product_id in ACTIVITY_PRODUCTS:
        schema.update(BATTERY_SCHEMA)
    return schema


STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): str,
        vol.Required(CONF_PASSWORD): str,
    }
)


class SurePetCareConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):  # type: ignore
    """Handle a config flow for SurePetCare integration."""

    VERSION = 1
    MINOR_VERSION = 6

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Handle the initial step to login the user."""
        errors: dict = {}
        if user_input is not None:
            client, errors = await self._authenticate(
                email=user_input.get(CONF_EMAIL), password=user_input.get(CONF_PASSWORD)
            )
            household_data: list[tuple] = []
            if not errors:
                household_data = await self._fetch_all_household_data(client)
                if not household_data:
                    errors["base"] = "no_devices_or_pet_found"
            await client.close()
            if not errors:
                unconfigured, already_configured = self._split_by_configured(
                    household_data
                )
                if not unconfigured:
                    return self.async_abort(reason="already_configured")
                (first_household, first_entity_info), *remaining = unconfigured
                self._trigger_discovery_flows(
                    client.token, client.device_id, remaining + already_configured
                )
                await self.async_set_unique_id(str(first_household.id))
                self._abort_if_unique_id_configured()
                logger.debug(
                    "Configuration complete, household %s, entities: %s",
                    first_household.id,
                    first_entity_info,
                )
                return self.async_create_entry(
                    title=self._household_title(first_household),
                    data={
                        CONF_TOKEN: client.token,
                        CLIENT_DEVICE_ID: client.device_id,
                        HOUSEHOLD_ID: first_household.id,
                    },
                    options={
                        OPTION_DEVICES: first_entity_info,
                        OPTION_PROPERTIES: {},
                    },
                )
        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
        )

    async def async_step_integration_discovery(
        self, discovery_info: dict[str, Any]
    ) -> ConfigFlowResult:
        """Handle a flow for an additional household discovered during user setup."""
        await self.async_set_unique_id(str(discovery_info[HOUSEHOLD_ID]))
        self._abort_if_unique_id_configured()
        title = (
            discovery_info.get(NAME) or f"SurePetCare {discovery_info[HOUSEHOLD_ID]}"
        )
        return self.async_create_entry(
            title=title,
            data={
                CONF_TOKEN: discovery_info[CONF_TOKEN],
                CLIENT_DEVICE_ID: discovery_info[CLIENT_DEVICE_ID],
                HOUSEHOLD_ID: discovery_info[HOUSEHOLD_ID],
            },
            options={
                OPTION_DEVICES: discovery_info[OPTION_DEVICES],
                OPTION_PROPERTIES: {},
            },
        )

    async def _fetch_all_household_data(
        self, client: SurePetcareClient
    ) -> list[tuple[Household, dict]]:
        """Return (household, entity_info) pairs for all households."""
        households: list[Household] = await client.api(Household.get_households())
        result = []
        for household in households:
            entity_info, _ = await self._async_fetch_entities_for_household(
                client, household
            )
            result.append((household, entity_info or {}))
        return result

    def _split_by_configured(
        self, household_data: list[tuple[Household, dict]]
    ) -> tuple[list, list]:
        """Split households into (unconfigured, already_configured) based on existing entries."""
        unconfigured = [
            (h, e)
            for h, e in household_data
            if not self.hass.config_entries.async_entry_for_domain_unique_id(
                DOMAIN, str(h.id)
            )
        ]
        already_configured = [
            (h, e) for h, e in household_data if (h, e) not in unconfigured
        ]
        return unconfigured, already_configured

    def _trigger_discovery_flows(
        self, token: str, device_id: str, households: list[tuple[Household, dict]]
    ) -> None:
        """Schedule integration-discovery flows for additional households."""
        for household, entity_info in households:
            self.hass.async_create_task(
                self.hass.config_entries.flow.async_init(
                    DOMAIN,
                    context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
                    data={
                        CONF_TOKEN: token,
                        CLIENT_DEVICE_ID: device_id,
                        HOUSEHOLD_ID: household.id,
                        NAME: household.data.get("name"),
                        OPTION_DEVICES: entity_info,
                    },
                )
            )

    @staticmethod
    def _household_title(household: Household) -> str:
        """Return a display title for a household."""
        return household.data.get("name") or f"SurePetCare {household.id}"

    async def _async_fetch_entities_for_household(
        self, client: SurePetcareClient, household: Household
    ):
        """Fetch devices/pets for a single household, return (entity_info, error)."""
        errors: dict[str, str] = {}
        _devices = {}
        _devices.update(
            {
                str(device.id): device
                for device in await client.api(household.get_devices())
            }
        )
        _devices.update(
            {
                str(device.id): device
                for device in await client.api(household.get_pets())
            }
        )
        if not _devices:
            return {}, {}
        entity_info = {
            str(device.id): {
                PRODUCT_ID: getattr(device, PRODUCT_ID, None),
                NAME: getattr(device, NAME, device.id),
            }
            for device in _devices.values()
        }
        return entity_info, errors

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None):
        """Refresh entities; splits legacy all-household entries into per-household entries."""
        # Deferred import to avoid a circular import: .migration imports this module.
        from .migration import create_household_config_entries

        entry = self.hass.config_entries.async_get_entry(
            cast(dict[str, Any], self.context)[ENTRY_ID]
        )
        if entry is None:
            return self.async_abort(reason="reconfigure_entry_not_found")
        client, errors = await self._authenticate(
            token=entry.data[TOKEN], device_id=entry.data[CLIENT_DEVICE_ID]
        )
        if errors:
            await client.close()
            return self.async_abort(reason="auth_failed")

        option_properties = entry.options.get(OPTION_PROPERTIES, {})
        household_id = entry.data.get(HOUSEHOLD_ID)
        household_data = await self._fetch_all_household_data(client)
        await client.close()

        if household_id:
            own = next(
                (h_e for h_e in household_data if h_e[0].id == household_id), None
            )
            if own is None:
                logger.warning(
                    "Household %s for entry %s was not found on this account",
                    household_id,
                    entry.entry_id,
                )
                return self.async_abort(reason="entities_reconfigured")
            household, entity_info = own
            self.hass.config_entries.async_update_entry(
                entry,
                title=self._household_title(household),
                options={
                    OPTION_DEVICES: entity_info,
                    OPTION_PROPERTIES: option_properties,
                },
            )
        else:
            # Households already claimed elsewhere are skipped, not re-triggered.
            unconfigured, _ = self._split_by_configured(household_data)
            if not unconfigured:
                logger.warning(
                    "No unclaimed household found on this account for entry %s",
                    entry.entry_id,
                )
                return self.async_abort(reason="entities_reconfigured")
            (first_household, first_entity_info), *remaining = unconfigured
            if await create_household_config_entries(
                self.hass, entry.data[TOKEN], entry.data[CLIENT_DEVICE_ID], remaining
            ):
                self.hass.config_entries.async_update_entry(
                    entry,
                    title=self._household_title(first_household),
                    data={**entry.data, HOUSEHOLD_ID: first_household.id},
                    options={
                        OPTION_DEVICES: first_entity_info,
                        OPTION_PROPERTIES: option_properties,
                    },
                )

        return self.async_abort(reason="entities_reconfigured")

    async def _authenticate(
        self, email=None, password=None, token=None, device_id=None
    ) -> tuple[SurePetcareClient, dict]:
        errors = {}
        client = SurePetcareClient()
        try:
            logged_in = await client.login(
                email=email, password=password, token=token, device_id=device_id
            )
        except AuthenticationError:
            return client, {"base": "auth_failed"}
        except ClientError, TimeoutError:
            return client, {"base": "cannot_connect"}

        if not logged_in:
            errors["base"] = "auth_failed"

        token = getattr(client, TOKEN, None)
        if not token:
            errors["base"] = "cannot_connect"

        return client, errors

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle configuration by re-auth."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dialog that informs the user that reauth is required."""
        reauth_entry = self._get_reauth_entry()
        errors: dict = {}
        if user_input is not None:
            client, errors = await self._authenticate(
                email=user_input[CONF_EMAIL], password=user_input[CONF_PASSWORD]
            )
            try:
                if not errors and (household_id := reauth_entry.data.get(HOUSEHOLD_ID)):
                    households = await client.api(Household.get_households())
                    if not any(
                        household.id == household_id for household in households
                    ):
                        errors["base"] = "wrong_account"
            except AuthenticationError:
                errors["base"] = "auth_failed"
            except ApiError as exc:
                errors["base"] = (
                    "auth_failed" if exc.status == 401 else "cannot_connect"
                )
            except ClientError, TimeoutError:
                errors["base"] = "cannot_connect"
            finally:
                await client.close()
            if not errors:
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data_updates={
                        CONF_TOKEN: client.token,
                        CLIENT_DEVICE_ID: client.device_id,
                    },
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """Return the options flow handler."""
        return SurePetCareOptionsFlow(config_entry)


class SurePetCareOptionsFlow(config_entries.OptionsFlowWithReload):
    """Options flow for SurePetCare integration."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._options = deepcopy(dict(config_entry.options))

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        """Show the top-level options menu.

        Polling settings are household-wide. Manual location labels are shown
        only when a configured flap can use them.
        """
        menu_options = ["timeline"]
        if any(
            "location_labels" in get_device_features(device.get(PRODUCT_ID))
            for device in self._options[OPTION_DEVICES].values()
        ):
            menu_options.insert(0, "manual_properties")
        if any(
            device_config_schema(device.get(PRODUCT_ID))
            for device in self._options[OPTION_DEVICES].values()
        ):
            menu_options.append("devices")

        return self.async_show_menu(
            step_id="init",
            menu_options=menu_options,
        )

    async def async_step_manual_properties(
        self, user_input: dict[str, Any] | None = None
    ):
        """Configure manual location labels."""

        if user_input is not None:
            option_properties = dict(self._options.get(OPTION_PROPERTIES, {}))
            if user_input:
                option_properties[MANUAL_PROPERTIES] = user_input
            self._options[OPTION_PROPERTIES] = option_properties
            return self.async_create_entry(title="", data=self._options)

        manual_properties = self._options.get(OPTION_PROPERTIES, {}).get(
            MANUAL_PROPERTIES, {}
        )
        manual_form_schema, _ = _build_schema_and_defaults(
            MANUAL_PROPERTIES_SCHEMA, manual_properties
        )
        return self.async_show_form(
            step_id="manual_properties",
            data_schema=vol.Schema(manual_form_schema),
        )

    async def async_step_timeline(self, user_input: dict[str, Any] | None = None):
        """Configure the shared household polling interval."""

        if user_input is not None:
            self._options[OPTION_TIMELINE] = user_input
            return self.async_create_entry(title="", data=self._options)

        timeline_options = self._options.get(OPTION_TIMELINE, {})
        timeline_form_schema, _ = _build_schema_and_defaults(
            TIMELINE_CONFIG_SCHEMA, timeline_options
        )
        return self.async_show_form(
            step_id="timeline",
            data_schema=vol.Schema(timeline_form_schema),
        )

    async def async_step_devices(self, user_input: dict[str, Any] | None = None):
        """Configure all devices in a single form."""

        device_sections = [
            (device_id, label)
            for device_id, label in _device_picker_options(
                self._options[OPTION_DEVICES]
            )
            if device_config_schema(
                self._options[OPTION_DEVICES][device_id].get(PRODUCT_ID)
            )
        ]

        if user_input is not None:
            for device_id, section_key in device_sections:
                if section_key in user_input:
                    self._options[OPTION_DEVICES][device_id].update(
                        vol.Schema(
                            device_config_schema(
                                self._options[OPTION_DEVICES][device_id].get(PRODUCT_ID)
                            ),
                            extra=vol.REMOVE_EXTRA,
                        )(user_input[section_key])
                    )
            return self.async_create_entry(title="", data=self._options)

        schema_dict = {}
        for device_id, section_key in device_sections:
            device = self._options[OPTION_DEVICES][device_id]
            device_schema, section_defaults = _build_schema_and_defaults(
                device_config_schema(device.get(PRODUCT_ID)), device
            )
            schema_dict[
                vol.Optional(
                    section_key,
                    default=section_defaults,
                )
            ] = section(vol.Schema(device_schema), {"collapsed": True})

        return self.async_show_form(
            step_id="devices",
            data_schema=vol.Schema(schema_dict),
        )


def _build_schema_and_defaults(
    schema_info: dict[Any, Any] | None, values: dict[str, Any]
) -> tuple[dict[Any, Any], dict[str, Any]]:
    """Build a schema and the corresponding default payload from saved values."""
    schema_dict = {}
    defaults = {}

    for key, field_type in (schema_info or {}).items():
        field_name = key.schema if hasattr(key, "schema") else key

        if field_name in values:
            default_value = values[field_name]
            schema_dict[type(key)(field_name, default=default_value)] = field_type
            defaults[field_name] = default_value
        elif hasattr(key, "default") and key.default is not vol.UNDEFINED:
            defaults[field_name] = key.default()
            schema_dict[key] = field_type
        else:
            schema_dict[key] = field_type

    return schema_dict, defaults


def _device_picker_options(devices: dict[str, dict[str, Any]]) -> list[tuple[str, str]]:
    """Return readable device labels for device sections."""
    options = []

    for device_id, device in devices.items():
        product_id = device.get(PRODUCT_ID)
        try:
            product_name = ProductId(product_id).name
        except TypeError, ValueError:
            product_name = str(product_id) if product_id is not None else "UNKNOWN"

        label = (
            f"{product_name.replace('_', ' ').title()}: {device.get(NAME) or device_id}"
        )
        options.append((device_id, label))

    return options
