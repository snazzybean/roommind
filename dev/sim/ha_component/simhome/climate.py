"""Climate entities backed by simulated devices."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback, EntityPlatform

from roommind_sim.devices import SimDevice

from .const import DOMAIN
from .entity import SimEntity
from .number import valve_device_info

_LOGGER = logging.getLogger(__name__)

_ACTIONS = {
    "heating": HVACAction.HEATING,
    "cooling": HVACAction.COOLING,
    "drying": HVACAction.DRYING,
    "fan": HVACAction.FAN,
    "idle": HVACAction.IDLE,
    "off": HVACAction.OFF,
}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    rt = hass.data[DOMAIN]
    own: list[SimClimate] = []
    foreign: dict[str, list[SimClimate]] = {}
    for dev in rt.world.devices.values():
        integration = dev.spec.capabilities.get("integration")
        (foreign.setdefault(str(integration), []) if integration else own).append(SimClimate(rt, dev))
    add(own)
    for integration, entities in foreign.items():
        await _add_as(hass, entry, integration, entities)


async def _add_as(hass: HomeAssistant, entry: ConfigEntry, integration: str, entities: list[SimClimate]) -> None:
    """Register *entities* under another integration's platform name: RoomMind tells some
    integrations apart by the entity registry's ``platform`` (netatmo, #562)."""
    platform = EntityPlatform(
        hass=hass,
        logger=_LOGGER,
        domain="climate",
        platform_name=integration,
        platform=None,
        scan_interval=timedelta(seconds=30),
        entity_namespace=None,
    )
    platform.config_entry = entry
    await platform.async_add_entities(entities)
    entry.async_on_unload(platform.async_reset)


class SimClimate(SimEntity, ClimateEntity):
    def __init__(self, rt: Any, dev: SimDevice) -> None:
        super().__init__(rt, dev.entity_id, dev.spec.name)
        self.dev = dev
        self._attr_hvac_modes = [HVACMode(m) for m in dev.hvac_modes]
        self._attr_target_temperature_step = dev.step_size
        features = ClimateEntityFeature.TARGET_TEMPERATURE
        if dev.range_only:
            features = ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        elif dev.range_setpoint:
            features |= ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        if dev.fan_modes:
            features |= ClimateEntityFeature.FAN_MODE
            self._attr_fan_modes = dev.fan_modes
        if "off" in dev.hvac_modes:
            features |= ClimateEntityFeature.TURN_OFF | ClimateEntityFeature.TURN_ON
        self._attr_supported_features = features
        if dev.spec.valve_numbers() or dev.spec.battery_entity() or dev.spec.capabilities.get("device_model"):
            self._attr_device_info = valve_device_info(dev)

    @callback
    def async_write_ha_state(self) -> None:
        # The first write after (re)adding the entity always goes out
        if self.dev.reports(self.now) or self.hass.states.get(self.entity_id) is None:
            super().async_write_ha_state()

    @property
    def available(self) -> bool:
        return self.dev.state(self.now) != "unavailable"

    @property
    def _attrs(self) -> dict[str, Any]:
        return self.dev.attributes(self.now)

    @property
    def min_temp(self) -> float:
        return self.dev.limits()[0]

    @property
    def max_temp(self) -> float:
        return self.dev.limits()[1]

    @property
    def hvac_mode(self) -> HVACMode | None:
        state = self.dev.state(self.now)
        if state == "unknown":
            return None
        return HVACMode(state) if state in self.dev.hvac_modes else None

    @property
    def hvac_action(self) -> HVACAction | None:
        action = self._attrs.get("hvac_action")
        return _ACTIONS.get(action) if action else None

    @property
    def native_current_temperature(self) -> float | None:
        return self._attrs.get("current_temperature")

    @property
    def native_target_temperature(self) -> float | None:
        return self._attrs.get("temperature")

    @property
    def native_target_temperature_low(self) -> float | None:
        return self._attrs.get("target_temp_low")

    @property
    def native_target_temperature_high(self) -> float | None:
        return self._attrs.get("target_temp_high")

    @property
    def native_temperature_unit(self) -> str:
        return UnitOfTemperature.FAHRENHEIT if self.dev.unit == "F" else UnitOfTemperature.CELSIUS

    # HA before 2026.11 reads the old names; a class providing both makes newer HA use native_*
    temperature_unit = native_temperature_unit
    current_temperature = native_current_temperature
    target_temperature = native_target_temperature
    target_temperature_low = native_target_temperature_low
    target_temperature_high = native_target_temperature_high

    @property
    def fan_mode(self) -> str | None:
        return self._attrs.get("fan_mode")

    def _command(self, service: str, data: dict[str, Any]) -> None:
        result = self.rt.world.device_call(self.entity_id, service, data, self.now)
        self.rt.log_command(self.entity_id, service, data, result.status)
        self.async_write_ha_state()
        if not result.ok:
            if result.invalid:
                raise ServiceValidationError(f"{self.entity_id}: {result.reason}")
            raise HomeAssistantError(f"{self.entity_id}: {result.reason}")

    async def _async_command(self, service: str, data: dict[str, Any]) -> None:
        # device.hang: the call waits until the hang ends and is lost (gateway reconnecting, #567)
        remaining = self.rt.world.hang_remaining(self.entity_id, self.now)
        if remaining > 0:
            self.rt.log_command(self.entity_id, service, data, "no_answer")
            await asyncio.sleep(remaining)
            raise HomeAssistantError(f"{self.entity_id}: no answer")
        self._command(service, data)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self._async_command("set_hvac_mode", {"hvac_mode": str(hvac_mode)})

    async def async_set_temperature(self, **kwargs: Any) -> None:
        data: dict[str, Any] = {}
        for key in (ATTR_TEMPERATURE, "target_temp_low", "target_temp_high", "hvac_mode"):
            if kwargs.get(key) is not None:
                data[key] = str(kwargs[key]) if key == "hvac_mode" else float(kwargs[key])
        await self._async_command("set_temperature", data)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        await self._async_command("set_fan_mode", {"fan_mode": fan_mode})

    async def async_turn_on(self) -> None:
        await self._async_command("turn_on", {})

    async def async_turn_off(self) -> None:
        await self._async_command("turn_off", {})
