"""Runoff dictionary boundaries. No inference of source definitions or area."""
from __future__ import annotations

from numeric_contract import safe_unit_family

RUNOFF = {
    "WT07": ("surface_runoff_depth", "amount", "length"),
    "WT08": ("surface_runoff_coefficient", "ratio", "generic_ratio"),
    "WT09": ("surface_runoff_volume", "amount", "volume"),
    "WT10": ("surface_runoff_discharge", "rate", "volume_per_day"),
}


def validate_runoff(row):
    """Use the shared case-sensitive scale whitelist for dimension checks.

    Aliases accepted by the conversion contract remain accepted here. Unknown
    spellings (including ML, which must not become mL) require an explicit unit
    extension; source identity, catchment area and time windows are not inferred.
    """
    spec = RUNOFF.get(row.get("outcome_id"))
    if spec is None:
        return []
    name, metric, family = spec
    oid = row.get("arm_observation_id", "?")
    issues = []
    if row.get("outcome_name_standard") != name or row.get("outcome_metric") != metric:
        issues.append(f"{oid}: Runoff ID requires its distinct name and metric")
    if safe_unit_family(row.get("unit_standard", "")) != family:
        issues.append(f"{oid}: Runoff standard unit does not match depth/coefficient/volume/discharge identity; do not infer catchment area or time")
    return issues
