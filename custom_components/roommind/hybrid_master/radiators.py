"""Radiators per TRV and what they mean for the supply temperature (fork extension).

The owner may enter, per radiator valve, the radiator's type and size. That is optional: the
energy-saving insights (insights.py) work without it, but with it they can say how much
lower the water could be with a bigger radiator.

Physics (EN 442): a radiator's rated output Φ50 is given at a mean water temperature 50 K above
the room (75/65/20 °C). At another difference ΔT the output is ``Φ50 · (ΔT/50)^n``, with n about
1.3 for panel radiators, 1.4 for convectors and 1.1 for floor heating.

Typical Φ50 per metre at 600 mm height (panel radiators, brands differ about 10 %; derived from
a Henrad datasheet with n = 1.3): type 11 ≈ 920 W, 21 ≈ 1 210 W, 22 ≈ 1 540 W, 33 ≈ 2 160 W.
Other heights scale by about (H/600)^0.85.

Pure logic, no Home Assistant imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

RadiatorType = Literal["11", "21", "22", "33", "convector", "floor"]
RADIATOR_TYPES: tuple[str, ...] = ("11", "21", "22", "33", "convector", "floor")
PANEL_TYPES = ("11", "21", "22", "33")
# Φ50 in W per metre of length at 600 mm height.
W_PER_M_600: dict[str, float] = {"11": 920.0, "21": 1210.0, "22": 1540.0, "33": 2160.0}
EXPONENT: dict[str, float] = {"convector": 1.4, "floor": 1.1}
DEFAULT_EXPONENT = 1.3
HEIGHTS_MM = (300, 400, 500, 600, 700, 900)
MAX_RADIATORS = 60


@dataclass
class RadiatorConfig:
    """One radiator, keyed by the TRV (climate entity) on it."""

    entity_id: str
    type: str
    length_cm: int | None = None
    height_mm: int | None = None
    # Rated output at 75/65/20 °C from the datasheet; overrides type and size.
    rated_w: int | None = None

    @classmethod
    def from_dict(cls, raw: Any) -> RadiatorConfig | None:
        if not isinstance(raw, dict) or not raw.get("entity_id") or raw.get("type") not in RADIATOR_TYPES:
            return None

        def whole(key: str) -> int | None:
            value = raw.get(key)
            return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None

        return cls(
            entity_id=str(raw["entity_id"]),
            type=str(raw["type"]),
            length_cm=whole("length_cm"),
            height_mm=whole("height_mm"),
            rated_w=whole("rated_w"),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "type": self.type,
            "length_cm": self.length_cm,
            "height_mm": self.height_mm,
            "rated_w": self.rated_w,
        }


def exponent(rad_type: str | None) -> float:
    return EXPONENT.get(rad_type or "", DEFAULT_EXPONENT)


def rated_output_w(rad: RadiatorConfig) -> float | None:
    """Φ50 in W: the datasheet value, or estimated from type, length and height."""
    if rad.rated_w:
        return float(rad.rated_w)
    per_m = W_PER_M_600.get(rad.type)
    if per_m is None or not rad.length_cm:
        return None
    height = rad.height_mm or 600
    return float(round(per_m * rad.length_cm / 100 * (height / 600) ** 0.85))


def output_w(phi50: float, mean_water: float, room: float, n: float = DEFAULT_EXPONENT) -> float:
    """Output at a mean water temperature; 0 when the water is not warmer than the room."""
    delta = mean_water - room
    return float(phi50 * (delta / 50) ** n) if delta > 0 else 0.0


def mean_water_for(ratio: float, mean_water_now: float, room: float, n: float = DEFAULT_EXPONENT) -> float:
    """Mean water temperature that gives ``ratio`` times the output it gives at ``mean_water_now``."""
    delta_now = mean_water_now - room
    if delta_now <= 0 or ratio <= 0:
        return mean_water_now
    return float(room + delta_now * ratio ** (1 / n))


def upgrade_for(rad: RadiatorConfig) -> str | None:
    """The next larger panel type with the same size, or None (already 33, not a panel)."""
    if rad.type not in PANEL_TYPES or rad.type == "33":
        return None
    return {"11": "21", "21": "22", "22": "33"}[rad.type]
