"""Persistent mirror of manual-mode schedules.

The Marstek Local API cannot read schedules back from the device: the
``manual_cfg`` slots are write-only and ``ES.GetMode`` only returns the current
mode. Writing ``ES.SetMode`` with ``mode: Manual`` therefore always requires a
schedule, and any schedule not included is lost.

To keep schedules configured in the Marstek app (or previously sent by this
integration) alive across mode switches, we keep the last-known 10-slot
schedule in Home Assistant storage and replay it whenever Manual mode is
activated.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store

from .const import DOMAIN, MAX_RETRIES, MODE_MANUAL, RETRY_DELAY

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = f"{DOMAIN}.manual_schedules"
STORAGE_VERSION = 1

# Fired (with {"mac": <device_mac>}) whenever the stored schedule of a device
# changes, so schedule entities can refresh.
SIGNAL_SCHEDULE_CHANGED = f"{DOMAIN}_schedule_changed"

SLOT_KEYS = ("time_num", "start_time", "end_time", "week_set", "power", "enable")


def normalize_slot(slot: dict[str, Any]) -> dict[str, int | str]:
    """Normalize a schedule slot to the fields the device expects."""
    normalized: dict[str, int | str] = {}
    for key in SLOT_KEYS:
        if key in slot:
            normalized[key] = slot[key]
    normalized.setdefault("enable", 1)
    return normalized


class ManualScheduleStore:
    """Store the last-known manual schedule per device MAC."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the store."""
        self._hass = hass
        self._store = Store[dict[str, list[dict[str, Any]]]](
            hass, STORAGE_VERSION, STORAGE_KEY
        )
        self._data: dict[str, list[dict[str, Any]]] | None = None
        self._load_lock = asyncio.Lock()

    async def _async_get_data(self) -> dict[str, list[dict[str, Any]]]:
        if self._data is None:
            async with self._load_lock:
                if self._data is None:
                    loaded = await self._store.async_load()
                    self._data = loaded if isinstance(loaded, dict) else {}
        return self._data

    async def async_get(self, device_mac: str) -> list[dict[str, Any]] | None:
        """Return the stored schedule for a device, or None if unknown."""
        data = await self._async_get_data()
        slots = data.get(device_mac)
        if not slots:
            return None
        return [dict(slot) for slot in slots]

    def get_cached(self, device_mac: str) -> list[dict[str, Any]] | None:
        """Synchronously return the already-loaded schedule for a device."""
        if self._data is None or device_mac not in self._data:
            return None
        return [dict(slot) for slot in self._data[device_mac]]

    async def async_update(
        self,
        device_mac: str,
        new_slots: list[dict[str, Any]],
        replace: bool = False,
    ) -> list[dict[str, Any]]:
        """Merge (or, with replace=True, overwrite) slots for a device and persist.

        Only slots explicitly configured through the integration are stored:
        the device preserves slots it does not receive, so replaying just the
        known slots never wipes schedules configured in the Marstek app.

        Returns the resulting schedule.
        """
        data = await self._async_get_data()
        if replace or not data.get(device_mac):
            merged: dict[int, dict[str, Any]] = {}
        else:
            merged = {
                int(slot.get("time_num", 0)): dict(slot)
                for slot in data[device_mac]
            }

        for slot in new_slots:
            merged[int(slot["time_num"])] = normalize_slot(slot)

        result: list[dict[str, Any]] = [
            merged[time_num] for time_num in sorted(merged)
        ]

        data[device_mac] = result
        await self._store.async_save(data)
        async_dispatcher_send(self._hass, SIGNAL_SCHEDULE_CHANGED, {"mac": device_mac})
        return result

    async def async_clear(self, device_mac: str) -> None:
        """Forget the stored schedule for a device (after wiping it on the device)."""
        data = await self._async_get_data()
        data[device_mac] = []
        await self._store.async_save(data)
        async_dispatcher_send(self._hass, SIGNAL_SCHEDULE_CHANGED, {"mac": device_mac})


def get_schedule_store(hass: HomeAssistant) -> ManualScheduleStore:
    """Return the shared schedule store for this Home Assistant instance."""
    store = hass.data.get(STORAGE_KEY)
    if store is None:
        store = ManualScheduleStore(hass)
        hass.data[STORAGE_KEY] = store
    return store


# Devices whose firmware silently ignores a batch manual_cfg list (observed on
# Venus A fw151): remember them so we do not pay a command timeout on every
# write before falling back to per-slot calls.
_batch_unsupported: set[str] = set()


async def async_apply_manual_schedule(
    api: Any,
    slots: list[dict[str, Any]],
) -> list[int]:
    """Push a full manual schedule to a device.

    Tries a single ES.SetMode call carrying all slots first (the fast path on
    firmware that accepts a slot list) and falls back to per-slot calls, which
    is what the integration historically used and what Venus A fw151 accepts.

    Returns the list of slot numbers the device rejected.
    """
    if not slots:
        return []

    ordered = sorted(slots, key=lambda slot: int(slot["time_num"]))
    payload = [normalize_slot(slot) for slot in ordered]
    device_key = getattr(api, "host", None) or id(api)

    if device_key not in _batch_unsupported:
        try:
            if await api.set_es_mode({"mode": MODE_MANUAL, "manual_cfg": payload}):
                return []
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Batch manual_cfg write failed, falling back per slot: %s", err)
        _batch_unsupported.add(device_key)

    failed: list[int] = []
    pending = list(enumerate(payload))
    # The device is known to drop UDP packets entirely for stretches of time,
    # so retry rejected/unanswered slots instead of failing the whole write.
    for attempt in range(1, MAX_RETRIES + 1):
        still_pending = []
        for _, slot in pending:
            try:
                accepted = await api.set_es_mode(
                    {"mode": MODE_MANUAL, "manual_cfg": slot}
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning(
                    "Error setting schedule slot %s (attempt %d/%d): %s",
                    slot.get("time_num"),
                    attempt,
                    MAX_RETRIES,
                    err,
                )
                accepted = False
            if not accepted:
                still_pending.append(slot)
            await asyncio.sleep(0.3)
        pending = still_pending
        if not pending:
            return []
        if attempt < MAX_RETRIES:
            await asyncio.sleep(RETRY_DELAY)

    return [int(slot["time_num"]) for slot in pending]
