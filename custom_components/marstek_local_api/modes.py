"""Operating mode helpers shared by the select platform and services."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import (
    MAX_RETRIES,
    MODE_AI,
    MODE_AUTO,
    MODE_MANUAL,
    MODE_UPS,
    RETRY_DELAY,
)
from .schedule import async_apply_manual_schedule, get_schedule_store

_LOGGER = logging.getLogger(__name__)


def _mode_state_from_config(mode: str, config: dict) -> dict:
    """Extract mode state information from a config payload."""
    state: dict[str, object] = {"mode": mode}

    if mode == MODE_AUTO and "auto_cfg" in config:
        state["auto_cfg"] = dict(config["auto_cfg"])
    elif mode == MODE_AI and "ai_cfg" in config:
        state["ai_cfg"] = dict(config["ai_cfg"])
    elif mode == MODE_UPS and "ups_cfg" in config:
        state["ups_cfg"] = dict(config["ups_cfg"])
    elif mode == MODE_MANUAL and "manual_cfg" in config:
        manual_cfg = config["manual_cfg"]
        if isinstance(manual_cfg, list):
            state["manual_cfg"] = [dict(slot) for slot in manual_cfg]
        else:
            state["manual_cfg"] = dict(manual_cfg)

    return state


async def _activate_manual_mode(
    hass: HomeAssistant,
    api: Any,
    device_mac: str,
    update_cached_mode,
) -> None:
    """Switch to Manual mode by replaying the locally stored schedule.

    The device API cannot read schedules back (they are write-only), so we
    replay the schedule last known to this integration. Without it, ES.SetMode
    would require a manual_cfg anyway and the app-configured schedule would be
    replaced by whatever we send.
    """
    schedule = await get_schedule_store(hass).async_get(device_mac)
    if not schedule:
        raise HomeAssistantError(
            f"No manual schedule known for device {device_mac}. The Marstek API "
            "cannot read schedules from the battery, so switching to Manual mode "
            "would overwrite the schedule configured in the Marstek app. Set the "
            "schedule once with the marstek_local_api.set_manual_schedule (or "
            "set_manual_schedules) service; it is then remembered and replayed "
            "whenever Manual mode is activated. Schedules that exist only in the "
            "app are left untouched."
        )

    last_failed: list[int] = []
    for attempt in range(1, MAX_RETRIES + 1):
        last_failed = await async_apply_manual_schedule(api, schedule)
        if not last_failed:
            update_cached_mode(
                {
                    "mode": MODE_MANUAL,
                    "manual_cfg": [dict(slot) for slot in schedule],
                }
            )
            _LOGGER.info(
                "Successfully activated Manual mode for %s with stored schedule",
                device_mac,
            )
            return

        _LOGGER.warning(
            "Device %s rejected schedule slots %s (attempt %d/%d)",
            device_mac,
            last_failed,
            attempt,
            MAX_RETRIES,
        )
        if attempt < MAX_RETRIES:
            await asyncio.sleep(RETRY_DELAY)

    raise HomeAssistantError(
        f"Failed to apply manual schedule for device {device_mac}; rejected slots: {last_failed}"
    )
