import json
import csv
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"adapter"))
sys.path.insert(0,str(ROOT/"package/scripts"))
from paper_sessions import route
from source_uncertainty import read_binding


def test_same_child_retry_and_cross_paper(tmp_path):
    (tmp_path/"protocol.json").write_text(json.dumps({"papers":[{"paper_id":"A0001"},{"paper_id":"A0002"}]}))
    def dispatch(tool,call,stage="PreToolUse",**extra):
        return route(tmp_path,dict(tool_name=tool,session_id="main1",tool_use_id=call,hook_event_name=stage,**extra))[0]
    arg={"subagent_type":"paper-extractor","prompt":"CA_PAPER=A0001\nread source"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        launches=list(pool.map(lambda c:dispatch("Agent",c,tool_input=arg),("first","other")))
    assert sum(launches)==1
    call=("first","other")[launches.index(True)]
    assert dispatch("Agent",call,"PostToolUse",tool_input=arg,tool_response={"agentId":"verified01"})
    assert not dispatch("Agent","second",tool_input=arg)
    follow={"to":"verified01","message":"CA_PAPER=A0001\ncheck source"}
    assert dispatch("SendMessage","follow",tool_input=follow)
    assert dispatch("SendMessage","follow","PostToolUse",tool_input=follow)
    assert not dispatch("SendMessage","bad",tool_input={**follow,"to":"other01"})
    assert not dispatch("SendMessage","bad",tool_input={**follow,"message":"CA_PAPER=A0002\nwrong"})
    assert not dispatch("Agent","nest",tool_input=arg,agent_id="child01")
    with sqlite3.connect(tmp_path/"state/paper_sessions.sqlite") as db:
        assert db.execute("select count(*) from continuations").fetchone()==(1,)

def test_guard_binds_paper_actions(tmp_path,monkeypatch):
    import guard
    monkeypatch.setattr(guard,"ROOT",tmp_path)
    (tmp_path/"state").mkdir()
    (tmp_path/"state/session_binding.json").write_text('{"session_id":"parent"}')
    with sqlite3.connect(tmp_path/"state/paper_sessions.sqlite") as db:
        db.execute("create table children(parent,paper,child)")
        db.execute("insert into children values ('parent','A0001','agent01')")
    def edit(pid):
        path=tmp_path/"runs"/pid/"batch"/pid/"coverage_manifest.json"
        return guard.decide(dict(tool_name="Write",agent_id="agent01",session_id="parent",tool_input={"file_path":str(path)}))[0]
    assert edit("A0001") and not edit("A0002")


def make_packet(lines):
    packet={"rows":{}}
    for i,(label,raw) in enumerate(lines):
        cells=[dict(raw=v,row_index=i,column_index=j,slot_status="anchor",origin="external_table",region_id="p01_table_01",table_index=0)
               for j,v in enumerate((label,raw))]
        packet["rows"][f"xt_p01_table_01_t000_r{i:04d}"]={"page":1,"cells":cells}
    return packet


def uncertainty(lines,mode,index=1,notation=None):
    packet=make_packet(lines)
    source={"line":"xt_p01_table_01_t000_r0000","index":1}
    evidence={"page":1,"locator":"Table footnote","exact_quote":True,"quote":"Mean values followed by standard errors in parenthesis."}
    b={"mode":mode,"evidence":evidence,"type":"SE","unit":"t ha-1"}
    if mode=="separate_cell":b.update(line=f"xt_p01_table_01_t000_r{index:04d}",index=1)
    if notation:b["notation"]=notation
    return read_binding(packet,"source_linked_sd_se",b,source,"t ha-1",lambda e:1)


@pytest.mark.parametrize("raw",["2986 $ ± $ $ 206a $","2986 $ ± $ 206a"])
def test_wrapped_inline_preserves_source(raw):
    result=uncertainty([("Wheat",raw)],"same_cell")
    assert result["value"]=="206" and result["mean_value"]=="2986"
    assert result["mean_source"]["raw"]==raw


def test_wrapped_se_and_duplicates():
    result=uncertainty([("CS1","6.12 ±"),("","±"),("","0.33")],"separate_cell",2)
    assert result["mean_value"]=="6.12" and result["value"]=="0.33"
    for rows in ([("CS1","6.12 ±"),("CS2","0.33")],[("CS1","6.12 ±"),("","-0.33")]):
        with pytest.raises(ValueError):uncertainty(rows,"separate_cell")
    with pytest.raises(ValueError):uncertainty([("CS1","6.12 ±")],"same_cell")


def test_parenthesis_is_explicit():
    with pytest.raises(ValueError):uncertainty([("BD","1.00 (0.00)")],"same_cell")
    assert uncertainty([("BD","1.00 (0.00)")],"same_cell",notation="parenthetical_se")["value"]=="0.00"

def test_source_inventory_and_formula_gate(tmp_path,monkeypatch):
    from coverage import check
    import external_table_sources
    line="xt_p01_table_01_t000_r0001"
    region="p01_table_01"
    packet={"pdf_sha256":"source","pages":1,"rows":{line:{
        "region_id":region,"origin":"external_table","text":"grain yield","cells":[{"raw":"6.12 ±"}]}}}
    monkeypatch.setattr(external_table_sources,"load_packet",lambda *args:packet)
    plan={"paper_id":"A0001"}
    assert check(tmp_path,tmp_path,plan)["status"]=="coverage_pending"
    inventory={"paper_id":"A0001","pdf_sha256":"source","pages":{"1":{"status":"reviewed","reason":"reviewed table"}},"tables":{}}
    path=tmp_path/"coverage_manifest.json"
    row={"arm_observation_id":"o1","outcome_id":"WT06","source_row_or_text":f"Table; {line} c0;","mean_value":"6.12","uncertainty_type":"","uncertainty_value":""}
    def emit():
        path.write_text(json.dumps(inventory))
        (tmp_path/"papers.csv").write_text("paper_id\nA0001\n")
        with (tmp_path/"arm_observations.csv").open("w",newline="") as out:
            writer=csv.DictWriter(out,fieldnames=list(row));writer.writeheader();writer.writerow(row)
        return check(tmp_path,tmp_path,plan)
    result=emit()
    assert result["formula_pending_observation_ids"]==["o1"]
    assert any("Unreviewed external tables" in msg for msg in result["issues"])
    assert any("uncertainty not linked" in msg for msg in result["issues"])
    inventory["tables"][region]={"status":"numeric","reason":"table caption and footnote","cells":{line:[0]}}
    row.update(outcome_id="FP01",uncertainty_type="SE",uncertainty_value="0.33")
    assert emit()["status"]=="complete"
    row.update(outcome_id="")
    assert emit()["status"]=="coverage_pending"
    row.update(outcome_id="FP01")
    packet["rows"]["p001r003"]={"page":1,"text":"No yield from maize as maize failed to grow","cells":[]}
    assert any("no linked FP01 zero" in text for text in emit()["issues"])
