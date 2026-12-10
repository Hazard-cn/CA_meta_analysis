"""Source-only, offline outcome location suggestions. Never changes scope or grades.

The legacy abstract_scope contract is intentionally not used: a missing abstract
hint never excludes a family. All configured families are searched in full text.
Locations and mentions are retrieval candidates, not verified measurements.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import unicodedata
from pathlib import Path

from v3_scope import CONFIG_PATH, load_config

VERSION = "ca_outcome_localization_1"
# Retrieval aliases only. These do not extend the scientific outcome ontology.
ALIASES = {
    "Yield": ["grain yields", "seed yields", "crop yields", "yields", "crop productivity", "system productivity", "rice equivalent yield", "rey", "weight of seeds", "weight of grain"],
    "SOC": ["soil organic c", "organic c", "soil c", "toc", "carbon stock", "carbon stocks", "carbon accumulation"],
    "SWC": ["soil water content", "soil water storage", "volumetric water", "gravimetric water"],
    "CE/SCE/CO2": ["co 2", "co2 flux", "carbon dioxide flux"],
    "MBC": ["microbial biomass", "microbial biomass c"],
    "Cost": ["costs", "cost of production", "cultivation cost", "economic profitability", "profitability", "net returns"],
    "WUE": ["water use efficiencies", "water use efficiency", "wpi", "wpi+r", "irrigation water productivity"],
    "NUE": ["n use efficiency", "nitrogen use efficiencies", "nitrogen utilization efficiency"],
    "Runoff": ["surface runoff", "run off"],
}
DEPENDENCIES = {
    "design_and_independent_n": r"\b(?:randomi[sz]ed|replicat\w*|blocks?|split.plot|experimental units?)\b",
    "treatment_and_management": r"\b(?:treatments?|tillage|residue|rotation|fertili[sz]\w*)\b",
    "depth_and_sampling": r"\b(?:soil depth|depths?|soil layers?|sampling|sampled)\b",
    "bulk_density": r"\bbulk density\b",
    "reported_uncertainty": r"\b(?:standard deviations?|standard errors?|sd|se|sem|lsd|confidence intervals?)\b",
    "formula_and_basis": r"\b(?:calculated|equation|formula|denominator|zero.n|water balance|evapotranspiration)\b",
}
HEADING = re.compile(r"^(?:\d+(?:\.\d+)*[.)]?\s*)?(?:introduction|materials? and methods|methods|results(?: and discussion)?|discussion|conclusions?|references|literature cited|acknowledg\w*|appendix)\b", re.I)
CAPTION = re.compile(r"^\s*(Table|Fig(?:ure)?\.?)\s*(S?\d+[a-z]?)\b", re.I)
LOCATOR = re.compile(r"\b(Table|Fig(?:ure)?\.?)\s*(S?\d+[a-z]?)\b", re.I)
METHOD = re.compile(r"\b(?:materials? and methods|experimental design|statistical analysis|soil sampling|study site)\b", re.I)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def normal(text):
    text = unicodedata.normalize("NFKC", text).replace("\u00ad", "")
    text = re.sub(r"(?<=\w)[-‐]\s*\n\s*(?=\w)", "", text)
    text = re.sub(r"[–—−‐]", "-", text)
    return re.sub(r"\s+", " ", text).strip()


def marker(text, word):
    return re.sub(r"[\s:.-]", "", normal(text)).casefold() == word


def read_pdf(pdf):
    """Keep original blocks, lines, bboxes and font sizes; no OCR/model calls."""
    import fitz
    units, pages = [], []
    with fitz.open(pdf) as doc:
        if doc.needs_pass:
            raise ValueError("Encrypted PDF cannot be scanned without a password")
        for number, page in enumerate(doc, 1):
            page_units = []
            for bi, block in enumerate(page.get_text("dict")["blocks"]):
                if "lines" not in block:
                    continue
                lines = []
                for li, line in enumerate(block["lines"]):
                    raw = " ".join(s["text"] for s in line["spans"])
                    if not raw.strip():
                        continue
                    lines.append({"line_id": f"p{number:03d}b{bi:04d}l{li:03d}", "raw_text": raw,
                                  "bbox": [round(v, 3) for v in line["bbox"]],
                                  "font_size": max(s["size"] for s in line["spans"])})
                if lines:
                    # Some PDFs expose each word as a separate native line.
                    # Rejoin only within the same PDF block and visual baseline.
                    visual = []
                    for line in sorted(lines, key=lambda l: ((l["bbox"][1]+l["bbox"][3])/2, l["bbox"][0])):
                        cy = (line["bbox"][1]+line["bbox"][3])/2
                        if not visual or abs(cy-visual[-1][0]) > 2:
                            visual.append((cy, []))
                        visual[-1][1].append(line)
                    merged = []
                    for _, parts in visual:
                        parts.sort(key=lambda l: l["bbox"][0])
                        columns = [[]]
                        for part in parts:
                            if columns[-1] and part["bbox"][0]-columns[-1][-1]["bbox"][2] > 80:
                                columns.append([])
                            columns[-1].append(part)
                        for group in columns:
                            merged.append({"line_id": group[0]["line_id"],
                                "native_line_ids": [l["line_id"] for l in group],
                                "raw_text": " ".join(l["raw_text"] for l in group),
                                "bbox": [min(l["bbox"][0] for l in group), min(l["bbox"][1] for l in group),
                                         max(l["bbox"][2] for l in group), max(l["bbox"][3] for l in group)],
                                "font_size": max(l["font_size"] for l in group)})
                    lines = merged
                    page_units.append({"unit_id": f"p{number:03d}b{bi:04d}", "page": number,
                        "bbox": [round(v, 3) for v in block["bbox"]], "lines": lines,
                        "raw_text": "\n".join(l["raw_text"] for l in lines),
                        "font_size": max(l["font_size"] for l in lines)})
            pages.append({"page": number, "width": page.rect.width, "height": page.rect.height,
                          "text_characters": sum(len(u["raw_text"]) for u in page_units),
                          "status": "text_scanned" if page_units else "no_text_requires_visual_route",
                          "image_reviewed": False, "model_read": False})
            units.extend(page_units)
    return units, pages


def front_matter(units, pages):
    """Heuristic geometric boundaries; never label these as source-reviewed."""
    def reading_order(items):
        groups = []
        for item in sorted(items, key=lambda l: (l["page"], (l["bbox"][1]+l["bbox"][3])/2, l["bbox"][0])):
            cy = (item["bbox"][1]+item["bbox"][3])/2
            if not groups or groups[-1][0] != item["page"] or abs(groups[-1][1]-cy) > 2:
                groups.append((item["page"], cy, []))
            groups[-1][2].append(item)
        return [item for _, _, group in groups for item in sorted(group, key=lambda l: l["bbox"][0])]

    lines = [{**line, "unit_id": u["unit_id"], "page": u["page"]} for u in units for line in u["lines"]]
    first = reading_order(l for l in lines if l["page"] == 1)
    sections = {name: {"status": "not_located", "text": "", "evidence": []} for name in ("title", "abstract", "keywords")}
    abs_anchor = next((l for l in lines if l["page"] <= 2 and marker(l["raw_text"], "abstract")), None)
    if abs_anchor is None:
        # Spaced section headings can be split over separate native PDF blocks.
        fragments = sorted((l for l in lines if l["page"] <= 2 and re.fullmatch(r"[A-Za-z\s]{1,30}", normal(l["raw_text"]))),
                           key=lambda l: (l["page"], l["bbox"][1], l["bbox"][0]))
        for lead in fragments:
            peers = sorted((l for l in fragments if l["page"] == lead["page"] and abs(l["bbox"][1]-lead["bbox"][1]) <= 2
                            and l["bbox"][0] >= lead["bbox"][0]), key=lambda l: l["bbox"][0])
            chain = []
            for peer in peers:
                if chain and peer["bbox"][0]-chain[-1]["bbox"][2] > 40:
                    break
                chain.append(peer)
                if marker(" ".join(l["raw_text"] for l in chain), "abstract"):
                    abs_anchor = {**lead, "bbox": [lead["bbox"][0], lead["bbox"][1], peer["bbox"][2], peer["bbox"][3]]}
                    break
            if abs_anchor:
                break
    key_anchor = next((l for l in first if re.match(r"^key\s*words?\s*:", normal(l["raw_text"]), re.I)), None)

    def assign(name, selected, status="heuristic_boundary_unreviewed"):
        if selected:
            sections[name] = {"status": status, "text": normal("\n".join(l["raw_text"] for l in selected)),
                              "evidence": [{k: l[k] for k in ("page", "unit_id", "line_id", "bbox", "raw_text")} for l in selected]}

    if abs_anchor:
        ap, box = abs_anchor["page"], abs_anchor["bbox"]
        same = [l for l in lines if l["page"] == ap and l["bbox"][1] > box[1] + 2 and l["bbox"][0] >= box[0] - 15]
        stop = min((l["bbox"][1] for l in same if HEADING.match(normal(l["raw_text"])) or re.match(r"^key\s*words?\s*:", normal(l["raw_text"]), re.I)), default=pages[ap-1]["height"]*.9)
        selected = reading_order(l for l in same if l["bbox"][1] < stop and not re.search(r"copyright|all rights reserved|©|^#\s*\d{4}", l["raw_text"], re.I))
        assign("abstract", selected)
    # Title is the largest coherent text above the abstract after the journal masthead.
    height = pages[0]["height"] if pages else 0
    top = abs_anchor["bbox"][1] if abs_anchor and abs_anchor["page"] == 1 else height*.5
    candidates = [l for l in first if height*.12 < l["bbox"][1] < top
                  and len(normal(l["raw_text"])) >= 3
                  and not re.search(r"https?://|www\.|contents lists|journal homepage|received|accepted|university|institute|\bdoi\b", l["raw_text"], re.I)]
    if candidates:
        size = max(l["font_size"] for l in candidates)
        large = [l for l in candidates if l["font_size"] >= size*.96]
        start = min(l["bbox"][1] for l in large)
        assign("title", [l for l in large if l["bbox"][1] - start <= size*6])
    if key_anchor:
        box = key_anchor["bbox"]
        anchor_unit = next(u for u in units if u["unit_id"] == key_anchor["unit_id"])
        right = max(box[2], anchor_unit["bbox"][2]) + 12
        # Side-column keywords cannot absorb the parallel abstract column.
        if abs_anchor and abs_anchor["bbox"][0] > box[0]+60:
            right = min(right, abs_anchor["bbox"][0]-5)
        selected = []
        for l in first:
            if l["bbox"][1] < box[1] or abs(l["bbox"][0]-box[0]) > 40 or l["bbox"][0] > right:
                continue
            if selected and (HEADING.match(normal(l["raw_text"])) or l["bbox"][1]-selected[-1]["bbox"][3] > 22
                             or len(normal(l["raw_text"])) > 200):
                break
            if l["bbox"][1] > box[1] + 160:
                break
            selected.append(l)
        assign("keywords", selected)
    return sections


def lexicon(config):
    return {family: [(term, re.compile(r"(?<!\w)" + re.escape(normal(term)).replace(r"\ ", r"\s+") + r"(?!\w)", re.I))
                     for term in sorted(set(spec["keywords"] + ALIASES.get(family, [])), key=lambda t: (-len(t), t))]
            for family, spec in config["families"].items()}


def terms_in(text, patterns):
    text = normal(text)
    return [term for term, pattern in patterns if pattern.search(text)]


def meaning_checks(family, text):
    text = normal(text).casefold()
    flags = ["candidate_family_only_definition_unverified"]
    if family == "SOC" and re.search(r"\b(?:total (?:carbon|c)|organic matter|som)\b", text):
        flags.append("total_c_or_som_requires_existing_scientific_conditions")
    if family == "SOC" and re.search(r"microbial|particulate|light fraction|dissolved|plant|straw", text):
        flags.append("carbon_fraction_or_context_must_be_distinguished")
    if family == "Yield" and re.search(r"equivalent|\brey\b|system productivity|biomass|straw|stover", text):
        flags.append("grain_yield_vs_equivalent_system_or_biomass_unresolved")
    if family == "Yield" and re.search(r"weight of (?:seeds|grain)", text):
        flags.append("seed_mass_vs_area_yield_definition_required")
    if family == "Cost" and re.search(r"profit|returns?|revenue|benefit", text):
        flags.append("cost_vs_returns_or_profitability_unresolved")
    if family in {"WUE", "NUE"}:
        flags.append("formula_denominator_and_reference_required")
    if family == "CE/SCE/CO2":
        flags.append("field_vs_incubation_and_co2_equivalent_unresolved")
    if re.search(r"\b(?:not measured|not assessed|not determined|not reported|did not measure)\b", text):
        flags.append("explicit_nonmeasurement_or_nonreporting_mention")
    return flags


def context_role(text):
    t = normal(text)
    if re.search(r"\b(?:objective|aim|we (?:measured|evaluated|determined|investigated)|to evaluate|to determine)\b", t, re.I):
        return "objective_or_measurement_cue_unreviewed"
    return "mention_role_unresolved"


def windows(units):
    """Join physically contiguous same-column fragments, retaining each block ID."""
    ordered = sorted(units, key=lambda u: (u["page"], u["bbox"][1], u["bbox"][0]))
    for unit in ordered:
        chain = [unit]
        if len(normal(unit["raw_text"])) < 180:
            for other in ordered:
                last = chain[-1]
                if other["page"] != unit["page"] or other["unit_id"] == last["unit_id"]:
                    continue
                if (0 <= other["bbox"][1]-last["bbox"][3] <= 12 and abs(other["bbox"][0]-last["bbox"][0]) <= 25
                        and abs(other["font_size"]-last["font_size"]) <= 1.2
                        and not HEADING.match(normal(other["raw_text"]))):
                    chain.append(other)
                if len(chain) >= 4:
                    break
        yield unit, chain, normal("\n".join(u["raw_text"] for u in chain))


def localize(pdf, paper_id, config=None):
    config = config or load_config()
    pdf = Path(pdf).resolve()
    pdf_sha = digest(pdf)
    units, pages = read_pdf(pdf)
    front = front_matter(units, pages)
    vocabulary = lexicon(config)
    hints = []
    for section, info in front.items():
        for family, patterns in vocabulary.items():
            hits = terms_in(info["text"], patterns)
            if hits:
                excerpts = [sentence for sentence in re.split(r"(?<=[.!?])\s+", info["text"]) if terms_in(sentence, patterns)]
                role = "retrieval_hint_only"
                if section == "abstract":
                    role = ("objective_or_measurement_cue_unreviewed" if any(context_role(s).startswith("objective_") for s in excerpts)
                            else "mention_role_unresolved")
                hints.append({"family": family, "section": section, "matched_terms": hits,
                    "role": role, "matched_excerpts": excerpts,
                    "meaning_checks": meaning_checks(family, " ".join(excerpts)),
                    "source_line_ids": [e["line_id"] for e in info["evidence"]]})
    hinted = {h["family"] for h in hints}
    abstract_hinted = {h["family"] for h in hints if h["section"] == "abstract"}
    front_units = {e["unit_id"] for info in front.values() for e in info["evidence"]}
    ref_heads = [u for u in units if marker(u["raw_text"], "references") or marker(u["raw_text"], "literaturecited")]
    first_ref = min(((u["page"], u["bbox"][1]) for u in ref_heads), default=(len(pages)+1, 0))
    candidates, dependencies = [], []
    for unit, chain, text in windows(units):
        page, uid = unit["page"], unit["unit_id"]
        ref = (page, unit["bbox"][1]) >= first_ref
        role = ("reference_section_candidate" if ref else "front_matter" if uid in front_units else
                "caption_candidate" if CAPTION.match(text) else "heading_candidate" if HEADING.match(text) else "body_mention")
        labels = [{"label": ("Table " if m[1].lower().startswith("table") else "Figure ")+m[2],
                   "relation": "caption_candidate" if m.start() == 0 else "cross_reference_only"} for m in LOCATOR.finditer(text)]
        provenance = {"page": page, "unit_id": uid, "bbox": unit["bbox"], "source_unit_ids": [u["unit_id"] for u in chain],
                      "source_locations": [{"unit_id": u["unit_id"], "bbox": u["bbox"], "raw_text": u["raw_text"]} for u in chain],
                      "source_text": text, "location_role": role, "locators": labels}
        for family, patterns in vocabulary.items():
            hits = terms_in(text, patterns)
            if not hits:
                continue
            base = {"caption_candidate": 60, "heading_candidate": 45, "body_mention": 25,
                    "front_matter": 5, "reference_section_candidate": 0}[role]
            # Statistical significance, effect direction and magnitude never affect rank.
            score = base + (10 if labels and role == "body_mention" else 0) + (8 if family in hinted else 0)
            candidates.append({"candidate_id": f"{paper_id}:{family}:{uid}", "family": family,
                "front_guided": family in hinted, "abstract_guided": family in abstract_hinted,
                "discovery_route": "front_guided" if family in hinted else "full_text_fallback",
                "score": score, "meaning_checks": meaning_checks(family, text), **provenance})
        if role not in {"front_matter", "reference_section_candidate"}:
            for name, pattern in DEPENDENCIES.items():
                if re.search(pattern, text, re.I):
                    dependencies.append({"dependency": name, "binding_status": "locator_only_not_bound_to_any_observation", **provenance})
    suggestions, coverage = [], []
    unit_by_id = {u["unit_id"]: u for u in units}
    for family, spec in config["families"].items():
        body = [c for c in candidates if c["family"] == family and c["location_role"] not in {"front_matter", "reference_section_candidate"}]
        retrievable = [c for c in candidates if c["family"] == family and c["location_role"] != "reference_section_candidate"]
        by_page = {}
        for candidate in retrievable:
            page = candidate["page"]
            if page not in by_page or candidate["score"] > by_page[page]["score"]:
                by_page[page] = {**candidate, "suggestion_basis": "text_hit", "evidence_pages": [page]}
        for candidate in body:
            page = candidate["page"]
            tail = unit_by_id[candidate["source_unit_ids"][-1]]
            if (page < len(pages) and page+1 not in by_page and tail["bbox"][3] > pages[page-1]["height"]*.80
                    and re.search(r"[A-Za-z0-9,)]$", candidate["source_text"])):
                by_page[page+1] = {**candidate, "score": 15, "suggestion_basis": "possible_page_continuation",
                                   "evidence_pages": [page]}
        for rank, (page, best) in enumerate(sorted(by_page.items(), key=lambda kv: (-kv[1]["score"], kv[0])), 1):
            suggestions.append({"family": family, "page": page, "rank": rank, "score": best["score"],
                "front_guided": family in hinted, "abstract_guided": family in abstract_hinted,
                "candidate_ids": [c["candidate_id"] for c in retrievable if c["page"] == page] or [best["candidate_id"]],
                "suggestion_basis": best["suggestion_basis"], "evidence_pages": best["evidence_pages"],
                "action": "suggested_location_only"})
        coverage.append({"family": family, "configured_tier_unchanged": spec["tier"],
            "title_abstract_keywords_hint": family in hinted, "abstract_hint": family in abstract_hinted,
            "body_candidate_pages": sorted({c["page"] for c in body}),
            "status": "full_text_added_family" if body and family not in hinted else
                      "hint_with_body_candidates" if body else "hint_without_body_candidate" if family in hinted else "not_located_in_searchable_text",
            "reported_or_absent_certified": False})
    return {"format": VERSION, "paper_id": paper_id, "advisory_only": True, "source_pdf": str(pdf), "source_pdf_sha256": pdf_sha,
        "scope_version": config["version"], "scope_sha256": hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest(),
        "front_matter": front, "hints": hints, "locations": candidates, "page_suggestions": suggestions,
        "dependency_locations": dependencies, "coverage": coverage, "scan_pages": pages,
        "fallback_review_pages": [p["page"] for p in pages if p["status"] != "text_scanned"],
        "all_input_pages_retained": True, "changes_to_scope_grades_values_or_reading_plan": False,
        "model_calls": 0, "source_accuracy_verified": False, "analysis_ready": False,
        "limitations": ["Heuristic boundaries and lexical retrieval, not measurement verification.",
            "No text hit does not establish absence; image-only content requires the existing visual route.",
            "Page suggestions do not replace required reading; no token or runtime saving is certified.",
            "Reference-section and front-matter mentions are retained but excluded from body-page ranking.",
            "Dependency locations do not certify unit, n, depth, formula or treatment bindings."]}


def paper_input(folder):
    folder = Path(folder).resolve()
    manifest_path = folder / "source/render_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    with (folder / "papers.csv").open(encoding="utf-8-sig", newline="") as handle:
        papers = list(csv.DictReader(handle))
    if len(papers) != 1 or papers[0].get("paper_id") != folder.name:
        raise ValueError("Input must contain exactly one paper matching the folder ID")
    pdf = Path(manifest["pdf"])
    if not pdf.is_absolute():
        pdf = manifest_path.parent / pdf
    if digest(pdf) != manifest.get("pdf_sha256") or manifest.get("pdf_sha256") != papers[0].get("source_pdf_sha256"):
        raise ValueError("PDF, render manifest and paper fingerprints differ")
    return pdf.resolve(), papers[0]["paper_id"]


def write_csv(path, rows, fields):
    with Path(path).open("x", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json.dumps(row[k], ensure_ascii=False) if isinstance(row[k], (list, dict, bool)) else row[k] for k in fields})


def write_outputs(result, output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    for filename, data in (("v3_localization.json", result),
                           ("v3_outcome_hints.json", {k: result[k] for k in ("paper_id", "front_matter", "hints", "advisory_only")}),
                           ("v3_outcome_coverage.json", result["coverage"])):
        (output / filename).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    write_csv(output / "v3_outcome_locations.csv", result["locations"],
              ["candidate_id", "family", "page", "unit_id", "bbox", "source_unit_ids", "source_text", "location_role", "locators", "front_guided", "abstract_guided", "discovery_route", "score", "meaning_checks"])
    write_csv(output / "v3_outcome_page_suggestions.csv", result["page_suggestions"],
              ["family", "page", "rank", "score", "front_guided", "abstract_guided", "candidate_ids", "suggestion_basis", "evidence_pages", "action"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--input-dir", type=Path)
    group.add_argument("--batch-dir", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    # Reserve an external output; never write inside an input tree or over history.
    source = (args.input_dir or args.batch_dir).resolve()
    output = args.output_dir.resolve()
    if output.is_relative_to(source):
        parser.error("Output must be outside the read-only input tree")
    output.mkdir(parents=True, exist_ok=False)
    folders = [source] if args.input_dir else sorted(p for p in source.iterdir() if p.is_dir() and (p / "papers.csv").exists())
    summary = []
    for folder in folders:
        try:
            pdf, paper_id = paper_input(folder)
            result = localize(pdf, paper_id)
            write_outputs(result, output / paper_id)
            summary.append({"paper_id": paper_id, "status": "advisory_written", "pages": len(result["scan_pages"]),
                            "hints": len(result["hints"]), "candidate_pages": len(result["page_suggestions"])})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            summary.append({"paper_id": folder.name, "status": "localization_unavailable", "reason": str(exc)})
    (output / "localization_batch_summary.json").write_text(json.dumps({"format": VERSION, "advisory_only": True,
        "model_calls": 0, "papers": summary}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return int(any(p["status"] != "advisory_written" for p in summary) or not summary)


if __name__ == "__main__":
    raise SystemExit(main())
