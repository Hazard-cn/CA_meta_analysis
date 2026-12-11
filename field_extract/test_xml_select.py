"""Regression tests for XML-only extraction and targeted reads; no network calls."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from .xml_bundle import build_bundle
from .xml_select import select_values
from .xml_native import parse_xml_tables
from .xml_values import iter_values


def records(markup):
    return list(iter_values({"table":parse_xml_tables(markup.encode())[0]}))


class Followup(unittest.TestCase):
    def build(self,markup):
        where=TemporaryDirectory()
        self.addCleanup(where.cleanup)
        d=Path(where.name)
        xml=d/"a.xml"
        xml.write_text(markup,encoding="utf8")
        build_bundle(xml,d/"data")
        return d/"data"

    def test_panels_and_missing_fields(self):
        bundle=self.build("""<table><thead><tr><th colspan="2">A</th><th colspan="2">B</th></tr>
        <tr><th>Treatment</th><th>Yield</th><th>Treatment</th><th>Yield</th></tr></thead>
        <tbody><tr><td>NT</td><td>3.2</td><td/><td>4.3</td></tr>
        <tr><td>CT</td><td>4.7</td><td>RT</td><td>5.1</td></tr></tbody></table>""")
        top,bottom=select_values(bundle,["B","Yield"],["Treatment","B > Treatment"])
        self.assertEqual(top["axis_paths"]["row"],[])
        self.assertIn("missing_or_ambiguous_field:Treatment",top["flags"])
        for name in ("Treatment","B > Treatment"):
            self.assertEqual([c["text"] for c in bottom["conditions"][0]["fields"][name]],["RT"])
        self.assertEqual([c["text"] for c in bottom["axis_paths"]["row"]],["RT"])

    def test_selection_and_ambiguity(self):
        markup="""<table><thead><tr><th>Site</th><th>Y</th><th>Y</th></tr></thead>
        <tbody><tr><td>N</td><td>10,420</td><td>&lt;0.3</td></tr></tbody></table>"""
        bundle=self.build("<article>"+markup+markup+"</article>")
        with self.assertRaisesRegex(ValueError,"多张"):
            list(select_values(bundle,["Y"]))
        a,b=select_values(bundle,["Y"],["Site"],ordinal=1)
        self.assertIsNone(a["numeric_primary"])
        self.assertIsNone(b["numeric_primary"])
        self.assertIn("repeated_value_header",a["flags"])
        for mode,expected in [("decimal",10.42),("thousands",10420)]:
            a,_=select_values(bundle,["Y"],ordinal=1,comma=mode)
            self.assertEqual(a["numeric_primary"],expected)
            self.assertEqual(a["raw_text"],"10,420")
            self.assertIsNone(a["value"]["components"][0]["number"])
        with self.assertRaisesRegex(ValueError,"没有匹配"):
            list(select_values(bundle,["Missing"]))
        with (bundle/"values.jsonl").open("a",encoding="utf8") as out:
            out.write(" ")
        with self.assertRaisesRegex(ValueError,"指纹"):
            list(select_values(bundle,["Y"],ordinal=1))

    def test_complex_values(self):
        cases=["1.2ab<br/>(0.07)","12b ± 0.12","±0.21<vsp/>","1<br/>2","3.21₁","2<br/>(3)<br/>4","0"]
        v=records("<table><thead><tr><th>Site</th><th>X</th></tr></thead><tbody>"+
            "".join("<tr><td>A</td><td>"+c+"</td></tr>" for c in cases)+"</tbody></table>")
        self.assertEqual([[p["number"] for p in a["value"]["components"]] for a in v],
                         [[1.2,.07],[12,.12],[.21],[],[],[],[0]])
        self.assertEqual([c["printed_line"] for c in v[0]["value"]["components"]],[1,2])
        self.assertEqual(v[1]["value"]["printed_letters"],"b")
        self.assertEqual(v[2]["value"]["kind"],"standalone_uncertainty")

    def test_footnote_and_candidates(self):
        v=records("""<article><table-wrap><table><thead><tr><th/><th>Period<xref rid="f">a</xref></th><th>X</th></tr></thead>
        <tbody><tr><td>Rain</td><td>April</td><td>2</td></tr>
        <tr><td/><td>May</td><td>3</td></tr><tr><td colspan="3"/></tr>
        <tr><td/><td>Oct</td><td>4</td></tr></tbody></table><table-wrap-foot><fn id="f">Months</fn></table-wrap-foot>
        </table-wrap></article>""")
        self.assertEqual([c["text"] for c in v[0]["axis_paths"]["row"]],["Rain","April"])
        self.assertEqual(v[0]["footnotes"][0]["reference"],"f")
        self.assertEqual(v[1]["axis_candidates"]["blank_group_stub"][0]["text"],"Rain")
        self.assertNotIn("blank_group_stub",v[-1]["axis_candidates"])
        self.assertEqual([c["text"] for c in v[1]["axis_paths"]["row"]],["May"])

    def test_local_f_band_and_alias(self):
        v=records("""<article><table-wrap><table><thead><tr><th>T</th><th>R</th><th>Yield (g)</th></tr></thead>
        <tbody><tr><td rowspan="3">NT</td><td>50%</td><td>6</td></tr>
        <tr><td colspan="2">Pr &gt; F</td></tr><tr><td>T</td><td>0.1</td></tr>
        <tr><td>CT</td><td>0%</td><td>4</td></tr></tbody></table>
        <table-wrap-foot><fn>T, tillage; R, residue retention level.</fn></table-wrap-foot></table-wrap></article>""")
        values={a["raw_text"]:a for a in v}
        self.assertEqual([a["text"] for a in values["6"]["axis_paths"]["row"]],["NT","50%"])
        self.assertEqual(values["0.1"]["field_purpose"],"statistical_test")
        self.assertEqual(values["0.1"]["units"],[])
        self.assertEqual(values["4"]["axis_paths"]["section"],[])

    def test_error_and_note_are_candidates(self):
        a,b=records("""<article><table-wrap><table><thead><tr><th>Site</th><th>Mass</th></tr></thead>
        <tbody><tr><td>Field</td><td>1.3 (0.2)</td></tr><tr><td>SE</td><td>±0.2</td></tr></tbody></table>
        <table-wrap-foot><fn>The number in the bracket is the standard error of the mean.</fn></table-wrap-foot>
        </table-wrap></article>""")
        self.assertTrue(any(n.get("component")=="secondary" for n in a["statistic_mentions"]))
        self.assertIsNone(a["scientific_statistic"])
        self.assertEqual(b["axis_candidates"]["possible_primary_cell"][0]["id"],a["source_cell_id"])
        self.assertEqual(b["axis_candidates"]["adjacent_error_row"][0]["text"],"Field")

    def test_end_of_indented_group_and_layer_units(self):
        xml="""<table><thead><tr><th/><th>NT</th></tr></thead><tbody>
        <tr><td colspan="2">Density</td></tr>
        <tr><td><hsp sp="1"/>0–5 cm</td><td>1.2</td></tr>
        <tr><td><hsp sp="1"/>5–10 cm</td><td>1.3</td></tr>
        <tr><td>Pores <hsp sp="0.25"/>(%)</td><td>3.2</td></tr></tbody></table>"""
        a,b,c=[r for r in records(xml) if r["col_start"]==2]
        self.assertEqual(a["axis_paths"]["section"][0]["text"],"Density")
        self.assertEqual(b["axis_paths"]["row"][0]["text"],"5–10 cm")
        self.assertEqual(c["axis_paths"]["section"],[])
        self.assertIn("section_end_by_indent",c["flags"])
        xml="""<table><thead><tr><th>Treatment</th><th>Soil layer, cm</th><th>Yield</th></tr></thead>
        <tbody><tr><td>Shallow 10 ≿m</td><td>0–10</td><td>8</td></tr></tbody></table>"""
        v=records(xml)[-1]
        self.assertEqual([h["text"] for h in v["axis_paths"]["row"]],["Shallow 10 ≿m","0–10"])
        self.assertIn("suspect_axis_glyph",v["flags"])

    def test_unit_scope_and_shared_model(self):
        vals=records("""<table><thead><tr><th rowspan="2">Item</th><th rowspan="2">Factor</th>
        <th rowspan="2">Unit</th><th colspan="2">Emissions (kg/ha)</th></tr>
        <tr><th>NT</th><th>CT</th></tr></thead><tbody>
        <tr><td>Seed</td><td>2.6</td><td>kg/kg</td><td>130</td><td>156</td></tr></tbody></table>""")
        self.assertEqual([u["text"] for u in vals[0]["units"]],["kg/kg"])
        self.assertEqual([u["text"] for u in vals[-1]["units"]],["kg/ha"])
        self.assertEqual([h["text"] for h in vals[-1]["axis_paths"]["row"]],["Seed"])
        model=records("""<table><thead><tr><th>Crop</th><th>R²</th><th>Parameter</th><th>Estimate</th></tr></thead>
        <tbody><tr><td rowspan="2">M-S</td><td rowspan="2">0.87</td><td>Constant</td><td>1.1</td></tr>
        <tr><td>Rain (mm)</td><td>2</td></tr></tbody></table>""")[0]
        self.assertEqual(model["units"],[])
        self.assertFalse(any(d["name"]=="Parameter" for r in model["row_contexts"] for d in r["named_descriptors"]))

if __name__=="__main__":
    unittest.main()
