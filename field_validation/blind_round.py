"""Lock independent paper families and the decision rule before running the extractor."""
import argparse
import json
import re
from datetime import datetime,timezone
from pathlib import Path
from field_extract.library import ROOT, REPORT, read_json, digest, save

BASE=ROOT/"reports/blind50_20261209"
BOOK=REPORT/"manifest.json"
RULES={
    "scope":"Nine target outcomes under the existing project protocol. All main and registered supplemental sources screened. Compare the first clearly resolvable directed managed contrast per target source, up to four distinct sources per paper, prioritizing one table, one figure, one quantitative prose or SI, then physical order. For an observed unpaired outcome use the first two arms as value anchors. Record excluded sites, external controls, unsupported uncertainties, and relevant sources beyond the cap.",
    "numeric":"Printed means and uncertainties must match to reported precision (a documented reversible unit conversion allowed). Digitized means within half a smallest printed tick spacing, capped at 3% of axis span. No error-bar magnitude without a defined basis. Check unit, arm, site, crop/period, depth, aggregation and physical source together.",
    "pass":"Paper must have a complete frozen source-only reference, successful real five-table export, all sampled key means/uncertainties and direction correct, correct contrast interpretation (conditional is allowed only when the reference supports uncertainty), no false target/arm or invented variance/n in a deterministic reverse sample of up to two main review-queue rows, and no missed target-bearing source in the source census. An expected comparable pair must be available among the actual pair records, not reconstructed by the scorer; queue misses reported separately. A genuine negative requires whole-paper evidence and no false eligible candidates. Unreadable/inconclusive papers never count as passes.",
    "threshold":"At least 50 individual passes under one unchanged extraction version in a locked cohort of 60 (at least 50/60). At least 30 passes must involve positive quantitative anchors. Report pass, fail, inconclusive and negatives separately. Assess all 60 irrespective of early results. Any substantive fix requires a new locked cohort; no accumulation of tuned-paper passes.",
    "blindness":"Original PDF images/text and registered SI only to the reference reader using GPT vision, independent of the DeepSeek extractor. Save source hashes, page-specific evidence, prompt versions and locked reference before matching predictions. Reverse sample chosen by SHA256 reverse50:pair-ID. Reference disagreements checked against original. Model agreement alone cannot certify an article.",
    "cost":"Production four single-paper slots, one in one out. Shared DeepSeek ledger, aggregate ceiling CNY 400; this blind test alone may use peak. OpenAI only with source images, cumulative trial guard USD 45 in first instance. No automated scientific Carbon High acceptance."
}

def freeze_round(number,engine="baseline"):
    out=BASE/f"round{number}"
    path=out/"lock.json"
    if path.exists():return read_json(path)
    manifest=read_json(BOOK)
    docs=manifest["papers"]
    prior=set(manifest["pilot"]+manifest["reserve"]+read_json(REPORT/"blind_reference/confirm_lock.json")["papers"])
    prior.update(p.name for p in (REPORT/"papers").iterdir() if p.is_dir())
    for name in manifest["excluded_manifests"]:
        prior.update(re.findall(r"CA\d{6}|[0-9a-f]{64}",(ROOT/name).read_text(encoding="utf-8-sig")))
    for prev in BASE.glob("round*/lock.json"):prior.update(read_json(prev)["ids"])
    known_history=BASE/"历史数量参照/historical_matches.json"
    if known_history.exists():prior.update(read_json(known_history))
    revised=engine in {"verified_sources","scoped_sources","checked_sources"}
    if revised:
        identity=lambda p:(p["doi"].strip().casefold(),re.sub(r"[^\w]","",p["title"].casefold()))
        prior_docs=[p for p in docs if p["id"] in prior or p["sha"] in prior]
        old_doi={identity(p)[0] for p in prior_docs}-{""}
        old_title={identity(p)[1] for p in prior_docs}-{""}
        prior.update(p["id"] for p in docs if identity(p)[0] in old_doi or identity(p)[1] in old_title)
    family=lambda p:set(filter(None,p["families"].split("、")))
    used={f for p in docs if p["id"] in prior or p["sha"] in prior for f in family(p)}
    seed=f"CA-fresh-blind50-20261209-v1-round{number}:"
    ranked=sorted(docs,key=lambda p:digest((seed+p["id"]).encode()))
    selected=[];shas=set();selected_doi=set();selected_titles=set()
    # Select the corpus-like SI fraction (nine of sixty); no filtering by article content.
    for with_si,quota in [(True,9),(False,51)]:
        pool=[]
        for p in ranked:
            if not p["independent"] or bool(p["si"])!=with_si or p["id"] in prior or p["sha"] in prior|shas or family(p)&used:continue
            if revised:
                doi,title=identity(p)
                if (doi and doi in selected_doi) or (title and title in selected_titles):continue
                if doi:selected_doi.add(doi)
                if title:selected_titles.add(title)
            pool.append(p);shas.add(p["sha"]);used.update(family(p))
            if len(pool)==quota:break
        if len(pool)!=quota:raise ValueError("Insufficient fresh families")
        selected+=pool
    selected.sort(key=lambda p:digest((seed+p["id"]).encode()))
    doc=dict(time_utc=datetime.now(timezone.utc).isoformat(),seed=seed,ids=[p["id"] for p in selected],engine=engine,
             rules=RULES,source_sha={p["id"]:p["sha"] for p in selected},
             si={p["id"]:[a["sha"] for a in p["si"]] for p in selected if p["si"]},
             extractor={p.name:digest(p.read_bytes()) for p in (ROOT/"field_extract").glob("*.py")},
             prior_exclusion_count=len(prior),manifest_sha=digest(BOOK.read_bytes()))
    if engine in {"original_pages","verified_sources","scoped_sources","checked_sources"}:
        doc["visual_extractor"]={p.name:digest(p.read_bytes()) for p in (ROOT/"field_extract_visual").glob("*.py")}
    if revised:
        doc["verified_extractor"]={p.name:digest(p.read_bytes()) for p in (ROOT/"field_extract_verified").glob("*.py")}
        doc["management_policy_sha"]=digest((ROOT/"reports/ca_management_evidence_20261206/保护性耕作管理差异_52项配对判定.md").read_bytes())
        doc["reference_protocol"]="verified_source_v2"
        doc["rules"]=dict(RULES,blindness="Original-only vision reference and second original-only reference review before comparison. No extraction is shown in either prompt. Extraction and assessment use independent contexts; for some image calls models can belong to the same family. The original reference, correction, observations, source hashes and final adjudication remain visible. Human review is not implied.",
            cost="Maximum cumulative CNY 400 for paid DeepSeek calls. The blind cohort may use peak. Original-image API calls share the existing USD ledger with a maximum of USD 160.11 including unresolved charges. Report production separately from independent assessment.")
        modules=["field_extract_verified","field_extract_visual","field_extract","field_validation"]
        if engine in {"scoped_sources","checked_sources"}:
            modules.append("field_extract_scoped")
            doc["scoped_extractor"]={p.name:digest(p.read_bytes()) for p in (ROOT/"field_extract_scoped").glob("*.py")}
            doc["reference_protocol"]="scoped_original_v3"
            doc["rules"]["threshold"]="At least 50 independent papers with a source-adjudicated pass under this unchanged extractor. Never count historic matches, tuning cases or duplicate families. Report positive paired papers, positives without pairs and proven negatives separately; the user did not specify a positive quota."
            doc["rules"]["quantity"]="Assess the original paper's target-source grid, ignoring author restatements as extra observations. v2.8.2 yields per paper and the older 425 paired positions calibrate scale, not a fixed per-paper quota. Compare each source's target-arm density to the frozen original census; unresolved estimates and minor ancillary discrepancies are reported separately. Material omissions, ineligible inclusions or wrong arm assignment preclude acceptance."
            doc["rules"]["estimand"]="Separate the intervention studied from design quality and eligibility for tillage alone. Retaining a genuinely different rotation as a secondary comparison with tillage explicitly excluded is valid. Unresolved numerical or management rows can remain in raw tables; unsupported rows exported as usable indicate an error."
            doc["rules"]["pass"]+=" For this version reverse-sample the forwarded meta_inputs file. Audit whether each sampled original-backed pair is correctly forwarded for its own estimand or held for a documented reason; an empty output cannot pass by suppressing supported pairs."
        if engine=="checked_sources":
            doc["rules"]["blindness"]="DeepSeek receives original-only source text and fixed pixel transcriptions, independently of the extractor output. Both scientific readers use the same model family. A final pass needs Codex adjudication against original sources; model agreement alone is insufficient."
            doc["rules"]["cost"]="DeepSeek scientific work uses the shared CNY 400 ceiling. OpenAI only copies visible content or graphical coordinates with fixed input schemas. Original-only scores, design and scientific decisions use no GPT API. Unresolved charges stay reserved."
            doc["provider_policy"]="image_transcription_only_v1"
            modules.append("field_extract_checked")
            doc["checked_extractor"]={p.name:digest(p.read_bytes()) for p in (ROOT/"field_extract_checked").glob("*.py")}
            doc["rules"]["measurement_basis"]="Retain printed scale and separate proposed conversions. Check whole-soil versus fraction denominators, reported units and stratum-specific pairing evidence. Distinguish reported replication counts from independent n used for weighting."
        for module in modules:
            dest=out/"locked_code"/module
            dest.mkdir(parents=True,exist_ok=True)
            for source in (ROOT/module).glob("*.py"):
                (dest/source.name).write_bytes(source.read_bytes())
    save(path,doc)
    return doc

if __name__=="__main__":
    ap=argparse.ArgumentParser();ap.add_argument("--round",type=int,required=True)
    ap.add_argument("--engine",choices=["baseline","original_pages","verified_sources","scoped_sources","checked_sources"],default="baseline")
    args=ap.parse_args();v=freeze_round(args.round,args.engine)
    print(len(v["ids"]),"papers locked;",len(v["si"]),"with SI;",v["time_utc"])
