"""Generic climate platform for MS Smart Home Integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from ._entity import MsSmartHomeEntity, async_register_platform


class MsSmartHomeClimate(MsSmartHomeEntity, ClimateEntity):
    """Climate entity (AC / heater) backed by a ProviderCoordinator control spec."""

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS

    @property
    def supported_features(self) -> ClimateEntityFeature:
        spec = self._spec
        meta = spec.meta if spec else {}
        feats = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )
        if meta.get("fan_modes"):
            feats |= ClimateEntityFeature.FAN_MODE
        if meta.get("swing_modes"):
            feats |= ClimateEntityFeature.SWING_MODE
        if meta.get("preset_modes"):
            feats |= ClimateEntityFeature.PRESET_MODE
        return feats

    @property
    def hvac_modes(self) -> list[HVACMode]:
        spec = self._spec
        raw = spec.meta.get("hvac_modes") if spec else None
        if not raw:
            return [HVACMode.OFF, HVACMode.COOL, HVACMode.AUTO]
        out: list[HVACMode] = []
        for item in raw:
            try:
                out.append(HVACMode(item))
            except ValueError:
                continue
        return out or [HVACMode.OFF, HVACMode.AUTO]

    @property
    def hvac_mode(self) -> HVACMode:
        spec = self._spec
        raw = str(spec.value or "off").lower() if spec else "off"
        try:
            mode = HVACMode(raw)
        except ValueError:
            mode = HVACMode.OFF
        return mode

    @property
    def native_current_temperature(self) -> float | None:
        spec = self._spec
        val = spec.meta.get("current_temperature") if spec else None
        return float(val) if val is not None else None

    @property
    def native_target_temperature(self) -> float | None:
        spec = self._spec
        val = spec.meta.get("target_temperature") if spec else None
        return float(val) if val is not None else None

    @property
    def min_temp(self) -> float:
        spec = self._spec
        return float(spec.min_value) if spec and spec.min_value is not None else 16.0

    @property
    def max_temp(self) -> float:
        spec = self._spec
        return float(spec.max_value) if spec and spec.max_value is not None else 30.0

    @property
    def target_temperature_step(self) -> float:
        spec = self._spec
        return float(spec.step) if spec and spec.step is not None else 1.0

    @property
    def fan_modes(self) -> list[str] | None:
        spec = self._spec
        return list(spec.meta["fan_modes"]) if spec and spec.meta.get("fan_modes") else None

    @property
    def fan_mode(self) -> str | None:
        spec = self._spec
        return spec.meta.get("fan_mode") if spec else None

    @property
    def swing_modes(self) -> list[str] | None:
        spec = self._spec
        return list(spec.meta["swing_modes"]) if spec and spec.meta.get("swing_modes") else None

    @property
    def swing_mode(self) -> str | None:
        spec = self._spec
        return spec.meta.get("swing_mode") if spec else None

    @property
    def preset_modes(self) -> list[str] | None:
        spec = self._spec
        return list(spec.meta["preset_modes"]) if spec and spec.meta.get("preset_modes") else None

    @property
    def preset_mode(self) -> str | None:
        spec = self._spec
        return spec.meta.get("preset_mode") if spec else None

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self.coordinator.async_send_command(
            self._device_id, self._control_key, {"hvac_mode": hvac_mode.value}
        )
        await self.coordinator.async_request_refresh()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if ATTR_TEMPERATURE in kwargs:
            await self.coordinator.async_send_command(
                self._device_id,
                self._control_key,
                {"temperature": float(kwargs[ATTR_TEMPERATURE])},
            )
            await self.coordinator.async_request_refresh()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        await self.coordinator.async_send_command(
            self._device_id, self._control_key, {"fan_mode": fan_mode}
        )
        await self.coordinator.async_request_refresh()

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        await self.coordinator.async_send_command(
            self._device_id, self._control_key, {"swing_mode": swing_mode}
        )
        await self.coordinator.async_request_refresh()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self.coordinator.async_send_command(
            self._device_id, self._control_key, {"preset_mode": preset_mode}
        )
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self) -> None:
        modes = [m for m in self.hvac_modes if m != HVACMode.OFF]
        target = HVACMode.COOL if HVACMode.COOL in modes else (modes[0] if modes else HVACMode.AUTO)
        await self.async_set_hvac_mode(target)

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_register_platform(hass, entry, async_add_entities, "climate", MsSmartHomeClimate)
