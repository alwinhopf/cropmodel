"""Independent DSSAT and APSIM execution and parsing."""
__version__ = "0.1.0"
from .sampling import sampling_strategy, select_cropland_samples, build_sampling_grid
from .sampling import sampling_grid_identity
from .env_sampling import (
    select_env_stratified_samples,
    build_env_stratified_grid,
    build_domain_env_stratified_grid,
    stratified_mean_and_se,
)
from .grid_boundary import grid_boundary_key
from .cell_geometry import audit_cells, cell_intersections

from .engine import (
    LAT_COLUMN,
    LONG_COLUMN,
    POINT_ID_COLUMN,
    MASTER_ROW_COLUMN,
    MASTER_COL_COLUMN,
    MASTER_SPACING_COLUMN,
    create_grid_points,
    create_master_grid_points,
    derive_nested_grid_points,
    append_utf8,
    safe_write_lines,
    write_sequence_phase_file,
    load_existing_points,
    extend_weather_repeat_single_ignore_partial,
    write_dssbatch,
    write_dssbatch_sequence,
    normalize_treatment_list,
    run_dssat,
    run_simulation,
    _write_dssbatch,
    _write_dssbatch_sequence,
    _run_dssat,
    _normalize_treatment_list,
    _read_csv_safe,
    _merge_supplemental,
    _build_result_rows,
    _run_simulation,
    _run_one_point,
)
from .output_parser import (
    parse_timeseries,
    parse_plantgro,
    parse_plantn,
    parse_summary,
    parse_evaluate,
    parse_csv,
    parse_dssat_output,
    read_run_directory,
    yyddd_to_date,
)

from .core import RunSpec, RunResult, run, run_grid
from .adapters import DSSATAdapter, APSIMAdapter
from .daycent import write_daycent_schedule, daycent_mapping, clone_daycent_crop, read_report as read_daycent_report
from .daycent_study import run_daycent_study, prepare_daycent_study, execute_daycent_manifest
__all__ = [name for name in globals() if not name.startswith("_")]
