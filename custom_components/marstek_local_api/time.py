"""Time platform: per-slot schedule start/end times."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DATA_COORDINATOR, DOMAIN
from .coordinator import MarstekDataUpdateCoordinator, MarstekMultiDeviceCoordinator
from .schedule import get_schedule_store
from .schedule_entities import async_setup_slot_entities_for_device


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up schedule slot time entities."""
    coordinator = hass.data[DOMAIN][entry.entry_id][DATA_COORDINATOR]
    store = get_schedule_store(hass)

    if isinstance(coordinator, MarstekMultiDeviceCoordinator):
        for mac in coordinator.get_device_macs():
            device_coordinator = coordinator.device_coordinators[mac]
            device_data = next(
                (d for d in coordinator.devices if (d.get("ble_mac") or d.get("wifi_mac")) == mac),
                {},
            )
            await async_setup_slot_entities_for_device(
                entry, store, device_coordinator.api, mac, async_add_entities,
                device_model=device_data.get("device"),
            )
    else:
        mac = entry.data.get("ble_mac") or entry.data.get("wifi_mac")
        if mac:
            await async_setup_slot_entities_for_device(
                entry, store, coordinator.api, mac, async_add_entities,
                device_model=entry.data.get("device"),
            )
