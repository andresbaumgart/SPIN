"""
# Model: Service-driven Product Stock Inventory (SPIN)
# Author: André Baumgart (BOKU/SEC), andre.baumgart@boku.ac.at
# File: Mobility infrastructure and private parking

Infrastructure: each type grows with the vehicle-km of the modes using it (relative to the base year) and is
never demolished (running maximum). Fuelling stations follow the fossil + hybrid road fleet, down to a minimum
share of the base year and only as far as charging stations replace them. Charging stations: the base-year network
first, then the fuelling-station area per base-year fossil + hybrid vehicle for each electric road vehicle.
'Road Network Growth' scales the yearly change of all road infrastructure (0 = no new roads from the End Year on).

Private parking built with new buildings (Stellplatzverpflichtung, data_parking_requirements.xlsx): Wiener
Garagengesetz 2008 for 'Urban centre (large)', NÖ BTV 2014 elsewhere:
  spaces = new floor area (unbuilt land and densification) x spaces per m2 x Parking Requirement Factor
  area   = spaces x (underground share x m2 per underground space + (1 - share) x m2 per surface space)
Stock 0 in the base year (existing private parking not included); independent of the number of cars.
"""

from __future__ import annotations
from dataclasses import dataclass
import pandas as pd
from .config import ModelError, Settings
from .data import read_sheet
from .mappings import INFRA_FUEL_LINK, INFRA_TO_TRAFFIC, PARKING_TO_MISO, ROAD_NETWORK, STATION_VEHICLES
from .scenarios import MobilityParams

#%% Infrastructure

def project_infrastructure(base: pd.DataFrame, vkm: dict, by_fuel: pd.DataFrame, base_year=2024,
                           end_year=2100, station_floor=0.3, params=None) -> pd.DataFrame:
    years = list(range(base_year, end_year + 1))
    road = by_fuel[by_fuel['Type_lv2'].isin(STATION_VEHICLES)] if len(by_fuel) else by_fuel
    fleet = road.groupby(['Fuel_type', 'Year'])['Value'].sum() if len(road) else pd.Series(dtype=float)
    base = base.groupby('Type_lv2', as_index=False)['Value'].sum()
    area = dict(zip(base['Type_lv2'], base['Value']))

    def fuel_fleet(itype):
        return sum(fleet.get(f, pd.Series(0.0, index=years)).reindex(years, fill_value=0)
                   for f in INFRA_FUEL_LINK[itype]) if len(fleet) else pd.Series(0.0, index=years)

    # charging stations: base-year network first, then the area per vehicle of base-year fuelling stations
    gas0, charge0 = area.get('gas_station_building', 0.0), area.get('charging_station', 0.0)
    fossil = fuel_fleet('gas_station_building')
    per_vehicle = gas0 / fossil[base_year] if fossil[base_year] > 0 else 0.0
    charging = (fuel_fleet('charging_station') * per_vehicle).clip(lower=charge0).cummax()
    rows = []
    for _, b in base.iterrows():
        itype, base_value = b['Type_lv2'], b['Value']
        modes = [m for m in INFRA_TO_TRAFFIC.get(itype, []) if m in vkm]
        if not modes:
            continue
        driver = sum(vkm[m].reindex(years) for m in modes)
        values = (base_value * driver / driver[base_year]).cummax()

        fuels = INFRA_FUEL_LINK.get(itype)
        if fuels and len(fleet):
            vehicles = sum(fleet.get(f, pd.Series(0.0, index=years)).reindex(years, fill_value=0) for f in fuels)
            if itype == 'gas_station_building' and vehicles[base_year] > 0:
                values = (base_value * vehicles / vehicles[base_year]).clip(lower=base_value * station_floor)
                values = values.clip(lower=(gas0 + charge0 - charging).clip(lower=0))
            elif itype == 'charging_station':
                values = charging
        if params is not None and params.road_growth and itype in ROAD_NETWORK:
            growth = values.diff().fillna(0) * [params.road_growth_factor(y) for y in values.index]
            values = base_value + growth.cumsum()
        rows += [{'Type_lv2': itype, 'Year': y, 'Value': v, 'Driver': '+'.join(modes)} for y, v in values.items()]
    return pd.DataFrame(rows)

#%% Private parking

@dataclass
class ParkingInputs:
    rules: pd.DataFrame     # Rule, Region_lv2, Type_lv2, Parameter, Value
    underground: pd.DataFrame   # Region_lv2, Type_lv2, Value
    area: dict              # Parking_type -> m2 per space

def load_parking_inputs(s: Settings) -> ParkingInputs:
    s.require('parking')
    d = read_sheet(s.input_path('parking'), ['Rule', 'Region_lv2', 'Type_lv2', 'Parking_type'])
    d['Value'] = d['Value'].astype(float)
    rules = d[d['Parameter'].isin(['Parking spaces per 100 m2', 'Parking spaces per dwelling'])]
    ug = d[d['Parameter'] == 'Underground share'][['Region_lv2', 'Type_lv2', 'Value']]
    area = dict(zip(d.loc[d['Parameter'] == 'Area per parking space', 'Parking_type'],
                    d.loc[d['Parameter'] == 'Area per parking space', 'Value']))
    missing = [t for t in PARKING_TO_MISO if t not in area]
    if missing:
        raise ModelError(f"data_parking_requirements.xlsx: no 'Area per parking space' for {missing}")
    return ParkingInputs(rules, ug, area)

def _lookup(table: pd.DataFrame, region, btype):
    """Value of the most specific row (region and type, 'All' as fallback)."""
    for r, t in ((region, btype), (region, 'All'), ('All', btype), ('All', 'All')):
        hit = table[(table['Region_lv2'] == r) & (table['Type_lv2'] == t)]
        if len(hit):
            return hit.iloc[0]
    return None

def project_parking(additions: pd.DataFrame, households: pd.DataFrame, p: MobilityParams, c: ParkingInputs,
                    base_year: int) -> pd.DataFrame:
    """Private parking built with new buildings: Year, Parking_type (Surface / Underground), New (m2 per year),
    Value (m2 stock, cumulative from the year after the base year)."""
    hh = households.groupby('Building_Type')[['Total_UFA_m2', 'Households']].sum()
    m2_per_dwelling = (hh['Total_UFA_m2'] / hh['Households']).to_dict()
    new = additions[(additions['Year'] > base_year) & ~additions['Converted'].astype(bool)] if len(additions) else additions
    rows = []
    if len(new):
        new = new.groupby(['Year', 'Region_lv2', 'Type_lv2'], as_index=False)['Value'].sum()
        cache = {}
        for x in new.itertuples(index=False):
            key = (x.Region_lv2, x.Type_lv2)
            if key not in cache:
                rule = _lookup(c.rules, x.Region_lv2, x.Type_lv2)
                if rule is None:
                    raise ModelError(f'data_parking_requirements.xlsx: no parking requirement for {key}')
                per_m2 = rule['Value'] / 100 if rule['Parameter'] == 'Parking spaces per 100 m2' else \
                    rule['Value'] / m2_per_dwelling.get(x.Type_lv2, float('nan'))
                ug = _lookup(c.underground, x.Region_lv2, x.Type_lv2)
                cache[key] = (per_m2, float(ug['Value']) if ug is not None else 0.0)
            per_m2, ug = cache[key]
            spaces = x.Value * per_m2 * p.parking_factor(x.Type_lv2, x.Year)
            rows.append((x.Year, 'Underground', spaces * ug * c.area['Underground']))
            rows.append((x.Year, 'Surface', spaces * (1 - ug) * c.area['Surface']))
    df = pd.DataFrame(rows, columns=['Year', 'Parking_type', 'New'])
    years = range(base_year, int(additions['Year'].max()) + 1 if len(additions) else base_year + 1)
    out = (df.groupby(['Parking_type', 'Year'])['New'].sum().unstack('Parking_type')
           .reindex(index=years, columns=list(PARKING_TO_MISO)).fillna(0.0))
    stock = out.cumsum()
    return (pd.concat({'New': out.stack(), 'Value': stock.stack()}, axis=1)
            .rename_axis(['Year', 'Parking_type']).reset_index())
