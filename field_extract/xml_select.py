"""Query a single XML bundle by exact header path, with cell provenance and ambiguous matches."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys
from .xml_values import json_records, open_new


def _key(text):
    return " ".join(text.split())


def _headers(cell):
    return [_key(h["text"]) for h in cell["column_headers"]]


def _eligible(cell, value):
    # A named field inside a column panel cannot describe a different panel.
    return all(h["col_start"]==h["col_end"] or
               h["col_start"]<=value["col_start"]<=value["col_end"]<=h["col_end"]
               for h in cell["column_headers"][:-1])


def _matches(c, field):
    path=_headers(c)
    if not path:
        return False
    wanted=[_key(s) for s in field.split(" > ")]
    if len(wanted)>1:
        return wanted==path
    leaf=c["column_headers"][-1]
    return wanted[0] in {_key(x) for x in (leaf["text"],leaf.get("text_without_note_marks",""),
                                           leaf.get("factor_definition","")) if x}


def _load(bundle):
    folder=Path(bundle)
    manifest=json.loads((folder/"manifest.json").read_bytes())
    for filename in ("values.jsonl","tables.jsonl"):
        with (folder/filename).open("rb") as f:
            if hashlib.file_digest(f,"sha256").hexdigest()!=manifest["output_sha256"][filename]:
                raise ValueError(f"{filename} 与清单指纹不一致")
    cells={}
    for row in json_records(folder/"tables.jsonl"):
        t=row["table"]
        if t["source_sha256"]!=manifest["source_sha256"]:
            raise ValueError("来源不是同一份 XML")
        for c in t["cells"]:
            if c["id"] in cells:
                raise ValueError("重复原格 ID")
            cells[c["id"]]=(t["ordinal"],c["text"])
    seen=set()
    for v in json_records(folder/"values.jsonl"):
        k=v["source_cell_id"]
        if (v["sha256"]!=manifest["source_sha256"] or k in seen or
                cells.get(k)!=(v["ordinal"],v["raw_text"])):
            raise ValueError(f"原格绑定错误 {k}")
        seen.add(k)
        yield v
    if len(seen)!=manifest["value_export"]["values"]:
        raise ValueError("值记录数与清单不一致")


def select_values(bundle, headers, fields=(), *, ordinal=None, comma="keep", section=None,
                  row_path=(), unique=False):
    """Read source evidence only. No automatic conversion to a study observation."""
    if comma not in ("keep","thousands","decimal"):
        raise ValueError("无效逗号选项")
    if len(set(fields))!=len(fields) or not all(_key(f) for f in fields):
        raise ValueError("同行字段须非空且不重复")
    target=list(map(_key,headers))
    if not target or not all(target):
        raise ValueError("请提供完整表头")
    rows=[]
    for v in _load(bundle):
        if ordinal is not None and v["ordinal"]!=ordinal:
            continue
        if v["role"]!="data" or [_key(h["text"]) for h in v["axis_paths"]["column"]]!=target:
            continue
        if section is not None and _key(section) not in [_key(x["text"]) for x in v["axis_paths"]["section"]]:
            continue
        if row_path:
            # Inheritance is separate from the printed row. Shared cells
            # cannot be reduced to whichever one of their rows matched.
            groups=[e["value"] for e in v.get("inherited_context",())
                    if e["field"]=="group" and e["accepted"] is True]
            path=groups+[h["text"] for h in v["axis_paths"]["row"]]
            if len(v["row_contexts"])!=1 or list(map(_key,path))!=list(map(_key,row_path)):
                continue
        rows.append(v)
    if len({v["ordinal"] for v in rows})>1:
        raise ValueError("多张表具有相同标题。请用 --table 限定表序号")
    if not rows:
        raise ValueError("没有匹配的正文值记录，请核对表序号、区段及从上至下的完整列名")
    if unique and len(rows)!=1:
        raise ValueError(f"有 {len(rows)} 个候选原格，不能唯一定位")
    collisions=Counter(r["row_context_id"] for v in rows for r in v["row_contexts"])
    for v in rows:
        flags=list(v["flags"])
        conditions=[]
        for r in v["row_contexts"]:
            if collisions[r["row_context_id"]]>1:
                flags.append("repeated_value_header")
            matches={}
            for field in fields:
                group=[s for s in r["cells"] if s["id"]!=v["source_cell_id"] and
                       (not v.get("panel_stub_id") or s["id"]==v["panel_stub_id"]) and
                       _matches(s,field) and _eligible(s,v)]
                matches[field]=group
                if len(group)!=1 or not group[0]["text"].strip():
                    flags.append("missing_or_ambiguous_field:"+field)
            conditions.append({"row_context_id":r["row_context_id"],"fields":matches,
                               "row_headers":r["row_headers"]})
        if len(conditions)!=1:
            flags.append("shared_or_absent_row")
        if v["field_purpose"]!="unclassified_data":
            flags.append(v["field_purpose"])
        parts=v["value"]["components"]
        primary=next((c for c in parts if c["syntax"]=="primary"),None)
        # Limit the override to an explicitly requested format for an ambiguous
        # primary. Keep the source literal, original parser flags and components.
        number=primary["number"] if primary is not None else None
        interpretation=None
        if (primary and number is None and "ambiguous_separators" in flags and comma!="keep"
                and re.fullmatch(r"[+-]?[1-9]\d{0,2},\d{3}",primary["literal"])):
            number=float(primary["literal"].replace(",","" if comma=="thousands" else "."))
            interpretation=comma
        if v["value"]["kind"] not in ("scalar","marked_scalar","plus_minus","parenthesized","bracketed"):
            number=None
        if v["semantic_evidence"] in ("physical_only","review_required"):
            flags.append(v["semantic_evidence"])
        if number is None:
            flags.append("no_single_primary")
        yield {k:v[k] for k in ("doi","doi_status","sha256","xml","ordinal","table_id","label","caption",
                "source_cell_id","raw_text","group","row","row_end","col_start","col_end","field_purpose",
                "semantic_evidence","axis_paths","axis_candidates","value","units","statistic_mentions",
                "footnotes","table_notes")} | {
                    k:v[k] for k in ("inherited_context","unit_text","period_text","depth_text",
                                     "uncertainty_type","pdf_page","pdf_table_pages","pdf_table_regions",
                                     "pdf_sha256","pdf_location_status","panel_stub_id","paragraph_ids") if k in v
                } | {
                    "conditions":conditions,"numeric_primary":number,"comma_interpretation":interpretation,
                    "flags":list(dict.fromkeys(flags)),"review_link":"review.html#"+v["source_cell_id"],
                    "record_type":"source_evidence"}


def main(argv=None):
    p=argparse.ArgumentParser(description="按完整表头和同行字段选择原格，不生成分析观测")
    p.add_argument("bundle",type=Path)
    p.add_argument("--table",type=int,help="从 1 开始的 XML 表序号")
    p.add_argument("--value-header",action="append",required=True,help="从上到下逐层传入原文标题")
    p.add_argument("--row-field",action="append",default=[],help="同行列名，多层可写成 A > Season")
    p.add_argument("--section",help="原文区段名称")
    p.add_argument("--row-label",action="append",default=[],help="依次给出完整行标签，含有依据的上级组名")
    p.add_argument("--unique",action="store_true",help="只接受唯一的匹配原格")
    p.add_argument("--comma",choices=("keep","thousands","decimal"),default="keep")
    p.add_argument("--out","-o",type=Path,help="新建的 JSONL 路径。省略时输出至终端")
    a=p.parse_args(argv)
    try:
        results=select_values(a.bundle,a.value_header,a.row_field,ordinal=a.table,comma=a.comma,section=a.section,
                              row_path=a.row_label,unique=a.unique)
        with open_new(a.out or sys.stdout) as stream:
            for record in results:
                print(json.dumps(record,ensure_ascii=False,allow_nan=False),file=stream)
    except (OSError,ValueError,KeyError) as exc:
        print("取数失败，"+str(exc),file=sys.stderr)
        return 1
    return 0


if __name__=="__main__":
    sys.exit(main())
