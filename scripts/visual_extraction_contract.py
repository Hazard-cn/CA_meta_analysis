"""Declared visual census and position accounting, independent of data schema.

This checks the declared page/panel/position graph and numerical provenance. It
does not discover figures in pixels or certify a reviewer's source judgement.
No files are written. Five core headers and the 2.2 bundle schema stay unchanged.
"""
from __future__ import annotations

import json
from repair_contracts import NONMEAN_TYPES, unknown_uncertainty_bridge
from automation_contract import background_crop_role
import re
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from source_result_contract import IDENTITY_FIELDS, UNKNOWN, decimal_value, scaled_equal

VISUAL_CONTRACT_VERSION = "1"
VISUAL_HEADERS = {
    "visual_page_review": "paper_id,source_pdf_page,evidence_image,panel_ids,review_status,reviewer,notes".split(","),
    "visual_panels": "panel_id,paper_id,source_pdf_page,figure_label,panel_label,source_id,panel_kind,outcome_family,axis_unit_reported,axis_direction,axis_scale,legend_mapping,statistic_level,expected_position_count,position_ids,coverage_status,source_locator,evidence_image,review_status,reviewer,notes".split(","),
    "visual_value_positions": "position_id,panel_id,series_id,context_id,measurement_identity,route,mean_capture,mean_result_id,arm_observation_id,candidate_result_ids,identity_evidence,uncertainty_capture,uncertainty_type,uncertainty_source_id,uncertainty_value_reported,uncertainty_unit_reported,bundle_dir,point_id,graph_to_reported_factor,source_locator,evidence_image,review_status,reviewer,notes".split(","),
}
ROUTES = {"graph_only", "text_table_direct", "conflict", "pending", "out_of_scope", "nonmean"}
MEAN_CAPTURES = {"printed", "digitized", "unavailable", "not_applicable"}
UNCERTAINTY_CAPTURES = {"printed", "digitized", "unavailable", "not_reported", "not_applicable"}
PANEL_KINDS = {"quantitative", "qualitative"}
FIGURE_KINDS = {"figure_printed", "figure_digitized", "figure_pending", "figure_reference"}
UNCERTAINTY_TYPES = {"SD", "SE", "SEM", "CI95_lower_upper", "none", "unclear", "not_reported"}


def visual_contract_required(review, task_metadata=()):
    for record in (review, *task_metadata):
        if str(record.get("visual_contract_version", "")) == VISUAL_CONTRACT_VERSION:
            return True
        version = re.match(r"^(\d+)\.(\d+)(?:\.|$)", str(record.get("release_version", "")))
        if version and tuple(map(int, version.groups())) >= (2, 4):
            return True
    return False


def validate_visual_contract(folder, data, sidecars, review, required, errors,
                             blockers, warnings, check_file):
    """Return verified generic bindings and secondary-source relationships.

    Generic bindings replace only the old SD-specific coordinate *mechanism*;
    missing/unreadable uncertainty still blocks completion. A declaration alone
    never grants this replacement. The caller still validates all core schemas,
    result ledger identities, types, units, scopes and inventory relationships.
    """
    result = {"generic_observation_ids": set(), "secondary_pairs": set(),
              "uncertainty_only_source_ids": set(), "counts": {}}
    initial_issue_counts = (len(errors), len(blockers))
    if not required and not any(sidecars.get(name) for name in VISUAL_HEADERS):
        warnings.append("Legacy input: visual page/panel/position contract was not applied.")
        return result
    if required:
        if str(review.get("visual_contract_version", "")) != VISUAL_CONTRACT_VERSION:
            errors.append("paper_review.visual_contract_version: this run requires 1")
        for field in ("visual_census_complete", "visual_positions_complete"):
            if type(review.get(field)) is not bool:
                errors.append(f"paper_review.{field}: must be an explicit JSON boolean")
            if review.get(field) is not True and field != "visual_positions_complete":
                blockers.append(f"paper_review.{field}: visual review incomplete")
        for name in VISUAL_HEADERS:
            if not (folder / (name + ".csv")).is_file():
                blockers.append(f"{name}.csv: required visual contract table missing")

    def array(value, label):
        try:
            values = json.loads(value)
        except (ValueError, TypeError):
            errors.append(f"{label}: must be a JSON string array")
            return []
        if (not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values)
                or len(values) != len(set(values))):
            errors.append(f"{label}: must contain unique nonempty strings")
            return []
        return values

    def mapping(value, label):
        try:
            values = json.loads(value)
        except (ValueError, TypeError):
            values = None
        if not isinstance(values, dict) or any(not isinstance(k, str) or not k.strip()
                or not isinstance(v, str) or not v.strip() for k, v in values.items()):
            errors.append(f"{label}: must be a JSON object of nonempty string keys/values")
            return {}
        return values

    def reviewed(row, label, location=True):
        if row.get("review_status") not in {"pending", "reviewed", "unresolved"}:
            errors.append(f"{label}: invalid review_status")
        if row.get("review_status") != "reviewed" or not row.get("reviewer", "").strip():
            blockers.append(f"{label}: source review pending")
        if location and not row.get("source_locator", "").strip():
            blockers.append(f"{label}: source locator missing")
        check_file(row.get("evidence_image", ""), label + ".evidence_image")

    def index(rows, field, label):
        counts = Counter(r.get(field, "") for r in rows)
        for key, count in counts.items():
            if not key or count != 1:
                errors.append(f"{label}: blank or duplicate {field} {key!r}")
        return {r.get(field, ""): r for r in rows}

    pages = sidecars.get("visual_page_review", [])
    panels = sidecars.get("visual_panels", [])
    positions = sidecars.get("visual_value_positions", [])
    page_map = index(pages, "source_pdf_page", "visual pages")
    panel_map = index(panels, "panel_id", "visual panels")
    position_map = index(positions, "position_id", "visual positions")
    inventories = {r.get("source_id"): r for r in sidecars.get("source_inventory", [])}
    ledger = {r.get("result_id"): r for r in sidecars.get("source_result_ledger", [])}
    obs = {r.get("arm_observation_id"): r for r in data.get("arm_observations", [])}
    evs = {r.get("arm_observation_id"): r for r in sidecars.get("observation_evidence", [])}
    result["counts"] = {"pages": len(pages), "panels": len(panels), "positions": len(positions),
                         "routes": dict(Counter(r.get("route", "") for r in positions))}
    manifest_path = folder / "source" / "render_manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError("object required")
    except (OSError, ValueError):
        manifest = {}
        blockers.append("visual census: rendered page manifest unavailable")
    manifest_pages = {str(p.get("page")): p for p in manifest.get("pages", []) if isinstance(p, dict)}
    if set(page_map) != set(manifest_pages) or not manifest_pages:
        blockers.append("visual census: each rendered PDF page needs exactly one page-review row")
    claimed_panels, claimed_positions = Counter(), Counter()
    for page_no, page in page_map.items():
        label = f"visual page {page_no}"
        if page.get("paper_id") != folder.name or page_no not in manifest_pages:
            errors.append(f"{label}: unknown page or paper mismatch")
        expected_image = "source/" + str(manifest_pages.get(page_no, {}).get("image", "")).replace("\\", "/")
        if page.get("evidence_image", "").replace("\\", "/") != expected_image:
            errors.append(f"{label}: image must be its rendered manifest page")
        reviewed(page, label, False)
        for pid in array(page.get("panel_ids", ""), label + ".panel_ids"):
            claimed_panels[pid] += 1
            if pid not in panel_map or panel_map[pid].get("source_pdf_page") != page_no:
                errors.append(f"{label}: panel {pid} is missing or belongs to a different page")
    legends = {}
    excluded_panels = set()
    for pid, panel in panel_map.items():
        label = f"visual panel {pid}"
        if claimed_panels[pid] != 1:
            blockers.append(f"{label}: exactly one page must list this panel")
        if panel.get("paper_id") != folder.name or panel.get("source_pdf_page") not in page_map:
            errors.append(f"{label}: paper/page foreign key mismatch")
        reviewed(panel, label)
        for key in ("figure_label", "panel_label", "outcome_family"):
            if not panel.get(key, "").strip():
                blockers.append(f"{label}: {key} missing")
        source = inventories.get(panel.get("source_id"))
        if not source or source.get("source_kind") not in FIGURE_KINDS:
            errors.append(f"{label}: source_id must identify a figure inventory entry")
        elif (source.get("source_pdf_page") != panel.get("source_pdf_page") or
              source.get("table_figure_id") != panel.get("figure_label") or
              source.get("outcome_family") != panel.get("outcome_family")):
            errors.append(f"{label}: source page/figure/outcome differs from inventory")
        if panel.get("panel_kind") not in PANEL_KINDS:
            errors.append(f"{label}: invalid panel_kind")
        if panel.get("coverage_status") not in {"complete", "partial", "out_of_scope"}:
            errors.append(f"{label}: invalid coverage_status")
        if panel.get("coverage_status") == "partial":
            blockers.append(f"{label}: panel coverage remains partial")
        if panel.get("coverage_status") == "out_of_scope":
            consistent_exclusion = bool(panel.get("notes", "").strip() and source
                                        and source.get("in_scope") == "no"
                                        and source.get("notes", "").strip())
            if not consistent_exclusion:
                blockers.append(f"{label}: exclusion needs matching inventory scope and source-grounded reason")
            # An exclusion records a discovered source; it cannot hide any
            # already extracted result or an unresolved competing result.
            source_results = [r for r in ledger.values() if r.get("source_id") == panel.get("source_id")]
            if source and (source.get("arm_observation_ids", "").strip() or source_results):
                errors.append(f"{label}: excluded source cannot bind core observations or source-result ledger rows")
                consistent_exclusion = False
            own_positions = [p for p in positions if p.get("panel_id") == pid]
            for p in own_positions:
                try:
                    no_candidates = json.loads(p.get("candidate_result_ids", "[]")) == []
                except (ValueError, TypeError):
                    no_candidates = False
                if (p.get("route") != "out_of_scope" or not p.get("notes", "").strip()
                        or p.get("arm_observation_id") or p.get("mean_result_id")
                        or not no_candidates
                        or p.get("mean_capture") in {"printed", "digitized"}
                        or p.get("uncertainty_capture") in {"printed", "digitized"}
                        or any(p.get(f, "").strip() for f in ("uncertainty_value_reported",
                            "uncertainty_unit_reported", "uncertainty_source_id", "bundle_dir", "point_id"))):
                    errors.append(f"{label}: excluded panel positions must agree on scope and cannot bind results or captured numbers")
                    consistent_exclusion = False
            if consistent_exclusion:
                excluded_panels.add(pid)
        legends[pid] = mapping(panel.get("legend_mapping", ""), label + ".legend_mapping")
        if panel.get("axis_direction") not in {"x", "y", "not_applicable", "unknown"}:
            errors.append(f"{label}: invalid axis_direction")
        if panel.get("axis_scale") not in {"linear", "log10", "not_applicable", "unknown"}:
            errors.append(f"{label}: invalid axis_scale")
        ids = array(panel.get("position_ids", ""), label + ".position_ids")
        for vid in ids:
            claimed_positions[vid] += 1
            if vid not in position_map or position_map[vid].get("panel_id") != pid:
                errors.append(f"{label}: position {vid} missing or belongs to another panel")
        count = decimal_value(panel.get("expected_position_count"))
        if count is None and pid not in excluded_panels:
            blockers.append(f"{label}: unknown expected_position_count cannot establish coverage")
        elif count is not None and (count < 0 or count != count.to_integral_value()):
            errors.append(f"{label}: expected_position_count must be a nonnegative integer")
        elif count is not None and count != len(ids) and pid not in excluded_panels:
            blockers.append(f"{label}: expected {count} value positions but lists {len(ids)}")
        if panel.get("panel_kind") == "qualitative":
            if ids or count != 0 or not panel.get("notes", "").strip():
                blockers.append(f"{label}: qualitative disposition requires zero positions and source explanation")
        elif panel.get("coverage_status") != "out_of_scope":
            if not ids:
                blockers.append(f"{label}: quantitative panel has no enumerated value positions")
            for field in ("axis_unit_reported", "statistic_level"):
                if not panel.get(field, "").strip() or UNKNOWN.search(panel[field]):
                    blockers.append(f"{label}: {field} unresolved; retain original axis wording")
            if not legends[pid]:
                blockers.append(f"{label}: quantitative panel legend mapping missing")
            if panel.get("axis_direction") == "unknown" or panel.get("axis_scale") == "unknown":
                blockers.append(f"{label}: axis interpretation unresolved")
    figure_sources = {sid for sid, r in inventories.items() if r.get("source_kind") in FIGURE_KINDS}
    for sid in figure_sources - {r.get("source_id") for r in panels}:
        blockers.append(f"visual census: figure source {sid} has no registered panel")

    bundle_cache = {}
    mapped_results, mapped_obs = set(), set()
    source_positions = defaultdict(list)
    ao_positions = defaultdict(list)

    def load_bundle(raw, label):
        path = (folder / raw).resolve()
        if not raw or Path(raw).is_absolute() or not path.is_relative_to(folder):
            errors.append(f"{label}: bundle_dir must remain inside the paper directory")
            return {}, {}
        if path in bundle_cache:
            return bundle_cache[path]
        try:
            bm = json.loads((path / "bundle_manifest.json").read_text(encoding="utf-8"))
            if bm.get("bundle_format") != "xy_v1":
                errors.append(f"{label}: visual bundle_dir supports xy_v1; legacy bundles use the existing digitization log")
                return {}, {}
            from digitize_xy_points import load_values, validate_bundle
            issues = validate_bundle(path)
            blockers.extend(f"{label}: generic bundle: {issue}" for issue in issues)
            if bm.get("paper_id") != folder.name or bm.get("source_pdf_sha256", "").lower() != str(manifest.get("pdf_sha256", "")).lower():
                errors.append(f"{label}: generic bundle paper/PDF hash mismatch")
                issues.append("source mismatch")
            values = load_values(path, require_valid=True) if not issues else []
            cal = json.loads((path / "calibration.json").read_text(encoding="utf-8")) if not issues else {}
            bundle_cache[path] = ({r["point_id"]: r for r in values}, cal)
        except (OSError, ValueError, TypeError, KeyError, ImportError) as exc:
            blockers.append(f"{label}: generic coordinate bundle cannot be verified: {exc}")
            bundle_cache[path] = ({}, {})
        return bundle_cache[path]

    for vid, pos in position_map.items():
        label = f"visual position {vid}"
        before_errors = len(errors)
        pid, oid = pos.get("panel_id"), pos.get("arm_observation_id", "")
        panel, core, ev = panel_map.get(pid, {}), obs.get(oid, {}), evs.get(oid, {})
        if not panel or claimed_positions[vid] != 1:
            errors.append(f"{label}: position needs exactly one owning panel")
        reviewed(pos, label)
        if pos.get("evidence_image") != panel.get("evidence_image"):
            errors.append(f"{label}: position image must identify its owning panel evidence")
        route, capture, uncertainty = pos.get("route"), pos.get("mean_capture"), pos.get("uncertainty_capture")
        if route not in ROUTES or capture not in MEAN_CAPTURES or uncertainty not in UNCERTAINTY_CAPTURES:
            errors.append(f"{label}: invalid mean/uncertainty route")
        if pos.get("uncertainty_type") not in UNCERTAINTY_TYPES:
            errors.append(f"{label}: invalid uncertainty_type")
        if pid in excluded_panels:
            # Page, image, inventory identity, source review and parent/child
            # links above still apply. Numerical identity and SD extraction
            # are outside this explicitly excluded source's remit.
            source_positions[panel.get("source_id")].append(pos)
            continue
        if pos.get("series_id") not in legends.get(pid, {}) or not pos.get("context_id", "").strip():
            blockers.append(f"{label}: explicit mapped series and context required")
        identity = mapping(pos.get("measurement_identity", ""), label + ".measurement_identity")
        if set(identity) != set(IDENTITY_FIELDS):
            errors.append(f"{label}: measurement_identity must contain exactly all nine result identity fields")
        for field in IDENTITY_FIELDS:
            if not identity.get(field) or UNKNOWN.search(identity.get(field, "")):
                blockers.append(f"{label}: {field} identity unknown; no cross-source equivalence can be established")
        if identity.get("statistic_level") != panel.get("statistic_level"):
            errors.append(f"{label}: statistic level differs from panel")
        if not pos.get("identity_evidence", "").strip():
            blockers.append(f"{label}: source evidence for the measurement identity is missing")
        candidates = array(pos.get("candidate_result_ids", ""), label + ".candidate_result_ids")
        for rid in candidates:
            if rid not in ledger:
                errors.append(f"{label}: unknown candidate result {rid}")
        mean_result = ledger.get(pos.get("mean_result_id"), {})
        source_positions[panel.get("source_id")].append(pos)
        if route == "nonmean":
            if oid or capture != "not_applicable" or pos.get("mean_result_id") or len(candidates) != 1:
                errors.append(f"{label}: nonmean route requires one candidate result and no core mean")
            nonmean = ledger.get(candidates[0], {}) if len(candidates) == 1 else {}
            if nonmean.get("disposition") != "nonmean" or nonmean.get("result_type") not in NONMEAN_TYPES:
                errors.append(f"{label}: nonmean route needs a typed nonmean ledger result")
            if nonmean.get("source_id") != panel.get("source_id"):
                errors.append(f"{label}: nonmean source differs from panel")
            for field in IDENTITY_FIELDS:
                if identity.get(field) != nonmean.get(field):
                    errors.append(f"{label}: nonmean result identity differs from position")
        elif route in {"pending", "conflict"}:
            blockers.append(f"{label}: {route} mean remains unresolved")
            if capture != "unavailable":
                errors.append(f"{label}: unresolved mean must use mean_capture=unavailable")
            if oid and core.get("mean_value", "").strip():
                errors.append(f"{label}: unresolved/conflicting position cannot claim an active numeric core mean")
            if route == "conflict" and len(candidates) < 2:
                blockers.append(f"{label}: conflict must retain at least two separately located candidate results")
            elif route == "conflict" and len({(ledger.get(rid, {}).get("source_id"), ledger.get(rid, {}).get("source_locator")) for rid in candidates}) < 2:
                blockers.append(f"{label}: conflict candidates need at least two distinct source locations")
            if pos.get("mean_result_id"):
                errors.append(f"{label}: pending/conflict cannot select a mean_result_id")
        elif route == "out_of_scope":
            if not pos.get("notes", "").strip() or oid or pos.get("mean_result_id"):
                errors.append(f"{label}: out-of-scope position needs a reason and cannot link an active core mean")
            if panel.get("coverage_status") != "out_of_scope":
                blockers.append(f"{label}: excluded position requires a consistent panel scope decision")
        else:
            if not core or not mean_result:
                blockers.append(f"{label}: resolved mean needs its core AO and individual source result")
            elif mean_result.get("arm_observation_id") != oid or mean_result.get("disposition") not in {"core", "duplicate"}:
                errors.append(f"{label}: mean result does not resolve to its declared core observation")
            else:
                mapped_results.add(pos.get("mean_result_id"))
                mapped_obs.add(oid)
                ao_positions[oid].append(pos)
                for field in IDENTITY_FIELDS:
                    if identity.get(field) != mean_result.get(field):
                        errors.append(f"{label}: graph/result {field} identity differs; value similarity is not equivalence")
                if not core.get("mean_value", "").strip():
                    blockers.append(f"{label}: core mean has not actually been extracted")
                source = inventories.get(mean_result.get("source_id"), {})
                if route == "graph_only":
                    if mean_result.get("source_id") != panel.get("source_id") or capture not in {"printed", "digitized"}:
                        errors.append(f"{label}: graph-only mean must resolve to this panel's source")
                    expected_kind = "figure_printed" if capture == "printed" else "figure_digitized"
                    if source.get("source_kind") != expected_kind:
                        errors.append(f"{label}: mean capture differs from graph source kind")
                    if mean_result.get("unit_reported") != panel.get("axis_unit_reported") and not pos.get("bundle_dir"):
                        errors.append(f"{label}: printed graph mean must retain original panel unit")
                elif route == "text_table_direct":
                    if capture != "printed" or source.get("source_kind") not in {"text", "table"}:
                        errors.append(f"{label}: text_table_direct needs a directly printed text/table mean")
                    # This is a declared identity link, not a duplicate numeric
                    # claim: the graph itself may not print/read an exact value.
                    if all(identity.get(f) and not UNKNOWN.search(identity[f]) and identity[f] == mean_result.get(f) for f in IDENTITY_FIELDS):
                        result["secondary_pairs"].add((panel.get("source_id"), oid))
                if candidates:
                    errors.append(f"{label}: resolved mean cannot silently retain unresolved conflict candidates")
        if oid and oid not in obs:
            errors.append(f"{label}: unknown arm_observation_id")

        # Uncertainty has its own source, type and value. No SE-to-SD conversion.
        uvalue = pos.get("uncertainty_value_reported", "").strip()
        if uncertainty in {"printed", "digitized"}:
            usource = inventories.get(pos.get("uncertainty_source_id"), {})
            if not usource or oid not in usource.get("arm_observation_ids", "").split(";"):
                errors.append(f"{label}: uncertainty source must explicitly link the same core observation")
            if not uvalue or not pos.get("uncertainty_unit_reported", "").strip():
                blockers.append(f"{label}: uncertainty not actually extracted with a unit")
            if pos.get("uncertainty_type") not in {"SD", "SE", "SEM", "CI95_lower_upper"}:
                errors.append(f"{label}: numeric uncertainty requires an explicit reported statistical type")
            if core:
                if core.get("uncertainty_type") != pos.get("uncertainty_type"):
                    errors.append(f"{label}: uncertainty type differs from core; do not turn SE/CI into SD")
                factor = core.get("unit_conversion_factor") if ev.get("uncertainty_scale") == "standard" else "1"
                if pos.get("uncertainty_unit_reported") != core.get("unit_reported"):
                    errors.append(f"{label}: uncertainty original unit differs from core reported unit")
                actual = core.get("uncertainty_value", "").split(";")
                vals = uvalue.split(";")
                if len(vals) != len(actual) or any(not scaled_equal(a, factor, b) for a, b in zip(vals, actual)):
                    errors.append(f"{label}: core uncertainty differs from reported source at declared scale")
                if len(vals) != (2 if pos.get("uncertainty_type") == "CI95_lower_upper" else 1):
                    errors.append(f"{label}: uncertainty needs one width or two CI endpoints")
            if usource and oid and usource.get("source_kind") in FIGURE_KINDS:
                result["secondary_pairs"].add((pos.get("uncertainty_source_id"), oid))
        elif uncertainty == "unavailable":
            blockers.append(f"{label}: graphical uncertainty remains unavailable")
            if uvalue or core.get("uncertainty_value", "").strip():
                errors.append(f"{label}: unavailable uncertainty cannot contain a guessed value")
            if core and core.get("uncertainty_type") != pos.get("uncertainty_type") and not unknown_uncertainty_bridge(core, pos):
                errors.append(f"{label}: preserve the source-known uncertainty type even when unreadable")
        else:
            if uvalue or pos.get("uncertainty_unit_reported") or core.get("uncertainty_value", "").strip():
                errors.append(f"{label}: absent uncertainty cannot carry a numeric value or unit")
            if pos.get("uncertainty_type") not in {"none", "not_reported"}:
                errors.append(f"{label}: known uncertainty cannot be relabelled as not reported/not applicable")

        # xy_v1 is checked independently of the legacy SD-only link schema.
        if pos.get("bundle_dir"):
            values, cal = load_bundle(pos["bundle_dir"], label)
            point = values.get(pos.get("point_id"), {})
            bound_errors = len(errors)
            if not point:
                blockers.append(f"{label}: generic point missing or bundle unverified")
                continue
            for field in ("position_id", "panel_id", "series_id", "context_id"):
                if point.get(field) != pos.get(field):
                    errors.append(f"{label}: generic point {field} mismatch")
            if str(point.get("source_pdf_page")) != panel.get("source_pdf_page") or point.get("table_figure_id") != panel.get("figure_label"):
                errors.append(f"{label}: generic point page/figure mismatch")
            if point.get("axis_unit_raw") != panel.get("axis_unit_reported"):
                errors.append(f"{label}: generic raw axis unit differs from panel")
            if point.get("outcome") != panel.get("outcome_family"):
                errors.append(f"{label}: generic outcome differs from the declared panel outcome_family")
            if core and point.get("crop") != core.get("crop_name"):
                if background_crop_role(folder, pos, point, core, errors):
                    warnings.append(f"{label}: frozen crop retained as site background; no crop attribution to this observation")
                elif not core.get("crop_name", "").strip() and (not point.get("crop", "").strip() or UNKNOWN.search(point.get("crop", ""))):
                    blockers.append(f"{label}: crop identity remains unknown; do not infer it from another outcome")
                else:
                    errors.append(f"{label}: generic crop differs from core crop_name")
            cal_panel = next((p for p in cal.get("panels", []) if p.get("panel_id") == pid), {})
            cal_context = next((c for c in cal_panel.get("contexts", []) if c.get("context_id") == pos.get("context_id")), {})
            cal_position = next((p for p in cal_context.get("positions", []) if p.get("position_id") == vid), {})
            frozen_identity = cal_position.get("measurement_identity")
            identity_verified = (isinstance(frozen_identity, dict) and set(frozen_identity) == set(IDENTITY_FIELDS)
                                 and frozen_identity == identity and all(identity.get(f) and not UNKNOWN.search(identity[f]) for f in IDENTITY_FIELDS))
            if not identity_verified:
                blockers.append(f"{label}: generic coordinate position needs the same complete known measurement_identity frozen with both reads; candidate cannot bypass the legacy evidence gate")
            cal_legend = {r.get("series_id"): r.get("source_label") for r in cal_panel.get("legend", [])}
            if cal_legend.get(pos.get("series_id")) != legends.get(pid, {}).get(pos.get("series_id")):
                errors.append(f"{label}: generic source legend differs from reviewed panel mapping")
            if cal_panel.get("value_axis") != panel.get("axis_direction") or cal_panel.get("axis_scale") != {"log10": "log"}.get(panel.get("axis_scale"), panel.get("axis_scale")):
                errors.append(f"{label}: generic value-axis/scale differs from reviewed panel")
            if uncertainty in {"unavailable", "digitized", "not_reported", "not_applicable"}:
                ptype = point.get("uncertainty_type")
                if ptype != pos.get("uncertainty_type") and not (ptype == "none" and pos.get("uncertainty_type") == "not_reported"):
                    errors.append(f"{label}: generic known uncertainty type was changed or discarded")
            applicable_flags = []
            for flag in array(point.get("precision_flags", "[]"), label + ".generic.precision_flags"):
                if flag.startswith("mean_") and capture != "digitized" and route != "nonmean":
                    continue
                if (flag.startswith("uncertainty_") or flag == "cap_grid_overlap") and uncertainty not in {"digitized", "unavailable"}:
                    continue
                applicable_flags.append(flag)
            for flag in applicable_flags:
                flag_targets = [(pos.get("notes", ""), "position notes")]
                if core:
                    flag_targets.append((core.get("extraction_notes", ""), "core extraction_notes"))
                for field_value, target in flag_targets:
                    if f"[{flag}]" not in field_value:
                        blockers.append(f"{label}: {target} must retain concrete precision flag [{flag}]")
            if applicable_flags:
                if point.get("bounds_interpretation") != "pixel_reading_sensitivity_not_statistical_ci" or "pixel_reading_sensitivity_not_statistical_ci" not in pos.get("notes", ""):
                    blockers.append(f"{label}: pixel sensitivity bounds must not be represented as statistical CI")
                for reference in array(point.get("evidence_reference", "[]"), label + ".generic.evidence_reference"):
                    if reference not in pos.get("notes", ""):
                        blockers.append(f"{label}: position notes must preserve generic precision evidence reference {reference}")
            graph_factor = decimal_value(pos.get("graph_to_reported_factor"))
            pending_axis_only = (route == "pending" and not oid and not core
                and not pos.get("mean_result_id") and capture == "unavailable"
                and uncertainty in {"unavailable", "not_reported", "not_applicable"}
                and not uvalue and not pos.get("uncertainty_unit_reported", "").strip()
                and not pos.get("uncertainty_source_id", "").strip()
                and point.get("unit_status") == "unresolved"
                and not point.get("mean_value", "").strip()
                and not point.get("uncertainty_value", "").strip()
                and all(not ledger.get(rid, {}).get("value_reported", "").strip()
                        and not ledger.get(rid, {}).get("arm_observation_id", "").strip()
                        and ledger.get(rid, {}).get("disposition") == "pending" for rid in candidates))
            empty_pending_factor = pending_axis_only and not pos.get("graph_to_reported_factor", "").strip()
            if empty_pending_factor:
                blockers.append(f"{label}: graph units unresolved; axis-only candidate retained without a conversion factor or core import")
            elif graph_factor is None or graph_factor <= 0:
                errors.append(f"{label}: graph_to_reported_factor must be finite and positive")
            if core and point.get("output_unit") != core.get("unit_reported") and graph_factor == 1:
                errors.append(f"{label}: different output/reported units need explicit conversion and identity evidence")
            if core and point.get("output_unit") == core.get("unit_reported") and graph_factor not in {None, Decimal(1)}:
                errors.append(f"{label}: matching output/reported units require factor 1; the bundle already applied unit_factor")
            if route == "nonmean" and len(candidates) == 1:
                nr = ledger.get(candidates[0], {})
                if point.get("unit_status") != "confirmed" or point.get("mean_usable") != "yes":
                    blockers.append(f"{label}: nonmean coordinate geometry/units are pending")
                if point.get("output_unit") != nr.get("unit_reported") or not scaled_equal(point.get("mean_value"), graph_factor, nr.get("value_reported")):
                    errors.append(f"{label}: nonmean coordinate differs from verified geometry value/unit")
            for capture_field, point_field, usable_field, core_field, scale_field in (
                ("mean_capture", "mean_value", "mean_usable", "mean_value", "value_scale"),
                ("uncertainty_capture", "uncertainty_value", "uncertainty_usable", "uncertainty_value", "uncertainty_scale"),
            ):
                if pos.get(capture_field) != "digitized":
                    continue
                if point.get("unit_status") != "confirmed" or point.get(usable_field) != "yes":
                    blockers.append(f"{label}: generic {point_field} is not usable after units/independent reads")
                    if core.get(core_field, "").strip():
                        errors.append(f"{label}: unusable generic {point_field} cannot populate core")
                    continue
                if core_field == "uncertainty_value" and point.get("uncertainty_type") != core.get("uncertainty_type"):
                    errors.append(f"{label}: generic uncertainty type differs from core")
                conversion = decimal_value(core.get("unit_conversion_factor")) if ev.get(scale_field) == "standard" else Decimal(1)
                factor = graph_factor * conversion if graph_factor is not None and conversion is not None else None
                values_in = point.get(point_field, "").split(";")
                values_out = core.get(core_field, "").split(";")
                if factor is None or factor <= 0 or len(values_in) != len(values_out) or any(not scaled_equal(a, factor, b) for a, b in zip(values_in, values_out)):
                    errors.append(f"{label}: core {core_field} differs from generic point at declared scale")
            if core and identity_verified and bound_errors == len(errors) and before_errors == len(errors):
                result["generic_observation_ids"].add(oid)
        elif capture == "digitized" or uncertainty == "digitized":
            # Legacy numeric chain is checked by validate_extraction, not waived.
            if not ev.get("digitization_id"):
                blockers.append(f"{label}: digitized values require either a verified generic bundle or legacy digitization link")

    for oid, rows in ao_positions.items():
        if len(rows) > 1:
            rids = [r.get("mean_result_id") for r in rows]
            if len(rids) != len(set(rids)):
                blockers.append(f"visual coverage {oid}: multiple positions reuse one result; require explicit duplicate results/identity relations")
    for pid, panel in panel_map.items():
        if panel.get("panel_kind") == "quantitative" and panel.get("coverage_status") != "out_of_scope":
            used = {p.get("series_id") for p in positions if p.get("panel_id") == pid}
            if used != set(legends.get(pid, {})):
                blockers.append(f"visual panel {pid}: every declared legend series needs value positions; unmatched series cannot disappear")
    for rid, row in ledger.items():
        if inventories.get(row.get("source_id"), {}).get("source_kind") in FIGURE_KINDS and row.get("disposition") in {"core", "duplicate"} and rid not in mapped_results:
            blockers.append(f"visual coverage {rid}: graphical mean result has no value-position link")
    for oid, row in obs.items():
        if evs.get(oid, {}).get("source_kind") in FIGURE_KINDS and oid not in mapped_obs:
            blockers.append(f"visual coverage {oid}: graphical core observation has no resolved value-position link")
    for sid, rows in source_positions.items():
        if rows and all(r.get("route") == "text_table_direct" for r in rows):
            # The position links account for this graph without inventing a
            # second numeric mean ledger row. This never waives uncertainty.
            if all((sid, r.get("arm_observation_id")) in result["secondary_pairs"] for r in rows):
                result["uncertainty_only_source_ids"].add(sid)
        if inventories.get(sid, {}).get("source_kind") == "figure_reference" and any(r.get("route") != "text_table_direct" for r in rows):
            errors.append(f"visual source {sid}: figure_reference is only for reconciled text_table_direct positions")
    if required and review.get("visual_positions_complete") is not True:
        # A complete, valid page census whose figures are all explicitly outside
        # the frozen scope does not require every weather-curve point enumerated.
        # Do not mutate the old global declaration or waive any source/scope error.
        if (review.get("visual_positions_complete") is False
                and review.get("visual_census_complete") is True
                and set(panel_map) == excluded_panels
                and (len(errors), len(blockers)) == initial_issue_counts):
            warnings.append("visual_positions_complete=false retained: valid census has only explicitly excluded panels; exhaustive out-of-scope numerical positions are not required")
        else:
            blockers.append("paper_review.visual_positions_complete: visual review incomplete")
    warnings.append("Visual coverage is conditional on the declared census; automated checks do not discover unlisted figures/panels in PDF pixels or prove cross-source identity.")
    return result
