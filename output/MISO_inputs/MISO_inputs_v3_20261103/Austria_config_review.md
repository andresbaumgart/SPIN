# Austria stock-driven config — review

Reviewed against `EU_stock_scenarios_v2` and the stock-driven checks in
`src/preprocessing/checks/MISO2_stock_driven_checks.py` (2026-10-22, second and third pass 2026-11-02, fourth pass 2026-11-03).
Only open items are listed; fixed, answered and superseded items are in `Austria_config_fixed_issues.md`.
No file in this folder except the md files was changed; all fixes were applied to a copy.

## Status (2026-11-03, fourth pass)

| | |
|---|---|
| Config as delivered | **Does not load**: fails on R14 only. |
| Working copy with R14 fixed | Loads with **all** optional groups, incl. energy feedback. All checks pass. |
| Run without feedback | Completes (287 s). Outputs: `model_output_data/Austria_stock_driven_2026-11-03/`. |
| Run with feedback | Runs, but **diverges** again (balance error 1.5e87): hydro_ror 6.1e3 MW (2025) → 2.3e5 (2026) → 3.7e10 (2030). Cause R15. With R15 corrected in the copy (p3/p5 × 1e-3) it is stable, but no power plant is ever built beyond the projection (R7). |

Fixed since the third pass (moved to `Austria_config_fixed_issues.md`): R2–R6, R10, D3, D4, D17, most of R8 and R9.

Blocking:

| # | File | Problem | Fix in the copy |
|---|---|---|---|
| R14 | `MISO2_Energy_Operational`, Cover | Replaces R1 (the cached counts are now there). Rows 26–27 still list `Time` (*Age cohort*) and a second `Energy_carrier`, so ODYM sees 5 row aspects and fails against `rgjt`. `No_Cols = COUNTA(values!1:1)-COUNTA(values!A1:E1)` subtracts 5 index columns instead of 3: 75 instead of 77, so 2099–2100 would not be read. | Rows 26–27 cleared, `No_Cols` = 77. |
# Done: Redundant categories removed; numbers updated
| R15 | `MISO2_Energy_p3`, `MISO2_Energy_p5` | Values are ~1000× too high for GJ/t: steel 7203, plastic 11207, nickel 73664 (p3), i.e. kWh/t or MJ/t. All other energy inputs (Operational: GJ/yr) are in GJ. Processing energy E_20_3 = 3.9e10 GJ in 2025, 35× Austria's total final energy; this alone drives the divergence. The Cover unit says `yr` (see D14). | Only as a test: × 1e-3. Not in the saved run. |
# Done: Replaced all units with GJ/t (originally GJ/kt, explaining "1000x too high")

Not blocking, but probably not intended:

| # | File | Problem |
|---|---|---|
| R7 | `MISO2_Stock_Intensity_Capacity` | Changed from 1 to 1e-5 MW per GJ/yr. That is now too **low**: 1e-5 means a capacity factor of 3.2 (`1 / (31 536 × CF)`), physically ≤ 1. Realistic values are 3e-5 (CF ≈ 1, base load) to 3e-4 (PV, CF ≈ 0.12), per plant type. With 1e-5 the feedback never binds: hydro_ror needs 1.1e8 × 0.41 × 1e-5 ≈ 1.2e3 MW from electricity demand, far below the 6.1e3 MW projection. |
| R8 | `MISO2_MaterialIntensity_Functions` | 23 of 28 vehicles fixed. Still no match: `veh_bus_bev`, `veh_bus_icev`, `veh_motorcycle_bev`, `veh_motorcycle_icev`, `veh_tram_train` (classification: `veh_buses_*`, `veh_motorcycles_*`, `veh_tram_train_electric`). These 5 still carry no material. |
# Done: Corrected spelling in MaterialIntensity_Functions
| R9 | `MISO2_Export_p8_shares`, `Import_p8_shares_secondary` | Typo `build_nr_unrr` (should be `build_nr_unr`), row dropped. `Import_p8_shares` is correct. |
# Done: Fixed typo
| R11 | Cover `Dataset_ID` (cell B9) | Still the old IDs: `Stock_Initialization` has `MISO2_Function_Initialization`, `Lifetimes_deviation` has `MISO2_Lifetimes`, `WasteRate_unrecov_p9` has `MISO2_WasteRate_recov_p9`. Harmless (ODYM reads by file name), but misleading. Stock_Initialization has no rows for the 8 `_tr`/`_tr_his` end-uses; fine, they start at 0. |
# Done: Updates Covers
| R12 | Leftover files | Still in the folder: `MISO2_Function_Initialization_v1.xlsx`, `MISO2_WasteRate_recov_p7_new.xlsx`, `MISO2_Energy_Supply_Mix_v1 (1).xlsx` (now differs from the registered file: old version without the placeholder rows). They are not registered, so the run ignores them. |
# Done: Removed
| R13 | Formulas in values | Supply mix fixed. Still: `MaterialIntensity_Functions`, 804 cells of `heat_ac` (`=18.45/3.5`), and `properties`, `SB_Material!D22:D24` (`=TRUE()`). |
# Done: Formulas removed

Model questions (unchanged from the third pass):
- **Renovation.** `build_*_unr` shrinks while `build_*_tr` grows. The stock-driven model has no transfer between
  end-uses, so a renovated building is built as a new `_tr` cohort with its full material intensity, and the
  `_unr` stock that is no longer needed sleeps or is demolished (depending on `negative_inflow`). If `_tr` is meant
  as "same building, renovated", its material intensity should hold only the renovation material, and the `_unr`
  decline must not be counted as demolition waste. Needs a decision.
- **2025 front-loading.** Inflow F_9_10 is 218 Mt in 2025, 116 Mt in 2030; end-of-life outflow 207 → 92 Mt. Driven
  by infrastructure (aggregates 148 Mt of the 218) with a nearly flat projection, i.e. much of the initial stock is
  in cohorts already past their mean lifetime. Check the cohort distribution of infrastructure in
  `Stock_Initialization` against `Lifetimes`.

Results without feedback (2026-11-03), placeholders D6, D13 still in:

| | 2025 | 2030 | 2050 | 2100 |
|---|---|---|---|---|
| Material stock S_10 (Mt) | 2687 | 2803 | 3337 | 4988 |
| of which aggregates / concrete / asphalt | 1368 / 668 / 332 | 1450 / 716 / 353 | 1829 / 810 / 448 | 3005 / 956 / 745 |
| of which iron_steel | 48.5 | 54.6 | 70.3 | 98.6 |
| Domestic extraction F_0_1 (Mt/yr) | 159 | 10 | 20 | 19 |
| Inflow to stock F_9_10 | 218 | 116 | 92 | 155 |
| End-of-life outflow F_10_11 | 207 | 92 | 66 | 123 |
| Recycling / downcycling | 0 / 0 | 84 / 8 | 42 / 17 | 83 / 34 |
| Energy recovery F_13_20 | 0 | 41 | 17 | 34 |
| Operational energy E_20_10 (PJ/yr): electricity / oil / biomass / gas | 115 / 273 / 86 / 42 | 114 / 289 / 84 / 41 | | |

Almost unchanged from the third pass (+16 Mt stock): the vehicles now carry material, but little mass compared with
buildings and infrastructure. Operational energy is now plausible (≈ 520 PJ/yr in total, against ≈ 1100 PJ of
Austrian final energy; industry is not an end-use). Process balance error unchanged at 6e-5 (tolerance 1e-5).

Reproduce: session scratchpad `repro/prepare_copy_v3.sh <dir>` (freezes formulas to cached values, then R14), then
`run_model.py <dir> <out> [--feedback]`; `scale_processing_energy.py <dir>` for the R15 test.

## Open from earlier passes

Deferred by the config side:

| # | File | Problem |
|---|---|---|
| N5 | `MISO2_WasteRate_{recov,unrecov}_p7/p9` | All four files are 0 everywhere. The old p7 rates and the `concrete` values in `unrecov_p9` (D7/D8) are gone. Manufacturing and construction produce no waste. `# Ignore for now` |
| N8 | WasteRate p7/p9 | Year header mixed: `2024` is a number, `2025`–`2100` are text (C11). `# Ignore for now` |
| N10 | `MISO2_Lifetimes_interventions` | Contains material columns; the loader warns and ignores them (lifetimes are `rgt`). `# Ignore for now` |
| C11 | All files except `MaterialIntensity` and `Stock_Initialization` | Year headers stored as text (`'2024'`). ODYM converts them, but the EU files use numbers. `# No change for now` |
| C12 | All Cover sheets | `No_Rows`/`No_Cols` are Excel formulas. ODYM reads the cached value, so a file saved by a tool that does not recalculate (openpyxl, pandas) loses them and fails to load (R1 is such a case). Write numbers instead. `# No change for now` |
| C19 | Cover sheets | Dates in mixed formats (`05.05.2026` as text, datetimes elsewhere). `# No change for now` |

## Open data issues (values)

Most parameters are visibly placeholders: constant over time, and often equal across all materials or end-uses.

| # | Parameter | Observation | Why it matters / suggested action |
|---|---|---|---|
| D6 | `MISO2_Rate{Collection,Recycling,Downcycling,EnergyRecovery}` | Flat 0.99 / 0.4 / 0.2 / 0.2 for every material, end-use and year. | Energy recovery of 20 % of concrete, bricks, steel is physically meaningless. Needs material-specific rates. |
| D9 | `Aggr_recycling_split` vs `Split_material`, concrete | Recycling returns a different composition (0.9 aggregates / 0.1 cement) than the material split assigns. | Check consistency. |
| D13 | `MISO2_Energy_p7`, `_p9`, `_Intensity_sec` | Zero everywhere. | No manufacturing/construction energy, energy recovery yields no energy. |
| D14 | `MISO2_Energy_p1/p11/p13_*/p14` | Flat 0.1 for all materials. `Energy_p3`/`p5` see R15. | Placeholders; please state units in the Cover (all say `yr`). |
| D15 | `MISO2_Lifetimes_deviation` | 0.2 everywhere; lifetimes constant over time. | Placeholder. |
| D16 | `MISO2_Import_p*_shares_secondary` | Flat 0.2. | Placeholder. |
| D18 | Trade p8 | Import/export p8 and secondary shares only set for 3 end-uses. | Intended? |
