"""Reproducible raster-reading precision flags and extraction propagation checks.

Flags describe source-reading limits, not statistical uncertainty. Numeric means
and SDs are never changed here. Legacy schema2.2 bundles are read-only inputs.
"""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import re

RULE_VERSION = "2.3.1"
BOUNDS_INTERPRETATION = "pixel_reading_sensitivity_not_statistical_ci"
FLAGS = frozenset({"mean_unresolved", "mean_low_pixel_precision", "sd_unresolved",
                  "sd_low_pixel_precision", "sd_bounds_include_zero", "sd_cap_grid_overlap",
                  "source_feature_ambiguity"})
OBSERVATION_PRECISION_FIELDS = "arm_observation_id,digitization_id,point_id,precision_flags,evidence_reference,precision_note,bounds_interpretation,review_status,reviewer".split(",")
PRECISION_FIELDS = "point_id,panel_id,series_id,year,precision_flags,mean_relative_span,sd_relative_span,sd_min_cap_pixels,sd_min_cap_pixel_error_ratio,mean_lower_bound,mean_upper_bound,sd_lower_bound,sd_upper_bound,mean_display,sd_display,evidence_reference,precision_note,bounds_interpretation,rule_version".split(",")
# These conservative review thresholds do not determine numeric acceptance.
MEAN_RELATIVE_SPAN_THRESHOLD = 0.10
SD_RELATIVE_SPAN_THRESHOLD = 0.50
SD_CAP_PIXEL_ERROR_RATIO_THRESHOLD = 4.0


def _number(value):
    if value in (None, ""):
        return None
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("Non-finite precision input")
    return value


def _csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _array(value, field):
    parsed = json.loads(value) if isinstance(value, str) else value
    if not isinstance(parsed, list) or any(not isinstance(x, str) or not x.strip() for x in parsed) or len(set(parsed)) != len(parsed):
        raise ValueError(f"{field} must be a JSON array of unique nonempty strings")
    return parsed


def _width(row, prefix):
    low, high = _number(row.get(prefix + "_lower_bound")), _number(row.get(prefix + "_upper_bound"))
    if (low is None) != (high is None) or (low is not None and high < low):
        raise ValueError("Invalid precision bounds")
    return None if low is None else high - low


def _relative(width, value):
    if width is None or value is None:
        return None
    if value == 0:
        return None  # Zero uses an explicit nonzero-width rule, never infinity.
    return width / abs(value)


def _display(value, width):
    if value is None:
        return ""
    if width is None or width <= 0:
        return format(value, ".6g")
    # At most two significant digits in the half-span, preserving the numeric
    # result elsewhere for reproducibility. This is a display recommendation.
    decimals = max(0, min(10, 1 - math.floor(math.log10(width / 2))))
    return f"{value:.{decimals}f}"


def _overlap_note(note):
    """Conservative positive wording only; generic 'not an error bar' is ignored."""
    note = note.lower()
    if re.search(r"(?:no|not|without)\s+(?:a\s+)?(?:cap\s+)?(?:overlap|intersection)|没有重叠|无重叠", note):
        return False
    cap = bool(re.search(r"cap|stem|error\s*bar|端帽|误差帽|误差线|竖杆", note))
    guide = bool(re.search(r"grid|guide|reference|dashed|网格|参考线|虚线", note))
    overlap = bool(re.search(r"overlap|joins?|coincid|intersect|near.{0,35}(?:grid|guide|reference)|重叠|相交|贴近", note))
    return cap and guide and overlap


def _review_flags(review, point_ids):
    if review is None:
        return {}
    if not isinstance(review, dict) or review.get("schema_version") != "1" or not str(review.get("reviewer", "")).strip():
        raise ValueError("precision_review.json requires schema_version1 and reviewer")
    records = review.get("point_flags")
    if not isinstance(records, list):
        raise ValueError("precision review point_flags must be an array")
    out = {}
    for row in records:
        pid = row.get("point_id")
        if pid not in point_ids or pid in out:
            raise ValueError("Unknown or duplicate precision-review point")
        flags = _array(row.get("flags"), "reviewer flags")
        if not flags or not set(flags) <= FLAGS or not str(row.get("evidence_note", "")).strip():
            raise ValueError("Reviewer flags require supported codes and a specific evidence_note")
        out[pid] = (flags, row["evidence_note"], review["reviewer"])
    return out


def compute_precision_records(rows, first_points, calibration, independent_points=None,
                              independent_calibration=None, reviewer_flags=None):
    """Derive flags from accepted outputs plus frozen reader geometry/notes.

    Explicit reviewer flags can add warnings; they cannot suppress automatic
    warnings or supply a missing numerical SD.
    """
    panels = {p["panel_id"]: p for p in calibration["panels"]}
    panels2 = {p["panel_id"]: p for p in (independent_calibration or calibration)["panels"]}
    review = _review_flags(reviewer_flags, {row["point_id"] for row in rows})
    results = []
    for row in rows:
        pid = row["point_id"]
        key = (row["panel_id"], row["series_id"], row["year"])
        first = first_points[key]
        second = independent_points.get(key) if independent_points is not None else None
        mean, sd = _number(row.get("mean_value")), _number(row.get("sd_value"))
        mw, sw = _width(row, "mean"), _width(row, "sd")
        mr, sr = _relative(mw, mean), _relative(sw, sd)
        flags, evidence, notes = set(), [], []
        cap_pixels, cap_ratios = [], []
        for reading, panel, filename in [(first, panels[key[0]], "raw_points_first.csv"),
                                         (second, panels2.get(key[0]), "raw_points_independent.csv")]:
            if reading is None:
                continue
            reference = filename + "#point_id=" + pid
            evidence.append(reference)
            note = reading.get("notes", "")
            if _overlap_note(note):
                flags.add("sd_cap_grid_overlap")
                notes.append(f"{reference}: {note}")
            tagged = re.findall(r"\[precision:([a-z_]+)\]", note)
            if any(flag not in FLAGS for flag in tagged):
                raise ValueError("Unknown explicit precision tag in raw-reader notes")
            flags.update(tagged)
            if tagged:
                notes.append(f"{reference}: {note}")
            top, cap = _number(reading.get("mean_y")), _number(reading.get("upper_y"))
            if reading.get("error_status") == "readable" and top is not None and cap is not None:
                error = _number(panel.get("pixel_error", 1.5))
                if error is None or error <= 0 or top <= cap:
                    raise ValueError("Invalid readable cap geometry for precision review")
                cap_pixels.append(top - cap)
                cap_ratios.append((top - cap) / error)
        if mean is None:
            flags.add("mean_unresolved")
        elif (mr is not None and mr >= MEAN_RELATIVE_SPAN_THRESHOLD) or (mean == 0 and mw and mw > 0):
            flags.add("mean_low_pixel_precision")
        if sd is None:
            flags.add("sd_unresolved")
        else:
            if sd <= 0:
                raise ValueError("Accepted SD must be positive; never infer zero")
            if (sr is not None and sr >= SD_RELATIVE_SPAN_THRESHOLD) or (cap_ratios and min(cap_ratios) <= SD_CAP_PIXEL_ERROR_RATIO_THRESHOLD):
                flags.add("sd_low_pixel_precision")
            if _number(row.get("sd_lower_bound")) is not None and _number(row["sd_lower_bound"]) <= 0:
                flags.add("sd_bounds_include_zero")
        if pid in review:
            extra, note, reader = review[pid]
            flags.update(extra)
            evidence.append("precision_review.json#point_id=" + pid)
            notes.append(f"Explicit reviewer {reader}: {note}")
        descriptions = {
            "mean_unresolved": "Mean is unavailable; do not fill a numerical estimate.",
            "mean_low_pixel_precision": "Mean has low pixel-reading precision relative to its value.",
            "sd_unresolved": "SD is unresolved/unreadable; retain known SD type and leave its value blank, never zero.",
            "sd_low_pixel_precision": "SD has low pixel-reading precision: reading-span/SD or short cap height triggers review.",
            "sd_bounds_include_zero": "The SD pixel-reading lower bound reaches zero; this is not an estimated zero SD.",
            "sd_cap_grid_overlap": "SD cap/stem overlaps or meets a grid/reference guide; the line is not an exact independent cap endpoint.",
            "source_feature_ambiguity": "A reviewer identified a source-feature ambiguity; retain the specific evidence note.",
        }
        explanation = " ".join(f"[{flag}] {descriptions[flag]}" for flag in sorted(flags))
        explanation += " Pixel bounds are reading sensitivity, not statistical confidence intervals. Computed decimal digits are not source precision."
        if notes:
            explanation += " Evidence: " + "; ".join(notes)
        data = dict(point_id=pid, panel_id=key[0], series_id=key[1], year=key[2],
                    precision_flags=json.dumps(sorted(flags), separators=(",", ":")),
                    mean_relative_span=mr, sd_relative_span=sr,
                    sd_min_cap_pixels=min(cap_pixels) if cap_pixels else None,
                    sd_min_cap_pixel_error_ratio=min(cap_ratios) if cap_ratios else None,
                    mean_lower_bound=row.get("mean_lower_bound", ""), mean_upper_bound=row.get("mean_upper_bound", ""),
                    sd_lower_bound=row.get("sd_lower_bound", ""), sd_upper_bound=row.get("sd_upper_bound", ""),
                    mean_display=_display(mean, mw), sd_display=_display(sd, sw),
                    evidence_reference=json.dumps(evidence, separators=(",", ":")), precision_note=explanation.strip(),
                    bounds_interpretation=BOUNDS_INTERPRETATION, rule_version=RULE_VERSION)
        results.append({field: "" if data[field] is None else format(data[field], ".10g") if isinstance(data[field], float) else str(data[field])
                        for field in PRECISION_FIELDS})
    return results


def derive_precision_records(bundle_dir):
    """Validate/recompute a bundle, then derive flags without changing its files."""
    from digitize_from_points import validate_bundle, read_points, compute
    root = Path(bundle_dir)
    errors = validate_bundle(root)
    if errors:
        raise ValueError("Invalid figure bundle: " + "; ".join(errors))
    cal = _json(root / "calibration.json")
    first = read_points(root / "raw_points_first.csv")
    independent = (root / "raw_points_independent.csv").is_file()
    second = read_points(root / "raw_points_independent.csv") if independent else None
    cal2 = _json(root / "independent_calibration.json") if independent else None
    review = _json(root / "precision_review.json") if (root / "precision_review.json").is_file() else None
    return compute_precision_records(compute(cal, first, cal2, second), first, cal, second, cal2, review)


def required_flags_for_link(record, link):
    flags = _array(record["precision_flags"], "precision_flags")
    return [flag for flag in flags if not (
        flag.startswith("mean_") and link.get("mean_source") != "digitized" or
        flag.startswith("sd_") and link.get("uncertainty_source") != "digitized" and
        not (flag == "sd_unresolved" and link.get("uncertainty_source") == "unavailable"))]


def validate_precision_propagation(bundle_dir, observation_rows, digitization_links, precision_rows):
    """Return actionable blockers for missing/incorrect precision propagation.

    The caller owns CSV-header validation and structural bundle errors. This
    function also catches malformed JSON, orphan/duplicate sidecar references,
    copied generic text, wrong flags and SD imputation. Acknowledging a flag
    does not resolve the underlying unreadable source or approve analysis.
    """
    errors = []
    try:
        expected = {row["point_id"]: row for row in derive_precision_records(bundle_dir)}
    except (OSError, ValueError, KeyError, TypeError) as error:
        return [f"precision bundle cannot be verified: {error}"]
    observations = {row.get("arm_observation_id"): row for row in observation_rows}
    associated = {}
    for link in digitization_links:
        key = (link.get("arm_observation_id"), link.get("digitization_id"), link.get("point_id"))
        if key in associated:
            errors.append(f"{key}: duplicate precision graph link")
        associated[key] = link
    supplied = {}
    for row in precision_rows:
        key = (row.get("arm_observation_id"), row.get("digitization_id"), row.get("point_id"))
        if key in supplied or key not in associated:
            errors.append(f"{key}: duplicate or orphan observation_precision row")
        supplied[key] = row
    for key, link in associated.items():
        aid, _, pid = key
        prefix = f"{aid}/{pid}"
        if pid not in expected or aid not in observations:
            errors.append(prefix + ": precision link has no source point/core record")
            continue
        record = expected[pid]
        required = required_flags_for_link(record, link)
        row = supplied.get(key)
        if not required and row is None:
            continue
        if row is None:
            errors.append(prefix + ": observation_precision missing required flags " + ",".join(required))
            continue
        try:
            flags = _array(row.get("precision_flags"), "precision_flags")
            refs = _array(row.get("evidence_reference"), "evidence_reference")
            if set(flags) != set(required):
                errors.append(prefix + ": precision_flags must exactly match applicable recomputed flags " + ",".join(required))
            if not set(_array(record["evidence_reference"], "source evidence references")) <= set(refs):
                errors.append(prefix + ": precision evidence_reference omits frozen reader provenance")
            if row.get("bounds_interpretation") != BOUNDS_INTERPRETATION:
                errors.append(prefix + ": pixel sensitivity must not be labelled statistical CI")
            if row.get("review_status") != "reviewed" or not str(row.get("reviewer", "")).strip():
                errors.append(prefix + ": precision acknowledgement needs a named reviewed status")
            note = str(row.get("precision_note", ""))
            core_note = observations[aid].get("extraction_notes", "")
            for flag in required:
                if f"[{flag}]" not in note or f"[{flag}]" not in core_note:
                    errors.append(prefix + f": specific [{flag}] must reach precision_note and core extraction_notes; generic approximate is insufficient")
            if "sd_unresolved" in required and (observations[aid].get("uncertainty_value") or observations[aid].get("uncertainty_type") != "SD"):
                errors.append(prefix + ": known unresolved SD must retain type SD and blank value")
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            errors.append(prefix + f": malformed precision sidecar: {error}")
    return errors
