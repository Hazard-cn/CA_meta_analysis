"""Conservative printed-number and unit-scale checks for v2.6.

These functions never change source strings, numeric fields or units. A range,
inequality, decimal-comma ambiguity or unsupported expression stays pending.
Graph-derived numbers require the coordinate contract; a graph description is
not a printed numeric string. Unit rules express scale only, never outcome,
denominator, carbon-species or measurement-identity equivalence.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, localcontext
import re


def decimal_value(value):
    try:
        result = Decimal(str(value))
        if (result.is_finite() and abs(result.adjusted()) <= 1000
                and len(result.as_tuple().digits) <= 1000):
            return result
    except (InvalidOperation, ValueError, TypeError):
        pass
    return None


def scaled_equal(value, factor, expected, power=1):
    values = [decimal_value(v) for v in (value, factor, expected)]
    if any(v is None for v in values) or power not in {1, 2}:
        return False
    with localcontext() as ctx:
        ctx.prec = 5000
        return values[0] * values[1] ** power == values[2]


# A comma is accepted only inside a conventional thousands group. Do not
# remove commas before matching: that would also accept decimal commas,
# missing digits and malformed grouping. Restrict digits to ASCII so Unicode
# superscripts cannot become values or exponents through normalization.
INTEGER = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3})+|[0-9]+)"
NUMBER = rf"[+\-]?(?:{INTEGER}(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+\-]?[0-9]+)?"
# Only the already-supported significance letters a-d and their letter-only
# superscript forms are allowed. Never NFKC-normalize a source expression:
# doing so would silently turn superscript numerals/signs into ordinary input.
SIGNIFICANCE = r"(?:\s*(?:[a-dA-D]{1,4}|[ᵃᵇᶜᵈᴬᴮᴰ]{1,4})|\s*\*{1,3})?"
PRINTED = re.compile(
    rf"^(?P<mean>{NUMBER}){SIGNIFICANCE}\s*(?P<percent1>%?)"
    rf"(?:\s*(?:±|\+/-)\s*(?P<uncertainty>{NUMBER}){SIGNIFICANCE}\s*(?P<percent2>%?))?$"
)
APPROX_PREFIX = re.compile(r"^(?:(?:about|approximately|approx\.?|circa)\s+|[~≈约]\s*)", re.I)
PRINTED_SOURCE_KINDS = {"table", "text", "figure_printed"}


def parse_printed_number(value_raw, unit_reported=None):
    """Return status/mean/uncertainty/percent/approximate, with exact Decimals.

    Only a whole-string match is accepted. Letters after a numeric token are
    preserved as significance annotations; an incomplete exponent is rejected.
    Commas are accepted only as complete three-digit thousands groups, with a
    dot as the decimal separator. Decimal commas, malformed groups, ranges,
    inequalities and parenthetic errors remain unresolved. A trailing unit is
    allowed only when it exactly matches the separately declared original unit
    after spelling normalization. No dimensional or outcome inference is used.
    Only explicit letter significance markers are recognized; no punctuation,
    superscript numeral, sign or scientific exponent is discarded. This parser
    checks transcription, never repairs a suspected source typo (e.g. 1135c).
    """
    raw = str("" if value_raw is None else value_raw).strip().replace("−", "-").replace("﹣", "-")
    result = dict(status="unresolved", mean=None, uncertainty=None, percent=False,
                  approximate=False, reason="ambiguous or unsupported printed expression; retain pending")
    if not raw:
        result.update(status="empty", reason="printed value_raw missing")
        return result
    prefix = APPROX_PREFIX.match(raw)
    if prefix:
        result["approximate"] = True
        raw = raw[prefix.end():].strip()
    match = PRINTED.fullmatch(raw)
    if match is None:
        # Separate only an entire declared unit suffix, never arbitrary prose.
        # The hyphen separator covers source typography such as 4.09-g kg-1;
        # ranges such as 4-9 g kg-1 still fail the numeric whole-string parser.
        declared = normalize_unit(unit_reported)
        if declared and re.search(r"[A-Za-zµμ%]", str(unit_reported)):
            for separator in re.finditer(r"\s+|(?<=[0-9])-", raw):
                expression, suffix = raw[:separator.start()].strip(), raw[separator.end():].strip()
                if suffix and normalize_unit(suffix) == declared:
                    parsed = parse_printed_number(expression)
                    if parsed["status"] == "parsed":
                        parsed["approximate"] = parsed["approximate"] or result["approximate"]
                        parsed["matched_unit_suffix"] = suffix
                        return parsed
        return result
    mean = decimal_value(match["mean"].replace(",", ""))
    uncertainty_token = match["uncertainty"]
    unc = decimal_value(uncertainty_token.replace(",", "")) if uncertainty_token is not None else None
    if mean is None or (match["uncertainty"] is not None and (unc is None or unc < 0)):
        return result
    result.update(status="parsed", mean=mean, uncertainty=unc,
                  percent=bool(match["percent1"] or match["percent2"]), reason="")
    return result


def normalize_unit(unit):
    """Normalize spelling only; preserve case, species and denominator tokens."""
    text = str(unit or "").strip().translate(str.maketrans({
        "−": "-", "–": "-", "⁻": "-", "⁰": "0", "¹": "1", "²": "2",
        "³": "3", "⁴": "4", "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9",
        "₀": "0", "₁": "1", "₂": "2", "₃": "3",
    }))
    return re.sub(r"[\s·⋅*^{}]", "", text)


# Every family includes the physical quantity and any explicitly written
# substance/time basis. No fallback dimensional algebra erases these labels.
_UNITS = {}


def _register(family, multiplier, *spellings):
    for spelling in spellings:
        key = normalize_unit(spelling)
        value = (family, Decimal(multiplier))
        if key in _UNITS and _UNITS[key] != value:
            raise ValueError("ambiguous internal unit alias: " + spelling)
        _UNITS[key] = value


for substance in ("", "C", "N", "CO2", "CO2-C"):
    for mass, amount in (("mg", ".000001"), ("g", ".001"), ("kg", "1"), ("Mg", "1000"), ("t", "1000")):
        token = f"{mass} {substance}".strip()
        _register("mass:" + substance, amount, token)
        _register("mass_per_area:" + substance, amount, f"{token} ha-1", f"{token}/ha")
        _register("mass_per_area:" + substance, str(Decimal(amount) * 10000), f"{token} m-2", f"{token}/m2")
        for year in ("yr", "year"):
            _register("mass_per_area_year:" + substance, amount,
                      f"{token} ha-1 {year}-1", f"{token}/ha/{year}")
        if substance in {"C", "N"}:
            _register("mass_fraction_soil:" + substance, amount,
                      f"{token} kg-1 soil", f"{token}/kg soil")
        if not substance:
            _register("mass_fraction:unspecified", amount, f"{token} kg-1", f"{token}/kg")
            _register("mass_per_area_water_depth", amount,
                      f"{token} ha-1 mm-1", f"{token}/ha/mm")
for unit, amount in (("mm", ".001"), ("cm", ".01"), ("m", "1")):
    _register("length", amount, unit)
    for time, frequency in (("h", "24"), ("hour", "24"), ("d", "1"), ("day", "1")):
        _register("length_per_day", str(Decimal(amount) * Decimal(frequency)),
                  f"{unit} {time}-1", f"{unit}/{time}")
    _register("length_per_season", amount, f"{unit} season-1", f"{unit}/season")
_register("generic_ratio", "1", "proportion", "fraction", "unitless", "dimensionless", "1")
_register("generic_ratio", ".01", "%", "percent", "percentage")
_register("volume_fraction", "1", "m3 m-3", "m3/m3", "cm3 cm-3", "cm3/cm3")
_register("mass_fraction:unspecified", "1", "g g-1", "g/g")
_register("bulk_density", "1", "Mg m-3", "Mg/m3", "g cm-3", "g/cm3")
_register("bulk_density", ".001", "kg m-3", "kg/m3")
for unit, amount in (("m3", "1"), ("L", ".001"), ("l", ".001"), ("mL", ".000001"), ("cm3", ".000001")):
    _register("volume", amount, unit)
    for time, frequency in (("s", "86400"), ("h", "24"), ("d", "1")):
        _register("volume_per_day", str(Decimal(amount) * Decimal(frequency)),
                  f"{unit} {time}-1", f"{unit}/{time}")


def safe_unit_family(unit):
    """Return the exact whitelist family, or None; never lowercase SI prefixes.

    This only identifies supported unit dimensions/species, not whether two
    reported outcomes have matching definitions, denominators or time windows.
    """
    spec = _UNITS.get(normalize_unit(unit))
    return spec[0] if spec is not None else None


def _issues():
    return {"errors": [], "blockers": []}


def _extend(target, other):
    for key in ("errors", "blockers"):
        target[key].extend(other[key])


def _reviewed_conversion(evidence, factor, reported, standard, record_id):
    if not evidence:
        return False
    rows = [evidence] if isinstance(evidence, dict) else list(evidence)
    if len(rows) != 1:
        return False
    row = rows[0]
    if (row.get("table") != "arm_observations" or row.get("field") != "unit_conversion_factor"
            or (record_id is not None and row.get("record_id") != record_id)
            or row.get("review_status") != "reviewed"
            or decimal_value(row.get("normalized_value")) != factor):
        return False
    fields = ("record_id", "reported_value", "definition", "source_pdf_page",
              "source_locator", "evidence_image", "reviewer")
    if any(not str(row.get(field, "")).strip() for field in fields):
        return False
    definition = normalize_unit(row["definition"])
    # This is a reviewable equation requirement, not a proof of arbitrary
    # semantic or context-dependent formulae. Its image is checked by callers.
    return ("=" in definition and normalize_unit(reported) in definition
            and normalize_unit(standard) in definition)


def validate_conversion_contract(unit_reported, unit_standard, factor,
                                 conversion_evidence=None, record_id=None):
    """Validate an explicit original-to-standard factor at either value scale.

    Known aliases/families have fixed factors. Unsupported conversions require
    one reviewed metadata_evidence row for unit_conversion_factor, including an
    equation with both unit strings. Such a declaration cannot override a known
    wrong factor or a recognized difference in quantity/species/time basis.
    """
    result = _issues()
    a, b = normalize_unit(unit_reported), normalize_unit(unit_standard)
    value = decimal_value(factor)
    if not a or not b:
        result["blockers"].append("unit conversion: original and standard units must both be explicit")
        return result
    if value is None or value <= 0:
        result["errors"].append("unit_conversion_factor must be a finite positive number")
        return result
    source, target = _UNITS.get(a), _UNITS.get(b)
    if a == b or (source is not None and source == target):
        if value != 1:
            result["errors"].append("same normalized reported/standard units require factor=1 at every declared value_scale")
        return result
    if source is not None and target is not None:
        if source[0] != target[0]:
            result["blockers"].append("unit conversion changes recognized quantity, substance or time basis; keep source/semantic decision pending")
        elif not scaled_equal(target[1], value, source[1]):
            result["errors"].append("unit_conversion_factor disagrees with the safe unit-scale whitelist")
        return result
    if not _reviewed_conversion(conversion_evidence, value, unit_reported, unit_standard, record_id):
        result["blockers"].append("unsupported unit conversion requires explicit reviewed unit_conversion_factor metadata evidence with both units and an equation")
    return result


def validate_printed_value(value_raw, value_reported, unit_reported, *,
                           raw_is_printed=True, approximate=None, label="value_raw"):
    """Check one ledger/original value. Nonprinted graph strings are exempt."""
    result = _issues()
    if not raw_is_printed:
        return result
    parsed = parse_printed_number(value_raw, unit_reported)
    value = decimal_value(value_reported)
    if parsed["status"] != "parsed":
        result["blockers"].append(f"{label}: {parsed['reason']}; do not infer a point mean")
        return result
    if parsed["approximate"] and approximate is not None and approximate != "yes":
        result["errors"].append(f"{label}: approximate source qualifier was lost")
    if parsed["percent"] and _UNITS.get(normalize_unit(unit_reported)) != ("generic_ratio", Decimal(".01")):
        result["errors"].append(f"{label}: printed percent requires a percent original unit; scale conversion belongs in unit_conversion_factor")
    if value is not None and parsed["mean"] != value:
        result["errors"].append(f"{label}: printed original string disagrees with value_reported")
    elif value is None:
        result["blockers"].append(f"{label}: printed point value has no resolved finite value_reported")
    return result


def _validate_printed_uncertainty(parsed, core, evidence, factor, label):
    result = _issues()
    if parsed.get("uncertainty") is None:
        return result
    unc, unc_scale = decimal_value(core.get("uncertainty_value")), evidence.get("uncertainty_scale")
    if unc is None:
        result["blockers"].append(f"{label}: printed uncertainty is present but no finite uncertainty_value is recorded")
    elif unc_scale not in {"reported", "standard"}:
        result["errors"].append(f"{label}: printed uncertainty requires an explicit uncertainty_scale")
    elif core.get("uncertainty_type", "").upper() not in {"SD", "SE", "SEM", "VARIANCE"}:
        result["blockers"].append(f"{label}: plus/minus value needs a source-confirmed uncertainty type")
    else:
        power = 2 if core.get("uncertainty_type", "").upper() == "VARIANCE" else 1
        unc_factor = Decimal(1) if unc_scale == "reported" else factor
        if not scaled_equal(parsed["uncertainty"], unc_factor, unc, power):
            result["errors"].append(f"{label}: printed uncertainty disagrees with uncertainty_value at its declared scale/type")
    return result


def validate_numeric_contract(core, evidence, ledger=None, conversion_evidence=None,
                              raw_is_printed=None):
    """Check core raw strings, exact declared scales, and optional ledger value.

    Return errors/blockers without mutating inputs. Callers decide completion or
    pairing eligibility. raw_is_printed overrides the source-kind rule only for
    explicitly linked mixed printed-mean/graph-error sources.
    """
    result = _issues()
    oid = core.get("arm_observation_id", "")
    raw_mean = str(core.get("mean_value", "")).strip()
    mean = decimal_value(raw_mean)
    if raw_mean:
        _extend(result, validate_conversion_contract(core.get("unit_reported"), core.get("unit_standard"),
            core.get("unit_conversion_factor"), conversion_evidence, oid))
        if mean is None:
            result["errors"].append("mean_value must be a finite number")
    scale = evidence.get("value_scale")
    factor = decimal_value(core.get("unit_conversion_factor"))
    if raw_mean and scale not in {"reported", "standard"}:
        result["errors"].append("value_scale must explicitly be reported or standard")
    if raw_is_printed is None:
        raw_is_printed = evidence.get("source_kind") in PRINTED_SOURCE_KINDS
    if raw_is_printed and raw_mean:
        parsed = parse_printed_number(core.get("value_raw", ""), core.get("unit_reported"))
        if parsed["status"] != "parsed":
            result["blockers"].append("core value_raw: " + parsed["reason"] + "; do not infer a point mean")
        else:
            if parsed["approximate"] and ledger is not None and ledger.get("approximate") != "yes":
                result["errors"].append("core value_raw: approximate source qualifier was lost from the primary ledger")
            if parsed["percent"] and _UNITS.get(normalize_unit(core.get("unit_reported"))) != ("generic_ratio", Decimal(".01")):
                result["errors"].append("core value_raw: printed percent requires a percent original unit")
            mean_factor = Decimal(1) if scale == "reported" else factor
            if mean is not None and not scaled_equal(parsed["mean"], mean_factor, mean):
                result["errors"].append("core value_raw: printed original string disagrees with mean_value at its declared value_scale")
            _extend(result, _validate_printed_uncertainty(parsed, core, evidence, factor, "core value_raw"))
    if ledger is not None:
        _extend(result, validate_printed_value(ledger.get("value_raw"), ledger.get("value_reported"),
            ledger.get("unit_reported"), raw_is_printed=raw_is_printed,
            approximate=ledger.get("approximate"), label="ledger value_raw"))
        if raw_is_printed:
            _extend(result, _validate_printed_uncertainty(parse_printed_number(ledger.get("value_raw"), ledger.get("unit_reported")),
                core, evidence, factor, "ledger value_raw"))
        reported = decimal_value(ledger.get("value_reported"))
        ledger_factor = Decimal(1) if scale == "reported" else factor
        if mean is not None and reported is not None and not scaled_equal(reported, ledger_factor, mean):
            result["errors"].append("core mean_value disagrees with ledger value_reported at its declared value_scale")
    return result
