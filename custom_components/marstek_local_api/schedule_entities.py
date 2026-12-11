"""Per-slot schedule entities: edit manual mode schedules from the UI.

Each schedule slot known to the mirror is exposed as a switch (enabled),
two time entities (start/end), a number (power, W) and a select (days).
Changing any of them writes the slot to the mirror (persisted in HA
storage, so it survives restarts) and pushes the full schedule to the
device. Entities are created dynamically as slots appear in the mirror.

Note: the Marstek API only accepts schedule writes together with a mode,
so editing a schedule also activates Manual mode. This matches the
behaviour of the set_manual_schedule service.
"""
from __future__ import annotations

import logging
from datetime import time as Time
from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.time import TimeEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, MODE_MANUAL
from .schedule import (
    SIGNAL_SCHEDULE_CHANGED,
    ManualScheduleStore,
    async_apply_manual_schedule,
    format_failed_slots,
)

_LOGGER = logging.getLogger(__name__)

DAY_PRESETS: dict[str, int] = {
    "Every day": 127,
    "Weekdays": 63,
    "Weekend": 96,
    "None": 0,
}
DAY_PRESET_CUSTOM = "Custom"
DAY_OPTIONS = [*DAY_PRESETS.keys(), DAY_PRESET_CUSTOM]

POWER_MIN = -10000
POWER_MAX = 10000
POWER_STEP = 50

# Verified device power limits; the device rejects out-of-limit schedule
# power values with "Invalid params" (Venus A fw151, tested).
DEVICE_POWER_LIMITS: dict[str, int] = {
    "venus a": 1200,
}


def power_limit_for_model(device_model: str | None) -> int:
    """Return the schedule power limit (W) for a device model."""
    if device_model:
        base = device_model.lower().replace(" ", "")
        for model_key, limit in DEVICE_POWER_LIMITS.items():
            if model_key.replace(" ", "") in base:
                return limit
    return POWER_MAX


def _week_set_to_preset(week_set: int) -> str:
    for preset, mask in DAY_PRESETS.items():
        if mask == week_set:
            return preset
    return DAY_PRESET_CUSTOM


def _parse_hhmm(value: Any) -> Time | None:
    try:
        parts = str(value).split(":")
        return Time(int(parts[0]), int(parts[1]))
    except (TypeError, ValueError, IndexError):
        return None


class _ScheduleSlotEntity(Entity):
    """Base class for per-slot schedule entities."""

    _attr_has_entity_name = True

    def __init__(
        self,
        store: ManualScheduleStore,
        api: Any,
        device_mac: str,
        slot_num: int,
        entity_kind: str,
        device_model: str | None = None,
    ) -> None:
        """Initialize the slot entity."""
        super().__init__()
        self._store = store
        self._api = api
        self._device_mac = device_mac
        self._device_model = device_model
        self._slot_num = slot_num
        self._attr_unique_id = f"{device_mac}_schedule_slot_{slot_num}_{entity_kind}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, device_mac)})

    @property
    def available(self) -> bool:
        """The entity is available while the slot exists in the mirror."""
        return self._get_slot() is not None

    def _get_slot(self) -> dict[str, Any] | None:
        """Read this slot from the cached store data."""
        for slot in self._store.get_cached(self._device_mac) or []:
            if int(slot.get("time_num", -1)) == self._slot_num:
                return slot
        return None

    def _default_slot(self) -> dict[str, Any]:
        return {
            "time_num": self._slot_num,
            "start_time": "00:00",
            "end_time": "00:00",
            "week_set": 127,
            "power": 0,
            "enable": 0,
        }

    async def _async_write_slot(self, updates: dict[str, Any]) -> None:
        """Merge updates into the slot, persist and push it to the device.

        Only this slot is written: the device preserves slots it does not
        receive, so a single-slot write cannot disturb the others.
        """
        slot = dict(self._get_slot() or self._default_slot())
        slot.update(updates)
        await self._store.async_update(self._device_mac, [slot])
        failed = await async_apply_manual_schedule(
            self._api, [slot], getattr(self, "_device_model", None)
        )
        if failed:
            raise HomeAssistantError(
                f"Device rejected schedule slot {self._slot_num}: "
                f"{format_failed_slots(failed)}"
            )
        _LOGGER.info(
            "Updated schedule slot %d for %s via entity (mode switched to %s)",
            self._slot_num,
            self._device_mac,
            MODE_MANUAL,
        )

    async def async_added_to_hass(self) -> None:
        """Refresh when the store changes."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_SCHEDULE_CHANGED,
                self._handle_schedule_changed,
            )
        )

    @callback
    def _handle_schedule_changed(self, payload: dict) -> None:
        if payload.get("mac") == self._device_mac:
            self.async_write_ha_state()


class ScheduleSlotSwitchEntity(_ScheduleSlotEntity, SwitchEntity):
    """Enable/disable a schedule slot."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the switch."""
        super().__init__(*args, **kwargs)
        self._attr_name = f"Schedule slot {self._slot_num}"

    @property
    def is_on(self) -> bool | None:
        slot = self._get_slot()
        if slot is None:
            return None
        return bool(slot.get("enable", 0))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_write_slot({"enable": 1})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_write_slot({"enable": 0})


class ScheduleSlotTimeEntity(_ScheduleSlotEntity, TimeEntity):
    """Start or end time of a schedule slot."""

    def __init__(self, *args: Any, field: str, **kwargs: Any) -> None:
        """Initialize the time entity."""
        super().__init__(*args, **kwargs)
        self._field = field
        self._attr_name = f"Schedule slot {self._slot_num} {field.replace('_', ' ')}"

    @property
    def native_value(self) -> Time | None:
        slot = self._get_slot()
        if slot is None:
            return None
        return _parse_hhmm(slot.get(self._field))

    async def async_set_value(self, value: Time) -> None:
        await self._async_write_slot({self._field: value.strftime("%H:%M")})


class ScheduleSlotPowerEntity(_ScheduleSlotEntity, NumberEntity):
    """Power of a schedule slot (negative = charge, positive = discharge)."""

    _attr_mode = NumberMode.BOX
    _attr_native_step = POWER_STEP
    _attr_native_unit_of_measurement = "W"

    def __init__(self, *args: Any, power_limit: int = POWER_MAX, **kwargs: Any) -> None:
        """Initialize the number entity."""
        super().__init__(*args, **kwargs)
        self._attr_name = f"Schedule slot {self._slot_num} power"
        self._attr_native_min_value = -power_limit
        self._attr_native_max_value = power_limit

    @property
    def native_value(self) -> float | None:
        slot = self._get_slot()
        if slot is None:
            return None
        try:
            return float(slot.get("power", 0))
        except (TypeError, ValueError):
            return None

    async def async_set_native_value(self, value: float) -> None:
        await self._async_write_slot({"power": int(value)})


class ScheduleSlotDaysEntity(_ScheduleSlotEntity, SelectEntity):
    """Days of the week a schedule slot is active."""

    _attr_options = DAY_OPTIONS

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the days select."""
        super().__init__(*args, **kwargs)
        self._attr_name = f"Schedule slot {self._slot_num} days"

    @property
    def current_option(self) -> str | None:
        slot = self._get_slot()
        if slot is None:
            return None
        return _week_set_to_preset(int(slot.get("week_set", 0)))

    async def async_select_option(self, option: str) -> None:
        if option not in DAY_PRESETS:
            raise HomeAssistantError(
                "Custom day combinations are not supported in the UI; use the "
                "marstek_local_api.set_manual_schedule service with a 'days' list"
            )
        await self._async_write_slot({"week_set": DAY_PRESETS[option]})


def _build_slot_entities(
    store: ManualScheduleStore,
    api: Any,
    device_mac: str,
    slot_nums: list[int],
    power_limit: int = POWER_MAX,
    device_model: str | None = None,
) -> list[Entity]:
    """Create all entities for the given slot numbers."""
    entities: list[Entity] = []
    for slot_num in slot_nums:
        base = (store, api, device_mac, slot_num)
        entities.extend(
            [
                ScheduleSlotSwitchEntity(*base, "enable", device_model=device_model),
                ScheduleSlotTimeEntity(*base, "start", field="start_time", device_model=device_model),
                ScheduleSlotTimeEntity(*base, "end", field="end_time", device_model=device_model),
                ScheduleSlotPowerEntity(*base, "power", power_limit=power_limit, device_model=device_model),
                ScheduleSlotDaysEntity(*base, "days", device_model=device_model),
            ]
        )
    return entities


async def async_setup_slot_entities_for_device(
    entry: ConfigEntry,
    store: ManualScheduleStore,
    api: Any,
    device_mac: str,
    async_add_entities,
    device_model: str | None = None,
) -> None:
    """Create entities for existing slots and add new ones as they appear."""

    power_limit = power_limit_for_model(device_model)
    created: set[int] = set()

    def _existing_slot_nums() -> list[int]:
        return sorted(
            {
                int(slot["time_num"])
                for slot in (store.get_cached(device_mac) or [])
                if str(slot.get("time_num", "")).lstrip("-").isdigit()
            }
        )

    def _add_new() -> None:
        new_nums = [num for num in _existing_slot_nums() if num not in created]
        if new_nums:
            created.update(new_nums)
            async_add_entities(
                _build_slot_entities(
                    store, api, device_mac, new_nums, power_limit, device_model
                )
            )

    @callback
    def _handle_schedule_changed(payload: dict) -> None:
        if payload.get("mac") == device_mac:
            _add_new()

    entry.async_on_unload(
        async_dispatcher_connect(
            entry.hass, SIGNAL_SCHEDULE_CHANGED, _handle_schedule_changed
        )
    )

    # Force-load the persisted store so entities for known slots are
    # created immediately, including after an HA restart.
    await store.async_get(device_mac)
    _add_new()
