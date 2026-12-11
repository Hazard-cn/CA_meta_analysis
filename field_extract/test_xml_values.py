import csv
import io
import json
from pathlib import Path
import tempfile
import unittest

from .xml_file import extract_file
from .xml_native import parse_xml_tables
from .xml_values import iter_values, main, numeric_form, write_values, write_values_csv


class XMLValueTests(unittest.TestCase):
    @staticmethod
    def records(xml):
        return list(iter_values({"table": parse_xml_tables(xml.encode())[0]}))

    def test_printed_forms_preserve_magnitude_syntax_but_never_assign_mean(self):
        cases = {"−1.0": ("scalar", [-1]), "1.2E-3": ("scalar",[.0012]), "−15–−8": ("range",[-15,-8]),
                 "<=0.1": ("comparison",[.1]), "2a": ("marked_scalar",[2]), "0.3±0.1": ("plus_minus",[.3,.1]),
                 "3.4 (0.3)": ("parenthesized",[3.4,.3]), "1,242": ("scalar",[None]),
                 "4.2 / 3.2": ("compound_unresolved",[]),"30 kg": ("compound_unresolved",[])}
        for raw,(kind,parsed) in cases.items():
            with self.subTest(raw=raw):
                out=numeric_form({"text":raw,"flags":[],"xml":"<td/>"})
                self.assertEqual(out["kind"],kind)
                self.assertEqual([v["number"] for v in out["components"]],parsed)
                self.assertNotIn("mean",out)
        item=numeric_form({"text":"2.2 ± 0.1%","flags":[],"xml":"<td/>"})
        self.assertEqual([c["percent"] for c in item["components"]],[False,True])

    def test_named_descriptors_include_right_hand_fields_and_all_source_ids(self):
        xml="""<article><table-wrap id="t"><label>Table 1</label><caption>Grain yield</caption><table>
        <thead><tr><th rowspan="2">Plot ID</th><th colspan="2">Rice</th><th rowspan="2">Season</th>
        <th rowspan="2">Calibration or evaluation</th></tr><tr><th>Mass (kg)</th><th>SE</th></tr></thead>
        <tbody><tr><td>14</td><td>8.25<xref ref-type="fn" rid="f">1</xref></td><td>0.12</td>
        <td>Winter 2004</td><td>Evaluation</td></tr></tbody></table>
        <table-wrap-foot><fn id="f"><p>Dry weights.</p></fn><fn><p>Parentheses refer to winter wheat.</p></fn></table-wrap-foot></table-wrap></article>"""
        vals=self.records(xml)
        self.assertEqual(len(vals),4)
        v=next(x for x in vals if x["raw_text"]=="8.251")
        self.assertEqual(v["value"]["components"][0]["number"],8.25)
        self.assertEqual(v["footnotes"][0]["targets"][0]["text"],"Dry weights.")
        general = next(n for n in v["table_notes"] if n["text"]=="Parentheses refer to winter wheat.")
        self.assertEqual((general["scope"],general["id"]),("table",""))
        self.assertTrue(all(general in x["table_notes"] for x in vals))
        self.assertFalse(any(n["reference"]=="" for n in v["footnotes"]))
        self.assertEqual([v["text"] for v in v["axis_paths"]["column"]],["Rice","Mass (kg)"])
        desc=v["row_contexts"][0]["named_descriptors"]
        self.assertEqual({r["name"]:r["cell"]["text"] for r in desc},
                         {"Plot ID":"14","Season":"Winter 2004","Calibration or evaluation":"Evaluation"})
        self.assertTrue(all(r["cell"]["id"] and r["cell"]["column_headers"][0]["id"] for r in desc))
        self.assertEqual(len(v["row_contexts"][0]["cells"]),5)
        self.assertEqual(v["units"][0]["text"],"kg")
        self.assertIsNone(v["scientific_statistic"])
        self.assertEqual(next(x for x in vals if x["raw_text"]=="14")["field_purpose"],"descriptor")
        se=next(x for x in vals if x["raw_text"]=="0.12")
        self.assertTrue(any(s["text"]=="SE" and s["evidence"]=="source_context_candidate" for s in se["statistic_mentions"]))

    def test_unknown_fields_not_attached_repeated_fields_retained_as_candidates(self):
        xml="""<table><thead><tr><th>Season</th><th>Stage</th><th>Season</th><th>Yield</th><th>Comment</th></tr></thead>
        <tbody><tr><td>Wet</td><td>Anthesis</td><td>Dry</td><td>4.6</td><td>Unspecified</td></tr></tbody></table>"""
        v=self.records(xml)[0]
        row=v["row_contexts"][0]
        self.assertEqual([x["name"] for x in row["named_descriptors"]],["Stage"])
        self.assertEqual([x["cell"]["text"] for x in row["candidate_named_descriptors"]],["Wet","Dry"])
        self.assertIn("ambiguous_named_row_descriptor",v["flags"])
        self.assertEqual(row["cells"][-1]["text"],"Unspecified")

    def test_distinct_panels_use_only_their_named_descriptors(self):
        xs=self.records("""<table><thead><tr><th colspan="2">Site A</th><th colspan="2">Site B</th></tr>
        <tr><th>Season</th><th>Protein</th><th>Season</th><th>Protein</th></tr></thead>
        <tbody><tr><td>Spring</td><td>2</td><td>Fall</td><td>3</td></tr></tbody></table>""")
        for r,season in zip(xs,["Spring","Fall"]):
            self.assertEqual([x["cell"]["text"] for x in r["row_contexts"][0]["named_descriptors"]],[season])

    def test_shared_value_retains_both_physical_rows_one_value_origin(self):
        xs=self.records("""<table><thead><tr><th>Site</th><th>Amount</th></tr></thead>
        <tbody><tr><td>A</td><td rowspan="2">8</td></tr><tr><td>B</td></tr></tbody></table>""")
        self.assertEqual(len(xs),1)
        rows=xs[0]["row_contexts"]
        self.assertEqual([r["row"] for r in rows],[1,2])
        self.assertEqual([r["named_descriptors"][0]["cell"]["text"] for r in rows],["A","B"])

    def test_markup_and_reported_codes_not_read_as_concatenated_numbers_or_zero(self):
        xs=self.records("""<article><table><thead><tr><th>Treatment</th><th>Mass</th></tr></thead><tbody>"""
          +"".join(f"<tr><td>Zone</td><td>{v}</td></tr>" for v in ["4.2<sup>1</sup>","10<sub>2</sub>",
          "ND","NA","&lt;LOD","—","NS","0","not measured","2<br/>7",""])+"</tbody></table></article>")
        self.assertEqual([x["value"]["kind"] for x in xs],["compound_unresolved","compound_unresolved",
                          "code","code","code","code","code","scalar","code","compound_unresolved"])
        self.assertTrue(all(not x["value"]["components"] for x in xs if x["value"]["kind"]=="code"))
        self.assertEqual(xs[-3]["value"]["components"][0]["number"],0)

    def test_entrypoint_csv_and_atomic_failure(self):
        xml=b"<table><thead><tr><th>ID</th><th>Amount</th></tr></thead><tbody><tr><td>1</td><td>2</td></tr></tbody></table>"
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            source=folder/"paper.xml"; source.write_bytes(xml)
            table=folder/"tables.jsonl"; extract_file(source,table)
            values=folder/"values.jsonl.gz"; datafile=folder/"values.csv"
            self.assertEqual(main([str(table),"-o",str(values),"--csv",str(datafile)]),0)
            with datafile.open(encoding="utf-8-sig") as f:
                rows=list(csv.DictReader(f))
            self.assertEqual(len(rows),2)
            self.assertEqual(json.loads(rows[1]["value"])["components"][0]["number"],2)
            self.assertEqual(rows[1]["column_path"],"Amount")
            with self.assertRaises(FileExistsError):
                write_values_csv(values,datafile)
            with self.assertRaises(ValueError):
                write_values(io.StringIO(table.read_text("utf8")+"{bad json}"),folder/"partial.jsonl")
            self.assertFalse((folder/"partial.jsonl").exists())
            with self.assertRaisesRegex(ValueError,"重复输入"):
                write_values(io.StringIO(table.read_text("utf8")*2),folder/"dup.jsonl")
            self.assertEqual(source.read_bytes(),xml)

    def test_unavailable_table_and_input_stream(self):
        xs=parse_xml_tables(b'<article><table-wrap><graphic href="fig.jpg"/></table-wrap></article>')
        source=io.StringIO("".join(json.dumps({"table":x})+"\n" for x in xs))
        dest=io.StringIO()
        s=write_values(source,dest)
        self.assertEqual((s["values"],dest.getvalue()),(0,""))
        self.assertEqual(s["table_status_counts"],{"image_only":1})


if __name__=="__main__":
    unittest.main()

