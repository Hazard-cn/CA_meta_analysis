"""Offline regression tests for inherited XML evidence and ambiguous neighbours."""
from pathlib import Path
from tempfile import TemporaryDirectory
import csv
import json
import unittest

from .xml_bundle import build_bundle
from .xml_native import parse_xml_tables
from .xml_values import iter_values, json_records
from .xml_select import select_values


def table(rows, headers=("Site","Treatment","Yield (kg)")):
    head="".join(f"<th>{v}</th>" for v in headers)
    body="".join(f"<tr>{r}</tr>" for r in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def row(*data):
    return "".join(f"<td>{v}</td>" for v in data)


def values(xml):
    return list(iter_values({"table":parse_xml_tables(xml.encode())[0]}))


def groups(v):
    return [e["value"] for e in v["inherited_context"] if e["field"]=="group" and e["accepted"]]


class AttributionTests(unittest.TestCase):
    def build(self,xml):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source=Path(tmp.name)/"source.xml"
        source.write_text(xml,encoding="utf-8")
        out=source.parent/"out"
        build_bundle(source,out)
        self.assertEqual(source.read_text(encoding="utf8"),xml)
        return out

    def test_repeated_group_with_blank_stubs_and_exact_lookup(self):
        xml=table(['<td colspan="3">A</td>',row("East","CT","1"),row("","NT","2"),
                   row("West","CT","1"),row("","NT","2")],headers=("","","Mass"))
        out=self.build(xml)
        vs=list(json_records(out/"values.jsonl"))
        self.assertEqual([groups(v) for v in vs],[[],["East"],[],["West"]])
        self.assertEqual([h["text"] for h in vs[1]["axis_paths"]["row"]],["NT"])
        cells={c["id"]:c for c in next(json_records(out/"tables.jsonl"))["table"]["cells"]}
        entry=next(e for e in vs[1]["inherited_context"] if e["field"]=="group")
        self.assertEqual(cells[entry["blank_id"]]["text"],"")
        self.assertEqual(cells[entry["source_id"]]["text"],"East")
        got,=select_values(out,["Mass"],section="A",row_path=["West","NT"],unique=True)
        self.assertEqual(got["source_cell_id"],vs[3]["source_cell_id"])
        with self.assertRaisesRegex(ValueError,"不能唯一"):
            list(select_values(out,["Mass"],unique=True))

    def test_no_inheritance_through_gap_or_changed_group(self):
        pairs=[row("East","CT","1"),row("","NT","2"),row("West","CT","1"),row("","NT","2")]
        for sep in ['<td colspan="3">New</td>',row("","",""),row("","LSD","2")]:
            with self.subTest(sep=sep):
                self.assertFalse(any(groups(v) for v in values(table(pairs[:2]+[sep]+pairs[2:]))))
        self.assertFalse(any(groups(v) for v in values(table(pairs[:3]+[row("","RT","2")]))))

    def test_repeated_summaries_retain_local_labels_not_individual_sites(self):
        xml=table([row("E","a","1"),row("F","b","2"),'<td colspan="2">Mean</td><td>1.5</td>',
                   row("W","c","1"),row("V","d","2"),'<td colspan="2">Mean</td><td>1.5</td>'])
        items=[e for v in values(xml) for e in v["inherited_context"] if e["field"]=="summary_block"]
        self.assertEqual([i["value"] for i in items],["E | a / F | b","W | c / V | d"])
        self.assertTrue(set(items[0]["source_ids"]).isdisjoint(items[1]["source_ids"]))

    def test_year_ranges_only_in_their_own_panel(self):
        out=self.build(table([row("2011","4","2011–2012","5"),row("2012","6","","7")],
                             ("Treatment","Maize yield","Treatment","Wheat yield")))
        a,b=select_values(out,["Wheat yield"],fields=["Treatment"])
        self.assertEqual([h["text"] for h in a["axis_paths"]["row"]],["2011–2012"])
        self.assertEqual(a["period_text"],"2011–2012")
        self.assertEqual([c["text"] for c in a["conditions"][0]["fields"]["Treatment"]],["2011–2012"])
        self.assertNotIn("ambiguous_named_row_descriptor",a["flags"])
        self.assertFalse(b["axis_paths"]["row"])
        self.assertIn("missing_or_ambiguous_field:Treatment",b["flags"])

    def test_refs_are_not_significance_without_scope(self):
        xml='<table-wrap>'+table([row("East","CT",'3<xref rid="x">*</xref> ± 1')])
        for text,mark in (("* Other samples",None),("* Significant, p &lt; 0.05","*")):
            v,=values(xml+f'<table-wrap-foot><fn id="x">{text}</fn></table-wrap-foot></table-wrap>')
            self.assertEqual(v["value"]["printed_marks"],mark)
            self.assertEqual([p["number"] for p in v["value"]["components"]],[3,1])
            self.assertEqual(v["footnotes"][0]["reference"],"x")

    def test_linked_note_must_not_leak_through_wrapper(self):
        xml=('<table-wrap>'+table([row("A","2 ± 1","2 ± 1")],
            ("Site",'Mass<xref rid="f">a</xref>',"Amount"))+
            '<table-wrap-foot><fn id="f">a Means ± SE at 0–10 cm depth.</fn></table-wrap-foot></table-wrap>')
        first,second=values(xml)
        self.assertEqual((first["uncertainty_type"],first["depth_text"]),("SE","0–10 cm"))
        self.assertIsNone(second["uncertainty_type"])
        self.assertIsNone(second["depth_text"])

    def test_pdf_bounds_not_requested_or_unconfirmed(self):
        t=parse_xml_tables(table([row("A","B","1")]).encode())[0]
        for status,pages,expected in [("partial",[3],None),("archive_table",[3,4],None),
                                      ("archive_table",[3],3),("located",[3],3)]:
            location=dict(status=status,pages=pages,evidence={"glyph_unverified":True})
            v,=iter_values({"table":t,"pdf_location":location})
            self.assertEqual(v["pdf_page"],expected)
            self.assertIn("pdf_table_glyph_unverified",v["flags"])

    def method_example(self,text,caption="Field values",section="Methods"):
        grid=table([row("North","0–5 cm","2 ± 1")],("Site","Depth","Total nitrogen (g)"))
        return (f'<article><body><sec><title>{section}</title><p>{text}</p>'
                '<p>See <xref rid="tab">Table 1</xref>.</p></sec></body>'
                f'<table-wrap id="tab"><caption>{caption}</caption>{grid}</table-wrap></article>')

    def test_explicit_sampling_year_and_global_error_with_paragraph_origin(self):
        out=self.build(self.method_example("Soil samples for total C and N were collected from the 0–10 cm layer once in 2018. "
                                           "Values in all tables are presented as means ± SD."))
        paras=list(json_records(out/"paragraphs.jsonl"))
        v=list(json_records(out/"values.jsonl"))[-1]
        self.assertEqual(v["paragraph_ids"],[paras[1]["paragraph_id"]])
        self.assertEqual((v["period_text"],v["uncertainty_type"]),("2018","SD"))
        self.assertTrue(any(e["source_id"]==paras[0]["paragraph_id"] and e["kind"]=="sampling_year"
                            for e in v["inherited_context"] if e.get("scope")=="methods_sampling"))
        self.assertNotIn("uncertainty_type_unspecified",v["flags"])
        self.assertIsNone(v["pdf_page"])
        with (out/"values.csv").open(encoding="utf-8-sig",newline="") as f:
            self.assertEqual(json.loads(list(csv.DictReader(f))[-1]["inherited_context"]),v["inherited_context"])

    def test_do_not_propagate_ambiguous_or_unrelated_methods(self):
        claim="Soil samples for total nitrogen were taken from the 0–10 cm layer once in 2010."
        for text,section in ((claim,"Introduction"),(claim.replace("nitrogen","carbon"),"Methods"),
                             (claim.replace("0–10","10–20"),"Methods"),
                             (claim+" "+claim.replace("2010","2011"),"Methods"),
                             (claim.replace("nitrogen","nitrogen at site A"),"Methods"),
                             ("Most values are reported as means ± SD.","Methods")):
            with self.subTest(text=text,section=section):
                out=self.build(self.method_example(text,section=section))
                v=list(json_records(out/"values.jsonl"))[-1]
                self.assertIsNone(v["period_text"])
                self.assertIsNone(v["uncertainty_type"])

    def test_local_global_error_conflict_is_not_resolved_by_priority(self):
        out=self.build(self.method_example("In all tables, data are expressed as mean ± SE.","Values ± SD"))
        v=list(json_records(out/"values.jsonl"))[-1]
        self.assertIsNone(v["uncertainty_type"])
        self.assertIn("context_error_type_conflict",v["flags"])
        self.assertFalse(any(e["accepted"] for e in v["inherited_context"] if e["field"]=="error_type"))


if __name__=="__main__":
    unittest.main()
