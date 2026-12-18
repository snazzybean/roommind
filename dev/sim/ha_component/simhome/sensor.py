"""Temperature, humidity and power sensors (rooms and outdoor)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import LIGHT_LUX, PERCENTAGE, UnitOfIrradiance, UnitOfPower, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from roommind_sim.sensors import SimSensor

from .const import DOMAIN
from .entity import SimEntity
from .number import valve_device_info


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    rt = hass.data[DOMAIN]
    add([SimSensorEntity(rt, s) for s in rt.world.sensors.values()])
    add([SimBatteryEntity(rt, rt.world.devices[dev], eid) for eid, dev in rt.world.batteries.items()])


class SimSensorEntity(SimEntity, SensorEntity):
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, rt: Any, sensor: SimSensor) -> None:
        super().__init__(rt, sensor.entity_id, sensor.spec.name)
        self.sensor = sensor
        unit = sensor.spec.params.get("unit")
        if sensor.spec.kind == "solar" and unit == "lx":
            self._attr_device_class = SensorDeviceClass.ILLUMINANCE
            self._attr_native_unit_of_measurement = LIGHT_LUX
        elif sensor.spec.kind == "solar" and unit == "pct":
            self._attr_native_unit_of_measurement = PERCENTAGE
        elif sensor.spec.kind == "solar":
            self._attr_device_class = SensorDeviceClass.IRRADIANCE
            self._attr_native_unit_of_measurement = UnitOfIrradiance.WATTS_PER_SQUARE_METER
        elif sensor.spec.kind.endswith("humidity"):
            self._attr_device_class = SensorDeviceClass.HUMIDITY
            self._attr_native_unit_of_measurement = PERCENTAGE
        elif sensor.spec.kind == "power":
            self._attr_device_class = SensorDeviceClass.POWER
            self._attr_native_unit_of_measurement = UnitOfPower.WATT
        else:
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
            self._attr_suggested_display_precision = 1

    @property
    def available(self) -> bool:
        return self.rt.world.is_available(self.entity_id, self.now)

    @property
    def native_value(self) -> float | None:
        return self.sensor.value


class SimBatteryEntity(SimEntity, SensorEntity):
    """Battery of a climate device in % (``battery_pct``, #229), on the device like Zigbee2MQTT's."""

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, rt: Any, dev: Any, entity_id: str) -> None:
        super().__init__(rt, entity_id, f"{dev.spec.name} battery")
        self.dev = dev
        self._attr_device_info = valve_device_info(dev)

    @property
    def available(self) -> bool:
        return self.rt.world.is_available(self.entity_id, self.now)

    @property
    def native_value(self) -> float | None:
        value = self.dev.spec.params.get("battery_pct")
        return None if value is None else round(float(value))
