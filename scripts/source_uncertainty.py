"""Opt-in SD/SE bindings: meanings from a plan, numbers from frozen source cells."""
from __future__ import annotations

from numeric_contract import parse_printed_number

POLICY = "source_linked_sd_se"
TYPES = {"SD", "SE", "SEM"}


def binding_for(group, row, column):
    """Whole-object override; never silently combine competing source selectors."""
    for item in (column, row, group):
        if "uncertainty" in item:
            return item["uncertainty"]
    return None


def source_cell(packet, line_id, index):
    if not isinstance(line_id, str) or line_id not in packet["rows"]:
        raise ValueError("Uncertainty source line not found")
    line = packet["rows"][line_id]
    if type(index) is not int or not 0 <= index < len(line["cells"]):
        raise ValueError("Uncertainty source index must identify an existing cell")
    cell = line["cells"][index]
    if cell.get("origin") == "external_table" and cell.get("slot_status") != "anchor":
        raise ValueError("Covered/missing external cell cannot supply mean or uncertainty")
    return {"line": line_id, "index": index, "page": line["page"], **line["cells"][index]}


def parsed(raw, unit, number_format=None):
    if number_format:
        from v32_ocr_numbers import parse
        result=parse(raw,unit,number_format)
    else:result = parse_printed_number(raw, unit)
    if result["status"] != "parsed" or result["approximate"]:
        raise ValueError("SD/SE binding requires a finite, unambiguous source number: " + str(raw))
    if result["percent"] and unit != "%":
        raise ValueError("Printed percent needs the matching reported unit; no conversion is inferred")
    return result


def read_binding(packet, policy, binding, mean_source, unit, check_evidence, number_format=None):
    """Return source-backed numbers and provenance; reject values supplied in a plan."""
    if policy != POLICY:
        if binding is not None:
            raise ValueError("SD/SE bindings require uncertainty_policy=" + POLICY)
        return None
    if not isinstance(binding, dict):
        raise ValueError("Every result in source_linked_sd_se needs an explicit uncertainty binding or not_reported declaration")
    mode = binding.get("mode")
    allowed = {"mode", "evidence", "reason"} if mode == "not_reported" else {"mode", "type", "unit", "evidence"}
    if mode == "separate_cell":
        allowed |= {"line", "index"}
    if mode not in {"same_cell", "separate_cell", "not_reported"} or set(binding) - allowed:
        raise ValueError("Invalid uncertainty mode/keys; declare source coordinates, never an uncertainty value")
    evidence = binding.get("evidence")
    if not isinstance(evidence, dict):
        raise ValueError("Uncertainty binding requires source evidence for its type or absence")
    check_evidence(evidence)
    if mode == "not_reported":
        if not isinstance(binding.get("reason"), str) or not binding["reason"].strip():
            raise ValueError("Explicit not_reported uncertainty needs a source-supported reason")
        return {"mode": mode, "evidence": evidence, "reason": binding["reason"]}
    if binding.get("type") not in TYPES:
        raise ValueError("Only source-defined SD, SE or SEM is supported; never infer a type from +/- or LSD")
    if not unit or binding.get("unit") != unit:
        raise ValueError("Uncertainty unit must equal the mean's reported unit; no conversion is inferred")
    if mean_source is None:
        raise ValueError("SD/SE values require a frozen table source cell; narrative uncertainty needs a separate route")
    mean = source_cell(packet, mean_source["line"], mean_source["index"])
    m = parsed(mean["raw"], unit,number_format)
    error = mean if mode == "same_cell" else source_cell(packet, binding.get("line"), binding.get("index"))
    if mean.get("origin", "native_pdf") != error.get("origin", "native_pdf"):
        raise ValueError("Mean and SD/SE must use the same source provider; use native fallback for the table")
    if mode == "same_cell":
        if m["uncertainty"] is None:
            raise ValueError("same_cell requires an explicit source mean +/- error expression")
        value = m["uncertainty"]
    else:
        if (error["line"], error["index"]) == (mean["line"], mean["index"]):
            raise ValueError("separate_cell must differ from the mean cell")
        if m["uncertainty"] is not None:
            raise ValueError("Separate uncertainty conflicts with the error already printed beside the mean")
        e = parsed(error["raw"], unit,number_format)
        if e["uncertainty"] is not None or e["mean"] < 0:
            raise ValueError("Separate SD/SE must be one nonnegative source number")
        value = e["mean"]
    return {"mode": mode, "type": binding["type"], "unit": unit, "value": str(value),
            "mean_value": str(m["mean"]), "mean_annotation": m["mean_annotation"],
            "mean_source": mean, "uncertainty_source": error, "evidence": evidence,
            "derived": False}
