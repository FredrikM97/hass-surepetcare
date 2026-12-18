from copy import deepcopy
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMockResponse
from surepcio import Household, SurePetcareClient, TimelineEvent
from surepcio.const import API_ENDPOINT_PRODUCTION
from surepcio.devices.pet import Pet
from surepcio.enums import DoorDirection, PetLocation, TimelineEventType
from surepcio.timeline import MovementResource, TimelineEntityInfo
from syrupy.assertion import SnapshotAssertion

from custom_components.surepcha.const import DOMAIN, SCAN_INTERVAL

from . import initialize_entry


@patch(
    "custom_components.surepcha.PLATFORMS",
    [Platform.SWITCH, Platform.SENSOR, Platform.BINARY_SENSOR],
)
# The official HTTP response mock omits these aiohttp metadata properties.
@patch.object(AiohttpClientMockResponse, "content_length", None, create=True)
@patch.object(AiohttpClientMockResponse, "reason", "OK", create=True)
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "mock_coordinator_update_data"
)
@pytest.mark.parametrize("command_source", ["switch", "service"])
@pytest.mark.parametrize("direction", [1, 2], ids=["inside", "outside"])
async def test_position_commands_read_raw_timeline_and_continue_polling(
    hass,
    aioclient_mock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry,
    mock_devices,
    command_source,
    direction,
) -> None:
    """Parse raw HTTP responses through startup, commands, and scheduled polls."""
    client = SurePetcareClient()
    client.session = async_create_clientsession(hass)
    pet = Pet(
        {
            "id": 10,
            "name": "Cat",
            "household_id": 12345,
            "tag": {"id": 100, "tag": "000.000000000100"},
        }
    )
    other_pet = Pet(
        {
            "id": 11,
            "name": "Other cat",
            "household_id": 12345,
            "tag": {"id": 101, "tag": "000.000000000101"},
        }
    )
    initial_direction = 3 - direction
    initial_event = {
        "id": 100,
        "type": 0,
        "data": "null",
        "created_at": "2026-12-17T18:08:58+00:00",
        "households": [{"id": 12345}],
        "pets": [{"id": 10, "household_id": 12345, "tag_id": 100}],
        "tags": [{"id": 100}],
        "devices": [],
        "users": [{"id": 42}],
        "movements": [
            {
                "id": 900,
                "tag_id": 100,
                "user_id": 42,
                "direction": initial_direction,
                "type": 0,
                "created_at": "2026-12-17T18:08:57+00:00",
            }
        ],
    }
    raw_events = [initial_event]

    async def timeline_response(method, url, data):
        return AiohttpClientMockResponse(method, url, json={"data": raw_events})

    timeline_url = f"{API_ENDPOINT_PRODUCTION}/timeline/household/12345"
    aioclient_mock.get(timeline_url, side_effect=timeline_response)
    aioclient_mock.post(
        f"{API_ENDPOINT_PRODUCTION}/pet/10/position",
        status=201,
        json={"data": {"pet_id": 10, "where": direction}},
    )
    aioclient_mock.get(
        f"{API_ENDPOINT_PRODUCTION}/pet/10",
        json={"data": {"status": {"activity": {"where": initial_direction}}}},
    )
    mock_config_entry.add_to_hass(hass)
    with patch(
        "custom_components.surepcha.setup_devices",
        new=AsyncMock(
            return_value=(
                client,
                [*mock_devices, pet, other_pet],
                [Household({"id": 12345})],
            )
        ),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    def position_states(pet_id):
        states = {}
        for domain, key in (
            ("switch", "position"),
            ("sensor", "position"),
            ("binary_sensor", "presence"),
        ):
            entity_id = entity_registry.async_get_entity_id(
                domain, DOMAIN, f"{pet_id}-{key}"
            )
            assert entity_id is not None
            states[domain] = hass.states.get(entity_id).state
        return states

    expected = {
        1: {"switch": "off", "sensor": "inside", "binary_sensor": "on"},
        2: {"switch": "on", "sensor": "outside", "binary_sensor": "off"},
    }
    assert position_states(10) == expected[initial_direction]
    assert set(position_states(11).values()) == {"unknown"}
    coordinator = mock_config_entry.runtime_data.coordinator
    assert coordinator.state.seen_id == 100

    command_event = deepcopy(initial_event)
    command_event.update(id=101, created_at="2026-12-17T18:09:03+00:00")
    command_event["movements"][0].update(id=901, direction=direction)
    raw_events[:] = [command_event, initial_event]
    switch_id = entity_registry.async_get_entity_id("switch", DOMAIN, "10-position")
    if command_source == "switch":
        await hass.services.async_call(
            "switch",
            "turn_on" if direction == 2 else "turn_off",
            {"entity_id": switch_id},
            blocking=True,
        )
    else:
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, "10"), mock_config_entry.entry_id
        )
        assert device is not None
        await hass.services.async_call(
            DOMAIN,
            "set_pet_position",
            {"pet_id": device.id, "action": "OUTSIDE" if direction == 2 else "INSIDE"},
            blocking=True,
        )

    assert position_states(10) == expected[direction]
    assert set(position_states(11).values()) == {"unknown"}
    assert coordinator.state.seen_id == 101
    sensor_id = entity_registry.async_get_entity_id("sensor", DOMAIN, "10-position")
    attributes = hass.states.get(sensor_id).attributes
    assert {
        key: attributes[key] for key in ("id", "tag_id", "device_id", "since", "where")
    } == {
        "id": 901,
        "tag_id": 100,
        "device_id": None,
        "since": "2026-12-17 18:09:03+00:00",
        "where": "INSIDE" if direction == 1 else "OUTSIDE",
    }
    requests = aioclient_mock.mock_calls
    post_index = next(i for i, call in enumerate(requests) if call[0] == "POST")
    assert requests[post_index][2]["where"] == direction
    assert [call[1].path for call in requests[post_index:]] == [
        "/api/pet/10/position",
        "/api/pet/10",
        "/api/timeline/household/12345",
    ]
    assert requests[-1][1].query["since_id"] == "100"

    flap_event = deepcopy(command_event)
    flap_event.update(id=102, created_at="2026-12-17T18:10:00+00:00")
    flap_event["movements"][0].update(
        id=902, device_id=1299453, direction=initial_direction, type=6
    )
    unmatched_event = deepcopy(command_event)
    unmatched_event.update(id=103, created_at="2026-12-17T18:11:00+00:00")
    unmatched_event["movements"][0]["tag_id"] = 999
    foreign_event = deepcopy(command_event)
    foreign_event.update(
        id=104,
        created_at="2026-12-17T18:12:00+00:00",
        households=[{"id": 999}],
    )
    looked_through_event = deepcopy(command_event)
    looked_through_event.update(id=105, created_at="2026-12-17T18:13:00+00:00")
    looked_through_event["movements"][0]["direction"] = 0
    raw_events[:] = [
        looked_through_event,
        foreign_event,
        unmatched_event,
        flap_event,
        command_event,
        initial_event,
    ]
    async_fire_time_changed(
        hass, datetime.now(UTC) + timedelta(seconds=SCAN_INTERVAL + 1)
    )
    await hass.async_block_till_done()

    assert position_states(10) == expected[initial_direction] | {
        "sensor": "Home" if initial_direction == 1 else "Away"
    }
    assert set(position_states(11).values()) == {"unknown"}
    assert coordinator.state.seen_id == 105
    assert aioclient_mock.mock_calls[-1][1].query["since_id"] == "101"
    attributes = hass.states.get(sensor_id).attributes
    assert {key: attributes[key] for key in ("id", "tag_id", "device_id", "since")} == {
        "id": 902,
        "tag_id": 100,
        "device_id": 1299453,
        "since": "2026-12-17 18:10:00+00:00",
    }
    assert await coordinator._store.async_load() == {"seen_id": 105}


@patch("custom_components.surepcha.PLATFORMS", [Platform.SWITCH])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.asyncio
async def test_platform_setup_and_discovery(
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
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@patch("custom_components.surepcha.PLATFORMS", [Platform.SWITCH])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.asyncio
async def test_platform_setup_and_discovery_missing_entities(
    hass: HomeAssistant,
    mock_client,
    mock_config_entry_missing_entities: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_devices,
    mock_pets,
) -> None:
    await initialize_entry(
        hass, mock_client, mock_config_entry_missing_entities, mock_devices, mock_pets
    )
    await snapshot_platform(
        hass, entity_registry, snapshot, mock_config_entry_missing_entities.entry_id
    )


@patch("custom_components.surepcha.PLATFORMS", [Platform.SWITCH])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.asyncio
async def test_switch_toggle_and_snapshot(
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
    await hass.async_block_till_done()

    # Iterate over all switch entities
    for entity_id in hass.states.async_entity_ids("switch"):
        if (
            entity_id.endswith("_indoor_only")
            and hass.states.get(entity_id).state == "unknown"
        ):
            for service in ("turn_on", "turn_off"):
                with pytest.raises(ValueError, match="No flap devices are assigned"):
                    await hass.services.async_call(
                        "switch", service, {"entity_id": entity_id}, blocking=True
                    )
            assert hass.states.get(entity_id) == snapshot(
                name=f"{entity_id}-unassigned"
            )
            continue
        # Turn on the switch
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()
        state_on = hass.states.get(entity_id)
        assert state_on is not None
        assert state_on == snapshot(name=f"{entity_id}-on")

        # Turn off the switch
        await hass.services.async_call(
            "switch",
            "turn_off",
            {"entity_id": entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()
        state_off = hass.states.get(entity_id)
        assert state_off is not None
        assert state_off == snapshot(name=f"{entity_id}-off")


@patch("custom_components.surepcha.PLATFORMS", [Platform.SWITCH])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case_name", "raw_where", "expected_state"),
    [
        ("inside", PetLocation.INSIDE, "off"),
        ("outside", PetLocation.OUTSIDE, "on"),
        ("unknown", 999, "unknown"),
        ("none", None, "unknown"),
    ],
)
async def test_position_switch_mapping_snapshot(
    hass: HomeAssistant,
    mock_client,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_devices,
    mock_pets,
    case_name: str,
    raw_where: PetLocation | int | None,
    expected_state: str,
) -> None:
    """Snapshot full position switch states for raw pet position values."""
    await initialize_entry(
        hass, mock_client, mock_config_entry, mock_devices, mock_pets, history=[]
    )
    direction = {
        PetLocation.INSIDE: DoorDirection.ENTERED,
        PetLocation.OUTSIDE: DoorDirection.LEFT,
    }.get(raw_where)
    if direction is not None:
        for pet in mock_pets:
            if pet.id in (472721, 532070):
                coordinator = mock_config_entry.runtime_data.coordinator
                coordinator._publish_timeline(
                    TimelineEvent(
                        id=1,
                        type=TimelineEventType.MOVEMENT,
                        created_at=datetime(2026, 1, 1, tzinfo=UTC),
                        pets=[TimelineEntityInfo(id=pet.id)],
                        movements=[MovementResource(direction=direction)],
                    )
                )
    await hass.async_block_till_done()

    for entity_id in ("switch.ajax_position", "switch.maui_position"):
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == expected_state
        assert state == snapshot(name=f"position-mapping-{case_name}-{entity_id}")
