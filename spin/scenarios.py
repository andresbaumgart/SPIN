"""
# Model: Service-driven Product Stock Inventory (SPIN)
# Author: André Baumgart (BOKU/SEC), andre.baumgart@boku.ac.at
# File: Measures and scenarios

Sheets 'buildings' (incl. heating) and 'mobility': one row = one measure (blank cell = no change),
identified by its 'Code' (e.g. reduced_office).
Sheet 'scenarios': matrix, one row = one scenario (identified by its 'Code', e.g. sc_baseline), one column
per measure code; 'x' = the scenario uses that measure (applied in column order). 'Run' = yes/no.
Scenario codes are used for all outputs (MISO2 folders, csv, summary, figures).
"""

from __future__ import annotations
import re
from dataclasses import dataclass, field
import pandas as pd
from .config import ModelError
from .mappings import BUILDING_TYPES, HEATING_SYSTEMS, RESIDENTIAL_TYPES

BASELINE = 'sc_baseline'
CODE = re.compile(r'[a-z][a-z0-9_]*')

#%% Phase-in

def phase_in_factor(year, start, end, target):
    """1.0 until start, then linearly to `target` at end."""
    if year <= start:
        return 1.0
    if year >= end:
        return target
    progress = (year - start) / (end - start)
    return 1.0 - (1.0 - target) * progress

def phase_in_share(year, start, end, target):
    """0.0 until start, then linearly to `target` at end."""
    if year <= start:
        return 0.0
    if year >= end:
        return target
    return target * ((year - start) / (end - start))

#%% Parameters

@dataclass
class Timed:
    value: float
    start: int
    end: int

@dataclass
class Conversion:
    sources: list
    targets: list
    rate: float
    mode: str  # 'type' or 'vacant'
    start: int
    end: int

@dataclass
class BuildingParams:
    floor_space: dict = field(default_factory=dict)
    urban_share: float | None = None
    conversions: list = field(default_factory=list)
    sharing: Timed | None = None
    households_follow: str = 'floor area'
    renovation: dict | None = None      # {year: thermal renovation rate} (settings sheet), interpolated in between
    renovation_target: int | None = None   # year by which all renovatable historic stock is renovated
    extended_sharing: Timed | None = None  # share of EXTENDED_SHARING_APPLIANCES shared
    public_share: list = field(default_factory=list)    # [(Timed, types)]: public share of new construction in End Year
    densification: list = field(default_factory=list)   # [(Timed, types)]: share of new construction as densification
    unbuilt_land: list = field(default_factory=list)    # [(Timed, types)]: factor on new construction on unbuilt land
    land_take_rest: str = 'densification'  # demand no longer built on unbuilt land: 'densification' or 'not built'

    def _types_value(self, items, btype, year, share=True):
        """Phase-in share (or factor) of the measures that cover this building type ([] = all types)."""
        out = None
        for t, types in items:
            if types and btype not in types:
                continue
            v = phase_in_share(year, t.start, t.end, t.value) if share else phase_in_factor(year, t.start, t.end, t.value)
            out = v if out is None else (max(out, v) if share else out * v)
        return out

    def densification_share(self, btype, year, baseline=0.0):
        """Share of new construction of this type built as densification (roof extensions, additions, infill
        on built land), 0 .. 1: the baseline share (settings sheet, all scenarios), moved linearly to the target of
        a densification measure (never below the baseline share)."""
        out = baseline
        for t, types in self.densification:
            if types and btype not in types:
                continue
            out = max(out, baseline + (t.value - baseline) * phase_in_share(year, t.start, t.end, 1.0))
        return out

    def unbuilt_land_factor(self, btype, year):
        """Factor on new construction on unbuilt land (1 = unchanged, 0 = no net land take)."""
        v = self._types_value(self.unbuilt_land, btype, year, share=False)
        return 1.0 if v is None else v

    def public_target(self, btype):
        """(Timed) public housing share measure for this building type, or None (no types given = residential)."""
        found = [t for t, types in self.public_share if btype in (types or RESIDENTIAL_TYPES)]
        return found[-1] if found else None

    def renovation_rate(self, year):
        """Thermal renovation rate in a year: linear between the given years, constant outside."""
        if not self.renovation:
            return 0.0
        years = sorted(self.renovation)
        if year <= years[0]:
            return self.renovation[years[0]]
        if year >= years[-1]:
            return self.renovation[years[-1]]
        for y0, y1 in zip(years, years[1:]):
            if y0 <= year <= y1:
                return self.renovation[y0] + (self.renovation[y1] - self.renovation[y0]) * (year - y0) / (y1 - y0)

    def floor_space_factor(self, btype, year):
        f = 1.0
        for t in self.floor_space.get(btype, []):
            f = f * phase_in_factor(year, t.start, t.end, t.value)
        return f

@dataclass
class MobilityParams:
    demand: list = field(default_factory=list)
    pkm_shift: Timed | None = None
    tkm_shift: Timed | None = None
    electrification: dict = field(default_factory=dict)
    occupancy: dict = field(default_factory=dict)   # vehicle type -> [Timed]: occupancy / load factor change (multiply)
    mileage: dict = field(default_factory=dict)     # vehicle type -> [Timed]: change of km per vehicle (multiply)
    road_growth: list = field(default_factory=list)  # [Timed]: factor on the growth of the road network (0 = no new roads)
    parking: list = field(default_factory=list)      # [Timed]: factor on the minimum parking requirement of new buildings

    def parking_factor(self, btype, year):
        """Factor on the minimum parking requirement for new buildings (1 = current rules, 0.5 = halved); all types."""
        f = 1.0
        for t in self.parking:
            f = f * phase_in_factor(year, t.start, t.end, t.value)
        return f

    def road_growth_factor(self, year):
        f = 1.0
        for t in self.road_growth:
            f = f * phase_in_factor(year, t.start, t.end, t.value)
        return f

    def mileage_factor(self, vtype, year):
        f = 1.0
        for t in self.mileage.get(vtype, []):
            f = f * phase_in_factor(year, t.start, t.end, t.value)
        return f

    def occupancy_factor(self, vtype, year):
        f = 1.0
        for t in self.occupancy.get(vtype, []):
            f = f * phase_in_factor(year, t.start, t.end, t.value)
        return f

    def demand_factor(self, year):
        f = 1.0
        for t in self.demand:
            f = f * phase_in_factor(year, t.start, t.end, t.value)
        return f

@dataclass
class HeatingMeasure:
    targets: dict          # {heating system: target share}; systems not listed share the rest (base-year proportions)
    statuses: list         # renovation statuses it applies to ([] = all)
    types: list            # building types it applies to ([] = all)
    start: int
    end: int

@dataclass
class HeatingParams:
    measures: list = field(default_factory=list)   # HeatingMeasure (heating system shares)

@dataclass
class Scenario:
    name: str                       # code, e.g. sc_baseline (used in all outputs)
    title: str = ''                 # readable name, e.g. Baseline
    description: str = ''
    measures: list = field(default_factory=list)
    run: bool = True
    buildings: BuildingParams = field(default_factory=BuildingParams)
    mobility: MobilityParams = field(default_factory=MobilityParams)
    heating: HeatingParams = field(default_factory=HeatingParams)

#%% Read excel

def _num(v):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    if isinstance(v, str):
        v = v.strip().replace(',', '.')
        if v in ('', '-'):
            return None
    try:
        return float(v)
    except (TypeError, ValueError):
        raise ModelError(f'Not a number: {v!r}') from None

def _text(v):
    return '' if v is None or (isinstance(v, float) and pd.isna(v)) else str(v).strip()

def _list(v):
    return [x.strip() for x in _text(v).split(';') if x.strip() and x.strip() != '-']

def _sheet(path, name):
    """Rows of a sheet that have a code; codes are checked (format, unique)."""
    df = pd.read_excel(path, sheet_name=name)
    df.columns = [str(c).strip() for c in df.columns]
    if 'Code' not in df.columns:
        raise ModelError(f'{path.name}[{name}]: column "Code" missing')
    df = df[df['Code'].map(_text) != ''].copy()
    df['Code'] = df['Code'].map(_text)
    bad = [c for c in df['Code'] if not CODE.fullmatch(c)]
    if bad:
        raise ModelError(f'{path.name}[{name}]: invalid code(s) {bad}: use lower case letters, digits and "_" only')
    twice = sorted(df['Code'][df['Code'].duplicated()].unique())
    if twice:
        raise ModelError(f'{path.name}[{name}]: code(s) used twice: {twice}')
    return df

def _apply_building_row(r, p: BuildingParams, label):
    start, end = int(_num(r.get('Start Year')) or 2024), int(_num(r.get('End Year')) or 2060)
    for t in BUILDING_TYPES:
        f = _num(r.get(t))
        if f is not None and f != 1:
            p.floor_space.setdefault(t, []).append(Timed(f, start, end))
    u = _num(r.get('Urban Share'))
    if u is not None:
        p.urban_share = u
    sources = _list(r.get('Conversion Source'))
    if sources:
        mode = _text(r.get('Conversion Mode')).lower() or 'type'
        targets = _list(r.get('Conversion Target'))
        if mode not in ('type', 'vacant'):
            raise ModelError(f"{label}: Conversion Mode must be 'type' or 'vacant'")
        if mode == 'type' and not targets:
            raise ModelError(f'{label}: Conversion Target is required for mode "type"')
        bad = [t for t in sources + targets if t not in BUILDING_TYPES]
        if bad:
            raise ModelError(f'{label}: unknown building type(s) {bad}')
        p.conversions.append(Conversion(sources, targets, _num(r.get('Conversion Rate')) or 0.0, mode, start, end))
    share = _num(r.get('Appliance Sharing'))
    if share:
        p.sharing = Timed(share, start, end)
    ext = _num(r.get('Extended Appliance Sharing'))
    if ext:
        p.extended_sharing = Timed(ext, start, end)
    for col, attr, lo, hi in (('Public Housing Share', 'public_share', 0, 1), ('Densification Share', 'densification', 0, 1),
                              ('Unbuilt Land Factor', 'unbuilt_land', 0, None)):
        v = _num(r.get(col))
        if v is None:
            continue
        v = v / 100 if v > 1 and hi == 1 else v      # 40 means 40 %
        if v < lo or (hi is not None and v > hi):
            raise ModelError(f'{label}: {col} must be between {lo} and {hi}')
        types = _list(r.get('Measure Building Types'))
        bad = [t for t in types if t not in BUILDING_TYPES]
        if bad:
            raise ModelError(f'{label}: unknown building type(s) in Measure Building Types: {bad}')
        getattr(p, attr).append((Timed(v, start, end), types))
    rest = _text(r.get('Unbuilt Land Rest')).lower()
    if rest:
        if rest not in ('densification', 'not built'):
            raise ModelError(f"{label}: Unbuilt Land Rest must be 'densification' or 'not built'")
        p.land_take_rest = rest
    target = _num(r.get('Renovation Target Year'))
    if target is not None:
        p.renovation_target = int(target)
    follow = _text(r.get('Households Follow')).lower()
    if follow == 'population':
        p.households_follow = 'population'
    elif follow not in ('', 'floor area'):
        raise ModelError(f"{label}: Households Follow must be 'floor area' or 'population'")

# Occupancy / load factor measures: column -> vehicle type (factor on the occupancy in End Year, e.g. 1.3 = +30 %)
OCCUPANCY_COLUMNS = {'Car Occupancy Factor': 'Cars', 'Bus Occupancy Factor': 'Buses', 'Truck Load Factor': 'Trucks'}
# Mileage measures: column -> vehicle type (factor on km per vehicle and year in End Year, e.g. 1.5 = +50 %)
MILEAGE_COLUMNS = {'Car Mileage Factor': 'Cars'}

ELECTRIFICATION_COLUMNS = {'car': 'Car Electrification', 'motorcycle': 'Motorcycle Electrification',
                           'bus': 'Bus Electrification', 'truck': 'Truck Electrification'}

def _apply_mobility_row(r, p: MobilityParams, label):
    start, end = int(_num(r.get('Start Year')) or 2024), int(_num(r.get('End Year')) or 2060)
    d = _num(r.get('Demand Reduction'))
    if d is not None and d != 1:
        p.demand.append(Timed(d, start, end))
    for attr, col in (('pkm_shift', 'PKM Shift to Rail'), ('tkm_shift', 'TKM Shift to Rail')):
        v = _num(r.get(col))
        if v:
            setattr(p, attr, Timed(v, start, end))
    for group, col in ELECTRIFICATION_COLUMNS.items():
        v = _num(r.get(col))
        if v:
            p.electrification[group] = Timed(v, start, end)
    for col, vtype in OCCUPANCY_COLUMNS.items():
        v = _num(r.get(col))
        if v is not None and v != 1:
            if v <= 0:
                raise ModelError(f'{label}: {col} must be > 0')
            p.occupancy.setdefault(vtype, []).append(Timed(v, start, end))
    g = _num(r.get('Road Network Growth'))
    if g is not None and g != 1:
        if g < 0:
            raise ModelError(f'{label}: Road Network Growth must be >= 0')
        p.road_growth.append(Timed(g, start, end))
    pf = _num(r.get('Parking Requirement Factor'))
    if pf is not None and pf != 1:
        if pf < 0:
            raise ModelError(f'{label}: Parking Requirement Factor must be >= 0')
        p.parking.append(Timed(pf, start, end))
    for col, vtype in MILEAGE_COLUMNS.items():
        v = _num(r.get(col))
        if v is not None and v != 1:
            if v <= 0:
                raise ModelError(f'{label}: {col} must be > 0')
            p.mileage.setdefault(vtype, []).append(Timed(v, start, end))

HEATING_STATUSES = ('Not renovated', 'Thermally renovated', 'New construction')

def _apply_heating_row(r, p: HeatingParams, label):
    start, end = int(_num(r.get('Start Year')) or 2024), int(_num(r.get('End Year')) or 2060)
    targets = {}
    for system in HEATING_SYSTEMS:
        v = _num(r.get(system))
        if v is not None:
            targets[system] = v / 100 if v > 1 else v      # 40 means 40 %
    if not targets:
        return
    if sum(targets.values()) > 1 + 1e-6:
        raise ModelError(f'{label}: target shares add up to more than 100 %')
    statuses, types = _list(r.get('Renovation Status')), _list(r.get('Building Types'))
    bad = [x for x in statuses if x not in HEATING_STATUSES] + [x for x in types if x not in BUILDING_TYPES]
    if bad:
        raise ModelError(f'{label}: unknown renovation status / building type {bad}')
    p.measures.append(HeatingMeasure(targets, statuses, types, start, end))

def load_scenarios(path) -> dict[str, Scenario]:
    """All scenarios on the 'scenarios' sheet, with their parameters resolved."""
    if not path.exists():
        raise ModelError(f'Scenario workbook not found: {path}')
    measures = {}
    for sheet, apply in (('buildings', _apply_building_row), ('mobility', _apply_mobility_row)):
        for _, r in _sheet(path, sheet).iterrows():
            if r['Code'] in measures:
                raise ModelError(f"Measure code {r['Code']!r} used on both the buildings and the mobility sheet")
            measures[r['Code']] = (sheet, apply, r)

    # Scenarios sheet = matrix: one row per scenario, one column per measure code, 'x' = measure is used
    sheet = _sheet(path, 'scenarios')
    fixed = {'Code', 'Scenario', 'Run', 'Description'}
    columns = [c for c in sheet.columns if c not in fixed and not c.startswith('Unnamed')]
    unknown = [c for c in columns if c not in measures]
    if unknown:
        raise ModelError(f"'scenarios' sheet: column(s) {unknown} are not measure codes on the buildings or "
                         'mobility sheet (check the spelling)')
    rows = {r['Code']: r for _, r in sheet.iterrows()}
    if BASELINE not in rows:
        raise ModelError(f"The 'scenarios' sheet needs a row with code {BASELINE!r}")

    def ticked(v):
        return _text(v).lower() in ('x', 'yes', 'y', '1', '1.0', 'true')

    scenarios = {}
    for code, r in rows.items():
        run = _text(r.get('Run')).lower() in ('yes', 'y', 'x', 'true', '1', '1.0')
        used = [c for c in columns if ticked(r.get(c))]     # in column order
        s = Scenario(code, _text(r.get('Scenario')), _text(r.get('Description')), used, run)
        for m in s.measures:
            sheet, apply, row = measures[m]
            if sheet == 'buildings':    # building measures can also set the heating system mix
                apply(row, s.buildings, f'Measure {m!r}')
                _apply_heating_row(row, s.heating, f'Measure {m!r}')
            else:
                apply(row, s.mobility, f'Measure {m!r}')
        scenarios[code] = s

    return scenarios
