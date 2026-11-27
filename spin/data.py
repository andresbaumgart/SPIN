"""
# Model: Service-driven Product Stock Inventory (SPIN)
# Author: André Baumgart (BOKU/SEC), andre.baumgart@boku.ac.at
# File: Input data: drivers and base-year stocks
"""

from __future__ import annotations
import io
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
import numpy as np
import pandas as pd
from scipy.interpolate import PchipInterpolator
from .config import ModelError, Settings
from .mappings import (ACEDC_NR_TYPES, BUILDING_TYPE_NAMES, BUILDING_TYPES, CONSTRUCTION_PERIODS, OWNERSHIP_NAMES, RESIDENTIAL_TYPES,
                       STATCUBE_COLUMNS, UFA_TO_NFA, URBAN_CENTRE)

log = logging.getLogger(__name__)

# Population years replaced by a PCHIP spline (used for buildings only)
POPULATION_SMOOTHING = (2022, 2030)

def require_columns(df, columns, source):
    missing = [c for c in columns if c not in df.columns]
    if missing:
        raise ModelError(f'{source}: missing column(s) {missing}. Found: {list(df.columns)}')

def read_sheet(path, required=(), sheet_name='input') -> pd.DataFrame:
    """Standard input sheet: keep columns 'Parameter' .. 'Value'."""
    path = Path(path)
    if not path.exists():
        raise ModelError(f'Input file not found: {path}')
    df = pd.read_excel(path, sheet_name=sheet_name)
    require_columns(df, ['Parameter', 'Value', *required], f'{path.name}[{sheet_name}]')
    return df.loc[:, 'Parameter':'Value']

def read_statcube_csv(path) -> pd.DataFrame:
    """StatCube CSV export (6 header lines), trying several encodings."""
    path = Path(path)
    if not path.exists():
        folder = path.parent
        found = sorted(p.name for p in folder.glob('*.csv')) if folder.exists() else []
        raise ModelError(f'StatCube file not found: {path}\n'
                         f'CSV files in {folder}: {found or "none (folder missing or empty)"}\n'
                         'Copy the file there.')
    raw = path.read_bytes()
    for encoding in ['utf-8-sig', 'cp1252', 'latin1']:
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    lines = [line.strip() for line in text.splitlines()]

    header = next((i for i, l in enumerate(lines) if l.lstrip('"').startswith('Year') and 'Number' in l), None)
    if header is None:
        raise ModelError(f'{path.name}: no table header (line starting with "Year" and containing "Number"). '
                         'First lines:\n  ' + '\n  '.join(lines[:10]))

    if lines[header].startswith('"Year,'):
        lines = [l[1:-1].replace('""', '"') if len(l) > 1 and l[0] == l[-1] == '"' else l for l in lines]
    sep = max([',', ';', '\t'], key=lines[header].count)
    german = sep == ';'
    df = pd.read_csv(io.StringIO('\n'.join(lines[header:])), sep=sep, low_memory=False, on_bad_lines='skip',
                     thousands='.' if german else ',', decimal=',' if german else '.')

    df = df.loc[:, ~df.columns.astype(str).str.contains('^Unnamed')].drop(columns='Annotations', errors='ignore')
    n_lines = len(df)
    df['Year'] = pd.to_numeric(df['Year'], errors='coerce')
    df = df[df['Year'].notna()].copy()
    df['Year'] = df['Year'].astype(int)
    if 'Number' in df.columns:
        number = df['Number']
        df['Number'] = pd.to_numeric(number, errors='coerce')
        bad = df['Number'].isna() & number.notna() & (number.astype(str).str.strip() != '-')
        if bad.any():
            raise ModelError(f'{path.name}: {bad.sum()} values in "Number" are not numbers, e.g. '
                             f'{number[bad].head(3).tolist()}')
    log.info('%s: %d rows read (separator %r, %d footer lines ignored)', path.name, len(df), sep, n_lines - len(df))
    return df

# ÖKS15 gives future changes relative to 1971-2000 but no Austrian mean for that period:
# the observed mean of the current period (1986-2010) is taken as the 1971-2000 reference.
DEGREE_DAY_REFERENCE = (1971, 2000)

def degree_days(s: Settings, kind: str) -> pd.Series:
    """Heating or cooling degree days (Kd) per year, base year .. end year, for the climate scenario on the
    settings sheet: reference value + change per period (data_degree_days.xlsx), placed at the period
    midpoints, linear in between, constant after the last period."""
    s.require('degree_days')
    dd = read_sheet(s.input_path('degree_days'), ['Climate_scenario', 'Year_from', 'Year_to', 'Unit'])
    obs = dd[dd['Parameter'] == f'{kind} degree days']
    chg = dd[(dd['Parameter'] == f'{kind} degree days change') & (dd['Climate_scenario'] == s.climate_scenario)]
    if obs.empty or chg.empty:
        raise ModelError(f"data_degree_days.xlsx: needs '{kind} degree days' and '{kind} degree days change' rows "
                         f'for climate scenario {s.climate_scenario!r}')
    ref = float(obs['Value'].iloc[0])
    pct = chg['Unit'].astype(str).str.contains('%')
    value = chg['Value'].astype(float)
    future = ref * (1 + value / 100) if pct.all() else ref + value
    mid = list((chg['Year_from'] + chg['Year_to']) / 2)
    points = sorted([(sum(DEGREE_DAY_REFERENCE) / 2, ref)] + list(zip(mid, future)))
    years = np.arange(s.base_year, s.end_year + 1)
    return pd.Series(np.interp(years, [p[0] for p in points], [p[1] for p in points]), index=years)

def fuel_label(series: pd.Series) -> pd.Series:
    return series.fillna('NA').astype(str).replace({'nan': 'NA', 'NAN': 'NA', '': 'NA'})

@dataclass
class Drivers:
    pop:            pd.Series       # Year -> population (mobility)
    pop_smooth:     pd.Series       # Year -> population, smoothed (buildings)
    gdp:            pd.Series       # Year -> GDP per capita
    traffic:        pd.DataFrame    # Type_lv2, Year, Value (billion pkm / tkm)
    fleet:          pd.DataFrame    # Type_lv2, Year_from, Value (vehicles)
    fuel_shares:    pd.DataFrame    # Type_lv2, Fuel_type, Share (base year)
    occupancy:      dict = None     # Type_lv2 -> Series Year -> pkm/vkm or tkm/vkm (types without data: constant)

def smooth_population(pop: pd.DataFrame, years) -> pd.Series:
    """Replace the given year range by a PCHIP spline through the other years."""
    pop = pop[pop['Year_to'].between(2000, 2100)].copy()
    y, v = pop['Year_to'].values, pop['Value'].values
    mask = (y >= years[0]) & (y <= years[1])
    pop['Smooth'] = v.astype(float)
    pop.loc[mask, 'Smooth'] = PchipInterpolator(y[~mask], v[~mask])(y[mask])
    return pop.set_index('Year_to')['Smooth']

def load_fuel_shares(s: Settings) -> pd.DataFrame:
    path = s.input_path('vehicle_fuel_shares')
    if not os.path.exists(path):
        return pd.DataFrame(columns=['Type_lv2', 'Fuel_type', 'Share'])
    df = read_sheet(path, ['Type_lv2', 'Fuel_type', 'Year_from'])
    df = df[df['Year_from'] == s.base_year].copy()
    df['Fuel_type'] = fuel_label(df['Fuel_type'])
    df['Value'] = pd.to_numeric(df['Value'], errors='coerce').fillna(0)
    df['Share'] = df['Value'] / df.groupby('Type_lv2')['Value'].transform('sum')
    return df[df['Share'] > 0][['Type_lv2', 'Fuel_type', 'Share']].reset_index(drop=True)

def load_occupancy(s: Settings) -> dict:
    """Occupancy (pkm/vkm) or load factor (tkm/vkm) per vehicle type and year: linear between the given years,
    constant outside (data_vehicle_occupancy.xlsx)."""
    s.require('vehicle_occupancy')
    d = read_sheet(s.input_path('vehicle_occupancy'), ['Type_lv2', 'Year_from'])
    years = np.arange(1990, s.end_year + 1)
    out = {}
    for t, g in d.groupby('Type_lv2'):
        g = g.groupby('Year_from')['Value'].mean().astype(float)
        if (g <= 0).any():
            raise ModelError(f'data_vehicle_occupancy.xlsx: occupancy of {t} must be > 0')
        out[t] = pd.Series(np.interp(years, g.index.to_numpy(float), g.to_numpy()), index=years)
    return out

POPULATION_TREND_YEARS = 20   # extrapolation after the last projected year

def population(s: Settings) -> pd.DataFrame:
    """Annual population (Year_to, Value) up to the end year for the projection chosen on the settings sheet
    ('Population scenario'), from data_POP.xlsx (observed years + the projection's published values).
    Between given years: monotone cubic interpolation (PCHIP). After the last given year (2025 projection: 2080):
    the mean annual change of the last POPULATION_TREND_YEARS years of the projection is continued."""
    pop = read_sheet(s.input_path('population'), ['Year_to'])
    if 'Scenario' in pop.columns:
        scen = pop['Scenario'].fillna('').astype(str).str.strip()
        available = sorted(set(scen) - {'Observed', ''})
        if s.population_scenario not in available:
            raise ModelError(f"data_POP.xlsx: population scenario {s.population_scenario!r} (settings sheet) not found; "
                             f'available: {available}')
        pop = pop[scen.isin(['Observed', '', s.population_scenario])]
    pts = pop.groupby('Year_to')['Value'].last().astype(float).sort_index()
    first, last = int(pts.index.min()), int(pts.index.max())
    years = np.arange(first, max(last, s.end_year) + 1)
    values = PchipInterpolator(pts.index.to_numpy(float), pts.to_numpy())(np.minimum(years, last))
    if s.end_year > last:
        ref = float(PchipInterpolator(pts.index.to_numpy(float), pts.to_numpy())(last - POPULATION_TREND_YEARS))
        rate = (pts[last] / ref) ** (1 / POPULATION_TREND_YEARS)
        later = years > last
        values[later] = pts[last] * rate ** (years[later] - last)
        log.info('Population %s: given until %d, extrapolated to %d with %+.2f %% per year (mean change %d-%d)',
                 s.population_scenario, last, s.end_year, (rate - 1) * 100, last - POPULATION_TREND_YEARS, last)
    return pd.DataFrame({'Parameter': 'Population', 'Year_to': years, 'Value': values})

def load_drivers(s: Settings) -> Drivers:
    s.require('population', 'gdp', 'traffic', 'vehicle_fleet')
    pop = population(s)
    gdp = read_sheet(s.input_path('gdp'), ['Year_from'])
    traffic = read_sheet(s.input_path('traffic'), ['Type_lv2', 'Year'])
    fleet = read_sheet(s.input_path('vehicle_fleet'), ['Type_lv2', 'Year_from'])

    pop_smooth = smooth_population(pop, POPULATION_SMOOTHING)
    for df in (pop, gdp, traffic, fleet):
        df['Value'] = df['Value'].astype(float)
    return Drivers(
        pop=pop[pop['Year_to'] <= 2100].set_index('Year_to')['Value'],
        pop_smooth=pop_smooth,
        gdp=gdp.set_index('Year_from')['Value'],
        traffic=traffic,
        fleet=fleet,
        fuel_shares=load_fuel_shares(s),
        occupancy=load_occupancy(s))

def _sources_by(path, key) -> dict:
    """{key value: 'source 1; source 2'} from the Source column of an input sheet."""
    if not os.path.exists(path):
        return {}
    df = pd.read_excel(path, sheet_name='input')
    if 'Source' not in df.columns:
        return {}
    df = df[df['Source'].notna()]
    if key is None:
        return {'all': '; '.join(dict.fromkeys(df['Source'].astype(str).str.strip()))}
    return {k: '; '.join(dict.fromkeys(g['Source'].astype(str).str.strip())) for k, g in df.groupby(key)}

def load_sources(s: Settings) -> dict:
    """Data sources per input file (and per type), for the 'sources' sheets of the MISO2 files."""
    return {
        'population': f"{_sources_by(s.input_path('population'), None).get('all', '')} ({s.population_scenario})",
        'gdp': _sources_by(s.input_path('gdp'), None).get('all', ''),
        'traffic': _sources_by(s.input_path('traffic'), 'Type_lv2'),
        'fleet': _sources_by(s.input_path('vehicle_fleet'), 'Type_lv2'),
        'fuel': _sources_by(s.input_path('vehicle_fuel_shares'), 'Type_lv2'),
        'appliances': _sources_by(s.input_path('appliance_penetration'), 'Appliance'),
        'capacity': _sources_by(s.input_path('installed_capacity'), 'Type_lv2'),
    }

#%% Base-year stocks

@dataclass
class BaseYear:
    buildings:      pd.DataFrame  # Floor area (m2) by region, type, ownership, occupancy, density, construction year
    appliances:     pd.DataFrame  # Appliance units
    households:     pd.DataFrame  # Households by type / region / density class
    infrastructure: pd.DataFrame  # Infrastructure area (m2) by type

def get_base_year(s: Settings) -> BaseYear:
    """Build the base year from the input files."""
    log.info('Base year: building from StatCube / GLOMIS')
    detail = floor_area_detail(s)
    buildings = floor_area_stock(detail)
    if s.acedc_non_residential:
        buildings = scale_non_residential(buildings, s)
    appliances, households = households_and_appliances(s, buildings)
    base = BaseYear(buildings, appliances, households, infrastructure_base(s))
    return base

#%% Buildings

def floor_area_detail(s: Settings) -> pd.DataFrame:
    """StatCube floor area, split into Vienna / Rest of Austria, spread over construction years."""
    # the CSV with 'Vienna' in its 2nd column is by federal state, all others are by urban-rural typology
    s.require('statcube')
    austria, regions = [], []
    for path in s.input_path('statcube'):
        df = read_statcube_csv(path)
        if (df.iloc[:, 1] == 'Vienna').any():
            regions.append((path.name, df.rename(columns={df.columns[1]: 'Region'})))
        else:
            austria.append((path.name, df.rename(columns={df.columns[1]: 'Urban_rural'})))
    log.info('StatCube Austria tables: %s | federal-state table: %s',
             [n for n, _ in austria], [n for n, _ in regions])
    if len(regions) != 1 or not austria:
        raise ModelError(f'{s.input_path("statcube")[0].parent} needs one CSV by federal state (with Vienna) and at least one '
                         f'CSV by urban-rural typology. Found federal-state: {[n for n, _ in regions]}, '
                         f'urban-rural: {[n for n, _ in austria]}')
    austria = pd.concat([df for _, df in austria], ignore_index=True)
    regions = regions[0][1]

    # Vienna is entirely 'Urban centre (large)': deduct it from Austria's urban centres
    austria.insert(1, 'Region', 'Austria')
    vienna = regions[regions['Region'] == 'Vienna'].copy()
    if vienna.empty:
        raise ModelError('StatCube regional data contains no Vienna rows')
    vienna.insert(2, 'Urban_rural', URBAN_CENTRE)
    urban = austria[austria['Urban_rural'] == URBAN_CENTRE]
    rest = austria[austria['Urban_rural'] != URBAN_CENTRE]
    keys = [c for c in urban.columns if c not in ['Year', 'Region', 'Urban_rural', 'Number']]
    merged = urban.merge(vienna, on=keys, how='left', suffixes=('', '_vienna'))
    merged['Number'] = merged['Number'] - merged['Number_vienna'].fillna(0)
    rest_of_austria = pd.concat([merged[['Year', 'Region', 'Urban_rural'] + keys + ['Number']], rest], ignore_index=True)
    rest_of_austria['Region'] = 'Rest of Austria'

    # Vienna gets explicit zero rows for all non-urban combinations
    zero = rest_of_austria[rest_of_austria['Urban_rural'] != URBAN_CENTRE][['Urban_rural'] + keys].drop_duplicates()
    zero.insert(0, 'Number', 0)
    zero.insert(0, 'Region', 'Vienna')
    zero.insert(0, 'Year', s.base_year)
    df = pd.concat([rest_of_austria, vienna, zero.reset_index(drop=True)], ignore_index=True)

    require_columns(df, list(STATCUBE_COLUMNS), 'StatCube building data')
    df = df.rename(columns=STATCUBE_COLUMNS)
    df.insert(0, 'Parameter', 'Function')
    df.insert(0, 'Type_lv1', 'Buildings')
    df['Value'] = df['Value'].fillna(0).astype(int)

    # Spread each construction period evenly over its single years
    df = df[df['Value'] > 0].reset_index(drop=True)
    unknown = sorted(set(df['Cohort']) - set(CONSTRUCTION_PERIODS))
    if unknown:
        raise ModelError(f'Unknown construction period(s) in StatCube data: {unknown}')
    first = df['Cohort'].map(lambda c: CONSTRUCTION_PERIODS[c][0])
    n = df['Cohort'].map(lambda c: CONSTRUCTION_PERIODS[c][1]) - first + 1
    out = df.loc[df.index.repeat(n)].copy()
    out['Value'] = out['Value'] / n.loc[out.index]
    out['Year_from'] = (first.loc[out.index] + out.groupby(level=0).cumcount()).astype('int64')
    out['Year_to'] = out['Year_from']
    out = out.reset_index(drop=True)
    out['Value'] = out['Value'].round().astype(int)
    out['Unit'] = 'm2 UFA'
    out = out[['Parameter', 'Region_lv1', 'Region_lv2', 'Type_lv1', 'Type_lv2', 'Ownership', 'Occupancy', 'Cohort',
               'Density', 'Year_from', 'Year_to', 'Year', 'Unit', 'Value']].copy()
    out['Source'] = 'Statistik Austria housing census'
    out['DOI'] = 'http://statcube.at/statcube/opendatabase?id=derzgwz_gwz_zr_geb'
    out['Notes'] = ''
    return out

def floor_area_stock(detail: pd.DataFrame) -> pd.DataFrame:
    """Aggregate to model building types, in m2 net floor area."""
    df = detail.copy()
    df['Year_from'] = df['Year_from'].astype(float)
    df['Year_to'] = df['Year_to'].astype(float)
    df['Type_lv2'] = df['Type_lv2'].replace(BUILDING_TYPE_NAMES)
    df['Ownership'] = df['Ownership'].replace(OWNERSHIP_NAMES)
    group_cols = df.loc[:, 'Parameter':'Unit'].columns.tolist()
    base = df.groupby(group_cols, as_index=False).agg({'Value': 'sum'})
    base['Value'] = base['Value'] * base['Type_lv2'].map(UFA_TO_NFA)
    log.info('Base-year floor area: %s m2', f"{base['Value'].sum():,.0f}")
    return base

def acedc_non_residential(s: Settings) -> dict:
    """Net floor area (m2) of whole non-residential buildings per SPIN type in the base year, from ACeDC
    (acedc_buildings, sheets Data_Stock and Calc_Stock): Registerzählung 2011 x ACeDC correction factor x change
    of the ACeDC non-residential stock (Ref scenario, 'TOTAL COM') from 2011 to the base year."""
    import openpyxl
    s.require('acedc')
    path = s.input_path('acedc')
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows = list(wb['Data_Stock'].iter_rows(values_only=True))
    start = next(i for i, r in enumerate(rows) if str(r[0]).startswith('Net floor area of building stock'))
    header = rows[start + 2]
    end = [j for j, x in enumerate(header) if x == header[0]][1]        # first table ends where the second begins
    area = {}
    for r in rows[start + 4:start + 20]:
        name = str(r[1] or '')
        t = next((v for k, v in ACEDC_NR_TYPES.items() if name.startswith(k)), None)
        if t:
            area[t] = area.get(t, 0) + sum(x for x in r[2:end] if isinstance(x, (int, float)))
    missing = sorted(set(ACEDC_NR_TYPES.values()) - set(area))
    if missing:
        raise ModelError(f'{path.name}: no net floor area for {missing} in sheet Data_Stock')

    rows = list(wb['Calc_Stock'].iter_rows(values_only=True))
    ref = next(i for i, r in enumerate(rows) if r[0] == 'Building stock (Ref)')
    correction = float(rows[ref][3])
    years = rows[ref + 2]
    com = next(r for r in rows[ref:ref + 40] if r[0] == 'TOTAL COM')
    col = {}
    for j, y in enumerate(years):                                       # first table only
        if isinstance(y, (int, float)) and y > 1900:
            col.setdefault(int(y), j)
    if s.base_year not in col:
        raise ModelError(f'{path.name}: no year {s.base_year} in sheet Calc_Stock')
    trend = com[col[s.base_year]] / com[col[2011]]
    wb.close()
    log.info('ACeDC non-residential floor area: 2011 x %.3f (correction) x %.3f (2011-%d)', correction, trend,
             s.base_year)
    return {t: v * correction * trend for t, v in area.items()}

def scale_non_residential(buildings: pd.DataFrame, s: Settings) -> pd.DataFrame:
    """Scale the non-residential types (census: dwellings in these buildings only) to the floor area of the whole
    buildings from ACeDC; the distribution over regions, ownership and construction periods is kept."""
    target = acedc_non_residential(s)
    year = buildings['Year'] == s.base_year
    have = buildings[year].groupby('Type_lv2')['Value'].sum()
    out = buildings.copy()
    for t, v in target.items():
        if have.get(t, 0) > 0:
            out.loc[out['Type_lv2'] == t, 'Value'] *= v / have[t]
    log.info('Non-residential floor area scaled to ACeDC: %s -> %s million m2',
             f"{have.reindex(list(target)).sum() / 1e6:.1f}", f'{sum(target.values()) / 1e6:.1f}')
    return out

#%% Appliances

def density_midpoint(density_class, under=0.80, over=1.20):
    """Representative m2 per occupant for a StatCube density class."""
    if density_class == 'Not applicable':
        return None
    numbers = re.findall(r'[\d.]+', density_class)
    if not numbers:
        return None
    if len(numbers) == 1:
        if 'Under' in density_class:
            return float(numbers[0]) * under
        if 'and over' in density_class:
            return float(numbers[0]) * over
        return float(numbers[0])
    return (float(numbers[0]) + float(numbers[1])) / 2

def households_and_appliances(s: Settings, buildings: pd.DataFrame):
    """Households = floor area / (m2 per occupant) / household size; appliances = households x penetration."""
    s.require('household_size', 'appliance_penetration')
    hh = pd.read_excel(s.input_path('household_size'), sheet_name='input', header=None)
    hh_size = {}
    for t in BUILDING_TYPES:
        if t in RESIDENTIAL_TYPES:
            match = hh[hh.iloc[:, 0] == t]
            if match.empty:
                raise ModelError(f'Household size table: no value for {t}')
            hh_size[t] = float(match.iloc[0, 1])
    pen = pd.read_excel(s.input_path('appliance_penetration'), sheet_name='input')
    require_columns(pen, ['Appliance', 'Value'], 'appliance penetration rates')
    penetration = dict(zip(pen['Appliance'], pen['Value']))
    under, over = s.density_under, s.density_over

    app_rows, hh_rows = [], []
    for year in buildings['Year'].unique():
        year_data = buildings[buildings['Year'] == year]
        for btype, size in hh_size.items():
            type_data = year_data[year_data['Type_lv2'] == btype]
            for region in type_data['Region_lv2'].unique():
                region_data = type_data[type_data['Region_lv2'] == region]
                for density_class in region_data['Density'].unique():
                    ufa = region_data[region_data['Density'] == density_class]['Value'].sum()
                    density = density_midpoint(density_class, under, over)
                    if ufa == 0 or density is None or density <= 0:
                        continue
                    occupants = ufa / density
                    households = occupants / size
                    hh_rows.append({'Year': year, 'Region_lv2': region, 'Building_Type': btype,
                                    'Density_Class': density_class, 'Total_UFA_m2': ufa,
                                    'Density_m2_per_person': density, 'Occupants': occupants,
                                    'Household_Size': size, 'Households': households})
                    for appliance, rate in penetration.items():
                        n = households * rate
                        if n > 0.1:
                            app_rows.append({'Parameter': 'Function', 'Type_lv1': 'Appliances', 'Type_lv2': appliance,
                                             'Building_Type': btype, 'Density_Class': density_class,
                                             'Region_lv1': s.region, 'Region_lv2': region, 'Year_from': year,
                                             'Year_to': year, 'Year': year, 'Unit': 'Units', 'Value': n,
                                             'Source': 'Derived from building stock',
                                             'Notes': f'Based on {households:.0f} households'})
    return pd.DataFrame(app_rows), pd.DataFrame(hh_rows)

#%% Infrastructure

def infrastructure_base(s: Settings) -> pd.DataFrame:
    s.require('glomis')
    df = pd.read_parquet(s.input_path('glomis'))
    require_columns(df, ['area', 'country', 'category'], 'GLOMIS')
    df = df[df['country'] == s.country_code]
    n_rows = len(df)
    df = df.groupby('category', as_index=False)['area'].sum()
    log.info('GLOMIS: %d rows summed to %d categories, total %s m2', n_rows, len(df), f"{df['area'].sum():,.0f}")
    y = s.base_year
    return pd.DataFrame({'Region_lv1': s.region, 'Region_lv2': 'NA', 'Type_lv1': 'Mobility infrastructure',
                         'Type_lv2': df['category'], 'Year_from': y, 'Year_to': y, 'Year': y, 'Unit': 'm2',
                         'Value': df['area']}).reset_index(drop=True)
