import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import async_get as async_get_device_registry
from pytest_homeassistant.common import MockConfigEntry
from surepcio.devices.device import DeviceBase
from surepcio.enums import (
    ModifyDeviceTag,
    PetDeviceLocationProfile,
    PetLocation,
    ProductId,
)
from syrupy.assertion import SnapshotAssertion

from custom_components.surepcha.const import DOMAIN
from custom_components.surepcha.coordinator import SurePetCareRuntimeData
from custom_components.surepcha.services import async_set_control, get_coordinator

from . import initialize_entry


def test_get_coordinator_unknown_device(hass: HomeAssistant) -> None:
    """Reject a device that is not present in the registry."""
    with pytest.raises(ServiceValidationError) as err:
        get_coordinator(hass, "unknown")

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "device_unavailable"
    assert err.value.translation_placeholders == {"device_id": "unknown"}


def test_get_coordinator_non_integration_device(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, device_registry
) -> None:
    """Reject a device without a SurePetCare identifier."""
    mock_config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={("other", "device")},
    )
    with pytest.raises(ServiceValidationError) as err:
        get_coordinator(hass, device.id)

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "device_unavailable"
    assert err.value.translation_placeholders == {"device_id": device.id}


def test_get_coordinator_without_matching_coordinator(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_coordinator,
    device_registry,
) -> None:
    """Reject a registered device with no matching loaded coordinator."""
    unrelated_entry = MockConfigEntry(domain=DOMAIN, unique_id="unrelated", data={})
    unrelated_entry.add_to_hass(hass)
    unrelated_entry.mock_state(hass, ConfigEntryState.LOADED)
    mock_config_entry.add_to_hass(hass)
    mock_config_entry.runtime_data = SurePetCareRuntimeData(mock_coordinator)
    mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "missing")},
    )
    with pytest.raises(ServiceValidationError) as err:
        get_coordinator(hass, device.id)

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "device_unavailable"
    assert err.value.translation_placeholders == {"device_id": device.id}


@pytest.mark.asyncio
async def test_set_control_service(hass: HomeAssistant) -> None:
    """Send a control update through the selected device coordinator."""
    coordinator = MagicMock()
    device = MagicMock(spec=DeviceBase)
    coordinator.client.api = AsyncMock()
    call = ServiceCall(
        hass,
        DOMAIN,
        "set_control",
        {"device_id": "device", "control": {"curfew": {"enabled": True}}},
    )
    with patch(
        "custom_components.surepcha.services.get_coordinator",
        return_value=(coordinator, device),
    ):
        await async_set_control(call)

    device.set_control.assert_called_once_with(curfew={"enabled": True})
    coordinator.client.api.assert_awaited_once_with(device.set_control.return_value)


@patch("custom_components.surepcha.PLATFORMS", [Platform.SENSOR])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.asyncio
async def test_platform_setup_and_service_call(
    hass: HomeAssistant,
    mock_client,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_devices,
    mock_pets,
) -> None:
    await initialize_entry(
        hass, mock_client, mock_config_entry, mock_devices, mock_pets
    )
    surepetcare_logger = logging.getLogger("custom_components.surepcha")
    surepcio_logger = logging.getLogger("surepcio")

    assert surepetcare_logger.getEffectiveLevel() == logging.INFO
    assert surepcio_logger.getEffectiveLevel() == logging.INFO
    await hass.services.async_call(
        DOMAIN,
        "set_debug_logging",
        {"level": "DEBUG"},
        blocking=True,
    )

    assert surepetcare_logger.getEffectiveLevel() == logging.DEBUG
    assert surepcio_logger.getEffectiveLevel() == logging.DEBUG


@patch("custom_components.surepcha.PLATFORMS", [Platform.SENSOR])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.asyncio
async def test_platform_setup_and_set_tag_service(
    hass,
    mock_client,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_devices,
    mock_pets,
) -> None:
    await initialize_entry(
        hass, mock_client, mock_config_entry, mock_devices, mock_pets
    )
    device_registry = async_get_device_registry(hass)
    device_id = next(
        d.id
        for d in device_registry.devices
        if any(ident[0] == DOMAIN for ident in d.identifiers)
        and getattr(d, "model_id", None) != str(ProductId.PET)
    )
    pet_id = next(
        d.id
        for d in device_registry.devices
        if any(ident[0] == DOMAIN for ident in d.identifiers)
        and getattr(d, "model_id", None) == str(ProductId.PET)
    )
    # Call add action
    await hass.services.async_call(
        DOMAIN,
        "set_tag",
        {
            "device_id": device_id,
            "pet_id": pet_id,
            "action": ModifyDeviceTag.REMOVE.name,
        },
        blocking=True,
    )
    # Call remove action
    await hass.services.async_call(
        DOMAIN,
        "set_tag",
        {"device_id": device_id, "pet_id": pet_id, "action": ModifyDeviceTag.ADD.name},
        blocking=True,
    )
    _, device = get_coordinator(hass, device_id)
    _, pet = get_coordinator(hass, pet_id)
    command = mock_client.api.await_args.args[0]
    assert command.method == ModifyDeviceTag.ADD.value
    assert command.endpoint.endswith(f"/device/{device.id}/tag/{pet.tag}/async")


@patch("custom_components.surepcha.PLATFORMS", [Platform.SENSOR])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.asyncio
async def test_platform_setup_and_set_pet_access_mode_service(
    hass,
    mock_client,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_devices,
    mock_pets,
) -> None:
    await initialize_entry(
        hass, mock_client, mock_config_entry, mock_devices, mock_pets
    )
    device_registry = async_get_device_registry(hass)
    device_id = next(
        d.id
        for d in device_registry.devices
        if any(ident[0] == DOMAIN for ident in d.identifiers)
        and getattr(d, "model_id", None) != str(ProductId.PET)
    )
    pet_id = next(
        d.id
        for d in device_registry.devices
        if any(ident[0] == DOMAIN for ident in d.identifiers)
        and getattr(d, "model_id", None) == str(ProductId.PET)
    )
    await hass.services.async_call(
        DOMAIN,
        "set_pet_access_mode",
        {
            "device_id": device_id,
            "pet_id": pet_id,
            "profile": PetDeviceLocationProfile.INDOOR_ONLY.name,
        },
        blocking=True,
    )
    command = mock_client.api.await_args.args[0]
    assert command.params == {"profile": PetDeviceLocationProfile.INDOOR_ONLY.value}


@patch("custom_components.surepcha.PLATFORMS", [Platform.SENSOR])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.asyncio
async def test_platform_setup_and_set_pet_position_service(
    hass,
    mock_client,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_devices,
    mock_pets,
) -> None:
    await initialize_entry(
        hass, mock_client, mock_config_entry, mock_devices, mock_pets
    )
    device_registry = async_get_device_registry(hass)
    pet_id = next(
        d.id
        for d in device_registry.devices
        if any(ident[0] == DOMAIN for ident in d.identifiers)
        and getattr(d, "model_id", None) == str(ProductId.PET)
    )
    await hass.services.async_call(
        DOMAIN,
        "set_pet_position",
        {
            "pet_id": pet_id,
            "action": PetLocation.INSIDE.name,
        },
        blocking=True,
    )
    command = mock_client.api.await_args.args[0]
    assert command.params["where"] == PetLocation.INSIDE.value


@patch("custom_components.surepcha.PLATFORMS", [Platform.SENSOR])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.asyncio
async def test_platform_setup_and_refresh_device_service(
    hass,
    mock_client,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_devices,
    mock_pets,
) -> None:
    await initialize_entry(
        hass, mock_client, mock_config_entry, mock_devices, mock_pets
    )
    device_registry = async_get_device_registry(hass)
    pet_id = next(
        d.id
        for d in device_registry.devices
        if any(ident[0] == DOMAIN for ident in d.identifiers)
        and getattr(d, "model_id", None) == str(ProductId.PET)
    )
    await hass.services.async_call(
        DOMAIN,
        "refresh_device",
        {
            "device_id": pet_id,
        },
        blocking=True,
    )
