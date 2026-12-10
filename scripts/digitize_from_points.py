#!/usr/bin/env python3
"""Calibrated, reproducible double reading of figure means and upper SD caps.

Coordinates are measurements made from source images, never predicted values.
The tool checks geometry and reader agreement, not source interpretation.
It never writes project core tables or computes effect sizes.
"""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import uuid

from path_safety import new_directory
from graph_precision import compute_precision_records, PRECISION_FIELDS

VERSION = "2.4.0"
POINT_FIELDS = "panel_id,series_id,year,reader_id,x,mean_y,upper_y,lower_y,mean_status,error_status,error_bar_type,notes".split(",")
VALUE_FIELDS = "point_id,panel_id,series_id,year,crop,outcome,unit,mean_value,sd_value,mean_status,sd_status,first_mean,second_mean,first_sd,second_sd,mean_lower_bound,mean_upper_bound,sd_lower_bound,sd_upper_bound,mean_tolerance,sd_tolerance,source_pdf_page,table_figure_id,error_bar_type,first_reader,independent_reader,notes".split(",")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def safe_relative(root, name):
    candidate = Path(name)
    if candidate.is_absolute() or ".." in candidate.parts or not name:
        raise ValueError(f"Unsafe relative path: {name}")
    result = (Path(root) / candidate).resolve()
    if Path(root).resolve() not in result.parents:
        raise ValueError(f"Path outside bundle: {name}")
    return result


def finite(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Non-finite coordinate or value")
    return result


def solve3(matrix, vector):
    rows = [list(map(float, matrix[i])) + [float(vector[i])] for i in range(3)]
    for col in range(3):
        pivot = max(range(col, 3), key=lambda row: abs(rows[row][col]))
        rows[col], rows[pivot] = rows[pivot], rows[col]
        if abs(rows[col][col]) < 1e-12:
            raise ValueError("Calibration points do not define a 2-D affine axis")
        divisor = rows[col][col]
        rows[col] = [x / divisor for x in rows[col]]
        for row in range(3):
            if row != col:
                scale = rows[row][col]
                rows[row] = [a - scale * b for a, b in zip(rows[row], rows[col])]
    return [rows[i][3] for i in range(3)]


def calibration(panel):
    anchors = panel["anchors"]
    if len(anchors) < 3 or panel.get("axis_scale", "linear") not in {"linear", "log"}:
        raise ValueError("At least three calibrated points and linear/log scale required")
    coords, values = [], []
    for point in anchors:
        x, y, value = [finite(point[k]) for k in ("x", "y", "value")]
        if not 0 <= x < panel["width"] or not 0 <= y < panel["height"]:
            raise ValueError("Calibration coordinate outside source image")
        if panel.get("axis_scale", "linear") == "log":
            if value <= 0:
                raise ValueError("Log-axis anchors must be positive")
            value = math.log(value)
        coords.append([x, y, 1.0]); values.append(value)
    if len(set(values)) < 2:
        raise ValueError("Calibration needs distinct axis values")
    normal = [[sum(row[i]*row[j] for row in coords) for j in range(3)] for i in range(3)]
    rhs = [sum(row[i]*v for row, v in zip(coords, values)) for i in range(3)]
    a, b, c = solve3(normal, rhs)
    if b >= 0:
        raise ValueError("This bar-reader requires an upward-increasing vertical axis")
    residual = max(abs(a*x+b*y+c-v) for (x,y,_),v in zip(coords,values))
    if residual > abs(b)*finite(panel.get("calibration_tolerance_pixels", 2)):
        raise ValueError("Calibration anchors exceed residual tolerance")
    def value_at(x, y):
        value = a*x+b*y+c
        return math.exp(value) if panel.get("axis_scale", "linear") == "log" else value
    return value_at


def read_points(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != POINT_FIELDS:
            raise ValueError("Point CSV header must match POINT_FIELDS exactly")
        rows = list(reader)
    keyed = {}
    for row in rows:
        if None in row or any(value is None for value in row.values()):
            raise ValueError("Ragged point row")
        key = (row["panel_id"], row["series_id"], row["year"])
        if key in keyed or not all(key) or not row["reader_id"].strip():
            raise ValueError("Duplicate/blank semantic key or reader")
        if row["mean_status"] not in {"readable", "unreadable"} or row["error_status"] not in {"readable", "unreadable", "below_resolution"}:
            raise ValueError("Invalid reading status")
        if row["error_bar_type"] != "SD":
            raise ValueError("This version only exports source-confirmed upper SD bars")
        keyed[key] = row
    return keyed


def read_one(row, panel):
    if row.get("error_bar_type") != "SD":
        raise ValueError("The bar reader requires source-confirmed SD, including direct Python calls")
    value_at = calibration(panel)
    x = finite(row["x"])
    if not 0 <= x < panel["width"]:
        raise ValueError("Point x outside source panel")
    def coordinate(field):
        if not row[field].strip():
            return None
        value = finite(row[field])
        if not 0 <= value < panel["height"]:
            raise ValueError(f"{field} outside source panel")
        return value
    mean_y, upper_y, lower_y = [coordinate(field) for field in ("mean_y", "upper_y", "lower_y")]
    if row["mean_status"] == "readable" and mean_y is None:
        raise ValueError("Readable mean requires a bar-top coordinate")
    if row["error_status"] == "readable" and (mean_y is None or upper_y is None):
        raise ValueError("Readable SD requires bar-top and upper-cap coordinates")
    if upper_y is not None and mean_y is not None and upper_y >= mean_y:
        raise ValueError("SD upper cap must be distinctly above the bar top; never infer zero")
    mean = value_at(x, mean_y) if mean_y is not None else None
    sd = value_at(x, upper_y)-mean if mean is not None and upper_y is not None else None
    if lower_y is not None and mean_y is not None and lower_y <= mean_y:
        raise ValueError("Lower cap must lie below the mean")
    pixel_error = finite(panel.get("pixel_error", 1.5))
    if pixel_error <= 0:
        raise ValueError("Pixel error must be positive")
    gain = (abs(value_at(x, mean_y-pixel_error)-mean) + abs(value_at(x, mean_y+pixel_error)-mean))/2 if mean is not None else 0
    return {"mean":mean,"sd":sd,"gain":gain,"mean_tolerance":gain*2,"sd_tolerance":gain*8/3,
            "mean_low":mean-gain if mean is not None else None,"mean_high":mean+gain if mean is not None else None,
            "sd_low":max(0,sd-2*gain) if sd is not None else None,"sd_high":sd+2*gain if sd is not None else None}


def compute(cal, points, independent_cal=None, independent_points=None):
    panels = {p["panel_id"]:p for p in cal["panels"]}
    if len(panels) != len(cal["panels"]):
        raise ValueError("Duplicate panel IDs")
    others = {p["panel_id"]:p for p in (independent_cal or cal)["panels"]}
    if len(others) != len((independent_cal or cal)["panels"]) or set(others) != set(panels):
        raise ValueError("Independent calibration must contain the same unique panels")
    if independent_cal is not None:
        for field in ("paper_id", "source_pdf_sha256"):
            if cal.get(field) != independent_cal.get(field):
                raise ValueError(f"Independent calibration source differs: {field}")
        # Recalibration may adjust anchors, never the scientific meaning of a
        # point, the source image, or the panel-specific legend mapping.
        for pid, first_panel in panels.items():
            second_panel = others[pid]
            for field in ("crop", "outcome", "unit", "source_pdf_page", "table_figure_id", "image", "sha256", "width", "height", "axis_scale"):
                default = "linear" if field == "axis_scale" else None
                if first_panel.get(field, default) != second_panel.get(field, default):
                    raise ValueError(f"Independent panel identity differs: {pid}.{field}")
            def legends(spec):
                items = spec.get("legend", [])
                keys = [item.get("series_id", "") for item in items]
                if not all(keys) or len(keys) != len(set(keys)):
                    raise ValueError(f"Duplicate or blank legend series: {pid}")
                result = {}
                for item in items:
                    identity = dict(item)
                    # Old bundles describe hatch/colour styles in free text.
                    # Normalize only word order and explicit morphological
                    # variants; never fuzzy-match labels, treatments or colours.
                    if isinstance(identity.get("pattern"), str):
                        words = re.findall(r"[\w]+", identity["pattern"].casefold())
                        words = ["hatch" if word in {"hatched", "hatching"} else word for word in words]
                        # Sort only plain style descriptors. Relation/negation
                        # words retain order (black over white != white over black).
                        descriptors = {"white", "black", "solid", "unfilled", "horizontal", "vertical", "hatch", "dotted", "dashed", "red", "blue", "green", "gray", "grey", "orange", "yellow", "diagonal"}
                        identity["pattern"] = sorted(words) if set(words) <= descriptors else words
                    result[item["series_id"]] = identity
                return result
            if legends(first_panel) != legends(second_panel):
                raise ValueError(f"Independent panel legend mapping differs: {pid}")
            # Legacy independent calibrations may omit this optional list.
            # Both readings still have identical keys and are checked against
            # the first inventory below; a second declared list must agree.
            if second_panel.get("expected_point_ids") is not None and first_panel.get("expected_point_ids") != second_panel.get("expected_point_ids"):
                raise ValueError(f"Independent panel expected positions differ: {pid}")
    if independent_points is not None and set(points) != set(independent_points):
        raise ValueError("Independent readings must cover the same semantic keys")
    for pid, panel in panels.items():
        expected = panel.get("expected_point_ids")
        if expected is not None and (len(expected) != len(set(expected)) or set(expected) != {"_".join(key) for key in points if key[0] == pid}):
            raise ValueError("Point set differs from the visually inventoried panel; do not omit missing readings")
    result = []
    for key, row in points.items():
        panel = panels[key[0]]
        if key[1] not in {x["series_id"] for x in panel["legend"]}:
            raise ValueError("Series missing from source legend mapping")
        first = read_one(row, panel)
        other = independent_points.get(key) if independent_points is not None else None
        second = read_one(other, others[key[0]]) if other else None
        if other and other["reader_id"] == row["reader_id"]:
            raise ValueError("The second reading must identify a distinct actual reader")
        mean_tol = max(first["mean_tolerance"],second["mean_tolerance"] if second else 0)
        sd_tol = max(first["sd_tolerance"],second["sd_tolerance"] if second else 0,
                     0.1*max(first["sd"] or 0,second["sd"] or 0) if second else 0)
        def status(kind, source_field):
            if row[source_field] != "readable":
                return row[source_field]
            if not other:
                return "single_read"
            if other[source_field] != "readable":
                return other[source_field]
            return "cross_read_agree" if abs(first[kind]-second[kind]) <= (mean_tol if kind=="mean" else sd_tol) else "cross_read_disagree"
        ms, ss = status("mean","mean_status"), status("sd","error_status")
        values={"point_id":"_".join(key),"panel_id":key[0],"series_id":key[1],"year":key[2],
                "crop":panel["crop"],"outcome":panel["outcome"],"unit":panel["unit"],
                "mean_value":first["mean"] if ms=="cross_read_agree" else None,
                "sd_value":first["sd"] if ss=="cross_read_agree" else None,
                "mean_status":ms,"sd_status":ss,"first_mean":first["mean"],"second_mean":second["mean"] if second else None,
                "first_sd":first["sd"],"second_sd":second["sd"] if second else None,
                "mean_lower_bound":min(first["mean_low"],second["mean_low"]) if second and first["mean_low"] is not None and second["mean_low"] is not None else first["mean_low"],
                "mean_upper_bound":max(first["mean_high"],second["mean_high"]) if second and first["mean_high"] is not None and second["mean_high"] is not None else first["mean_high"],
                "sd_lower_bound":min(first["sd_low"],second["sd_low"]) if second and first["sd_low"] is not None and second["sd_low"] is not None else first["sd_low"],
                "sd_upper_bound":max(first["sd_high"],second["sd_high"]) if second and first["sd_high"] is not None and second["sd_high"] is not None else first["sd_high"],
                "mean_tolerance":mean_tol,"sd_tolerance":sd_tol,"source_pdf_page":panel["source_pdf_page"],
                "table_figure_id":panel["table_figure_id"],"error_bar_type":"SD","first_reader":row["reader_id"],
                "independent_reader":other["reader_id"] if other else "",
                "notes":"Approximate source-image reading. SD is cap minus graphical bar top, not cap minus printed mean. Pixel bounds are reading sensitivity, not statistical confidence intervals. "+row["notes"]+("; independent: "+other["notes"] if other else "")}
        result.append({k:("" if values[k] is None else format(values[k],".10g") if isinstance(values[k],float) else str(values[k])) for k in VALUE_FIELDS})
    return result


def validate_bundle(folder):
    """Recompute saved readings and check manifest; does not verify visual truth."""
    errors=[]; folder=Path(folder)
    try:
        manifest=read_json(folder/"bundle_manifest.json")
        provenance=manifest.get("provenance_status")
        if manifest.get("schema_version")!="2.2" or provenance not in {"created_for_current_reextraction", "reused_verified_source_digitization"}:
            raise ValueError("Unexpected bundle provenance/version")
        if provenance=="reused_verified_source_digitization":
            source_hash=manifest.get("source_bundle_manifest_sha256")
            if (not isinstance(manifest.get("source_generation_id"),str)
                    or not manifest["source_generation_id"].strip()
                    or not isinstance(source_hash,str) or not re.fullmatch(r"[a-fA-F0-9]{64}",source_hash)
                    or manifest.get("requires_source_rereview") is not True):
                raise ValueError("Reused figure readings require source_generation_id, source_bundle_manifest_sha256 and requires_source_rereview=true")
        listed=set()
        for item in manifest["files"]:
            path=safe_relative(folder,item["path"])
            if item["path"] in listed or not path.is_file() or digest(path)!=item["sha256"]:
                raise ValueError(f"Missing, duplicate or changed bundle file: {item['path']}")
            listed.add(item["path"])
        required={"calibration.json","raw_points_first.csv","digitized_values.csv","digitization_summary.json"}
        if not required <= listed:
            raise ValueError("Bundle does not freeze all computational inputs/outputs")
        cal=read_json(folder/"calibration.json")
        if cal["paper_id"]!=manifest["paper_id"] or cal["source_pdf_sha256"]!=manifest["source_pdf_sha256"]:
            raise ValueError("Bundle source identity mismatch")
        independent=(folder/"raw_points_independent.csv").is_file()
        if independent and not {"raw_points_independent.csv","independent_calibration.json"} <= listed:
            raise ValueError("Independent inputs not frozen")
        cal2=read_json(folder/"independent_calibration.json") if independent else None
        for spec in [cal]+([cal2] if cal2 else []):
            if spec["paper_id"]!=cal["paper_id"] or spec["source_pdf_sha256"]!=cal["source_pdf_sha256"]:
                raise ValueError("Independent calibration source mismatch")
            for panel in spec["panels"]:
                if panel["image"] not in listed or digest(safe_relative(folder,panel["image"]))!=panel["sha256"]:
                    raise ValueError("Source panel not frozen or hash mismatch")
        first=read_points(folder/"raw_points_first.csv")
        second=read_points(folder/"raw_points_independent.csv") if independent else None
        rows=compute(cal,first,cal2,second)
        with (folder/"digitized_values.csv").open(encoding="utf-8-sig",newline="") as f:
            reader=csv.DictReader(f)
            if reader.fieldnames!=VALUE_FIELDS or list(reader)!=rows:
                raise ValueError("Digitized values do not exactly reproduce the frozen calibration and coordinates")
        # Legacy schema2.2 bundles remain valid and are never rewritten. New
        # bundles freeze the warnings alongside the unchanged numeric output.
        precision_version=manifest.get("precision_contract_version")
        if precision_version not in {None,"2.3"}:
            raise ValueError("Unsupported precision contract version")
        for name in ("precision_flags.csv","precision_review.json"):
            if (folder/name).exists() and name not in listed:
                raise ValueError(f"Precision evidence is not frozen in manifest: {name}")
        if precision_version=="2.3" and "precision_flags.csv" not in listed:
            raise ValueError("New precision contract requires precision_flags.csv")
        review=read_json(folder/"precision_review.json") if "precision_review.json" in listed else None
        precision=compute_precision_records(rows,first,cal,second,cal2,review)
        if "precision_flags.csv" in listed:
            with (folder/"precision_flags.csv").open(encoding="utf-8-sig",newline="") as f:
                reader=csv.DictReader(f)
                if reader.fieldnames!=PRECISION_FIELDS or list(reader)!=precision:
                    raise ValueError("Precision flags do not reproduce frozen geometry, bounds and notes")
    except (OSError,ValueError,KeyError,TypeError,ZeroDivisionError) as exc:
        errors.append(str(exc))
    return errors


def create_bundle(calibration_path, points_path, output_dir, independent_points=None, independent_calibration=None,
                  precision_review=None):
    calibration_path,points_path=Path(calibration_path),Path(points_path)
    if bool(independent_points)!=bool(independent_calibration):
        raise ValueError("Provide both independent points and independent calibration")
    cal=read_json(calibration_path)
    cal2=read_json(independent_calibration) if independent_calibration else None
    points=read_points(points_path)
    points2=read_points(independent_points) if independent_points else None
    rows=compute(cal,points,cal2,points2)
    review=read_json(precision_review) if precision_review else None
    precision=compute_precision_records(rows,points,cal,points2,cal2,review)
    input_paths=[calibration_path,points_path]+[Path(p) for p in (independent_points,independent_calibration,precision_review) if p]
    out=new_directory(output_dir,inputs=[p.parent for p in input_paths])
    for source,name in [(calibration_path,"calibration.json"),(points_path,"raw_points_first.csv"),
                        (independent_calibration,"independent_calibration.json"),(independent_points,"raw_points_independent.csv"),
                        (precision_review,"precision_review.json")]:
        if source:
            shutil.copyfile(source,out/name)
    for spec,source in [(cal,calibration_path)]+([(cal2,Path(independent_calibration))] if cal2 else []):
        for panel in spec["panels"]:
            src=safe_relative(Path(source).parent,panel["image"])
            if digest(src)!=panel["sha256"]:
                raise ValueError("Panel hash changed before reading")
            dest=safe_relative(out,panel["image"]);dest.parent.mkdir(parents=True,exist_ok=True)
            if dest.exists():
                if digest(dest)!=digest(src): raise ValueError("Conflicting source panel copies")
            else: shutil.copyfile(src,dest)
    with (out/"digitized_values.csv").open("x",encoding="utf-8",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=VALUE_FIELDS);writer.writeheader();writer.writerows(rows)
    with (out/"precision_flags.csv").open("x",encoding="utf-8",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=PRECISION_FIELDS);writer.writeheader();writer.writerows(precision)
    summary={"tool":"calibrated-pixel-reader","tool_version":VERSION,"paper_id":cal["paper_id"],
             "records":len(rows),"means_accepted":sum(r["mean_status"]=="cross_read_agree" for r in rows),
             "sd_accepted":sum(r["sd_status"]=="cross_read_agree" for r in rows),
             "independent_reading_present":bool(points2),"source_accuracy_verified":False,"analysis_ready":False,
             "precision_contract_version":"2.3",
             "precision_flagged_points":sum(bool(json.loads(r["precision_flags"])) for r in precision),
             "note":"Agreement and reproducibility do not establish visual correctness or statistical independence. Do not replace printed means with these estimates. Precision flags preserve pixel/feature warnings; display suggestions do not change core numeric values and pixel bounds are not statistical confidence intervals."}
    (out/"digitization_summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    files=[{"path":p.relative_to(out).as_posix(),"sha256":digest(p)} for p in sorted(out.rglob("*")) if p.is_file()]
    manifest={"schema_version":"2.2","paper_id":cal["paper_id"],"source_pdf_sha256":cal["source_pdf_sha256"],
              "generation_id":str(uuid.uuid4()),"provenance_status":"created_for_current_reextraction",
              "precision_contract_version":"2.3","figures":cal["panels"],"files":files,"analysis_ready":False}
    (out/"bundle_manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    errors=validate_bundle(out)
    if errors: raise ValueError("; ".join(errors))
    return summary


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--calibration",type=Path,required=True);p.add_argument("--points",type=Path,required=True)
    p.add_argument("--independent-points",type=Path);p.add_argument("--independent-calibration",type=Path)
    p.add_argument("--precision-review",type=Path,help="Optional named reviewer flags JSON; adds warnings, never changes values")
    p.add_argument("--output-dir",type=Path,required=True)
    args=p.parse_args()
    try:
        print(json.dumps(create_bundle(args.calibration,args.points,args.output_dir,args.independent_points,args.independent_calibration,args.precision_review),ensure_ascii=False))
    except (OSError,ValueError,KeyError,TypeError) as exc:
        p.exit(2,f"Digitization stopped: {exc}\n")


if __name__=="__main__":
    main()
