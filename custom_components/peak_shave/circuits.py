"""Virtual breaker/circuit models."""
from __future__ import annotations

from typing import Any, Dict, List


class VirtualCircuit:
    """A monitored breaker that can shed a selected group of devices."""

    def __init__(self, config: Dict[str, Any]) -> None:
        self.circuit_id = str(config.get("id", ""))
        self.name = str(config.get("name", self.circuit_id))
        self.breaker_amps = max(1.0, float(config.get("breaker_amps", 16)))
        self.voltage = max(1.0, float(config.get("voltage", 230)))
        self.phases = max(1, int(config.get("phases", 1)))
        self.sensors: List[str] = list(config.get("sensors", []))
        self.device_ids: List[str] = list(config.get("device_ids", []))
        self.sensor_mode = str(config.get("sensor_mode", "auto"))
        self.current_power_kw = 0.0

    @property
    def limit_kw(self) -> float:
        """Return the breaker rating converted to an active power limit."""
        return self.breaker_amps * self.voltage * self.phases / 1000.0

    def update_power(self, power_kw: float) -> None:
        """Update the measured circuit load."""
        self.current_power_kw = max(0.0, power_kw)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize circuit configuration and live state."""
        return {
            "id": self.circuit_id,
            "name": self.name,
            "breaker_amps": self.breaker_amps,
            "voltage": self.voltage,
            "phases": self.phases,
            "sensors": self.sensors,
            "device_ids": self.device_ids,
            "sensor_mode": self.sensor_mode,
            "current_power_kw": round(self.current_power_kw, 3),
            "limit_kw": round(self.limit_kw, 3),
            "headroom_kw": round(self.limit_kw - self.current_power_kw, 3),
        }
