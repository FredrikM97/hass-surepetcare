import importlib
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry
from surepcio import SurePetcareClient
from surepcio.devices.device import DeviceBase, PetBase
from syrupy.assertion import SnapshotAssertion

import custom_components.surepcha.__init__ as surepetcare_init
from custom_components.surepcha import DOMAIN

from . import initialize_entry


@pytest.mark.asyncio
async def test_async_setup_entry_and_unload(
    hass, mock_client, mock_config_entry, mock_devices, mock_pets
):
    """Setting up and unloading uses Home Assistant's real config-entry lifecycle."""
    await initialize_entry(
        hass, mock_client, mock_config_entry, mock_devices, mock_pets
    )
    coordinator = mock_config_entry.runtime_data.coordinator
    assert coordinator._listeners

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert coordinator._listeners == {}


@pytest.mark.asyncio
async def test_async_setup_registers_global_services(hass: HomeAssistant) -> None:
    """Ensure integration services are available before any config entry loads."""
    result = await surepetcare_init.async_setup(hass, {})

    assert result is True
    for service_name, _, _ in surepetcare_init._service_registry:
        assert hass.services.has_service(DOMAIN, service_name)


def test_import_init():
    importlib.import_module("custom_components.surepcha.__init__")


@pytest.mark.asyncio
async def test_async_setup_entry_login_failure(
    hass: HomeAssistant,
    mock_client: SurePetcareClient,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An unsuccessful login surfaces as an authentication failure."""
    mock_client.login = AsyncMock(return_value=False)
    mock_client.close = AsyncMock()
    with (
        patch.object(surepetcare_init, "SurePetcareClient", return_value=mock_client),
        pytest.raises(ConfigEntryAuthFailed, match="authentication failed"),
    ):
        await surepetcare_init.async_setup_entry(hass, mock_config_entry)

    mock_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_async_setup_entry_api_exception(
    hass: HomeAssistant,
    mock_client: SurePetcareClient,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An inventory API failure prevents setup and preserves its root cause."""
    mock_client.api = AsyncMock(side_effect=RuntimeError("API error"))
    mock_client.close = AsyncMock()
    with (
        patch.object(surepetcare_init, "SurePetcareClient", return_value=mock_client),
        pytest.raises(ConfigEntryNotReady, match="Configuration not finished") as error,
    ):
        await surepetcare_init.async_setup_entry(hass, mock_config_entry)

    assert isinstance(error.value.__cause__, RuntimeError)
    assert str(error.value.__cause__) == "API error"
    mock_client.close.assert_awaited_once()


async def test_setup_removes_only_devices_missing_from_household(
    hass, mock_client, mock_config_entry, mock_devices, mock_pets, device_registry
):
    mock_config_entry.add_to_hass(hass)
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    stale = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "removed-device")},
    )
    other = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        identifiers={(DOMAIN, "other-household-device")},
    )
    device = mock_devices[0]
    device.status.online = False
    existing = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, str(device.id))},
    )
    await initialize_entry(
        hass, mock_client, mock_config_entry, mock_devices, mock_pets
    )
    assert device_registry.async_get(stale.id) is None
    assert device_registry.async_get(other.id) is not None
    assert device_registry.async_get(existing.id) is not None


async def test_failed_inventory_load_does_not_remove_registered_devices(
    hass, mock_config_entry, device_registry
):
    mock_config_entry.add_to_hass(hass)
    registered = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "existing-device")},
    )
    with (
        patch.object(
            surepetcare_init,
            "setup_devices",
            new=AsyncMock(side_effect=ConfigEntryAuthFailed("Inventory failed")),
        ),
        pytest.raises(ConfigEntryAuthFailed),
    ):
        await surepetcare_init.async_setup_entry(hass, mock_config_entry)
    assert device_registry.async_get(registered.id) is not None


async def test_device_registry(
    hass: HomeAssistant,
    mock_client: SurePetcareClient,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_devices: list[DeviceBase],
    mock_pets: list[PetBase],
) -> None:
    """Validate device registry snapshots for all devices, including unsupported ones."""

    await initialize_entry(
        hass, mock_client, mock_config_entry, mock_devices, mock_pets
    )

    device_registry_entries = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )

    # Ensure the device registry contains same amount as DEVICE_MOCKS

    for device_registry_entry in device_registry_entries:
        assert device_registry_entry == snapshot(
            name=next(iter(device_registry_entry.identifiers))[1]
        )

        # Ensure model is suffixed with "(unsupported)" when no entities are generated
        assert (" (unsupported)" in device_registry_entry.model) == (
            not er.async_entries_for_device(
                entity_registry,
                device_registry_entry.id,
                include_disabled_entities=True,
            )
        )


async def test_client_closed_on_entry_unload(
    hass: HomeAssistant,
    mock_client: SurePetcareClient,
    mock_config_entry: MockConfigEntry,
    mock_devices: list[DeviceBase],
    mock_pets: list[PetBase],
) -> None:
    """entry.async_on_unload(client.close) must actually run on a real
    reload/unload - the case EVENT_HOMEASSISTANT_STOP alone doesn't cover,
    since HA does not unload every entry on a full shutdown (see the
    hass-stop test below). Regression test for the session leak this fixes:
    previously the client was only ever closed on EVENT_HOMEASSISTANT_STOP,
    so every reload (options change, manual reload, reauth) leaked the
    previous client's aiohttp session.
    """
    mock_client.close = AsyncMock(return_value=None)
    await initialize_entry(
        hass, mock_client, mock_config_entry, mock_devices, mock_pets
    )
    # setup_devices() also closes the session once on its own success path
    # (a separate, pre-existing quirk - the session gets lazily reopened by
    # the next request) - so assert the *unload* causes one more close,
    # rather than assuming zero closes happened before it.
    calls_before_unload = mock_client.close.call_count

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_client.close.call_count == calls_before_unload + 1


async def test_client_closed_on_hass_stop(
    hass: HomeAssistant,
    mock_client: SurePetcareClient,
    mock_config_entry: MockConfigEntry,
    mock_devices: list[DeviceBase],
    mock_pets: list[PetBase],
) -> None:
    """The EVENT_HOMEASSISTANT_STOP listener must keep closing the session too:
    ConfigEntry.async_shutdown() - what actually runs for every entry on a
    full HA stop - only cancels the retry-setup timer, it never processes
    async_on_unload callbacks. Without this listener, a full shutdown would
    leak the session even though entry.async_on_unload(client.close) is
    wired up for the reload/unload case above.
    """
    mock_client.close = AsyncMock(return_value=None)
    await initialize_entry(
        hass, mock_client, mock_config_entry, mock_devices, mock_pets
    )
    # See the equivalent comment in test_client_closed_on_entry_unload above.
    calls_before_stop = mock_client.close.call_count

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert mock_client.close.call_count == calls_before_stop + 1
