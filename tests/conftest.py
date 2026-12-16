import logging
from collections.abc import AsyncGenerator, Callable
from enum import Enum
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import surepcio.enums
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntityPlatform,
    MockPlatform,
    load_json_value_fixture,
)
from surepcio import Household, SurePetcareClient
from surepcio.devices import load_device_class
from surepcio.devices.device import DeviceBase, PetBase
from surepcio.enums import ProductId

from custom_components.surepcha.const import (
    CLIENT_DEVICE_ID,
    DOMAIN,
    HOUSEHOLD_ID,
    LOCATION_INSIDE,
    LOCATION_OUTSIDE,
    MANUAL_PROPERTIES,
    NAME,
    OPTION_DEVICES,
    OPTION_PROPERTIES,
    PRODUCT_ID,
    TOKEN,
)
from custom_components.surepcha.coordinator import SurePetCareCoordinator

from . import DEVICE_MOCKS, PET_MOCKS

# Auto-detect common enum fields by importing all enums from surepcio
_KNOWN_ENUMS = {
    name: obj
    for name, obj in vars(surepcio.enums).items()
    if isinstance(obj, type) and issubclass(obj, Enum) and obj is not Enum
}


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir: str) -> str:
    """Keep Home Assistant configuration isolated between tests."""
    return hass_tmp_config_dir


@pytest.fixture(autouse=True)
def integration_log_levels(caplog: pytest.LogCaptureFixture) -> None:
    """Reset the integration's configurable log levels for each test."""
    caplog.set_level(logging.INFO, logger="custom_components.surepcha")
    caplog.set_level(logging.INFO, logger="surepcio")


@pytest.fixture
async def mock_entity_platform(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> AsyncGenerator[Callable[[str], MockEntityPlatform]]:
    """Create official test platforms and remove their entities after the test."""
    mock_config_entry.add_to_hass(hass)
    platforms: list[MockEntityPlatform] = []

    def create(domain: str) -> MockEntityPlatform:
        platform = MockEntityPlatform(
            hass, domain=domain, platform_name=DOMAIN, platform=MockPlatform()
        )
        platform.config_entry = mock_config_entry
        platforms.append(platform)
        return platform

    yield create

    for platform in platforms:
        await platform.async_reset()


@pytest.fixture
def mock_coordinator(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: SurePetcareClient,
    mock_devices: list[DeviceBase],
) -> SurePetCareCoordinator:
    """Provide a real coordinator without starting network polling."""
    return SurePetCareCoordinator(
        hass, mock_config_entry, mock_client, Household({"id": 12345}), mock_devices
    )


@pytest.fixture
def mock_client(mock_coordinator_update_data):
    """Mock SurePetcareClient. Workaround is to use side_effect to return different data based on cmd.endpoint."""
    """Caused by the __init__ which calls multiple endpoints."""
    client = SurePetcareClient()
    client.login = AsyncMock(return_value=client)
    return client


@pytest.fixture
def mock_coordinator_update_data():
    """Keep fixture models unchanged while exercising real household publication."""

    async def return_device_data(self, device, *, publish):
        publish(device)

    with patch(
        "surepcio.household.HouseholdState.refresh_device",
        new=return_device_data,
    ):
        yield


def _create_entity(details):
    entity = load_device_class(details["entity_info"][PRODUCT_ID])(
        details["entity_info"], timezone="utc"
    )
    entity.status = entity.statusCls(**details["status"])
    entity.control = entity.controlCls(**details["control"])
    return entity


async def _create_device(mock_device_name: str) -> list[DeviceBase]:
    """Load a device or pet entity from a fixture file."""
    details = load_json_value_fixture(f"{mock_device_name}.json")
    details = convert_enum_names(details)

    if isinstance(details, list):
        return [_create_entity(item) for item in details]
    else:
        return [_create_entity(details)]


@pytest.fixture
async def mock_device(mock_device_name: str) -> list[DeviceBase]:
    """Return mock device object(s) as a list."""
    return await _create_device(mock_device_name)


@pytest.fixture
async def mock_pet(mock_device_name: str) -> list[DeviceBase]:
    """Return mock pet object(s) as a list."""
    return await _create_device(mock_device_name)


@pytest.fixture
async def mock_devices() -> list[DeviceBase]:
    """Return flat list of mock device objects."""
    devices = []
    for device in DEVICE_MOCKS:
        devices.extend(await _create_device(device))
    return devices


@pytest.fixture
async def mock_pets() -> list[PetBase]:
    """Return flat list of mock pet objects."""
    pets = []
    for pet in PET_MOCKS:
        pets.extend(await _create_device(pet))
    return pets


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Mock a config entry."""
    return MockConfigEntry(
        title="Test SurePetCare entry",
        domain=DOMAIN,
        data={TOKEN: "abc", CLIENT_DEVICE_ID: "123", HOUSEHOLD_ID: 12345},
        options={
            OPTION_DEVICES: {
                "1299453": {
                    NAME: "DualScanConnect door",
                    PRODUCT_ID: ProductId.DUAL_SCAN_CONNECT,
                    LOCATION_INSIDE: "Home",
                    LOCATION_OUTSIDE: "Away",
                },
                "269654": {
                    NAME: "Feeder",
                    PRODUCT_ID: ProductId.FEEDER_CONNECT,
                },
                "727608": {
                    NAME: "PetDoor",
                    PRODUCT_ID: ProductId.PET_DOOR,
                },
            },
            OPTION_PROPERTIES: {
                MANUAL_PROPERTIES: {
                    LOCATION_INSIDE: "Home",
                    LOCATION_OUTSIDE: "Away",
                }
            },
        },
        unique_id="12345",
    )


@pytest.fixture
def mock_config_entry_missing_entities() -> MockConfigEntry:
    """Mock a config entry with missing entities."""
    return MockConfigEntry(
        title="Test SurePetCare entry",
        domain=DOMAIN,
        data={TOKEN: "abc", CLIENT_DEVICE_ID: "123", HOUSEHOLD_ID: 12345},
        options={OPTION_DEVICES: {}},
        unique_id="12345",
    )


@pytest.fixture
def mock_setup_entry():
    """Skip device setup when a test only exercises configuration flows."""
    with patch(
        "custom_components.surepcha.async_setup_entry", return_value=True
    ) as setup_entry:
        yield setup_entry


@pytest.fixture
def mock_device_name() -> str:
    """Fixture to parametrize the type of the mock device.

    To set a configuration, tests can be marked with:
    @pytest.mark.parametrize("mock_device_name", ["device_name_1", "device_name_2"])
    """
    return None


@pytest.fixture
async def mock_surepetcare_login_control(
    mock_pets,
    mock_devices,
) -> AsyncGenerator[MagicMock]:
    """Return a mocked SurePetcareClient for config_flow login."""
    with (
        patch(
            "custom_components.surepcha.config_flow.SurePetcareClient", autospec=True
        ) as client_mock,
        patch(
            "custom_components.surepcha.SurePetcareClient", autospec=True
        ) as setup_mock,
    ):
        instance = client_mock.return_value
        setup_mock.return_value = instance
        instance.login = AsyncMock(return_value=True)
        # Mock token and device_id attributes
        instance.token = "mocked_token"
        instance.device_id = "mocked_device_id"
        instance.api = AsyncMock(return_value=[])

        def api_side_effect(cmd):
            """Return different data based on cmd.endpoint."""
            if hasattr(cmd, "endpoint") and "household" in cmd.endpoint:
                household = MagicMock()
                household.id = 12345
                household.data = {"id": 12345, "name": "Test Household"}
                household.get_devices.return_value = mock_devices
                household.get_pets.return_value = mock_pets
                return [household]
            return cmd

        instance.api = AsyncMock(side_effect=api_side_effect)
        yield client_mock


def convert_enum_names(data):
    """Convert enum names in test fixture data to their actual values.

    Automatically detects enum values by trying all known enums from surepcio.enums.
    If a string value matches an enum member name, it's converted to the enum's value.

    Example:
        convert_enum_names({"product_id": "DUAL_SCAN_CONNECT"})
        # Returns: {"product_id": 6}
    """
    if isinstance(data, dict):
        result = {}
        for key, value in data.items():
            if isinstance(value, str):
                # Try to find matching enum
                converted = False
                for enum_class in _KNOWN_ENUMS.values():
                    try:
                        result[key] = getattr(enum_class, value).value
                        converted = True
                        break
                    except AttributeError, KeyError:
                        continue
                if not converted:
                    result[key] = convert_enum_names(value)
            else:
                result[key] = convert_enum_names(value)
        return result
    elif isinstance(data, list):
        return [convert_enum_names(item) for item in data]
    else:
        return data
