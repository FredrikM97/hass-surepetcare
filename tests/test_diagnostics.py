import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import (
    get_diagnostics_for_config_entry,
    get_diagnostics_for_device,
)
from surepcio import SurePetcareClient
from surepcio.devices.device import DeviceBase, PetBase
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from custom_components.surepcha.const import (
    DOMAIN,
    MANUAL_PROPERTIES,
    OPTION_DEVICES,
    OPTION_PROPERTIES,
)
from custom_components.surepcha.coordinator import SurePetCareRuntimeData
from custom_components.surepcha.diagnostics import (
    async_get_device_diagnostics,
)

from . import initialize_entry


@pytest.mark.parametrize("mock_device_name", ["feeder_connect"])
async def test_entry_diagnostics(
    hass: HomeAssistant,
    mock_client: SurePetcareClient,
    mock_config_entry: MockConfigEntry,
    mock_device: list[DeviceBase],
    mock_pet: list[PetBase],
    hass_client,
    snapshot: SnapshotAssertion,
) -> None:
    """Test config entry diagnostics through Home Assistant's HTTP API."""
    await initialize_entry(hass, mock_client, mock_config_entry, mock_device, mock_pet)

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    # Verify sensitive data is redacted
    assert result["entry_data"]["token"] == "**REDACTED**"
    assert result["entry_data"]["client_device_id"] == "**REDACTED**"

    # Legacy manual properties should not be treated as a pseudo-device anymore.
    assert MANUAL_PROPERTIES not in result["options"][OPTION_DEVICES]
    assert OPTION_PROPERTIES in result["options"]
    assert isinstance(result["options"][OPTION_PROPERTIES], dict)

    assert result == snapshot(
        exclude=props("last_changed", "last_reported", "last_updated")
    )


@pytest.mark.parametrize("mock_device_name", ["feeder_connect"])
async def test_device_diagnostics(
    hass: HomeAssistant,
    mock_client: SurePetcareClient,
    mock_config_entry: MockConfigEntry,
    mock_device: list[DeviceBase],
    mock_pet: list[PetBase],
    device_registry: dr.DeviceRegistry,
    hass_client,
    snapshot: SnapshotAssertion,
) -> None:
    """Test device diagnostics through Home Assistant's HTTP API."""
    await initialize_entry(hass, mock_client, mock_config_entry, mock_device, mock_pet)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_device[0].id}"), mock_config_entry.entry_id
    )
    assert device, repr(device_registry.devices)

    result = await get_diagnostics_for_device(
        hass, hass_client, mock_config_entry, device
    )

    # Device diagnostics includes entry options, so validate the same contract here.
    assert MANUAL_PROPERTIES not in result["options"][OPTION_DEVICES]
    assert OPTION_PROPERTIES in result["options"]
    assert isinstance(result["options"][OPTION_PROPERTIES], dict)

    assert result == snapshot(
        exclude=props("last_changed", "last_reported", "last_updated")
    )


async def test_device_diagnostics_without_matching_coordinator(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_coordinator,
    device_registry,
) -> None:
    """Return no diagnostics when this entry has no coordinator for the device."""
    mock_config_entry.add_to_hass(hass)
    mock_config_entry.runtime_data = SurePetCareRuntimeData(mock_coordinator)
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "missing")},
    )

    result = await async_get_device_diagnostics(hass, mock_config_entry, device)

    assert result == {}
