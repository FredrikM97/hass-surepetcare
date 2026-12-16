"""Native entity restoration and live observations."""

import asyncio
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.components.sensor import SensorDeviceClass, SensorExtraStoredData
from homeassistant.core import State
from pytest_homeassistant.common import (
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)

from custom_components.surepcha.binary_sensor import (
    SurePetCareBinarySensor,
    SurePetCareBinarySensorEntityDescription,
)
from custom_components.surepcha.button import (
    SurePetCareButton,
    SurePetCareButtonEntityDescription,
)
from custom_components.surepcha.const import (
    OPTION_TIMELINE,
    SCAN_INTERVAL,
    TIMELINE_POLLING_SPEED,
)
from custom_components.surepcha.lock import (
    SurePetCareLock,
    SurePetCareLockEntityDescription,
)
from custom_components.surepcha.select import (
    SurePetCareSelect,
    SurePetCareSelectEntityDescription,
)
from custom_components.surepcha.sensor import (
    SurePetCareSensor,
    SurePetCareSensorEntityDescription,
)
from custom_components.surepcha.switch import (
    SurePetCareSwitch,
    SurePetCareSwitchEntityDescription,
)

from . import initialize_entry


@pytest.mark.parametrize(
    ("saved", "attributes", "metadata"),
    [
        ("Saved label", {"detail": "retained"}, {}),
        (
            "0.00523",
            {"unit_of_measurement": "kg"},
            {
                "device_class": SensorDeviceClass.WEIGHT,
                "native_unit_of_measurement": "g",
            },
        ),
        ("0", {"unit_of_measurement": "%"}, {"native_unit_of_measurement": "%"}),
    ],
    ids=["label", "converted-weight", "zero"],
)
async def test_sensor_restores_legacy_state_without_native_data(
    hass,
    mock_entity_platform,
    mock_coordinator,
    mock_devices,
    saved,
    attributes,
    metadata,
    snapshot,
):
    entity = SurePetCareSensor(
        mock_coordinator,
        mock_devices[0],
        SurePetCareSensorEntityDescription(key="example", **metadata),
    )
    entity.entity_id = "sensor.example"
    mock_restore_cache(hass, [State("sensor.example", saved, attributes)])
    await mock_entity_platform("sensor").async_add_entities([entity])
    mock_coordinator.async_update_listeners()
    assert {
        "value": entity.native_value,
        "attributes": entity.extra_state_attributes,
    } == snapshot


@pytest.mark.parametrize("polling_speed", [None, 120])
async def test_setup_awaits_restore_hook_before_polling(
    hass, mock_client, mock_config_entry, mock_devices, mock_pets, polling_speed
):
    if polling_speed is not None:
        mock_config_entry.add_to_hass(hass)
        hass.config_entries.async_update_entry(
            mock_config_entry,
            options={
                **mock_config_entry.options,
                OPTION_TIMELINE: {TIMELINE_POLLING_SPEED: polling_speed},
            },
        )
    restored = asyncio.Event()
    finish_restore = asyncio.Event()
    added_to_hass = SurePetCareSensor.async_added_to_hass
    target_id = mock_pets[0].id
    captured = {}

    async def added(entity):
        if entity.device.id == target_id and entity.entity_description.key == "feeding":
            captured["entity"] = entity
            restored.set()
            await finish_restore.wait()
        await added_to_hass(entity)

    with patch.object(SurePetCareSensor, "async_added_to_hass", new=added):
        task = hass.async_create_task(
            initialize_entry(
                hass, mock_client, mock_config_entry, mock_devices, mock_pets
            )
        )
        try:
            async with asyncio.timeout(10):
                await restored.wait()
            coordinator = mock_config_entry.runtime_data.coordinator
            assert coordinator.update_interval is None
            assert coordinator._unsub_refresh is None
            assert not any(
                hasattr(call.args[0], "endpoint")
                and "timeline" in call.args[0].endpoint
                for call in mock_client.api.await_args_list
            )
        finally:
            finish_restore.set()
            await task
    assert coordinator.update_interval == timedelta(
        seconds=SCAN_INTERVAL if polling_speed is None else polling_speed
    )
    assert coordinator._unsub_refresh is not None
    assert coordinator.state.seen_id is not None
    assert captured["entity"].native_value == 5.23


@pytest.mark.parametrize(
    "entity_type,description_type,platform,saved_value,saved_state,live_value",
    [
        (
            SurePetCareBinarySensor,
            SurePetCareBinarySensorEntityDescription,
            "binary_sensor",
            False,
            "off",
            False,
        ),
        (
            SurePetCareSwitch,
            SurePetCareSwitchEntityDescription,
            "switch",
            False,
            "off",
            False,
        ),
        (
            SurePetCareLock,
            SurePetCareLockEntityDescription,
            "lock",
            False,
            "unlocked",
            False,
        ),
        (
            SurePetCareSensor,
            SurePetCareSensorEntityDescription,
            "sensor",
            "Saved label",
            "Saved label",
            0,
        ),
    ],
)
async def test_platform_restores_native_state_then_reads_live_observations(
    hass,
    mock_entity_platform,
    mock_coordinator,
    mock_devices,
    entity_type,
    description_type,
    platform,
    saved_value,
    saved_state,
    live_value,
):
    reading = {"value": None}
    description = description_type(
        key="example",
        value=lambda entity: reading["value"],
        **(
            {
                "format_value": lambda entity: (
                    entity._attr_native_value
                    if isinstance(entity._attr_native_value, str)
                    else "Live label"
                )
            }
            if platform == "sensor"
            else {}
        ),
    )
    entity = entity_type(mock_coordinator, mock_devices[0], description)
    entity.entity_id = f"{platform}.example"
    saved = State(entity.entity_id, saved_state, {"saved_attribute": "retained"})
    if platform == "sensor":
        mock_restore_cache_with_extra_data(
            hass, [(saved, SensorExtraStoredData(saved_value, None).as_dict())]
        )
    else:
        mock_restore_cache(hass, [saved])
    await mock_entity_platform(platform).async_add_entities([entity])

    assert entity.available
    if platform == "sensor":
        assert entity.native_value == saved_value
    else:
        assert (
            getattr(
                entity,
                {"binary_sensor": "is_on", "switch": "is_on", "lock": "is_locked"}[
                    platform
                ],
            )
            is False
        )
    assert entity.extra_state_attributes == {"saved_attribute": "retained"}

    reading["value"] = live_value
    mock_coordinator.async_update_listeners()
    if platform == "sensor":
        assert entity.native_value == "Live label"
    else:
        assert (
            getattr(
                entity,
                {"binary_sensor": "is_on", "switch": "is_on", "lock": "is_locked"}[
                    platform
                ],
            )
            is False
        )
    assert entity.available

    reading["value"] = None
    mock_coordinator.async_update_listeners()
    if platform == "sensor":
        assert entity.native_value is None
    else:
        assert (
            getattr(
                entity,
                {"binary_sensor": "is_on", "switch": "is_on", "lock": "is_locked"}[
                    platform
                ],
            )
            is None
        )
    assert entity.extra_state_attributes == {}
    assert entity.available


@pytest.mark.parametrize("platform_state", ["unknown", "unavailable"])
async def test_invalid_saved_state_does_not_restore_native_data(
    hass, mock_entity_platform, mock_coordinator, mock_devices, platform_state
):
    entity = SurePetCareSensor(
        mock_coordinator,
        mock_devices[0],
        SurePetCareSensorEntityDescription(key="example"),
    )
    entity.entity_id = "sensor.example"
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(entity.entity_id, platform_state),
                SensorExtraStoredData("Saved", None).as_dict(),
            )
        ],
    )
    await mock_entity_platform("sensor").async_add_entities([entity])
    assert entity.native_value is None


@pytest.mark.parametrize(
    "entity_type,description_type,platform",
    [
        (SurePetCareSelect, SurePetCareSelectEntityDescription, "select"),
        (SurePetCareButton, SurePetCareButtonEntityDescription, "button"),
    ],
)
async def test_command_only_entities_do_not_restore_domain_attributes(
    hass,
    mock_entity_platform,
    mock_coordinator,
    mock_devices,
    entity_type,
    description_type,
    platform,
):
    entity = entity_type(
        mock_coordinator,
        mock_devices[0],
        description_type(
            key="example",
            command=lambda *_: "command",
            **({"options": ["saved"]} if platform == "select" else {}),
        ),
    )
    entity.entity_id = f"{platform}.example"
    mock_restore_cache(
        hass,
        [
            State(
                entity.entity_id,
                "saved" if platform == "select" else "2026-12-01T00:00:00+00:00",
                {"options": ["saved"], "saved_attribute": "must not restore"},
            )
        ],
    )
    await mock_entity_platform(platform).async_add_entities([entity])
    assert entity.extra_state_attributes == {}
    if platform == "select":
        assert entity.current_option is None
        assert hass.states.get(entity.entity_id).state == "unknown"
    else:
        assert hass.states.get(entity.entity_id).state == "2026-12-01T00:00:00+00:00"
