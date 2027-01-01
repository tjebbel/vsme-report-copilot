"""Energy and emissions from quantities on a bill: m3, litres, GJ and kWh to MWh and tCO2e.

Plain arithmetic, no model. Factors are the Dutch ones per year from co2emissiefactoren.nl, the list Dutch
companies use for carbon footprints. Scope 1 and 2 take the direct (TTW) value: emissions from
extracting and refining the fuel (WTT) belong to Scope 3, which the Basic Module does not ask for.
Heating values are net calorific values. Other countries and years need their own factors.
"""
from __future__ import annotations

from dataclasses import dataclass

FACTOR_COUNTRY = "Netherlands"
FACTOR_SOURCE = "https://co2emissiefactoren.nl"


@dataclass(frozen=True)
class Carrier:
    key: str
    label: str
    unit: str
    mj_per_unit: float
    kg_co2e_per_unit: float
    scope: int


def _carriers(electricity: float, heat: float) -> tuple[Carrier, ...]:
    """The fuels have had the same factors since 2025; the electricity and heat mix change every year."""
    return (
        Carrier("electricity_kwh", "Electricity", "kWh", 3.6, electricity, 2),  # grid average ("stroom onbekend"): location-based
        Carrier("gas_m3", "Natural gas", "m³", 31.65, 1.779, 1),  # G-gas
        Carrier("diesel_l", "Diesel", "litres", 36.0, 2.462, 1),  # B7
        Carrier("petrol_l", "Petrol", "litres", 31.4, 2.139, 1),  # E10
        Carrier("heat_gj", "District heating", "GJ", 1000.0, heat, 2),  # average of Dutch heat networks
    )


BY_YEAR = {2025: _carriers(electricity=0.220, heat=31.95), 2026: _carriers(electricity=0.200, heat=34.31)}


def factor_year(year: int) -> int:
    """The nearest year with factors; the page says so when that is not the year of the report."""
    return min(BY_YEAR, key=lambda known: abs(known - year))


def carriers(year: int) -> tuple[Carrier, ...]:
    return BY_YEAR[factor_year(year)]


@dataclass(frozen=True)
class Line:
    carrier: Carrier
    quantity: float
    mwh: float
    tco2e: float


@dataclass(frozen=True)
class Result:
    lines: tuple[Line, ...]

    def _sum(self, attribute: str, keep) -> float:
        return round(sum(getattr(line, attribute) for line in self.lines if keep(line.carrier)), 2)

    @property
    def fields(self) -> dict[str, float]:
        """Values for the B3 form. Its fuel field includes heat, as its help text says."""
        return {
            "electricity_mwh": self._sum("mwh", lambda c: c.key == "electricity_kwh"),
            "fuels_mwh": self._sum("mwh", lambda c: c.key != "electricity_kwh"),
            "scope1_tco2e": self._sum("tco2e", lambda c: c.scope == 1),
            "scope2_location_tco2e": self._sum("tco2e", lambda c: c.scope == 2),
        }


def calculate(quantities: dict[str, float], year: int) -> Result:
    """`quantities` maps carrier keys to amounts; carriers that are left out count as zero."""
    unknown = set(quantities) - {c.key for c in carriers(year)}
    if unknown:
        raise ValueError(f"unknown energy carriers: {', '.join(sorted(unknown))}")
    if any(q < 0 for q in quantities.values()):
        raise ValueError("quantities cannot be negative")
    return Result(tuple(
        Line(c, quantities[c.key], quantities[c.key] * c.mj_per_unit / 3600, quantities[c.key] * c.kg_co2e_per_unit / 1000)
        for c in carriers(year) if quantities.get(c.key)
    ))
