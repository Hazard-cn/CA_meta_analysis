"""Read field-trial sources from a numbered original-page inventory."""
import json
import re
from collections import Counter

from field_extract.gpt_vision import complete_image
from field_extract.library import ROOT, revise
from field_extract.plan import SCOPE, policy
from field_extract.provider import complete, IncompleteAnswer
from field_extract_visual.api import IncompleteVisual
from field_extract_visual.originals import source_inputs, text_item
from field_extract_visual.read import DESIGN, VALUES
from .regions import table_region
from .transport import request

OUTPUT = ROOT / "reports/field_verified_v3"
DESIGN_FACTS = """Read the methods and legends. Identify the field trial(s), factual assignment at each
factorial level, field independent n where established for particular measurement groups, actual
management operations per arm, their page and short quote. Give a source-based, directed matrix for
each within-stratum tillage, residue and rotation comparison. For each direction specify changed CA
components, reason for any other change, not-reported vs known unequal management, facts that
affect only certain outcomes, and whether strict, package, conditional or ineligible. Imbalance in
evidence quality and the actual number of components are separate facts. Two clearly changed active
components define a package even when design quality is uncertain. Apply the supplied project rules:
when residue is left on the surface in one arm and incorporated in the other, classify the joint
tillage/placement difference as a package even at an equal residue amount. Do not infer residue
placement from a tillage abbreviation alone. Read placement, removal, mulch rates, crop and systems.
Record design quality separately. Distinguish a treatment with two independent mechanisms from a single
component implemented by different machinery. If only labels are known retain uncertainty.
Do not return measurements. Return JSON with trials, management_matrix, directed_contrasts,
and replication_basis. Keep every entry tied to original page IDs and quote. Do not assume that
all measurements from a randomized trial have the same n."""
CATALOG = """Use the supplied physical source KEYS. Census all trial results, and also measured site-specific
baseline SOC, MBC or water values and numerical context with original units even when only one value
is available. Retain separate narrative locators if a sentence actually prints arm values. If several
sources repeat one measurement, label those sources as duplicates by locator. Explicitly screen the
abstract, results, tables, figure panels and registered SI. Mark target vs contextual/support.
Reserve 'support' for a reported observation of a target metric outside the eligible arm pair, or a
direct carbon or soil-water conversion input such as SOM or bulk density. Design descriptions,
climate data, rainfall, dates of field operations, socioeconomic context, generic fertilizer doses,
and significance tests alone belong in methods or excluded locators; never transcribe time series of
these as arm observations. Use only one source entry per physical original paragraph, table or panel
unless distinct printed sources exist. Label reprints elsewhere but never invent extra source entries.
For each source add 'strata' listing original row/column/series axes, extrema, relative-only, fitted
vs observed markers, eligible and isolated reported values; 'n_basis' for the actual measured subsample.
Freeze this inventory before reading cells. KEY means only the identifier such as main:p4.
Use decision target/support/blocked/exclude. Never decide eligibility solely from significant results."""
QUALITY = """Read the original image and supplied candidate as an independent page editor. Correct every
wrong or missing group/cell/pair; return the complete source in the SAME extraction schema, including
all unaffected original data. Faithfully transcribe the original values. For tables check rows against
column headers and footnotes. For graphs reread symbols and legends; a range, a modeled curve,
site contextual baseline, or relative difference alone cannot generate a within-treatment comparison.
Retain printed point estimates even if n is unknown. For an observed curve with many dates keep times
explicit. Preserve independent-replicate n ONLY with basis for this outcome at its assignment unit.
For means reported for different estimated populations keep distinct groups. Compare marginal
tillages over the same declared background even if individual factorial cells were not supplied.
Use the causal and management facts to decide direction and class for each stratum. Give all genuinely
eligible contrasts with the proper management interpretation. For single isolated measurements,
including baseline, keep cells without any pair. Use user supplied source_index and page_key verbatim."""


def resolve_key(candidate, evidence):
    if not isinstance(candidate, str):
        return None
    if candidate in evidence:
        return candidate
    # A field sometimes contains the entire displayed citation. A unique delimited key
    # is recoverable. Never guess a document or resolve a range to just its first page.
    tokens = re.findall(r"[\w.-]+:[\w.-]+", candidate)
    hits = {token.rstrip(".") for token in tokens if token.rstrip(".") in evidence}
    return next(iter(hits)) if len(hits) == 1 else None


def normalized_inventory(inventory, evidence):
    if not isinstance(inventory.get("sources"), list) or not isinstance(inventory.get("experiments"), list):
        raise ValueError("Incomplete original-page inventory")
    for source in inventory["sources"]:
        key = resolve_key(source.get("key"), evidence)
        if key is None and source.get("decision") != "exclude":
            raise ValueError(f"Unresolved original page for {source.get('label')}")
        source["key"] = key
        continuations = [resolve_key(k, evidence) for k in source.get("continuation_keys") or []]
        if None in continuations and source.get("decision") != "exclude":
            raise ValueError("Unresolved continuation of an original source")
        source["continuation_keys"] = [k for k in continuations if k]
    return inventory


def as_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def get_groups(result, index, key, allowed):
    sources = result.get("sources")
    if not isinstance(sources, list) or len(sources) != 1:
        raise ValueError("Incomplete single-source response")
    source = sources[0]
    if str(source.get("source_index")) != str(index):
        raise ValueError("Source index does not match requested original")
    if not isinstance(source.get("groups"), list):
        raise ValueError("Missing original source groups")
    for group in source["groups"]:
        page = group.get("page_key") or key
        group["page_key"] = resolve_key(page, allowed)
        if not group["page_key"]:
            raise ValueError("Observation has no unique original page")
    return source


def signatures(source):
    cells, pairs = Counter(), Counter()
    for g in source.get("groups", []):
        by_id = {}
        for v in g.get("cells") or []:
            if not isinstance(v,list) or len(v)!=9 or not isinstance(v[2],(float,int)):
                continue
            k,label,m,err,etype,n,row,col,quote=v
            # Use the original numerical distinctions, allowing editorial normalization
            # of prose, arm names and location labels between readings.
            cells[(m,err,etype if err is not None else None,n)]+=1
            by_id[k]=m
        for link in g.get("pairs") or []:
            if isinstance(link,list) and len(link)==4 and link[0] in by_id and link[1] in by_id:
                pairs[(by_id[link[0]],by_id[link[1]],link[2])]+=1
    return cells,pairs


def resolve_disagreement(pid,i,prompt,items,cap):
    blocks=[dict(type="text",text=item["text"]) if item["type"]=="input_text" else
            dict(type="image_url",image_url=dict(url=item["image_url"])) for item in items]
    return complete_image(pid,"verified_original_resolution_"+str(i),prompt,blocks,cap)


def read(p, evidence, issues, cap):
    pid = p["id"]
    folder = OUTPUT / "papers" / pid
    pages = {k: v["text"] for k, v in evidence.items()}
    raw = request(pid, "verified_original_inventory", "gpt-6-luna", SCOPE+"\n"+DESIGN+"\n"+CATALOG,
                  source_inputs(evidence, evidence), cap, 14000)
    inventory = normalized_inventory(raw, evidence)
    revise(folder/"inventory.json", inventory)
    # The textual analysis and the original-page transcriber use independent inputs.
    design_system = SCOPE+"\n"+DESIGN_FACTS+"\n"+policy()
    design_input = as_json(dict(physical_pages=pages))
    try:
        design = complete(pid, "verified_assignment", design_system, design_input, 7500)
    except IncompleteAnswer:
        design = complete(pid, "verified_assignment_short", design_system+
                          "\nGroup equivalent contrasts as rules over a common background. Use compact tuples, no duplicated field lists."
                          " Maximum 12 explicit contrasts plus applicable grouping rules.", design_input, 14000)
    revise(folder/"management_and_replication.json", design)
    context = dict(arms=inventory.get("arms"), experiments=inventory.get("experiments"),
                   original_design=design, methods={k:pages[k] for k in evidence
                   if k in {resolve_key(v,evidence) for v in inventory.get("methods_keys") or []}})
    answers = {}
    for i, source in enumerate(inventory["sources"]):
        if source.get("decision") == "exclude":
            continue
        key = source["key"]
        keys = [key, *source["continuation_keys"]]
        allowed = {k:evidence[k] for k in keys}
        source_spec = dict(source, source_index=i)
        crop = table_region(p,source,evidence[key],folder) if source.get("kind")=="table" else None
        visual=bool(crop) or any(evidence[k]["images"] for k in keys)
        source_content=crop[0] if crop else source_inputs(evidence,keys) if visual else [
            text_item(as_json(dict(key=k,source=evidence[k]["locator"],native_text=evidence[k]["text"]))) for k in keys]
        inputs = [text_item(as_json(dict(source=source_spec, context=context))), *source_content]
        def source_request(stage,prompt,items,limit):
            if visual:return request(pid,stage,"gpt-6-luna",prompt,items,cap,limit)
            return complete(pid,stage+"_native",prompt,"\n".join(item["text"] for item in items),min(14000,limit))
        prompt = SCOPE+"\n"+VALUES+"\nRead only this one numbered source. Preserve its source_index and page_key. "
        prompt+="Measurements printed by an adjacent table or paragraph must never be attributed to the requested source. "
        prompt+="An ANOVA or measurement-protocol source returns zero arm means unless arm means are printed inside that exact source. "
        prompt+="Weather, soil pH, weed indices, crop management doses and design counts are context or methods, never source cells. Retain measured target metrics and explicitly useful conversion inputs only."
        draft = None
        try:
            result = source_request("verified_draft_"+str(i),prompt,inputs,19000)
            draft = get_groups(result, i, key, allowed)
        except (IncompleteVisual, ValueError) as exc:
            issues.append(dict(source=i, issue="draft needs original review", reason=str(exc)))
        # Only send a second image when the source carries target data, the first read
        # failed, or a supporting source actually contains data relevant to a target.
        needs_review = (source.get("decision")=="target" or draft is None or
                        any(g.get("domain") not in ("support",None) for g in (draft or {}).get("groups",[])))
        second = None
        resolved = False
        if needs_review:
            review_inputs = [*inputs, text_item(as_json(dict(proposed_reading=draft)))]
            editor_prompt = SCOPE+"\n"+VALUES+"\n"+QUALITY+"\nRespect the supplied project management matrix including residue placement. Never assign direction by which arm the paper calls control."
            try:
                result = source_request("verified_page_review_"+str(i),editor_prompt,review_inputs,24000)
                checked = get_groups(result, i, key, allowed)
                second = checked
            except (IncompleteVisual,ValueError):
                checked = None
            if checked is None or (source.get("decision")=="target" and
                   (draft is None or signatures(draft)!=signatures(checked) or not checked.get("groups"))):
                final_inputs = [*inputs,text_item(as_json(dict(first=draft,second=checked)))]
                dispute_prompt=editor_prompt+(
                    "\nThe two readings are incomplete or disagree on numerical or pairing facts. Resolve using the original page. "
                    "Never prefer a reading based on agreement. Verify each arm label, stratum, n, and management class from the original.")
                result=(resolve_disagreement(pid,i,dispute_prompt,final_inputs,cap) if visual else
                        source_request("verified_attachment_resolution_"+str(i),dispute_prompt,final_inputs,14000))
                checked = get_groups(result,i,key,allowed)
                resolved = True
        else:
            checked = draft
        answers[i] = checked
        revise(folder/"sources"/f"{i}.json", dict(source=source_spec, original_sha=evidence[key]["sha"],
               first_read=draft, second_read=second, final_read=checked, reviewed=needs_review,
               third_read_resolved=resolved,source_mode="original_image" if visual else "native_attachment",
               original_region=crop[1] if crop else None))
    return inventory, answers
