"""Select platform for Marstek Local API - operating mode dropdown."""
from __future__ import annotations

import asyncio
import logging

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.const import Platform

from .button import _activate_manual_mode, _mode_state_from_config
from .const import (
    DATA_COORDINATOR,
    DOMAIN,
    MAX_RETRIES,
    MODE_AI,
    MODE_AUTO,
    MODE_MANUAL,
    MODE_PASSIVE,
    MODE_UPS,
    OPERATING_MODES,
    RETRY_DELAY,
)
from .coordinator import MarstekDataUpdateCoordinator, MarstekMultiDeviceCoordinator

_LOGGER = logging.getLogger(__name__)

# Passive mode chosen from the dropdown acts as a battery "disable": hold 0 W
# for a full day instead of the old 5-minute countdown, after which the device
# falls back to Auto. Custom power/duration is available via the
# set_passive_mode service.
PASSIVE_DEFAULT_POWER = 0
PASSIVE_DEFAULT_DURATION = 86400


def _build_mode_config(mode: str) -> dict:
    """Build the ES.SetMode config for a simple mode (not Manual)."""
    if mode == MODE_AUTO:
        return {"mode": MODE_AUTO, "auto_cfg": {"enable": 1}}
    if mode == MODE_AI:
        return {"mode": MODE_AI, "ai_cfg": {"enable": 1}}
    if mode == MODE_UPS:
        return {"mode": MODE_UPS, "ups_cfg": {"enable": 1}}
    if mode == MODE_PASSIVE:
        return {
            "mode": MODE_PASSIVE,
            "passive_cfg": {
                "power": PASSIVE_DEFAULT_POWER,
                "cd_time": PASSIVE_DEFAULT_DURATION,
            },
        }
    return {}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Marstek select based on a config entry."""
    coordinator = hass.data[DOMAIN][entry.entry_id][DATA_COORDINATOR]

    entities = []

    if isinstance(coordinator, MarstekMultiDeviceCoordinator):
        for mac in coordinator.get_device_macs():
            device_coordinator = coordinator.device_coordinators[mac]
            device_data = next(
                d for d in coordinator.devices if (d.get("ble_mac") or d.get("wifi_mac")) == mac
            )
            entities.append(
                MarstekMultiDeviceOperatingModeSelect(
                    coordinator=coordinator,
                    device_coordinator=device_coordinator,
                    device_mac=mac,
                    device_data=device_data,
                )
            )
    else:
        entities.append(MarstekOperatingModeSelect(coordinator, entry))

    async_add_entities(entities)


class _ModeSelectBase:
    """Shared mode-switching logic for the operating mode select."""

    async def _async_select_mode(self, option: str) -> None:
        """Apply the selected operating mode on this select's device."""
        if option not in OPERATING_MODES:
            _LOGGER.error("Invalid operating mode: %s", option)
            return

        if option == MODE_MANUAL:
            # Replays the stored schedule (refuses when none is known, so the
            # app-configured schedule is never wiped).
            await _activate_manual_mode(
                self.coordinator.hass,
                self._mode_api(),
                self._mode_mac(),
                self._update_cached_mode,
            )
            await self._refresh_mode_data()
            return

        config = _build_mode_config(option)
        last_error: str | None = None

        try:
            for attempt in range(1, MAX_RETRIES + 1):
                try:
                    if await self._mode_api().set_es_mode(config):
                        self._update_cached_mode(config)
                        _LOGGER.info("Successfully set operating mode to %s", option)
                        return
                    last_error = "device rejected mode change"
                    _LOGGER.warning(
                        "Device rejected mode change to %s (attempt %d/%d)",
                        option,
                        attempt,
                        MAX_RETRIES,
                    )
                except Exception as err:
                    last_error = str(err)
                    _LOGGER.error(
                        "Error setting mode to %s (attempt %d/%d): %s",
                        option,
                        attempt,
                        MAX_RETRIES,
                        err,
                    )
                if attempt < MAX_RETRIES:
                    await asyncio.sleep(RETRY_DELAY)
        finally:
            await self._refresh_mode_data()

        message = f"Failed to set operating mode to {option}"
        if last_error:
            message = f"{message}: {last_error}"
        raise HomeAssistantError(message)

    def _update_cached_mode(self, config: dict) -> None:
        """Update cached data so the operating mode sensor reflects the change immediately."""
        raise NotImplementedError

    def _mode_api(self):
        raise NotImplementedError

    def _mode_mac(self) -> str:
        raise NotImplementedError


class MarstekOperatingModeSelect(_ModeSelectBase, CoordinatorEntity, SelectEntity):
    """Representation of the Marstek operating mode select (single device)."""

    _attr_options = OPERATING_MODES

    def __init__(
        self,
        coordinator: MarstekDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the select."""
        super().__init__(coordinator)
        self._attr_has_entity_name = True
        device_mac = entry.data.get("ble_mac") or entry.data.get("wifi_mac")
        self._device_mac = device_mac
        self._attr_unique_id = f"{device_mac}_operating_mode_select"
        self._attr_name = "Operating mode"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_mac)},
            name=f"Marstek {entry.data['device']}",
            manufacturer="Marstek",
            model=entry.data["device"],
            sw_version=str(entry.data.get("firmware", "Unknown")),
        )

    def _mode_api(self):
        return self.coordinator.api

    def _mode_mac(self) -> str:
        return self._device_mac

    @property
    def current_option(self) -> str | None:
        """Return the current operating mode."""
        mode_data = self.coordinator.data.get("mode", {}) if self.coordinator.data else {}
        return mode_data.get("mode")

    @property
    def available(self) -> bool:
        """Keep the entity available if we have any data at all."""
        return self.coordinator.data is not None and len(self.coordinator.data) > 0

    async def async_select_option(self, option: str) -> None:
        """Change the operating mode."""
        await self._async_select_mode(option)

    async def _refresh_mode_data(self) -> None:
        """Force a coordinator refresh so entities reflect the latest state."""
        try:
            await self.coordinator.async_refresh()
        except Exception as err:
            _LOGGER.warning("Failed to refresh data after mode change: %s", err)

    def _update_cached_mode(self, config: dict) -> None:
        current = self.coordinator.data or {}
        updated = dict(current)
        mode_state = _mode_state_from_config(config.get("mode", ""), config)
        updated["mode"] = {**(current.get("mode") or {}), **mode_state}
        self.coordinator.async_set_updated_data(updated)


class MarstekMultiDeviceOperatingModeSelect(
    _ModeSelectBase, CoordinatorEntity, SelectEntity
):
    """Representation of the Marstek operating mode select in multi-device mode."""

    _attr_options = OPERATING_MODES

    def __init__(
        self,
        coordinator: MarstekMultiDeviceCoordinator,
        device_coordinator: MarstekDataUpdateCoordinator,
        device_mac: str,
        device_data: dict,
    ) -> None:
        """Initialize the select."""
        super().__init__(coordinator)
        self.device_coordinator = device_coordinator
        self.device_mac = device_mac
        self._attr_has_entity_name = True
        self._attr_unique_id = f"{device_mac}_operating_mode_select"
        self._attr_name = "Operating mode"

        mac_suffix = device_mac.replace(":", "")[-4:]

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_mac)},
            name=f"Marstek {device_data.get('device', 'Device')} {mac_suffix}",
            manufacturer="Marstek",
            model=device_data.get("device", "Unknown"),
            sw_version=str(device_data.get("firmware", "Unknown")),
        )

    def _mode_api(self):
        return self.device_coordinator.api

    def _mode_mac(self) -> str:
        return self.device_mac

    @property
    def current_option(self) -> str | None:
        """Return the current operating mode."""
        device_data = self.coordinator.get_device_data(self.device_mac) or {}
        mode_data = device_data.get("mode", {})
        return mode_data.get("mode")

    @property
    def available(self) -> bool:
        """Keep the entity available if the device has any data at all."""
        device_data = self.coordinator.get_device_data(self.device_mac)
        return device_data is not None and len(device_data) > 0

    async def async_select_option(self, option: str) -> None:
        """Change the operating mode."""
        await self._async_select_mode(option)

    async def _refresh_mode_data(self) -> None:
        """Refresh device and aggregate coordinators after a mode change."""
        try:
            await self.device_coordinator.async_refresh()
        except Exception as err:
            _LOGGER.warning(
                "Failed to refresh device %s data after mode change: %s",
                self.device_mac,
                err,
            )
        try:
            await self.coordinator.async_refresh()
        except Exception as err:
            _LOGGER.warning(
                "Failed to refresh aggregate data after mode change for %s: %s",
                self.device_mac,
                err,
            )

    def _update_cached_mode(self, config: dict) -> None:
        current_device = self.device_coordinator.data or {}
        updated_device = dict(current_device)
        mode_state = _mode_state_from_config(config.get("mode", ""), config)
        updated_device["mode"] = {**(current_device.get("mode") or {}), **mode_state}
        self.device_coordinator.async_set_updated_data(updated_device)

        current_system = self.coordinator.data or {}
        devices = dict(current_system.get("devices") or {})
        devices[self.device_mac] = updated_device
        updated_system = dict(current_system)
        updated_system["devices"] = devices
        self.coordinator.async_set_updated_data(updated_system)
