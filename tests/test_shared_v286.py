import copy, json, csv, sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from shared_evidence import compact_metadata, expand_metadata, group_issues, fingerprint, read_csv
from shared_materialize import validate_plan_fields, apply_review, expand_statistics, build, review_targets
from test_semantic_v284 import fixture


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader(); w.writerows(rows)


def test_metadata_lossless_and_no_scope_leak(tmp_path):
    obs = [{"arm_observation_id": f"A9999_O{i}", "paper_id": "A9999",
            "measurement_year": year, "arm_id": arm, "crop_name": "wheat"}
           for i, (year, arm) in enumerate([("2000","a"),("2000","a"),("2001","a"),("2000","b")])]
    write_csv(tmp_path/"arm_observations.csv", obs)
    rows = [{"record_id": x["arm_observation_id"], "field":"method", "reported_value":"",
             "definition":"same words", "source_locator":str(i), "evidence_image":"page.png",
             "review_status":"pending"} for i,x in enumerate(obs)]
    write_csv(tmp_path/"metadata_evidence.csv", rows)
    bundle=compact_metadata(tmp_path,tmp_path/"shared.json")
    assert bundle["group_count"]==3
    assert expand_metadata(bundle)==rows
    damaged=copy.deepcopy(bundle);damaged["groups"][0]["common"]["review_status"]="reviewed"
    with pytest.raises(ValueError):expand_metadata(damaged)
    damaged["groups_sha256"]=fingerprint(damaged["groups"])
    with pytest.raises(ValueError):expand_metadata(damaged)


def test_issue_counts_and_context_do_not_clear_gates(tmp_path):
    rows=[{"arm_observation_id":f"A9999_O{i}","measurement_year":year,"arm_id":arm,
           "source_pdf_page":page} for i,(year,arm,page) in enumerate(
               [("2000","a","1"),("2000","a","1"),("2001","a","1"),("2000","b","1"),("2000","a","2")])]
    write_csv(tmp_path/"arm_observations.csv",rows)
    raw={"errors":[],"blockers":[f'{r["arm_observation_id"]}: method unknown' for r in rows],
         "warnings":["2000 unresolved","2001 unresolved"],"extraction_complete":False}
    result=group_issues(tmp_path,raw,tmp_path/"groups.json")
    assert result["raw_counts"]=={"errors":0,"blockers":5,"warnings":2}
    assert len(result["groups"])==6
    assert sum(x["count"] for x in result["groups"])==7
    assert not any(x["clears_gate"] for x in result["groups"])
    assert not result["extraction_complete"]
    assert sorted(x["message"] for g in result["groups"] for x in g["members"])==sorted(raw["blockers"]+raw["warnings"])


def extended(tmp_path):
    p,f,plan=fixture(tmp_path)
    (p/"source/text").mkdir()
    (p/"source/text/page_0001.txt").write_text("LSD source 0.8 bullet",encoding="utf-8")
    packet=json.loads((p/"semantic_input/source_lines.json").read_text())
    packet["rows"]["p001r003"]={"page":1,"text":"LSD 0.8","cells":[{"raw":"0.8","bbox":[1,1,2,2],"word_id":"3"}]}
    (p/"semantic_input/source_lines.json").write_text(json.dumps(packet))
    from compile_semantics import digest
    plan["packet_sha256"]=digest(p/"semantic_input/source_lines.json")
    e={"page":1,"locator":"synthetic LSD row","quote":"LSD source 0.8 bullet","exact_quote":True}
    plan["statistics_groups"]=[{"table":"Table 1","evidence":e,"comparison":"T",
                               "outcome":"root N","rows":[{"line":"p001r003"}],"columns":[{"index":0}]}]
    plan["statistics_expected_counts"]={"Table 1":1}
    plan["glyph_overrides"]=[{"line":"p001r003","index":0,"raw":"0.8•","evidence":e}]
    plan["narrative_inventory"]=[{"page":1,"scope":"synthetic","disposition":"fixture only"}]
    (p/"source/render_manifest.json").write_text(json.dumps({"pdf_sha256":packet["pdf_sha256"]}))
    from management_contract import DIMENSIONS
    plan["management_rules"]=[{"experiment":"e","dimension":d,"status":"not_reported",
                              "reason":"synthetic fixture","evidence":e} for d in DIMENSIONS]
    f.write_text(json.dumps(plan))
    return p,f,plan,e


def test_local_shared_build_and_real_review_patch(tmp_path):
    p,f,plan,e=extended(tmp_path)
    result=build(p,f,p/"build_initial")
    assert result["shared_extension"]["statistics"]==1
    assert not result["analysis_ready"]
    assert not result["shared_extension"]["source_review_coverage"]["source_review_declared_complete"]
    reviewed=copy.deepcopy(plan);reviewed["paper"]["fields"]["title"]="Corrected synthetic title"
    review={"input_plan_sha256":fingerprint(plan),"review_kind":"model_semantic_source_review",
            "patches":[{"op":"replace","path":"/paper/fields/title","old_value":"Synthetic test",
                        "value":"Corrected synthetic title","reason":"fixture source","evidence":e}],
            "reviewed_targets":review_targets(reviewed),"page_reviews":[{"page":1,"reviewed":True,"note":"fixture"}]}
    rp=p/"review.json";rp.write_text(json.dumps(review))
    done=build(p,f,p/"build_review",rp)
    assert done["shared_extension"]["source_review_coverage"]["source_review_declared_complete"]
    assert read_csv(p/"build_review/papers.csv")[1][0]["title"]=="Corrected synthetic title"
    assert read_csv(p/"build_initial/papers.csv")[1][0]["title"]=="Synthetic test"
    assert json.loads(f.read_text())==plan
    with pytest.raises(FileExistsError):build(p,f,p/"build_review",rp)


@pytest.mark.parametrize("damage",["enum","baseline","stale","old_value","wrong_page","quote","glyph_value","stat_is_mean"])
def test_fail_closed_before_scientific_overwrite(tmp_path,damage):
    p,f,plan,e=extended(tmp_path)
    review={"input_plan_sha256":fingerprint(plan),"patches":[{"op":"replace","path":"/paper/fields/title",
        "old_value":"Synthetic test","value":"x","reason":"fixture","evidence":copy.deepcopy(e)}]}
    if damage=="enum":
        plan["outcomes"]["rootN"]["fields"]["missing_reason"]="freeform invented"
        with pytest.raises(ValueError):validate_plan_fields(plan)
    elif damage=="baseline":
        plan["experiments"][0]["fields"]["baseline_ph"]="7.1"
        with pytest.raises(ValueError):validate_plan_fields(plan)
    elif damage in ("stale","old_value","wrong_page","quote"):
        if damage=="stale":review["input_plan_sha256"]="wrong"
        if damage=="old_value":review["patches"][0]["old_value"]="wrong"
        if damage=="wrong_page":review["patches"][0]["evidence"]["page"]=2
        if damage=="quote":review["patches"][0]["evidence"]["quote"]="not in source"
        with pytest.raises(ValueError):apply_review(plan,review,p)
    else:
        if damage=="glyph_value":plan["glyph_overrides"][0]["raw"]="8•"
        if damage=="stat_is_mean":plan["statistics_groups"][0]["rows"][0]["line"]="p001r000"
        with pytest.raises(ValueError):expand_statistics(p,plan)
    assert json.loads(f.read_text())["paper"]["fields"]["title"]=="Synthetic test"


def test_cache_invalidates_on_all_dependencies(tmp_path,monkeypatch):
    import validation_receipt as v
    package=tmp_path/"package";package.mkdir();(package/"rule.py").write_text("rule")
    schema=package/"schema";schema.mkdir();(schema/"x.csv").write_text("schema")
    folder=tmp_path/"A9999";folder.mkdir();(folder/"data.csv").write_text("id\nx\n")
    external=tmp_path/"external.pdf";external.write_text("source")
    (folder/"external.json").write_text(json.dumps({"evidence":str(external)}))
    monkeypatch.setattr(v,"PACKAGE",package)
    calls=[]
    def validator(*args):
        calls.append(args);return {"errors":[],"blockers":["pending"],"warnings":[],"analysis_ready":False}
    cache=v.ValidationCache()
    one=cache.validate(folder,schema,validator);one["blockers"].clear()
    assert cache.validate(folder,schema,validator)["blockers"]==["pending"]
    assert len(calls)==1 and cache.events[-1]["reused"]
    for path in (folder/"data.csv",external,package/"rule.py",schema/"x.csv"):
        path.write_text(path.read_text()+" changed")
        cache.validate(folder,schema,validator)
        assert not cache.events[-1]["reused"]
    cache.validate(folder,schema,validator,config={"strict":True})
    assert not cache.events[-1]["reused"]
    cache.validate(folder,schema,validator,force=True)
    assert not cache.events[-1]["reused"]
    (folder/"external.json").write_text(json.dumps({"evidence":str(tmp_path/"absent.pdf")}))
    cache.validate(folder,schema,validator);cache.validate(folder,schema,validator)
    assert not cache.events[-1]["cache_eligible"]


def test_shared_stage_requires_matching_plan_and_completed_coverage(tmp_path):
    from run_shared_extraction import successful_build
    out=tmp_path/"build_01";out.mkdir()
    (out/"effective_semantic_plan.json").write_text(json.dumps({"a":1}))
    (out/"shared_materialization.json").write_text(json.dumps(
        {"shared_extension":{"source_review_coverage":{"source_review_declared_complete":False}}}))
    assert successful_build(tmp_path,{"a":1},False)==out
    with pytest.raises(ValueError):successful_build(tmp_path,{"a":2},False)
    with pytest.raises(ValueError):successful_build(tmp_path,{"a":1},True)


def test_fixable_remaining_finding_is_not_complete(tmp_path):
    from shared_materialize import verify_review_coverage
    p,f,plan,e=extended(tmp_path)
    review={"review_kind":"model_semantic_source_review","reviewed_targets":review_targets(plan),
            "page_reviews":[{"page":1,"reviewed":True,"note":"fixture"}],
            "remaining_findings":[{"category":"fixable","reason":"unfilled source year","evidence":e}]}
    result=verify_review_coverage(plan,review,p)
    assert not result["source_review_declared_complete"]
    review["remaining_findings"][0]["category"]="source_conflict"
    assert verify_review_coverage(plan,review,p)["source_review_declared_complete"]


def test_unsupported_nonmean_is_interface_hold_not_missing_payload(tmp_path):
    p,f,plan,e=extended(tmp_path)
    plan["text_results"]=[{"experiment":"e","outcome":"rootN","result_type":"author_threshold",
                          "value":">80","interpretation_resolved":True,**e}]
    f.write_text(json.dumps(plan))
    build(p,f,p/"build")
    pending=json.loads((p/"build/nonmean_interface_pending.json").read_text())
    assert pending[0]["reason"]=="unsupported nonmean type retained in full source register"
    assert json.loads((p/"build/full_source_nonmean_register.json").read_text())[0]["value"]==">80"


def test_merge_reuse_still_checks_cross_paper_dependencies_and_doi(tmp_path):
    from test_dependency_merge import DependencyMergeTests
    import test_validation as fixtures
    from validate_extraction import validate_paper
    from merge_validate import merge
    fx=DependencyMergeTests();fx.setUp()
    try:
        for paper in fx.papers:
            fixtures.modify(paper,"papers","doi","10.9999/same-publication")
        reports={str(p):validate_paper(p) for p in fx.papers}
        class ExistingReports:
            calls=[]
            def validate(self,folder,schema,validator):
                self.calls.append(str(folder))
                return copy.deepcopy(reports[str(folder)])
        cache=ExistingReports()
        result=merge(fx.inputs,fx.base/"cached_merge",fx.base.parents[1]/"codebook",validation_cache=cache)
        assert len(cache.calls)==2
        assert any("Duplicate DOI" in b for b in result["blockers"])
        assert any("cross-paper reuse requires source review" in b for b in result["blockers"])
        assert not result["exported"] and not result["analysis_ready"]
    finally:
        fx.tearDown()


def test_early_cli_exit_is_incomplete_and_resumable_without_overwrite(tmp_path,monkeypatch):
    import run_shared_extraction as runner
    batch=tmp_path/"trial";batch.mkdir()
    paper=batch/"A9999";paper.mkdir()
    (paper/"task_prompt.md").write_text("source-only test")
    (batch/"batch_preparation.json").write_text(json.dumps(
        {"execution_route":"shared_v286","papers":[{"paper_id":"A9999","folder":"A9999"}]}))
    monkeypatch.setattr(runner,"verify",lambda *a,**k:None)
    seen=[]
    def fake(workdir,prompt,output,**kwargs):
        output.mkdir(parents=True)
        (output/"invocation.json").write_text("{}")
        (output/"usage_summary.json").write_text('{"usage_complete":true}')
        (output/"last_message.txt").write_text("Source read but plan not yet written")
        seen.append((prompt,output,kwargs))
        return {"usage_complete":True,"process_exit_code":0}
    monkeypatch.setattr(runner,"run",fake)
    assert runner.execute(batch)==3
    assert runner.execute(batch)==3
    assert [x[1].name for x in seen]==["extraction_01","extraction_02"]
    assert all(x[2]["tier"]=="default" for x in seen)
    assert (batch/"A9999_extraction_pending_01.json").exists()
    assert (batch/"A9999_extraction_pending_02.json").exists()
    assert "source-only test" in seen[1][0].read_text()
    assert not (batch/"stages").exists()
    with pytest.raises(ValueError,match="Existing invocation"):
        orphan=paper/"telemetry/extraction_03";orphan.mkdir()
        (orphan/"invocation.json").write_text("{}")
        runner.next_attempt(paper,"extraction")


@pytest.mark.parametrize("kind,payload",[
    ("range",{"lower":"10","upper":"1"}),
    ("absolute_difference",{"value":"3","minuend":"NT","direction":"increase"}),
    ("threshold",{"value":"80","operator":"~","criterion":"N response"})
])
def test_malformed_nonmean_payload_rejected_locally(tmp_path,kind,payload):
    p,f,plan,e=extended(tmp_path)
    plan["text_results"]=[{"experiment":"e","outcome":"rootN","result_type":kind,
                          "value":"10-1" if kind=="range" else payload["value"],
                          "payload":payload,**e}]
    f.write_text(json.dumps(plan))
    with pytest.raises(ValueError,match="nonmean_plan_errors"):build(p,f,p/"build")
    assert not (p/"build/shared_materialization.json").exists()


def test_range_cannot_use_only_one_endpoint_as_original_expression(tmp_path):
    p,f,plan,e=extended(tmp_path)
    plan["text_results"]=[{"experiment":"e","outcome":"rootN","result_type":"range",
                          "value":"43","payload":{"lower":"43","upper":"441"},**e}]
    f.write_text(json.dumps(plan))
    with pytest.raises(ValueError,match="full original range"):build(p,f,p/"build")


def test_local_dependency_ids_keep_cross_experiment_groups_apart():
    from shared_local_sync import dependency_ids
    from dependency_contract import validate_dependency_contract
    rows=[dict(paper_id='P',experiment_id=e,comparison_id=e+c,treatment_arm_id=a,control_arm_id=b)
          for e in ('E1','E2') for c,a,b in [('C1','A','B'),('C2','C','B'),('C3','D','C')]]
    log=dependency_ids(rows)
    assert len(log)==10 and validate_dependency_contract(rows)==[]
    assert rows[0]['multiarm_set_id']!=rows[3]['multiarm_set_id']
    rows[0]['multiarm_set_id']='bad'
    with pytest.raises(ValueError,match='Conflicting'):dependency_ids(rows)


def test_blank_metadata_scope_roundtrip_and_no_numeric_imputation():
    from shared_local_sync import missing_metadata
    rows=[dict(arm_observation_id='O1',measurement_year='',years_since_adoption='',table_figure_id='T1',data_location_type='table'),
          dict(arm_observation_id='O2',measurement_year='2001',years_since_adoption='',table_figure_id='T2',data_location_type='table')]
    facts=[dict(observation_id='O1',outcome='water'),dict(observation_id='O2',outcome='yield')]
    ev={'quote':'source year unclear','locator':'paragraph'}
    rules=[dict(field='years_since_adoption',match={'all_observations':True},reason_code='not_reported',explanation='No explicitly reported elapsed years',evidence=ev),
           dict(field='measurement_year',match={'outcome_keys':['water']},reason_code='unclear',explanation='Water year unclear',evidence=ev)]
    evidence,links=missing_metadata(rows,facts,rules,lambda e:1,{'not_reported','unclear'})
    assert len(evidence)==len(links)==3
    assert rows[0]['measurement_year']=='' and rows[1]['measurement_year']=='2001'
    assert rows[0]['missing_reason']=='unclear' and rows[1]['missing_reason']=='not_reported'
    with pytest.raises(ValueError,match='Overlapping'):
        missing_metadata(rows,facts,[rules[1],rules[1]],lambda e:1,{'not_reported','unclear'})
