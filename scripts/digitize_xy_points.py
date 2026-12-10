#!/usr/bin/env python3
"""Reproducible Cartesian readings, with explicit context and uncertainty types.

This module measures supplied coordinates; it does not recognize visual features,
resolve units, or establish that two named readers actually read independently.
Legacy bar/SD bundles remain the responsibility of digitize_from_points.py.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import re
import shutil
import struct
import uuid

from digitize_from_points import digest, finite, read_json, safe_relative, solve3
from path_safety import new_directory

VERSION = "2.4.0"
BUNDLE_FORMAT = "xy_v1"
POINT_FIELDS = "point_id,panel_id,series_id,context_id,position_id,reader_id,mean_x,mean_y,lower_x,lower_y,upper_x,upper_y,mean_status,uncertainty_status,uncertainty_type,notes".split(",")
VALUE_FIELDS = "point_id,panel_id,series_id,context_id,position_id,outcome,crop,source_pdf_page,table_figure_id,axis_unit_raw,output_unit,unit_status,unit_factor,axis_mean_value,axis_uncertainty_value,mean_value,uncertainty_value,uncertainty_type,mean_status,uncertainty_status,mean_usable,uncertainty_usable,first_axis_mean,second_axis_mean,first_axis_uncertainty,second_axis_uncertainty,axis_mean_lower_bound,axis_mean_upper_bound,axis_uncertainty_lower_bound,axis_uncertainty_upper_bound,precision_flags,evidence_reference,bounds_interpretation,first_reader,independent_reader,notes".split(",")
UNCERTAINTY_TYPES = {"SD", "SE", "SEM", "CI95_lower_upper", "none", "unclear"}
BOUNDS_INTERPRETATION = "pixel_reading_sensitivity_not_statistical_ci"
SEMANTIC_PANEL_FIELDS = ("panel_id", "image", "sha256", "width", "height", "source_pdf_page", "table_figure_id", "crop", "outcome", "coordinate_system", "value_axis", "axis_direction", "axis_scale", "axis_unit_raw", "output_unit", "unit_status", "unit_factor", "unit_kind", "output_unit_kind", "unit_evidence", "legend", "contexts", "expected_point_ids")


def image_dimensions(path):
    """Read actual PNG/JPEG size metadata without adding an image dependency."""
    data = Path(path).read_bytes()
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        if len(data) < 33 or data[8:12] != b"\x00\x00\x00\r" or data[12:16] != b"IHDR":
            raise ValueError("Malformed PNG dimensions")
        dimensions = struct.unpack(">II", data[16:24])
    elif data.startswith(b"\xff\xd8"):
        i, dimensions = 2, None
        while i < len(data):
            if data[i] != 0xff:
                raise ValueError("Malformed JPEG marker")
            while i < len(data) and data[i] == 0xff:
                i += 1
            if i >= len(data):
                break
            marker = data[i]
            i += 1
            if marker in {0xda, 0xd9}:
                break
            if marker in {0x01, 0xd8, *range(0xd0, 0xd8)}:
                continue
            if i + 2 > len(data):
                raise ValueError("Truncated JPEG segment")
            size = int.from_bytes(data[i:i+2], "big")
            if size < 2 or i + size > len(data):
                raise ValueError("Invalid JPEG segment length")
            if marker in {0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf}:
                if size < 8:
                    raise ValueError("Malformed JPEG dimensions")
                dimensions = (int.from_bytes(data[i+5:i+7], "big"), int.from_bytes(data[i+3:i+5], "big"))
                break
            i += size
        if dimensions is None:
            raise ValueError("JPEG contains no supported frame dimensions")
    else:
        raise ValueError("XY source panels must be PNG or JPEG with verifiable dimensions")
    if not all(dimensions):
        raise ValueError("Source image dimensions must be positive")
    return dimensions


def verify_panel_image(path, panel):
    if digest(path) != panel["sha256"]:
        raise ValueError("Source panel changed before reading")
    if image_dimensions(path) != (panel["width"], panel["height"]):
        raise ValueError("Declared panel dimensions differ from actual image metadata")


def required_text(obj, name):
    value = obj.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Nonblank {name} required")
    return value


def unique(items, key, label):
    result = {}
    for item in items:
        value = required_text(item, key)
        if value in result:
            raise ValueError(f"Duplicate {label}: {value}")
        result[value] = item
    if not result:
        raise ValueError(f"Empty {label}")
    return result


def read_points(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != POINT_FIELDS:
            raise ValueError("Point CSV must exactly match POINT_FIELDS")
        rows = list(reader)
    return point_index(rows)


def point_index(rows):
    result, identities = {}, set()
    for row in rows:
        if set(row) != set(POINT_FIELDS) or any(v is None for v in row.values()):
            raise ValueError("Malformed XY point row")
        pid = required_text(row, "point_id")
        identity = tuple(required_text(row, k) for k in ("panel_id", "series_id", "context_id", "position_id"))
        if pid in result or identity in identities:
            raise ValueError("Duplicate point ID or semantic position")
        required_text(row, "reader_id")
        if row["mean_status"] not in {"readable", "unreadable"}:
            raise ValueError("Invalid mean_status")
        if row["uncertainty_status"] not in {"readable", "unreadable", "below_resolution", "not_reported"}:
            raise ValueError("Invalid uncertainty_status")
        if row["uncertainty_type"] not in UNCERTAINTY_TYPES:
            raise ValueError("Unsupported uncertainty_type; never relabel to SD")
        identities.add(identity)
        result[pid] = row
    return result


def validate_panel(panel):
    for key in ("panel_id", "image", "table_figure_id", "crop", "outcome", "axis_unit_raw", "unit_evidence"):
        required_text(panel, key)
    if not re.fullmatch(r"[a-fA-F0-9]{64}", required_text(panel, "sha256")):
        raise ValueError("Panel SHA256 required")
    for key in ("width", "height", "source_pdf_page"):
        if not isinstance(panel.get(key), int) or isinstance(panel[key], bool) or panel[key] <= 0:
            raise ValueError(f"Positive integer {key} required")
    if panel.get("coordinate_system") != "cartesian":
        raise ValueError("Only Cartesian numerical axes supported; printed polar/radar labels do not require this reader")
    if panel.get("value_axis") not in {"x", "y"} or panel.get("axis_direction") not in {"increasing", "decreasing"}:
        raise ValueError("Explicit value_axis and pixel-axis direction required")
    if panel.get("axis_scale") not in {"linear", "log"}:
        raise ValueError("Numerical linear/log axis required")
    if panel.get("unit_status") not in {"confirmed", "unresolved"}:
        raise ValueError("Explicit unit_status required")
    if panel.get("unit_kind") not in {"absolute", "percent", "fraction", "unknown"}:
        raise ValueError("Explicit unit_kind required")
    if panel["unit_status"] == "confirmed":
        required_text(panel, "output_unit")
        factor = finite(panel.get("unit_factor"))
        if factor <= 0 or panel["unit_kind"] == "unknown":
            raise ValueError("Confirmed units require positive factor and known kind")
        output_kind = panel.get("output_unit_kind")
        if output_kind not in {"absolute", "percent", "fraction"}:
            raise ValueError("Confirmed output_unit_kind required")
        source_kind = panel["unit_kind"]
        if source_kind in {"percent", "fraction"} or output_kind in {"percent", "fraction"}:
            expected = {("percent", "fraction"): .01, ("fraction", "percent"): 100.,
                        ("percent", "percent"): 1., ("fraction", "fraction"): 1.}.get((source_kind, output_kind))
            if expected is None or not math.isclose(factor, expected, rel_tol=1e-12, abs_tol=0):
                raise ValueError("Percent/fraction conversion conflicts with explicit axis/output kind")
    elif panel.get("unit_factor") not in (None, "") or panel.get("output_unit") not in (None, "") or panel.get("output_unit_kind") not in (None, "", "unknown"):
        raise ValueError("Unresolved unit must not advertise a conversion/output unit")
    legend = unique(panel.get("legend", []), "series_id", "panel legend")
    for item in legend.values():
        required_text(item, "source_label")
        required_text(item, "visual_mapping")
    contexts = unique(panel.get("contexts", []), "context_id", "panel context")
    for item in contexts.values():
        required_text(item, "definition")
        for position in unique(item.get("positions", []), "position_id", "context position").values():
            required_text(position, "definition")
    expected = panel.get("expected_point_ids")
    if not isinstance(expected, list) or not expected or any(not isinstance(x, str) or not x.strip() for x in expected) or len(set(expected)) != len(expected):
        raise ValueError("Explicit visually inventoried expected_point_ids required")
    return legend, contexts


def calibration(panel):
    validate_panel(panel)
    anchors = panel.get("anchors", [])
    if len(anchors) < 3:
        raise ValueError("Three noncollinear calibration anchors required")
    coords, values = [], []
    for point in anchors:
        x, y, value = (finite(point[k]) for k in ("x", "y", "value"))
        if not 0 <= x < panel["width"] or not 0 <= y < panel["height"]:
            raise ValueError("Calibration coordinate outside image")
        if panel["axis_scale"] == "log":
            if value <= 0:
                raise ValueError("Log calibration needs positive axis values")
            value = math.log(value)
        coords.append([x, y, 1.])
        values.append(value)
    if len(set(values)) < 2:
        raise ValueError("Calibration needs two distinct axis values")
    matrix = [[sum(r[i]*r[j] for r in coords) for j in range(3)] for i in range(3)]
    vector = [sum(r[i]*v for r, v in zip(coords, values)) for i in range(3)]
    a, b, c = solve3(matrix, vector)
    primary, other = (a, b) if panel["value_axis"] == "x" else (b, a)
    if abs(primary) <= abs(other) or (primary > 0) != (panel["axis_direction"] == "increasing"):
        raise ValueError("Calibration contradicts declared value axis or direction")
    tolerance = finite(panel.get("calibration_tolerance_pixels", 2))
    if tolerance <= 0 or max(abs(a*x+b*y+c-v) for (x,y,_),v in zip(coords,values)) > abs(primary)*tolerance:
        raise ValueError("Calibration anchors exceed pixel residual tolerance")
    def value_at(x, y):
        v = a*x+b*y+c
        return math.exp(v) if panel["axis_scale"] == "log" else v
    return value_at


def read_one(row, panel):
    value_at = calibration(panel)
    pixel_error = finite(panel.get("pixel_error", 1.5))
    if pixel_error <= 0:
        raise ValueError("Positive pixel_error required")
    def endpoint(prefix):
        raw = [row[prefix + "_" + axis] for axis in ("x", "y")]
        if not any(str(v).strip() for v in raw):
            return None
        if not all(str(v).strip() for v in raw):
            raise ValueError("Endpoint requires both x and y")
        x, y = map(finite, raw)
        if not 0 <= x < panel["width"] or not 0 <= y < panel["height"]:
            raise ValueError("Point coordinate outside image")
        value = value_at(x, y)
        bounds = [value_at(x+dx, y+dy) for dx in (-pixel_error, pixel_error) for dy in (-pixel_error, pixel_error)]
        return value, min(bounds), max(bounds)
    mean, lower, upper = [endpoint(k) for k in ("mean", "lower", "upper")]
    if row["mean_status"] == "readable" and mean is None:
        raise ValueError("Readable mean requires coordinates")
    kind, status = row["uncertainty_type"], row["uncertainty_status"]
    if kind == "none" and (status != "not_reported" or lower is not None or upper is not None):
        raise ValueError("Absent uncertainty requires not_reported and no cap coordinates")
    if kind != "none" and status == "not_reported":
        raise ValueError("Known/unclear plotted error cannot be relabelled not_reported")
    if lower and upper and lower[0] >= upper[0]:
        raise ValueError("Lower endpoint must be numerically below upper endpoint")
    if mean and ((lower and lower[0] >= mean[0]) or (upper and upper[0] <= mean[0])):
        raise ValueError("Error endpoints must bracket the mean; identical caps never establish zero error")
    value = low = high = None
    if status == "readable" and kind != "unclear":
        if mean is None or not (lower or upper):
            raise ValueError("Readable uncertainty requires mean and endpoint coordinates")
        if kind == "CI95_lower_upper":
            if not lower or not upper:
                raise ValueError("CI requires both absolute endpoints")
            value, low, high = (lower[0], upper[0]), (lower[1], upper[1]), (lower[2], upper[2])
        elif kind in {"SD", "SE", "SEM"}:
            widths = []
            if lower:
                widths.append((mean[0]-lower[0], max(0., mean[1]-lower[2]), mean[2]-lower[1]))
            if upper:
                widths.append((upper[0]-mean[0], max(0., upper[1]-mean[2]), upper[2]-mean[1]))
            if len(widths) == 2 and abs(widths[0][0]-widths[1][0]) > max(w[2]-w[1] for w in widths):
                raise ValueError("Asymmetric endpoints cannot be represented as one symmetric SD/SE/SEM")
            value, low, high = widths[-1]
    return dict(mean=mean[0] if mean else None, mean_low=mean[1] if mean else None,
                mean_high=mean[2] if mean else None, uncertainty=value, uncertainty_low=low,
                uncertainty_high=high, endpoints={"lower": lower, "upper": upper})


def formatted(value):
    if value is None:
        return ""
    if isinstance(value, (tuple, list)):
        return ";".join(formatted(x) for x in value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Non-finite calculated value")
        return format(value, ".12g")
    return str(value)


def scaled(value, factor):
    if value is None:
        return None
    return tuple(x*factor for x in value) if isinstance(value, tuple) else value*factor


def compute(cal, points, independent_cal=None, independent_points=None):
    panels = unique(cal.get("panels", []), "panel_id", "panel")
    if bool(independent_cal) != (independent_points is not None):
        raise ValueError("Independent points and calibration must be supplied together")
    points = point_index(list(points.values()) if isinstance(points, dict) else points)
    others = None
    if independent_points is not None:
        independent_points = point_index(list(independent_points.values()) if isinstance(independent_points, dict) else independent_points)
        others = unique(independent_cal.get("panels", []), "panel_id", "independent panel")
        if set(panels) != set(others) or set(points) != set(independent_points):
            raise ValueError("Independent panel and point inventories must match")
        for field in ("paper_id", "source_pdf_sha256"):
            if cal.get(field) != independent_cal.get(field):
                raise ValueError("Independent PDF/paper identity mismatch")
        for pid, panel in panels.items():
            for field in SEMANTIC_PANEL_FIELDS:
                if panel.get(field) != others[pid].get(field):
                    raise ValueError(f"Independent panel semantic mismatch: {pid}.{field}")
    for pid, panel in panels.items():
        validate_panel(panel)
        actual = {key for key, row in points.items() if row["panel_id"] == pid}
        if actual != set(panel["expected_point_ids"]):
            raise ValueError(f"Visual point inventory mismatch for {pid}")
    result = []
    for point_id, row in points.items():
        if row["panel_id"] not in panels:
            raise ValueError("Unknown point panel")
        panel = panels[row["panel_id"]]
        legend, contexts = validate_panel(panel)
        if row["series_id"] not in legend or row["context_id"] not in contexts:
            raise ValueError("Point series/context absent from panel-specific definitions")
        if row["position_id"] not in {p["position_id"] for p in contexts[row["context_id"]]["positions"]}:
            raise ValueError("Position absent from context definition")
        first = read_one(row, panel)
        other = independent_points[point_id] if independent_points is not None else None
        if other:
            if other["reader_id"].strip().casefold() == row["reader_id"].strip().casefold():
                raise ValueError("Distinct actual independent reader required")
            for field in ("panel_id", "series_id", "context_id", "position_id", "uncertainty_type"):
                if row[field] != other[field]:
                    raise ValueError(f"Independent point identity/type mismatch: {point_id}.{field}")
        second = read_one(other, others[row["panel_id"]]) if other else None
        def reading_status(field):
            if row[field] != "readable":
                return row[field]
            if other is None:
                return "single_read"
            if other[field] != "readable":
                return other[field]
            return "candidate"
        ms = reading_status("mean_status")
        if ms == "candidate":
            tolerance = max(v["mean_high"]-v["mean_low"] for v in (first, second))
            ms = "cross_read_agree" if abs(first["mean"]-second["mean"]) <= tolerance else "cross_read_disagree"
        us = reading_status("uncertainty_status")
        kind = row["uncertainty_type"]
        if kind == "unclear":
            us = "type_unresolved"
        elif us == "candidate":
            if ms != "cross_read_agree":
                us = "mean_unresolved"
            elif kind == "CI95_lower_upper":
                agree = all(abs(first["uncertainty"][i]-second["uncertainty"][i]) <= max(v["uncertainty_high"][i]-v["uncertainty_low"][i] for v in (first,second)) for i in (0,1))
                us = "cross_read_agree" if agree else "cross_read_disagree"
            else:
                tolerance = max(*(v["uncertainty_high"]-v["uncertainty_low"] for v in (first, second)), .1*max(first["uncertainty"], second["uncertainty"]))
                us = "cross_read_agree" if abs(first["uncertainty"]-second["uncertainty"]) <= tolerance else "cross_read_disagree"
        confirmed = panel["unit_status"] == "confirmed"
        factor = finite(panel["unit_factor"]) if confirmed else None
        mean_ok = ms == "cross_read_agree" and confirmed
        error_ok = us == "cross_read_agree" and confirmed and mean_ok
        mean_low = min(v["mean_low"] for v in (first, second) if v and v["mean_low"] is not None) if first["mean_low"] is not None else None
        mean_high = max(v["mean_high"] for v in (first, second) if v and v["mean_high"] is not None) if first["mean_high"] is not None else None
        ulow, uhigh = first["uncertainty_low"], first["uncertainty_high"]
        if second and ulow is not None and second["uncertainty_low"] is not None:
            if isinstance(ulow, tuple):
                ulow = tuple(min(ulow[i], second["uncertainty_low"][i]) for i in (0,1))
                uhigh = tuple(max(uhigh[i], second["uncertainty_high"][i]) for i in (0,1))
            else:
                ulow, uhigh = min(ulow, second["uncertainty_low"]), max(uhigh, second["uncertainty_high"])
        flags = []
        if ms != "cross_read_agree":
            flags.append("mean_unresolved")
        if not confirmed:
            flags.append("unit_unresolved")
        if kind == "unclear":
            flags.append("uncertainty_type_unresolved")
        elif kind != "none" and us != "cross_read_agree":
            flags.append("uncertainty_unresolved")
        if first["mean"] is not None and mean_low is not None and mean_high-mean_low >= .1*max(abs(first["mean"]), 1e-300):
            flags.append("mean_low_pixel_precision")
        if kind in {"SD", "SE", "SEM"} and first["uncertainty"] is not None:
            if uhigh-ulow >= .5*first["uncertainty"]:
                flags.append("uncertainty_low_pixel_precision")
            if ulow == 0:
                flags.append("uncertainty_bounds_include_zero")
        notes = row["notes"] + ("; independent: " + other["notes"] if other else "")
        # Explicit source warnings supplement geometry; they never edit values.
        for match in re.findall(r"\[precision:([a-z_]+)\]", notes):
            if match not in {"cap_grid_overlap", "source_feature_ambiguity"}:
                raise ValueError("Unknown explicit XY precision flag")
            flags.append(match)
        values = dict(point_id=point_id, panel_id=row["panel_id"], series_id=row["series_id"], context_id=row["context_id"], position_id=row["position_id"],
                      outcome=panel["outcome"], crop=panel["crop"], source_pdf_page=panel["source_pdf_page"], table_figure_id=panel["table_figure_id"],
                      axis_unit_raw=panel["axis_unit_raw"], output_unit=panel.get("output_unit") or "", unit_status=panel["unit_status"], unit_factor=factor,
                      axis_mean_value=first["mean"] if ms == "cross_read_agree" else None,
                      axis_uncertainty_value=first["uncertainty"] if us == "cross_read_agree" else None,
                      mean_value=scaled(first["mean"], factor) if mean_ok else None,
                      uncertainty_value=scaled(first["uncertainty"], factor) if error_ok else None,
                      uncertainty_type=kind, mean_status=ms, uncertainty_status=us, mean_usable="yes" if mean_ok else "no", uncertainty_usable="yes" if error_ok else "no",
                      first_axis_mean=first["mean"], second_axis_mean=second["mean"] if second else None,
                      first_axis_uncertainty=first["uncertainty"], second_axis_uncertainty=second["uncertainty"] if second else None,
                      axis_mean_lower_bound=mean_low, axis_mean_upper_bound=mean_high,
                      axis_uncertainty_lower_bound=ulow, axis_uncertainty_upper_bound=uhigh,
                      precision_flags=json.dumps(sorted(set(flags))), evidence_reference=json.dumps([f"raw_points_first.csv#point_id={point_id}"] + ([f"raw_points_independent.csv#point_id={point_id}"] if other else [])),
                      bounds_interpretation=BOUNDS_INTERPRETATION, first_reader=row["reader_id"], independent_reader=other["reader_id"] if other else "",
                      notes="Coordinates and declared semantics require source review. Uncertainty type is preserved, never converted. Pixel bounds are sensitivity, not statistical CI; numerical digits are not source precision. " + notes)
        result.append({k: formatted(values[k]) for k in VALUE_FIELDS})
    return result


def validate_bundle(folder):
    errors = []
    folder = Path(folder)
    try:
        manifest = read_json(folder / "bundle_manifest.json")
        if manifest.get("schema_version") != "2.2" or manifest.get("bundle_format") != BUNDLE_FORMAT:
            raise ValueError("Expected schema 2.2 / xy_v1 bundle")
        required_text(manifest, "paper_id")
        if not re.fullmatch(r"[a-fA-F0-9]{64}", manifest.get("source_pdf_sha256", "")):
            raise ValueError("Source PDF SHA256 required")
        if manifest.get("provenance_status") not in {"created_for_current_reextraction", "reused_verified_source_digitization"}:
            raise ValueError("Invalid source provenance")
        required_text(manifest, "generation_id")
        if manifest["provenance_status"] == "reused_verified_source_digitization":
            required_text(manifest, "source_generation_id")
            if not re.fullmatch(r"[a-fA-F0-9]{64}", manifest.get("source_bundle_manifest_sha256", "")) or manifest.get("requires_source_rereview") is not True:
                raise ValueError("Reused XY readings require frozen provenance and source rereview")
        listed = set()
        for item in manifest["files"]:
            name = item["path"]
            normalized = name.replace("\\", "/").casefold()
            if normalized in listed or normalized in {"bundle_manifest.json", "freeze_manifest.json"}:
                raise ValueError("Duplicate/reserved manifest member")
            path = safe_relative(folder, name)
            if not path.is_file() or digest(path) != item["sha256"]:
                raise ValueError(f"Missing or changed XY bundle member: {name}")
            listed.add(normalized)
        required = {"calibration.json", "raw_points_first.csv", "generic_values.csv", "digitization_summary.json"}
        if not required <= listed:
            raise ValueError("Bundle must freeze all computational inputs and outputs")
        cal = read_json(folder / "calibration.json")
        independent = (folder / "raw_points_independent.csv").is_file()
        if independent != (folder / "independent_calibration.json").is_file():
            raise ValueError("Independent inputs must be paired")
        if independent and not {"raw_points_independent.csv", "independent_calibration.json"} <= listed:
            raise ValueError("Independent inputs not frozen")
        cal2 = read_json(folder / "independent_calibration.json") if independent else None
        if manifest.get("figures") != cal["panels"]:
            raise ValueError("Manifest panel definitions differ from calibration")
        for spec in [cal] + ([cal2] if cal2 else []):
            if any(spec.get(k) != manifest.get(k) for k in ("paper_id", "source_pdf_sha256")):
                raise ValueError("XY source PDF/paper identity mismatch")
            for panel in spec["panels"]:
                if panel["image"].replace("\\", "/").casefold() not in listed:
                    raise ValueError("Source panel not frozen")
                verify_panel_image(safe_relative(folder, panel["image"]), panel)
        first = read_points(folder / "raw_points_first.csv")
        second = read_points(folder / "raw_points_independent.csv") if independent else None
        expected = compute(cal, first, cal2, second)
        with (folder / "generic_values.csv").open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames != VALUE_FIELDS or list(reader) != expected:
                raise ValueError("Generic values do not exactly reproduce the frozen readings")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, ZeroDivisionError, OverflowError) as exc:
        errors.append(str(exc))
    return errors


def load_values(folder, require_valid=True):
    if require_valid:
        errors = validate_bundle(folder)
        if errors:
            raise ValueError("; ".join(errors))
    with (Path(folder) / "generic_values.csv").open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def create_bundle(calibration_path, points_path, output_dir, independent_points=None, independent_calibration=None):
    if bool(independent_points) != bool(independent_calibration):
        raise ValueError("Provide both independent inputs")
    calibration_path, points_path = Path(calibration_path), Path(points_path)
    cal = read_json(calibration_path)
    if not re.fullmatch(r"[a-fA-F0-9]{64}", cal.get("source_pdf_sha256", "")):
        raise ValueError("Source PDF SHA256 required")
    required_text(cal, "paper_id")
    cal2 = read_json(independent_calibration) if independent_calibration else None
    first, second = read_points(points_path), read_points(independent_points) if independent_points else None
    rows = compute(cal, first, cal2, second)
    images = {}
    for spec, src in [(cal, calibration_path)] + ([(cal2, Path(independent_calibration))] if cal2 else []):
        for panel in spec["panels"]:
            image = safe_relative(src.parent, panel["image"])
            verify_panel_image(image, panel)
            if panel["image"] in images and digest(images[panel["image"]]) != digest(image):
                raise ValueError("Conflicting source images")
            if panel["image"].replace("\\", "/").casefold() in {"calibration.json", "independent_calibration.json", "raw_points_first.csv", "raw_points_independent.csv", "generic_values.csv", "digitization_summary.json", "bundle_manifest.json", "freeze_manifest.json"}:
                raise ValueError("Reserved source-image path")
            images[panel["image"]] = image
    inputs = [calibration_path, points_path] + [Path(p) for p in (independent_calibration, independent_points) if p]
    out = new_directory(output_dir, inputs=[p.parent for p in inputs])
    for src, name in [(calibration_path, "calibration.json"), (points_path, "raw_points_first.csv"), (independent_calibration, "independent_calibration.json"), (independent_points, "raw_points_independent.csv")]:
        if src:
            with Path(src).open("rb") as source, (out / name).open("xb") as dest:
                shutil.copyfileobj(source, dest)
    for name, src in images.items():
        dest = safe_relative(out, name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with src.open("rb") as source, dest.open("xb") as target:
            shutil.copyfileobj(source, target)
    with (out / "generic_values.csv").open("x", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=VALUE_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    summary = dict(tool="calibrated-xy-reader", tool_version=VERSION, bundle_format=BUNDLE_FORMAT, paper_id=cal["paper_id"], records=len(rows),
                   means_usable=sum(r["mean_usable"] == "yes" for r in rows), uncertainties_usable=sum(r["uncertainty_usable"] == "yes" for r in rows),
                   independent_reading_present=second is not None, source_accuracy_verified=False, analysis_ready=False,
                   note="Recomputation and reader agreement do not establish source interpretation, correct unit declaration, or independent study units.")
    with (out / "digitization_summary.json").open("x", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    files = [{"path": p.relative_to(out).as_posix(), "sha256": digest(p)} for p in sorted(out.rglob("*")) if p.is_file()]
    manifest = dict(schema_version="2.2", bundle_format=BUNDLE_FORMAT, paper_id=cal["paper_id"], source_pdf_sha256=cal["source_pdf_sha256"], generation_id=str(uuid.uuid4()),
                    provenance_status="created_for_current_reextraction", figures=cal["panels"], files=files, analysis_ready=False)
    with (out / "bundle_manifest.json").open("x", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    errors = validate_bundle(out)
    if errors:
        raise ValueError("; ".join(errors))
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calibration", required=True)
    parser.add_argument("--points", required=True)
    parser.add_argument("--independent-calibration")
    parser.add_argument("--independent-points")
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args(argv)
    summary = create_bundle(args.calibration, args.points, args.output_dir, args.independent_points, args.independent_calibration)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
