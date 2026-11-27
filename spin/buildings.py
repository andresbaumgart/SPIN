"""
# Model: Service-driven Product Stock Inventory (SPIN)
# Author: André Baumgart (BOKU/SEC), andre.baumgart@boku.ac.at
# File: Floor area and appliance projections

New construction per year and building type = population growth x base-year floor area per capita x floor space
factor - floor area supplied by conversions, split over regions with base-year (or urban-share) proportions.
It is built on unbuilt land or by densification (R_APB in urban centres only; total limited by the densification
potential, per year by 'Densification rate' x the potential left). 'Unbuilt Land Factor' limits construction on
unbuilt land; residential demand not built there goes to densification while potential is left, the rest is not built.
Ownership of new construction: mix of the most recent construction period; a public housing measure moves the public
share (incl. limited-profit associations) linearly to its target.
Households grow with floor area (or population); appliances per household are constant except for sharing measures.

Thermal renovation of the base-year ('historic') stock: per year renovation rate x historic stock, or with a target
year at least the renovatable rest / years left, taken proportionally from all renovatable floor area. A
'Non-renovatable share' is never renovated. Converted floor area counts as historic, renovated; construction after
the base year as 'New construction'.
"""

from __future__ import annotations
import logging
from dataclasses import dataclass
import numpy as np
import pandas as pd
from .mappings import (DENSIFICATION, DENSIFICATION_TYPES, EXTENDED_SHARING_APPLIANCES, RESIDENTIAL_TYPES, URBAN_REGIONS, LAUNDRY_APPLIANCES, LPHA, NEW_LAND, PUBLIC_OWNERS,
                       PROJECTION_COHORTS, RECENT_COHORT, URBAN_CENTRE)
from .scenarios import BuildingParams, phase_in_share

log = logging.getLogger(__name__)
MIN_M2 = 0.01

@dataclass
class BuildingResult:
    new_floor_area:     pd.DataFrame  # Additions: Region_lv2, Type_lv2, Year, Value (m2), Converted, Development
    annual:             pd.DataFrame  # Year, Population, Cumulative_Stock, New_Additions, Converted_Stock, Per_Capita,
                                      # New_Unbuilt_Land, New_Densification, Not_Built,
                                      # Renovation_Rate, Renovated_Flow, Not_Renovated_Stock, Renovated_Stock,
                                      # New_Construction_Stock
    appliances:         pd.DataFrame  # Type_lv2, Year, Value (units)
    renovation:         pd.DataFrame = None  # Year, Type_lv2, Construction_period, Renovation_status, Development, Value (m2)
    ownership:          pd.DataFrame = None  # Year, Type_lv2, Ownership, New_construction (m2/yr), Stock (m2)

def region_shares(base: pd.DataFrame, urban_share=None) -> dict:
    by_region = base.groupby('Region_lv2')['Value'].sum()
    shares = (by_region / by_region.sum()).to_dict()
    if urban_share is None:
        return shares
    out = {URBAN_CENTRE: urban_share}
    rest = {k: v for k, v in shares.items() if k != URBAN_CENTRE}
    total = sum(rest.values())
    if total > 0:
        for region, share in rest.items():
            out[region] = (share / total) * (1.0 - urban_share)
    total = sum(out.values())
    return {k: v / total for k, v in out.items()} if total > 0 else out

def _conversion_plan(p: BuildingParams, base: pd.DataFrame) -> list:
    plan = []
    for c in p.conversions:
        for source in c.sources:
            src = base[base['Type_lv2'] == source]
            by_region = src.groupby('Region_lv2')['Value'].sum().to_dict()
            total = sum(by_region.values())
            if c.mode == 'vacant':
                vacant = src[src['Occupancy'] == 'No residents'].groupby('Region_lv2')['Value'].sum().to_dict()
                amount = sum(vacant.values()) * c.rate
                # converted vacant area stays the source type, now occupied
                regions = {r: v / total if total > 0 else 0 for r, v in vacant.items()}
                targets = [source]
            else:
                amount = total * c.rate
                regions = {r: v / total if total > 0 else 0 for r, v in by_region.items()}
                targets = c.targets
            plan.append(dict(source=source, targets=targets, vacant=c.mode == 'vacant', amount=amount,
                             regions=regions, start=c.start, end=c.end, done=0))
    return plan

def project_buildings(p: BuildingParams, stock: pd.DataFrame, pop: pd.Series, end_year=2100,
                      renovated_share: dict | None = None, non_renovatable=0.0,
                      densification_potential=0.20, densification_rate=0.05,
                      baseline_densification=0.0) -> BuildingResult:
    base_year = stock['Year'].min()
    base = stock[stock['Year'] == base_year]
    pop_base = pop.get(base_year, pop.iloc[0])
    type_stock = base.groupby('Type_lv2')['Value'].sum()
    per_capita = {t: v / pop_base for t, v in type_stock.items()}
    base_shares = region_shares(base)
    shares = region_shares(base, p.urban_share) if p.urban_share is not None else base_shares
    plan = _conversion_plan(p, base)

    # densification: where (urban centres, base-year apartment floor area) and how much in total
    urban = base[base['Type_lv2'].isin(DENSIFICATION_TYPES) & base['Region_lv2'].isin(URBAN_REGIONS)]
    urban = urban.groupby('Region_lv2')['Value'].sum()
    dens_regions = (urban / urban.sum()).to_dict() if urban.sum() > 0 else {}
    dens_left = urban.sum() * densification_potential
    dens_type = DENSIFICATION_TYPES[0]

    stock_by_type = type_stock.to_dict()
    rows, annual, removals = [], [], []

    def add(btype, region, year, value, converted=False, development=NEW_LAND):
        rows.append({'Region_lv2': region, 'Type_lv2': btype, 'Year': year, 'Value': value, 'Converted': converted,
                     'Development': 'Conversion' if converted else development})
        stock_by_type[btype] = stock_by_type.get(btype, 0) + value

    for year in range(base_year, end_year + 1):
        if year == base_year:   # Growth from previous year into base year, base-year distribution
            pop_now = pop_base
            growth = max(0, pop_base - pop.get(base_year - 1, pop_base))
            year_shares = base_shares
        else:
            pop_now = pop.get(year, pop.iloc[-1])
            growth = max(0, pop_now - pop.get(year - 1, pop_base))
            year_shares = shares

        converted, supplied = [], {}
        for c in plan:
            amount = 0
            if year > base_year and c['start'] <= year <= c['end']:
                progress = (year - c['start']) / (c['end'] - c['start']) if c['end'] > c['start'] else 1.0
                total = c['amount'] * progress
                amount = max(0, total - c['done'])
                c['done'] = total
            converted.append(amount)
            for t in c['targets']:
                supplied[t] = supplied.get(t, 0) + amount

        # New construction
        new = land_new = dens_new = not_built = 0
        later = year > base_year
        land_build = {}                 # building type -> floor area on unbuilt land
        dens_wanted = restricted = 0.0
        for btype, intensity in per_capita.items():
            factor = p.floor_space_factor(btype, year) if later else 1.0
            needed = growth * intensity * factor
            if plan and btype in supplied:
                needed = max(0, needed - supplied[btype])
            if needed <= MIN_M2:
                continue
            dens = (needed * p.densification_share(btype, year, baseline_densification)
                    if later and btype in DENSIFICATION_TYPES else 0.0)
            land = needed - dens
            allowed = land * (p.unbuilt_land_factor(btype, year) if later else 1.0)
            dens_wanted += dens
            land_build[btype] = land_build.get(btype, 0.0) + allowed
            if p.land_take_rest == 'densification' and btype in RESIDENTIAL_TYPES:
                restricted += land - allowed
            else:
                not_built += land - allowed
        # densification within this year's share of the remaining potential: first the densification measure
        # (the excess goes back to unbuilt land), then residential demand without land
        dens_year = dens_left * densification_rate
        granted = min(dens_wanted, dens_year)
        dens_year -= granted
        dens_left -= granted
        overflow = dens_wanted - granted
        if overflow > 0:
            f = p.unbuilt_land_factor(dens_type, year) if later else 1.0
            land_build[dens_type] = land_build.get(dens_type, 0.0) + overflow * f
            if p.land_take_rest == 'densification':
                restricted += overflow * (1 - f)
            else:
                not_built += overflow * (1 - f)
        extra = min(restricted, dens_year)
        dens_left -= extra
        not_built += restricted - extra
        granted += extra
        for btype, amount in land_build.items():
            if amount <= MIN_M2:
                continue
            for region, share in year_shares.items():
                val = amount * share
                if val > MIN_M2:
                    add(btype, region, year, val, development=NEW_LAND)
                    new += val
                    land_new += val
        if granted > MIN_M2:
            for region, share in dens_regions.items():
                val = granted * share
                if val > MIN_M2:
                    add(dens_type, region, year, val, development=DENSIFICATION)
                    new += val
                    dens_new += val

        # Converted floor area
        for c, amount in zip(plan, converted):
            if amount <= 0:
                continue
            for region, share in c['regions'].items():
                val = amount * share
                if val <= MIN_M2:
                    continue
                for t in c['targets']:
                    add(t, region, year, val, converted=True)
                if not c['vacant']:
                    left = stock_by_type.get(c['source'], 0)
                    if left < val:
                        log.warning('Not enough %s floor area to convert %.0f m2 in %s', c['source'], val, year)
                    stock_by_type[c['source']] = max(0, left - val)
                    removals.append((year, c['source'], min(left, val)))

        total = sum(stock_by_type.values())
        annual.append({'Year': year, 'Population': pop_now, 'Cumulative_Stock': total, 'New_Additions': new,
                       'Converted_Stock': sum(converted), 'Per_Capita': total / pop_now,
                       'New_Unbuilt_Land': land_new, 'New_Densification': dens_new, 'Not_Built': not_built,
                       'Densification_Potential_Left': dens_left})

    annual = pd.DataFrame(annual)
    additions = pd.DataFrame(rows)
    renovation, flows = renovation_status(p, base, additions, removals, base_year, end_year,
                                          renovated_share or {}, non_renovatable)
    status = renovation.groupby(['Year', 'Renovation_status'])['Value'].sum().unstack(fill_value=0)
    status = status.reindex(columns=[NOT_RENOVATED, RENOVATED, NEW_BUILD], fill_value=0).reindex(annual['Year'], fill_value=0)
    annual['Renovation_Rate'] = [p.renovation_rate(y) if y > base_year else 0.0 for y in annual['Year']]
    annual['Renovated_Flow'] = flows.reindex(annual['Year'], fill_value=0).values
    annual['Not_Renovated_Stock'] = status[NOT_RENOVATED].values
    annual['Renovated_Stock'] = status[RENOVATED].values          # historic stock, thermally renovated
    annual['New_Construction_Stock'] = status[NEW_BUILD].values   # built after the base year
    return BuildingResult(additions, annual, None, renovation, ownership(p, base, additions, renovation, base_year))


def _owner_shares(base: pd.DataFrame, cohort=None) -> pd.DataFrame:
    """Ownership shares per building type (all construction periods, or one)."""
    b = base if cohort is None else base[base['Cohort'] == cohort]
    t = b.groupby(['Type_lv2', 'Ownership'])['Value'].sum()
    return (t / t.groupby(level=0).transform('sum')).rename('Share').reset_index()


def ownership(p: BuildingParams, base: pd.DataFrame, additions: pd.DataFrame, renovation: pd.DataFrame,
              base_year) -> pd.DataFrame:
    """New construction (m2 per year) and floor area stock (m2) per year, building type and ownership.
    New construction: ownership mix of the most recent construction period (Baseline); a public housing measure moves
    the share of PUBLIC_OWNERS linearly to its target, owners within the public and the private group keep their
    proportions. Historic stock and converted floor area: base-year ownership mix of the building type."""
    recent = _owner_shares(base, RECENT_COHORT)
    overall = _owner_shares(base)
    built = additions[(additions['Year'] > base_year) & ~additions['Converted'].astype(bool)] if len(additions) else additions
    built = built.groupby(['Year', 'Type_lv2'])['Value'].sum() if len(built) else pd.Series(dtype=float)
    rows = []
    for (year, t), v in built.items():
        sh = recent[recent['Type_lv2'] == t]
        if sh.empty:
            sh = overall[overall['Type_lv2'] == t]
        shares = dict(zip(sh['Ownership'], sh['Share']))
        timed = p.public_target(t)
        if timed is not None:
            b = sum(x for o, x in shares.items() if o in PUBLIC_OWNERS)
            target = b + (timed.value - b) * phase_in_share(year, timed.start, timed.end, 1.0)
            if b <= 0:                       # no public owner in the base mix: limited-profit associations
                shares[LPHA], b = 1e-9, 1e-9
            shares = {o: x * (target / b if o in PUBLIC_OWNERS else ((1 - target) / (1 - b) if b < 1 else 0.0))
                      for o, x in shares.items()}
        rows += [(year, t, o, v * x) for o, x in shares.items() if x > 0]
    new = pd.DataFrame(rows, columns=['Year', 'Type_lv2', 'Ownership', 'New_construction'])

    hist = renovation[renovation['Renovation_status'] != NEW_BUILD].groupby(['Year', 'Type_lv2'])['Value'].sum()
    hist = hist.reset_index().merge(overall, on='Type_lv2')
    hist['Stock'] = hist['Value'] * hist['Share']
    hist = hist.groupby(['Year', 'Type_lv2', 'Ownership'])['Stock'].sum()
    if len(new):
        cum = new.sort_values('Year').groupby(['Type_lv2', 'Ownership'])['New_construction'].cumsum()
        cum = new.assign(Stock=cum).set_index(['Year', 'Type_lv2', 'Ownership'])['Stock']
        cum = cum.unstack('Year').T.reindex(sorted(hist.index.get_level_values(0).unique())).ffill().fillna(0)
        cum = cum.stack(['Type_lv2', 'Ownership']).reorder_levels(['Year', 'Type_lv2', 'Ownership'])
        stock = hist.add(cum, fill_value=0)
    else:
        stock = hist
    out = stock.rename('Stock').reset_index().merge(new, on=['Year', 'Type_lv2', 'Ownership'], how='left')
    out['New_construction'] = out['New_construction'].fillna(0.0)
    return out[['Year', 'Type_lv2', 'Ownership', 'New_construction', 'Stock']]


NOT_RENOVATED, RENOVATED, NEW_BUILD = 'Not renovated', 'Thermally renovated', 'New construction'


def _new_cohort(year):
    for last, label in PROJECTION_COHORTS:
        if year <= last:
            return label
    return f'{year}'


def renovation_status(p: BuildingParams, base: pd.DataFrame, additions: pd.DataFrame, removals: list,
                      base_year, end_year, renovated_share: dict,
                      non_renovatable=0.0) -> tuple[pd.DataFrame, pd.Series]:
    """Floor area stock per year by building type, construction period and renovation status,
    plus the floor area renovated per year.

    Historic stock (base year incl. base-year additions): renovated share per construction period
    from the settings sheet, the rest not renovated; `non_renovatable` x historic stock is never
    renovated. Each later year, renovation = rate x historic stock or, with a target year, at least
    the renovatable rest / years left (at most the renovatable rest), proportionally from all
    renovatable floor area. Floor area removed by conversions is taken proportionally from that
    type's historic stock. Converted floor area counts as historic, renovated ('Converted');
    new construction after the base year as 'New construction' by construction period.
    """
    existing = base.groupby(['Type_lv2', 'Cohort'])['Value'].sum()
    if len(additions):
        early = additions[additions['Year'] <= base_year].groupby('Type_lv2')['Value'].sum()
        for t, v in early.items():
            key = (t, '2016 or later')
            existing[key] = existing.get(key, 0) + v
    existing = existing.sort_index()
    unknown = sorted(set(existing.index.get_level_values(1)) - set(renovated_share))
    if renovated_share and unknown:
        log.warning('No base-year renovated share for construction period(s) %s; 0 assumed', unknown)
    share = existing.index.get_level_values(1).map(lambda c: renovated_share.get(c, 0.0)).to_numpy(float)
    total = existing.to_numpy(float)
    ren = total * share
    nren = total - ren
    fixed = np.minimum(total * non_renovatable, nren)       # never renovated
    types = existing.index.get_level_values(0).to_numpy()

    later = additions[additions['Year'] > base_year] if len(additions) else additions
    new = conv = pd.Series(dtype=float)
    if len(later):
        built = later[~later['Converted'].astype(bool)]
        if 'Development' not in built:
            built = built.assign(Development=NEW_LAND)
        new = built.assign(Cohort=built['Year'].map(_new_cohort)).groupby(
            ['Year', 'Type_lv2', 'Cohort', 'Development'])['Value'].sum()
        conv = later[later['Converted'].astype(bool)].groupby(['Year', 'Type_lv2'])['Value'].sum()
    removed = {}
    for y, t, v in removals:
        removed.setdefault(y, {}).setdefault(t, 0)
        removed[y][t] += v

    out, flows, new_cum, conv_cum = [], {}, {}, {}
    for year in range(base_year, end_year + 1):
        if year > base_year:
            for t, v in removed.get(year, {}).items():          # conversions out of the historic stock
                m = types == t
                have = nren[m].sum() + ren[m].sum()
                if have > 0:
                    f = min(1.0, v / have)
                    nren[m] *= (1 - f)
                    ren[m] *= (1 - f)
                    fixed[m] *= (1 - f)
            pool = np.maximum(nren - fixed, 0)                  # renovatable, not yet renovated
            flow = p.renovation_rate(year) * (nren.sum() + ren.sum())
            if p.renovation_target and year <= p.renovation_target:
                flow = max(flow, pool.sum() / (p.renovation_target - year + 1))
            flow = min(flow, pool.sum())
            if flow > 0:
                move = pool * (flow / pool.sum())
                ren += move
                nren -= move
            flows[year] = flow
            if year in new.index.get_level_values(0):
                for (t, c, dv), v in new.loc[year].items():
                    new_cum[(t, c, dv)] = new_cum.get((t, c, dv), 0) + v
            if year in conv.index.get_level_values(0):
                for t, v in conv.loc[year].items():
                    conv_cum[t] = conv_cum.get(t, 0) + v
        for i, (t, c) in enumerate(existing.index):
            out.append((year, t, c, NOT_RENOVATED, 'Existing', nren[i]))
            out.append((year, t, c, RENOVATED, 'Existing', ren[i]))
        for t, v in conv_cum.items():
            out.append((year, t, 'Converted', RENOVATED, 'Conversion', v))
        for (t, c, dv), v in new_cum.items():
            out.append((year, t, c, NEW_BUILD, dv, v))
    df = pd.DataFrame(out, columns=['Year', 'Type_lv2', 'Construction_period', 'Renovation_status', 'Development',
                                    'Value'])
    return df, pd.Series(flows, dtype=float)

def project_appliances(p: BuildingParams, annual: pd.DataFrame, appliances: pd.DataFrame,
                       households: pd.DataFrame) -> pd.DataFrame:
    base = annual.iloc[0]
    hh_base = households['Households'].sum()
    per_household = {a: n / hh_base for a, n in appliances.groupby('Type_lv2')['Value'].sum().items()}
    driver = 'Population' if p.households_follow == 'population' else 'Cumulative_Stock'
    rows = []
    for _, r in annual.iterrows():
        hh = hh_base * (r[driver] / base[driver])
        for appliance, ratio in per_household.items():
            n = hh * ratio
            if p.sharing and appliance in LAUNDRY_APPLIANCES:
                n = n * (1 - phase_in_share(r['Year'], p.sharing.start, p.sharing.end, p.sharing.value))
            if p.extended_sharing and appliance in EXTENDED_SHARING_APPLIANCES:
                e = p.extended_sharing
                n = n * (1 - phase_in_share(r['Year'], e.start, e.end, e.value))
            rows.append({'Type_lv2': appliance, 'Year': r['Year'], 'Value': n})
    return pd.DataFrame(rows)
