from unittest.mock import AsyncMock, MagicMock, patch

import probatio as vol
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.area_registry import async_get as async_get_area_registry
from pytest_homeassistant.common import MockConfigEntry
from surepcio import Household
from surepcio.enums import ProductId
from surepcio.security.exceptions import ApiError, AuthenticationError
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from custom_components.surepcha import async_migrate_entry
from custom_components.surepcha.config_flow import (
    SurePetCareConfigFlow,
    SurePetCareOptionsFlow,
    _device_picker_options,
    device_config_schema,
)
from custom_components.surepcha.const import (
    BATTERY_TYPE,
    BATTERY_TYPE_ALKALINE,
    CLIENT_DEVICE_ID,
    CONF_EMAIL,
    CONF_PASSWORD,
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
    POLLING_SPEED,
    PRODUCT_ID,
    TIMELINE_POLLING_SPEED,
    TOKEN,
)
from custom_components.surepcha.migration import (
    _ensure_household_split,
    create_household_config_entries,
)

DEVICE_CONFIG_SCHEMAS = {
    product: device_config_schema(product) for product in ProductId
}


def test_snapshot_schema(snapshot):
    assert DEVICE_CONFIG_SCHEMAS == snapshot


def test_snapshot_schema_with_example_values(snapshot):
    """For each schema, validate example config values and snapshot the results."""
    example_values = {
        ProductId.DUAL_SCAN_PET_DOOR: {
            LOCATION_INSIDE: "Hall",
            LOCATION_OUTSIDE: "Garden",
            POLLING_SPEED: 300,
        },
    }
    validated = {}
    for pid, schema in DEVICE_CONFIG_SCHEMAS.items():
        if schema is None:
            validated[pid] = None
        else:
            vol_schema = vol.Schema(schema, extra=vol.REMOVE_EXTRA)
            values = example_values.get(pid, {})
            validated[pid] = vol_schema(values)
    assert validated == snapshot


def test_snapshot_schema_with_missing_values(snapshot):
    """For each schema, validate empty config dict and snapshot the results."""
    validated = {}
    for pid, schema in DEVICE_CONFIG_SCHEMAS.items():
        if schema is None:
            validated[pid] = None
        else:
            vol_schema = vol.Schema(schema, extra=vol.REMOVE_EXTRA)
            validated[pid] = vol_schema({})
    assert validated == snapshot


class MockDevice:
    def __init__(self, device_id="123", name="Test Device", product_id=None):
        self.id = device_id
        self.name = name
        self.product_id = product_id


class MockClient:
    def __init__(
        self, login_success=True, token="test_token", device_id="test_device_id"
    ):
        self.token = token if login_success else None
        self.device_id = device_id
        self._login_success = login_success

    async def login(
        self,
        email: str | None = None,
        password: str | None = None,
        token=None,
        device_id: str | None = None,
    ):
        return self._login_success

    async def api(self, command):
        if "household" in command.endpoint:
            return [Household({"id": 1, "name": "Test Household"})]
        if "device" in command.endpoint:
            return [MockDevice(device_id=444, product_id=10)]
        if "pet" in command.endpoint:
            return [MockDevice(device_id=111, product_id=1)]

    async def close(self):
        pass


@pytest.mark.asyncio
@pytest.mark.usefixtures("mock_setup_entry")
async def test_setup_complete_flow(hass):
    with patch("custom_components.surepcha.config_flow.SurePetcareClient", MockClient):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "user"},
            data={"email": "test@example.com", "password": "password123"},
        )
        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert result["result"].unique_id == "1"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_options_flow(hass: HomeAssistant, mock_config_entry):
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, minor_version=SurePetCareConfigFlow.MINOR_VERSION
    )

    area_registry = async_get_area_registry(hass)
    area_registry.async_get_or_create("Kitchen")  # area1
    area_registry.async_get_or_create("Garden")  # area2

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] == FlowResultType.MENU
    assert result["step_id"] == "init"
    assert result["menu_options"] == ["manual_properties", "timeline", "devices"]

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "manual_properties"}
    )
    assert result2["type"] == FlowResultType.FORM
    assert result2["step_id"] == "manual_properties"
    assert LOCATION_INSIDE in result2["data_schema"].schema
    assert LOCATION_OUTSIDE in result2["data_schema"].schema

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        {
            LOCATION_INSIDE: "Kitchen",
            LOCATION_OUTSIDE: "Garden",
        },
    )

    assert result3["type"] == FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options[OPTION_PROPERTIES][MANUAL_PROPERTIES] == {
        LOCATION_INSIDE: "Kitchen",
        LOCATION_OUTSIDE: "Garden",
    }

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result_timeline = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "timeline"}
    )
    assert result_timeline["type"] == FlowResultType.FORM
    assert result_timeline["step_id"] == "timeline"
    assert TIMELINE_POLLING_SPEED in result_timeline["data_schema"].schema

    result_timeline2 = await hass.config_entries.options.async_configure(
        result_timeline["flow_id"], {TIMELINE_POLLING_SPEED: 120}
    )
    assert result_timeline2["type"] == FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options[OPTION_TIMELINE] == {TIMELINE_POLLING_SPEED: 120}

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result4 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "devices"}
    )
    assert result4["type"] == FlowResultType.FORM
    assert result4["step_id"] == "devices"
    device_sections = dict(
        _device_picker_options(mock_config_entry.options[OPTION_DEVICES])
    )
    assert device_sections["1299453"] in result4["data_schema"].schema
    assert device_sections["269654"] in result4["data_schema"].schema
    assert device_sections["727608"] in result4["data_schema"].schema

    result5 = await hass.config_entries.options.async_configure(
        result4["flow_id"],
        {
            device_sections["1299453"]: {
                LOCATION_INSIDE: "Kitchen",
                LOCATION_OUTSIDE: "Garden",
            },
        },
    )

    assert result5["type"] == FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options[OPTION_DEVICES]["1299453"] == {
        NAME: "DualScanConnect door",
        PRODUCT_ID: 6,
        LOCATION_INSIDE: "Kitchen",
        LOCATION_OUTSIDE: "Garden",
        BATTERY_TYPE: BATTERY_TYPE_ALKALINE,
    }
    assert mock_config_entry.options[OPTION_DEVICES]["269654"] == {
        NAME: "Feeder",
        PRODUCT_ID: 4,
        BATTERY_TYPE: BATTERY_TYPE_ALKALINE,
    }
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_surepetcare_login_control")
async def test_user_flow(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the expected path user flow from start to finish."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
    )

    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "user"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_EMAIL: "test@example.com", CONF_PASSWORD: "password123"},
    )

    assert result2.get("type") is FlowResultType.CREATE_ENTRY

    assert result2 == snapshot


async def test_user_step_skips_fetch_when_auth_has_errors(hass: HomeAssistant) -> None:
    """A failed login must not attempt to fetch entities with an unauthenticated
    client - regression test for the session-leak fix's auth-failure guard."""
    client = MagicMock()
    client.close = AsyncMock()

    with (
        patch.object(
            SurePetCareConfigFlow,
            "_authenticate",
            AsyncMock(return_value=(client, {"base": "auth_failed"})),
        ),
        patch.object(
            SurePetCareConfigFlow, "_fetch_all_household_data", AsyncMock()
        ) as fetch_mock,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "user"},
            data={"email": "test@example.com", "password": "bad-password"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "auth_failed"
    fetch_mock.assert_not_awaited()
    client.close.assert_awaited_once()


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_step_calls_fetch_when_auth_ok(hass: HomeAssistant) -> None:
    """A successful login still fetches entities and creates the entry."""

    client = MagicMock()
    client.token = "tok"
    client.device_id = "dev"
    client.close = AsyncMock()

    mock_household = MagicMock(id=123, data={"name": "Test Household"})

    with (
        patch.object(
            SurePetCareConfigFlow, "_authenticate", AsyncMock(return_value=(client, {}))
        ),
        patch.object(
            SurePetCareConfigFlow,
            "_fetch_all_household_data",
            AsyncMock(
                return_value=[
                    (mock_household, {"123": {"name": "Device", "product_id": 4}})
                ]
            ),
        ) as fetch_mock,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "user"},
            data={"email": "test@example.com", "password": "good-password"},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    fetch_mock.assert_awaited_once_with(client)
    client.close.assert_awaited_once()


@pytest.mark.usefixtures("mock_surepetcare_login_control")
async def test_reconfiguration_flow(
    hass: HomeAssistant, mock_config_entry, snapshot: SnapshotAssertion
):
    """Test the reconfiguration step updates entities correctly."""

    original_devices = dict(mock_config_entry.options[OPTION_DEVICES])

    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    new_devices = mock_config_entry.options[OPTION_DEVICES]

    diff_keys = set(original_devices.keys()) ^ set(new_devices.keys())

    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "entities_reconfigured"

    assert diff_keys or original_devices != new_devices
    assert mock_config_entry == snapshot


@pytest.mark.asyncio
async def test_reconfigure_refreshes_title_for_already_split_entry(
    hass: HomeAssistant,
) -> None:
    """Reconfiguring an already-split entry must refresh a stale title to match
    the current household name; discovering other households is out of scope
    for reconfigure (only the legacy pre-split path does that)."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Stale Title",
        data={TOKEN: "abc", CLIENT_DEVICE_ID: "123", HOUSEHOLD_ID: 1},
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
        unique_id="1",
    )
    entry.add_to_hass(hass)

    with patch("custom_components.surepcha.config_flow.SurePetcareClient", MockClient):
        result = await entry.start_reconfigure_flow(hass)
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entities_reconfigured"
    assert entry.title == "Test Household"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert hass.config_entries.flow.async_progress() == []


@pytest.mark.usefixtures("mock_setup_entry")
async def test_options_flow_full(
    mock_config_entry,
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
):
    """Test the full options flow for device selection and configuration."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, minor_version=SurePetCareConfigFlow.MINOR_VERSION
    )

    area_registry = async_get_area_registry(hass)
    area_registry.async_get_or_create("Kitchen")  # area1
    area_registry.async_get_or_create("Garden")  # area2

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] == "menu"
    assert result["step_id"] == "init"
    assert result["menu_options"] == ["manual_properties", "timeline", "devices"]

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "devices"}
    )
    assert result2["type"] == "form"
    assert result2["step_id"] == "devices"

    device_sections = dict(
        _device_picker_options(mock_config_entry.options[OPTION_DEVICES])
    )

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        {
            device_sections["1299453"]: {
                LOCATION_INSIDE: "Kitchen",
                LOCATION_OUTSIDE: "Garden",
            }
        },
    )

    assert result3["type"] == "create_entry"
    assert result3["handler"] == mock_config_entry.entry_id
    assert result3 == snapshot(exclude=props("handler"))
    assert mock_config_entry == snapshot
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_async_migrate_entry_adds_manual_properties(
    hass: HomeAssistant, snapshot: SnapshotAssertion
):
    # Simulate an old config entry with legacy manual properties at top level.
    options = {
        OPTION_DEVICES: {
            "12345": {
                NAME: "Test Device",
                PRODUCT_ID: 1,
            }
        },
        MANUAL_PROPERTIES: {
            LOCATION_INSIDE: "Home",
            LOCATION_OUTSIDE: "Away",
        },
    }
    entry = MockConfigEntry(
        version=1,
        minor_version=1,
        title="Test SurePetCare entry",
        domain=DOMAIN,
        data={TOKEN: "abc", CLIENT_DEVICE_ID: "123"},
        options=options,
        unique_id="12345",
    )
    entry.add_to_hass(hass)

    with patch("custom_components.surepcha.migration.SurePetcareClient", MockClient):
        migrated = await async_migrate_entry(hass, entry)
    assert migrated
    assert MANUAL_PROPERTIES not in entry.options
    assert entry.minor_version == 6
    assert entry.version == 1
    assert OPTION_PROPERTIES in entry.options
    assert entry.options[OPTION_PROPERTIES][MANUAL_PROPERTIES] == {
        LOCATION_INSIDE: "Home",
        LOCATION_OUTSIDE: "Away",
    }
    assert entry.data[HOUSEHOLD_ID] == 1
    assert entry.unique_id == "1"
    assert entry.title == "Test Household"
    assert entry == snapshot


@pytest.mark.asyncio
async def test_async_migrate_entry_renames_entry_to_household_name(
    hass: HomeAssistant,
) -> None:
    """Migration must rename the entry's title to match the account's household name."""
    entry = MockConfigEntry(
        version=1,
        minor_version=1,
        title="SurePetCare Devices",
        domain=DOMAIN,
        data={TOKEN: "abc", CLIENT_DEVICE_ID: "123"},
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
        unique_id="legacy",
    )
    entry.add_to_hass(hass)

    with patch("custom_components.surepcha.migration.SurePetcareClient", MockClient):
        await async_migrate_entry(hass, entry)

    assert entry.title == "Test Household"


@pytest.mark.asyncio
async def test_async_migrate_entry_fixes_entries_stuck_on_4(
    hass: HomeAssistant,
) -> None:
    """Entries stuck at minor_version 4 (from a prior release that bumped the
    version without ever splitting them) get migrated once MINOR_VERSION is
    bumped to 5, since that's what makes HA re-invoke migration for them."""
    entry = MockConfigEntry(
        version=1,
        minor_version=4,
        title="Test SurePetCare entry",
        domain=DOMAIN,
        data={TOKEN: "abc", CLIENT_DEVICE_ID: "123"},
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
        unique_id="12345",
    )
    entry.add_to_hass(hass)

    with patch("custom_components.surepcha.migration.SurePetcareClient", MockClient):
        migrated = await async_migrate_entry(hass, entry)

    assert migrated
    assert entry.minor_version == 6
    assert entry.data[HOUSEHOLD_ID] == 1
    assert entry.unique_id == "1"
    assert entry.title == "Test Household"


@pytest.mark.asyncio
async def test_async_migrate_entry_is_noop_once_household_id_present(
    hass: HomeAssistant,
) -> None:
    """An entry that already has a HOUSEHOLD_ID must not be re-split or re-fetched."""
    entry = MockConfigEntry(
        version=1,
        minor_version=4,
        title="Test Household",
        domain=DOMAIN,
        data={TOKEN: "abc", CLIENT_DEVICE_ID: "123", HOUSEHOLD_ID: 1},
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
        unique_id="1",
    )
    entry.add_to_hass(hass)

    with patch("custom_components.surepcha.migration.SurePetcareClient") as client_cls:
        migrated = await async_migrate_entry(hass, entry)

    assert migrated
    client_cls.assert_not_called()
    assert entry.minor_version == 6
    assert entry.title == "Test Household"


@pytest.mark.asyncio
@pytest.mark.parametrize("minor_version", [1, 2, 3, 4])
async def test_async_migrate_entry_handles_every_historical_minor_version(
    hass: HomeAssistant, minor_version: int
) -> None:
    """Exercise every `if config_entry.minor_version < N` branch in async_migrate_entry.

    An entry below 3 must get its legacy manual_properties migrated. Every
    entry without a HOUSEHOLD_ID - including one already stuck on minor_version
    4 - must get the household split, since the MINOR_VERSION bump to 5 makes
    HA re-invoke migration for all of them.
    """
    options: dict = {OPTION_DEVICES: {}}
    if minor_version < 3:
        options[MANUAL_PROPERTIES] = {LOCATION_INSIDE: "Home"}
    else:
        options[OPTION_PROPERTIES] = {}

    entry = MockConfigEntry(
        version=1,
        minor_version=minor_version,
        title="Test SurePetCare entry",
        domain=DOMAIN,
        data={TOKEN: "abc", CLIENT_DEVICE_ID: "123"},
        options=options,
        unique_id="legacy-unique-id",
    )
    entry.add_to_hass(hass)

    with patch("custom_components.surepcha.migration.SurePetcareClient", MockClient):
        migrated = await async_migrate_entry(hass, entry)

    assert migrated
    assert entry.version == 1
    assert entry.minor_version == 6
    assert MANUAL_PROPERTIES not in entry.options
    assert OPTION_PROPERTIES in entry.options
    assert entry.data[HOUSEHOLD_ID] == 1
    assert entry.unique_id == "1"
    assert entry.title == "Test Household"


async def test_single_household_polling_migrates_device_overrides(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        minor_version=5,
        data={TOKEN: "abc", CLIENT_DEVICE_ID: "123", HOUSEHOLD_ID: 1},
        options={
            OPTION_DEVICES: {
                "20": {
                    NAME: "Flap",
                    PRODUCT_ID: 3,
                    POLLING_SPEED: 10,
                    LOCATION_INSIDE: "Home",
                }
            },
            OPTION_TIMELINE: {TIMELINE_POLLING_SPEED: 120},
        },
    )
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry)
    assert entry.minor_version == 6
    assert entry.options[OPTION_TIMELINE] == {TIMELINE_POLLING_SPEED: 120}
    assert entry.options[OPTION_DEVICES]["20"] == {
        NAME: "Flap",
        PRODUCT_ID: 3,
        LOCATION_INSIDE: "Home",
    }


@pytest.mark.asyncio
async def test_ensure_household_split_renames_pre_household_split_legacy_entry(
    hass: HomeAssistant,
) -> None:
    """Regression test: entries created before the household-split feature existed
    kept the old hardcoded "SurePetCare Devices" title forever, since neither the
    original migration nor a version downgrade/upgrade cycle ever renamed them.
    This must be renamed to the actual household name on the very next setup."""
    entry = MockConfigEntry(
        version=1,
        minor_version=4,
        title="SurePetCare Devices",
        domain=DOMAIN,
        data={TOKEN: "abc", CLIENT_DEVICE_ID: "123"},
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
        unique_id=None,
    )
    entry.add_to_hass(hass)

    with patch("custom_components.surepcha.migration.SurePetcareClient", MockClient):
        await _ensure_household_split(hass, entry)

    assert entry.title == "Test Household"
    assert entry.data[HOUSEHOLD_ID] == 1
    assert entry.unique_id == "1"


@pytest.mark.asyncio
async def test_ensure_household_split_assigns_household_and_renames_entry(
    hass: HomeAssistant,
) -> None:
    """A legacy entry without HOUSEHOLD_ID gets split and renamed on setup, not migration."""
    entry = MockConfigEntry(
        version=1,
        minor_version=4,
        title="Test SurePetCare entry",
        domain=DOMAIN,
        data={TOKEN: "abc", CLIENT_DEVICE_ID: "123"},
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
        unique_id="12345",
    )
    entry.add_to_hass(hass)

    with patch("custom_components.surepcha.migration.SurePetcareClient", MockClient):
        await _ensure_household_split(hass, entry)

    assert entry.data[HOUSEHOLD_ID] == 1
    assert entry.unique_id == "1"
    assert entry.title == "Test Household"
    # The version/minor_version are untouched; the split isn't gated behind a bump.
    assert entry.minor_version == 4


@pytest.mark.usefixtures("mock_setup_entry")
async def test_ensure_household_split_splits_remaining_households(
    hass: HomeAssistant,
) -> None:
    """Splitting a legacy multi-household entry triggers discovery flows for the rest."""

    class MultiHouseholdClient(MockClient):
        async def api(self, command):
            if "household" in command.endpoint:
                return [
                    Household({"id": 1, "name": "First Household"}),
                    Household({"id": 2, "name": "Second Household"}),
                ]
            return await super().api(command)

    entry = MockConfigEntry(
        version=1,
        minor_version=4,
        title="Test SurePetCare entry",
        domain=DOMAIN,
        data={TOKEN: "abc", CLIENT_DEVICE_ID: "123"},
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
        unique_id="12345",
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.surepcha.migration.SurePetcareClient",
            MultiHouseholdClient,
        ),
    ):
        await _ensure_household_split(hass, entry)

    assert entry.data[HOUSEHOLD_ID] == 1
    assert entry.unique_id == "1"
    assert entry.title == "First Household"
    sibling = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, "2")
    assert sibling is not None
    assert sibling.data[HOUSEHOLD_ID] == 2
    assert sibling.title == "Second Household"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_create_household_config_entries_disables_entry_with_no_devices(
    hass: HomeAssistant,
) -> None:
    """A household with no devices/pets has nothing to show, so its new entry
    is disabled by default instead of being enabled with zero entities."""
    empty_household = Household({"id": 2, "name": "Empty Household"})
    populated_household = Household({"id": 3, "name": "Populated Household"})

    result = await create_household_config_entries(
        hass,
        "tok",
        "dev",
        [(empty_household, {}), (populated_household, {"1": {"name": "Feeder"}})],
    )

    created_entries = {
        entry.data[HOUSEHOLD_ID]: entry
        for entry in hass.config_entries.async_entries(DOMAIN)
    }
    assert result is True
    assert created_entries[2].disabled_by is not None
    assert created_entries[3].disabled_by is None


@pytest.mark.asyncio
async def test_ensure_household_split_retries_everything_if_a_sibling_fails(
    hass: HomeAssistant,
) -> None:
    """If creating a sibling entry fails, this entry must not be marked split either.

    Otherwise the failed sibling would never be retried again, since this
    entry's own HOUSEHOLD_ID check is what triggers the whole split attempt.
    """

    class MultiHouseholdClient(MockClient):
        async def api(self, command):
            if "household" in command.endpoint:
                return [
                    Household({"id": 1, "name": "First Household"}),
                    Household({"id": 2, "name": "Second Household"}),
                ]
            return await super().api(command)

    entry = MockConfigEntry(
        version=1,
        minor_version=4,
        title="Test SurePetCare entry",
        domain=DOMAIN,
        data={TOKEN: "abc", CLIENT_DEVICE_ID: "123"},
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
        unique_id="12345",
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.surepcha.migration.SurePetcareClient",
            MultiHouseholdClient,
        ),
        patch.object(
            hass.config_entries.flow,
            "async_init",
            AsyncMock(side_effect=RuntimeError("boom")),
        ),
    ):
        await _ensure_household_split(hass, entry)

    assert HOUSEHOLD_ID not in entry.data
    assert entry.unique_id == "12345"
    assert entry.title == "Test SurePetCare entry"


@pytest.mark.asyncio
async def test_ensure_household_split_keeps_legacy_data_on_fetch_failure(
    hass: HomeAssistant,
) -> None:
    """A failed household fetch must not break the entry."""

    entry = MockConfigEntry(
        version=1,
        minor_version=4,
        title="Test SurePetCare entry",
        domain=DOMAIN,
        data={TOKEN: "abc", CLIENT_DEVICE_ID: "123"},
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
        unique_id="12345",
    )
    entry.add_to_hass(hass)

    client = MagicMock()
    client.login = AsyncMock(side_effect=ConnectionError("boom"))
    client.close = AsyncMock()

    with patch(
        "custom_components.surepcha.migration.SurePetcareClient",
        return_value=client,
    ):
        await _ensure_household_split(hass, entry)

    assert HOUSEHOLD_ID not in entry.data
    assert entry.unique_id == "12345"
    assert entry.title == "Test SurePetCare entry"


@pytest.mark.asyncio
async def test_ensure_household_split_is_noop_once_household_id_present(
    hass: HomeAssistant,
) -> None:
    """Once HOUSEHOLD_ID is set, the split must not re-fetch or re-run."""
    entry = MockConfigEntry(
        version=1,
        minor_version=SurePetCareConfigFlow.MINOR_VERSION,
        title="Test SurePetCare entry",
        domain=DOMAIN,
        data={TOKEN: "abc", CLIENT_DEVICE_ID: "123", HOUSEHOLD_ID: 1},
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
        unique_id="1",
    )
    entry.add_to_hass(hass)

    with patch("custom_components.surepcha.migration.SurePetcareClient") as client_cls:
        await _ensure_household_split(hass, entry)

    client_cls.assert_not_called()


async def test_user_step_no_devices_found(hass: HomeAssistant) -> None:
    """async_step_user shows an error when fetch returns no devices."""
    client = MagicMock()
    client.close = AsyncMock()

    with (
        patch.object(
            SurePetCareConfigFlow, "_authenticate", AsyncMock(return_value=(client, {}))
        ),
        patch.object(
            SurePetCareConfigFlow,
            "_fetch_all_household_data",
            AsyncMock(return_value=[]),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "user"},
            data={"email": "test@example.com", "password": "pass"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "no_devices_or_pet_found"
    client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_user_step_aborts_when_all_households_already_configured(
    hass: HomeAssistant,
) -> None:
    """async_step_user aborts when every returned household already has a config entry."""
    client = MagicMock()
    client.token = "tok"
    client.device_id = "dev"
    client.close = AsyncMock()
    mock_household = MagicMock(id=999)

    existing_entry = MockConfigEntry(domain=DOMAIN, unique_id="999", data={})
    existing_entry.add_to_hass(hass)
    with (
        patch.object(
            SurePetCareConfigFlow, "_authenticate", AsyncMock(return_value=(client, {}))
        ),
        patch.object(
            SurePetCareConfigFlow,
            "_fetch_all_household_data",
            AsyncMock(return_value=[(mock_household, {})]),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "user"},
            data={"email": "test@example.com", "password": "pass"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    client.close.assert_awaited_once()


@pytest.mark.usefixtures("mock_setup_entry")
async def test_integration_discovery_step(hass) -> None:
    """async_step_integration_discovery creates an entry for the discovered household."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "integration_discovery"},
        data={
            HOUSEHOLD_ID: 99,
            NAME: "Second Home",
            TOKEN: "tok",
            CLIENT_DEVICE_ID: "dev",
            OPTION_DEVICES: {"1": {NAME: "Cat flap", PRODUCT_ID: 6}},
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Second Home"
    assert result["data"][HOUSEHOLD_ID] == 99
    assert result["result"].unique_id == "99"


@pytest.mark.asyncio
async def test_async_fetch_entities_no_devices() -> None:
    """_async_fetch_entities_for_household returns empty dicts when no devices/pets exist."""
    flow = SurePetCareConfigFlow()
    client = MagicMock()
    client.api = AsyncMock(return_value=[])
    household = MagicMock()

    entity_info, errors = await flow._async_fetch_entities_for_household(
        client, household
    )

    assert entity_info == {}
    assert errors == {}


@pytest.mark.asyncio
async def test_reconfigure_auth_failure(hass) -> None:
    """async_step_reconfigure aborts with auth_failed when credentials are rejected."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={TOKEN: "old_tok", CLIENT_DEVICE_ID: "dev", HOUSEHOLD_ID: 1},
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
        unique_id="1",
    )
    entry.add_to_hass(hass)

    client = MagicMock()
    client.close = AsyncMock()

    with patch.object(
        SurePetCareConfigFlow,
        "_authenticate",
        AsyncMock(return_value=(client, {"base": "auth_failed"})),
    ):
        result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "auth_failed"
    client.close.assert_awaited_once()


async def test_reconfigure_entry_not_found(hass: HomeAssistant) -> None:
    """Reconfigure aborts cleanly if its config entry was removed."""
    flow = SurePetCareConfigFlow()
    flow.hass = hass
    flow.context = {ENTRY_ID: "missing-entry"}

    result = await flow.async_step_reconfigure()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_entry_not_found"


async def test_reconfigure_household_not_found(
    hass: HomeAssistant,
) -> None:
    """Reconfigure keeps the entry when its household is no longer available."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={TOKEN: "tok", CLIENT_DEVICE_ID: "dev", HOUSEHOLD_ID: 123},
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
    )
    entry.add_to_hass(hass)
    client = MagicMock(close=AsyncMock())

    with (
        patch.object(
            SurePetCareConfigFlow, "_authenticate", AsyncMock(return_value=(client, {}))
        ),
        patch.object(
            SurePetCareConfigFlow,
            "_fetch_all_household_data",
            AsyncMock(return_value=[]),
        ),
    ):
        result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entities_reconfigured"
    client.close.assert_awaited_once()


async def test_reconfigure_no_unclaimed_household(hass: HomeAssistant) -> None:
    """Legacy reconfigure aborts when all households belong to other entries."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={TOKEN: "tok", CLIENT_DEVICE_ID: "dev"},
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
    )
    entry.add_to_hass(hass)
    client = MagicMock(close=AsyncMock())

    with (
        patch.object(
            SurePetCareConfigFlow, "_authenticate", AsyncMock(return_value=(client, {}))
        ),
        patch.object(
            SurePetCareConfigFlow,
            "_fetch_all_household_data",
            AsyncMock(return_value=[]),
        ),
    ):
        result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entities_reconfigured"
    client.close.assert_awaited_once()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (AuthenticationError("Expired"), "auth_failed"),
        (ApiError("get", "households", 401, "Unauthorized"), "auth_failed"),
        (ApiError("get", "households", 500, "Server error"), "cannot_connect"),
        (TimeoutError(), "cannot_connect"),
    ],
)
async def test_reauth_household_lookup_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    error: Exception,
    expected: str,
) -> None:
    """Authentication, API, and connection errors keep the reauth form open."""
    mock_config_entry.add_to_hass(hass)
    client = MagicMock(close=AsyncMock())
    client.api = AsyncMock(side_effect=error)

    with (
        patch.object(
            SurePetCareConfigFlow, "_authenticate", AsyncMock(return_value=(client, {}))
        ),
    ):
        result = await mock_config_entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: "test@example.com", CONF_PASSWORD: "password"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected}
    client.close.assert_awaited_once()


@pytest.mark.usefixtures("mock_surepetcare_login_control")
async def test_reconfigure_legacy_no_household_id(hass: HomeAssistant) -> None:
    """async_step_reconfigure migrates a legacy entry that has no HOUSEHOLD_ID."""
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data={TOKEN: "tok", CLIENT_DEVICE_ID: "dev"},  # no HOUSEHOLD_ID
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
        unique_id="legacy",
    )
    legacy_entry.add_to_hass(hass)

    result = await legacy_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entities_reconfigured"
    assert legacy_entry.data[HOUSEHOLD_ID] == 12345


@pytest.mark.asyncio
async def test_authenticate_cannot_connect() -> None:
    """_authenticate returns cannot_connect when login succeeds but token is absent."""
    flow = SurePetCareConfigFlow()
    client = MagicMock()
    client.token = None
    client.login = AsyncMock(return_value=True)

    with patch(
        "custom_components.surepcha.config_flow.SurePetcareClient",
        return_value=client,
    ):
        _, errors = await flow._authenticate(email="a@b.com", password="pw")

    assert errors["base"] == "cannot_connect"


async def test_authenticate_connection_error() -> None:
    """A network timeout during login is reported as a connection error."""
    flow = SurePetCareConfigFlow()
    client = MagicMock()
    client.login = AsyncMock(side_effect=TimeoutError)

    with patch(
        "custom_components.surepcha.config_flow.SurePetcareClient",
        return_value=client,
    ):
        _, errors = await flow._authenticate(email="a@b.com", password="pw")

    assert errors["base"] == "cannot_connect"


@pytest.mark.asyncio
async def test_reauth_step_delegates_to_confirm(hass) -> None:
    """async_step_reauth delegates directly to async_step_reauth_confirm."""
    flow = SurePetCareConfigFlow()
    flow.hass = hass
    confirm_mock = AsyncMock(return_value={"type": "form"})

    with patch.object(flow, "async_step_reauth_confirm", confirm_mock):
        await flow.async_step_reauth({})

    confirm_mock.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_reauth_confirm_shows_form(hass) -> None:
    """async_step_reauth_confirm with no input shows the reauth form."""
    reauth_entry = MockConfigEntry(
        domain=DOMAIN,
        data={TOKEN: "tok", CLIENT_DEVICE_ID: "dev", CONF_EMAIL: "a@b.com"},
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
    )
    reauth_entry.add_to_hass(hass)

    result = await reauth_entry.start_reauth_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"


@pytest.mark.asyncio
async def test_reauth_confirm_success(hass: HomeAssistant) -> None:
    """Valid credentials update the existing entry and reload it."""
    reauth_entry = MockConfigEntry(
        domain=DOMAIN,
        data={TOKEN: "old", CLIENT_DEVICE_ID: "dev"},
        options={OPTION_DEVICES: {}, OPTION_PROPERTIES: {}},
    )
    reauth_entry.add_to_hass(hass)

    client = MagicMock()
    client.token = "new_token"
    client.device_id = "new_dev"
    client.close = AsyncMock()

    with (
        patch.object(
            SurePetCareConfigFlow, "_authenticate", AsyncMock(return_value=(client, {}))
        ) as authenticate,
        patch.object(
            hass.config_entries, "async_reload", return_value=True
        ) as reload_entry,
    ):
        result = await reauth_entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_EMAIL: "a@b.com", CONF_PASSWORD: "new_pass"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    authenticate.assert_awaited_once_with(email="a@b.com", password="new_pass")
    assert reauth_entry.data == {TOKEN: "new_token", CLIENT_DEVICE_ID: "new_dev"}
    reload_entry.assert_awaited_once_with(reauth_entry.entry_id)
    client.close.assert_awaited_once()


async def test_reauth_invalid_credentials(hass: HomeAssistant) -> None:
    """Rejected credentials keep the form open without changing the entry."""
    entry = MockConfigEntry(domain=DOMAIN, data={TOKEN: "old", CLIENT_DEVICE_ID: "dev"})
    entry.add_to_hass(hass)
    client = MagicMock()
    client.login = AsyncMock(side_effect=AuthenticationError("Unauthorized"))
    client.close = AsyncMock()

    with (
        patch(
            "custom_components.surepcha.config_flow.SurePetcareClient",
            return_value=client,
        ),
    ):
        result = await entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_EMAIL: "a@b.com", CONF_PASSWORD: "wrong"}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "auth_failed"}
    assert entry.data[TOKEN] == "old"
    client.close.assert_awaited_once()


@pytest.mark.parametrize(
    ("household_id", "errors"),
    [(12345, {}), (99999, {"base": "wrong_account"})],
)
async def test_reauth_checks_household(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    household_id: int,
    errors: dict[str, str],
) -> None:
    """Only an account with access to the existing household can replace credentials."""
    mock_config_entry.add_to_hass(hass)
    client = MagicMock()
    client.token = "new_token"
    client.device_id = "new_dev"
    client.api = AsyncMock(return_value=[Household({"id": household_id})])
    client.close = AsyncMock()

    with (
        patch.object(
            SurePetCareConfigFlow, "_authenticate", AsyncMock(return_value=(client, {}))
        ),
        patch.object(
            hass.config_entries, "async_reload", return_value=True
        ) as reload_entry,
    ):
        result = await mock_config_entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_EMAIL: "a@b.com", CONF_PASSWORD: "new_pass"}
        )
        await hass.async_block_till_done()

    if errors:
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == errors
        assert mock_config_entry.data[TOKEN] == "abc"
        reload_entry.assert_not_awaited()
    else:
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reauth_successful"
        assert mock_config_entry.data[TOKEN] == "new_token"
        assert mock_config_entry.data[HOUSEHOLD_ID] == 12345
        reload_entry.assert_awaited_once_with(mock_config_entry.entry_id)
    client.close.assert_awaited_once()


async def test_reauth_updates_existing_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """A completed reauth replaces credentials, preserves options, and reloads."""
    mock_config_entry.add_to_hass(hass)
    old_options = dict(mock_config_entry.options)
    client = MagicMock()
    client.token = "new_token"
    client.device_id = "new_device_id"
    client.login = AsyncMock(return_value=client)
    client.api = AsyncMock(return_value=[Household({"id": 12345})])
    client.close = AsyncMock()

    with (
        patch(
            "custom_components.surepcha.config_flow.SurePetcareClient",
            return_value=client,
        ),
        patch.object(
            hass.config_entries, "async_reload", AsyncMock(return_value=True)
        ) as reload_entry,
    ):
        result = await mock_config_entry.start_reauth_flow(hass)
        assert result["step_id"] == "reauth_confirm"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: "a@b.com", CONF_PASSWORD: "new_pass"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data == {
        TOKEN: "new_token",
        CLIENT_DEVICE_ID: "new_device_id",
        HOUSEHOLD_ID: 12345,
    }
    assert mock_config_entry.options == old_options
    assert hass.config_entries.async_entries(DOMAIN) == [mock_config_entry]
    reload_entry.assert_awaited_once_with(mock_config_entry.entry_id)
    client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_options_init_hides_flap_and_devices_menus_when_no_devices(
    hass: HomeAssistant, mock_config_entry_missing_entities
) -> None:
    """Options init omits flap settings when OPTION_DEVICES is empty.

    Timeline is household-wide, but manual properties require an assigned flap.
    """
    mock_config_entry_missing_entities.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(
        mock_config_entry_missing_entities.entry_id
    )

    assert result["type"] == FlowResultType.MENU
    assert result["menu_options"] == ["timeline"]


def test_device_picker_unknown_product_id() -> None:
    """_device_picker_options handles unrecognized and None product_id values gracefully."""
    devices = {
        "42": {NAME: "Mystery Device", PRODUCT_ID: 9999},
        "99": {NAME: "Null Device", PRODUCT_ID: None},
    }
    labels = {device_id: label for device_id, label in _device_picker_options(devices)}

    assert "9999" in labels["42"]
    assert "Unknown" in labels["99"]


@pytest.mark.usefixtures("mock_setup_entry")
async def test_trigger_discovery_flows(hass) -> None:
    """Scheduled discovery flows create entries for additional households."""
    flow = SurePetCareConfigFlow()
    flow.hass = hass
    mock_household = MagicMock(id=99)
    mock_household.data = {"name": "Second Home"}

    flow._trigger_discovery_flows(
        "tok", "dev", [(mock_household, {"1": {NAME: "Cat flap"}})]
    )
    await hass.async_block_till_done()

    entry = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, "99")
    assert entry is not None
    assert entry.title == "Second Home"
    assert entry.data == {TOKEN: "tok", CLIENT_DEVICE_ID: "dev", HOUSEHOLD_ID: 99}
    assert entry.options[OPTION_DEVICES] == {"1": {NAME: "Cat flap"}}


@pytest.mark.asyncio
async def test_authenticate_login_failed() -> None:
    """_authenticate returns auth_failed when the login call returns False."""
    flow = SurePetCareConfigFlow()
    client = MagicMock()
    client.token = "tok"
    client.login = AsyncMock(return_value=False)

    with patch(
        "custom_components.surepcha.config_flow.SurePetcareClient",
        return_value=client,
    ):
        _, errors = await flow._authenticate(email="a@b.com", password="wrong")

    assert errors["base"] == "auth_failed"


def test_async_get_options_flow(mock_config_entry) -> None:
    """async_get_options_flow returns a SurePetCareOptionsFlow instance."""
    result = SurePetCareConfigFlow.async_get_options_flow(mock_config_entry)
    assert isinstance(result, SurePetCareOptionsFlow)
