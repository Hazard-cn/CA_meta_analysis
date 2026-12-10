"""Opt-in SD/SE bindings: meanings from a plan, numbers from frozen source cells."""
from __future__ import annotations

import re
from numeric_contract import NUMBER, parse_printed_number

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


def parsed(raw, unit):
    result = parse_printed_number(raw, unit)
    if result["status"] != "parsed" or result["approximate"]:
        raise ValueError("SD/SE binding requires a finite, unambiguous source number: " + str(raw))
    if result["percent"] and unit != "%":
        raise ValueError("Printed percent needs the matching reported unit; no conversion is inferred")
    return result


def read_binding(packet, policy, binding, mean_source, unit, check_evidence):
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
    if mode == "same_cell":
        allowed.add("notation")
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
    error = mean if mode == "same_cell" else source_cell(packet, binding.get("line"), binding.get("index"))
    raw = mean["raw"]
    if mean.get("origin") == "external_table":
        # Only the layout around a printed numeric pair is decoded. The two
        # source records returned below retain the original text and location.
        inline = re.fullmatch(rf"({NUMBER})\s*\$\s*±\s*\$\s*\$\s*({NUMBER}[a-dA-D]?)\s*\$", raw)
        if not inline:
            inline = re.fullmatch(rf"({NUMBER})\s*\$\s*±\s*\$\s*({NUMBER}[a-dA-D]?)", raw)
        if inline and mode == "same_cell":
            raw = inline[1] + " ± " + inline[2]
        if "notation" in binding:
            if (binding["notation"]!="parenthetical_se" or binding["type"] not in ("SE","SEM")
                    or evidence.get("page")!=mean["page"] or evidence.get("exact_quote") is not True
                    or not re.search(r"standard errors? in parenthes", evidence["quote"], re.I)):
                raise ValueError("Parenthetical SE requires an exact same-page definition")
            pair=re.fullmatch(rf"({NUMBER})\s*\(\s*({NUMBER})\s*\)",raw)
            if not pair:raise ValueError("Not a single parenthetical mean/SE pair")
            raw=pair[1]+" ± "+pair[2]
        trailing = re.fullmatch(rf"({NUMBER})\s*±", raw)
        if trailing and mode == "separate_cell":
            if any(mean[k] != error[k] for k in ("page","region_id","table_index","column_index")):
                raise ValueError("Wrapped error must be in the same table column")
            start, end = mean["row_index"], error["row_index"]
            if end not in (start + 1, start + 2):
                raise ValueError("Wrapped error must follow the printed mean")
            for pos in range(start + 1, end):
                line = mean["line"].rsplit("_r",1)[0] + f"_r{pos:04d}"
                token = packet["rows"][line]["cells"][mean["index"]]["raw"].strip()
                if token not in ("", "±"):
                    raise ValueError("Intervening value in wrapped uncertainty")
            # A new treatment label means a different row, not the continuation.
            for pos in range(start + 1, end + 1):
                line = mean["line"].rsplit("_r",1)[0] + f"_r{pos:04d}"
                if mean["index"] > 0 and packet["rows"][line]["cells"][0]["raw"].strip():
                    raise ValueError("Wrapped binding crosses a labelled row")
            raw = trailing[1]
    m = parsed(raw, unit)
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
        e = parsed(error["raw"], unit)
        if e["uncertainty"] is not None or e["mean"] < 0:
            raise ValueError("Separate SD/SE must be one nonnegative source number")
        value = e["mean"]
    return {"mode": mode, "type": binding["type"], "unit": unit, "value": str(value),
            "mean_value": str(m["mean"]), "mean_annotation": m["mean_annotation"],
            "mean_source": mean, "uncertainty_source": error, "evidence": evidence,
            "derived": False}
