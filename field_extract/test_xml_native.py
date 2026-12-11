"""Regression tests for XML-only extraction at the publisher-file entry point."""
import unittest

if __package__:
    from .xml_native import parse_xml_tables
else:
    from xml_native import parse_xml_tables


class PublisherTables(unittest.TestCase):
    def test_jats_refs_spans_and_empty_slot(self):
        xml=b"""<article><table-wrap id="t"><label>Table 1</label><table>
        <thead><tr><th rowspan="2">Treatment</th><th colspan="2" id="y">2022</th></tr>
        <tr><th id="m" headers="y">Mean</th><th>SE</th></tr></thead>
        <tbody><tr><th scope="row" id="r">NT</th><td headers="m r">4.0<xref ref-type="fn" rid="n"><sup>a</sup></xref></td><td/></tr>
        <tr><th scope="row">CT</th><td>&lt;0.1</td></tr></tbody></table><table-wrap-foot>
        <fn id="n"><label>a</label><p>Dry matter</p></fn></table-wrap-foot></table-wrap></article>"""
        t,=parse_xml_tables(xml);self.assertEqual(t["status"],"structured")
        cs={c["id"]:c for c in t["cells"]};x=next(c for c in cs.values() if c["text"]=="4.0a")
        self.assertEqual([cs[i]["text"] for i in x["column_header_ids"]],["2022","Mean"])
        self.assertEqual([cs[i]["text"] for i in x["row_header_ids"]],["NT"])
        self.assertEqual(x["footnote_ids"],["n"]);self.assertIn("<sup>a</sup>",x["xml"])
        self.assertEqual(x["semantic_evidence"],"explicit_xml_axes")
        self.assertEqual(t["groups"][0]["sections"][1]["missing_ranges"],[{"row":2,"ranges":[[3,3]]}])
        self.assertTrue(any(c["role"]=="blank" and c["row"]==1 and c["col_start"]==3 for c in cs.values()))

    def test_cals_shared_provenance(self):
        xml=b"""<table><tgroup cols="4"><colspec colname="a"/><colspec colname="b"/><colspec colname="c"/>
        <colspec colname="d"/><spanspec spanname="grp" namest="c" nameend="d"/>
        <thead><row><entry>Region</entry><entry>Province</entry><entry spanname="grp">2022</entry></row>
        <row><entry/><entry/><entry>Mean</entry><entry>SE</entry></row></thead>
        <tbody><row><entry morerows="1">R</entry><entry>P1</entry><entry morerows="1">0.0</entry><entry>0.1</entry></row>
        <row><entry>P2</entry><entry>0.2</entry></row></tbody></tgroup></table>"""
        t,=parse_xml_tables(xml);self.assertEqual(t["status"],"structured")
        cs={c["id"]:c for c in t["cells"]};v=next(c for c in cs.values() if c["text"]=="0.0")
        self.assertEqual([[cs[i]["text"] for i in r["row_header_ids"]] for r in v["shared_row_contexts"]],[["R","P1"],["R","P2"]])
        self.assertEqual(len(v["row_context_ids"]),2)
        contexts=t["groups"][0]["row_contexts"]
        self.assertEqual([cs[contexts[k]["cell_ids"][1]]["text"] for k in v["row_context_ids"]],["P1","P2"])

    def test_conflicts_and_image_container(self):
        xml=b"""<article><table-wrap id="img"><graphic href="table.png"/></table-wrap>
        <table><tgroup cols="1"><tbody><row><entry namest="absent" nameend="absent">3</entry></row></tbody></tgroup></table></article>"""
        pic,bad=parse_xml_tables(xml)
        self.assertEqual(pic["status"],"image_only")
        self.assertEqual(bad["status"],"grid_conflict")
        self.assertEqual(bad["cells"][0]["text"],"3")
        self.assertIsNone(bad["cells"][0]["col_start"])

    def test_mixed_year_spans(self):
        xml=b"""<table><thead><tr><th/><th/><th>2020</th><th>2021</th></tr></thead>
        <tbody><tr><th scope="row">NT</th><td colspan="2">5</td><td>8</td></tr></tbody></table>"""
        t,=parse_xml_tables(xml);x=next(c for c in t["cells"] if c["text"]=="5")
        self.assertIn("partial_column_header_span",x["flags"])
        self.assertEqual(x["column_header_ids"],[])

    def test_tail_padding_is_not_a_physical_cell(self):
        def parse(body):
            return parse_xml_tables(('<table><tgroup cols="2"><colspec colname="a"/><colspec colname="b"/>'
                 +'<tbody>'+body+'</tbody></tgroup></table>').encode())[0]
        row='<row><entry namest="a" nameend="b">Group</entry>'
        t=parse(row+'<entry/></row><row><entry>NT</entry><entry>7</entry></row>')
        self.assertEqual(t["status"],"structured")
        pad=t["cells"][1]
        self.assertEqual(pad["role"],"padding")
        self.assertIsNone(pad["col_start"])
        self.assertEqual(t["normalizations"][0]["cell_id"],pad["id"])
        spacer='<vsp xmlns="http://www.elsevier.com/xml/common/dtd" sp="0.5"/>'
        self.assertEqual(parse(row+'<entry>'+spacer+'</entry></row>')["status"],"structured")
        for extra in ('<entry>6</entry>','<entry id="mark"/>','<entry><sup/></entry>',
                      '<entry><graphic/></entry>','<entry><xref rid="fn"/></entry>',
                      '<entry><vsp sp="0.5"/></entry>', '<entry>'+spacer+'7</entry>',
                      '<entry>'+spacer.replace('sp="0.5"','sp="0.5" id="a"')+'</entry>',
                      '<entry/><entry>5</entry>'):
            self.assertEqual(parse(row+extra+'</row>')["status"],"grid_conflict")
        self.assertEqual(parse('<row><entry morerows="1">A</entry><entry>1</entry></row>'
                               '<row><entry>2</entry><entry/></row>')["status"],"grid_conflict")

    def test_quantity_is_not_a_stub_based_on_one_category_word(self):
        xml=b"""<table><thead><tr><th>Treatment</th><th>Soil depth (cm)</th>
          <th>Yield of the cropping system (kg)</th><th>Crop</th><th>SE</th></tr></thead>
          <tbody><tr><td>NT</td><td>20</td><td>4.6</td><td>3</td><td>0.2</td></tr></tbody></table>"""
        t,=parse_xml_tables(xml);cs={c["id"]:c for c in t["cells"]}
        values={c["text"]:c for c in cs.values() if c["section"]=="tbody"}
        self.assertEqual(values["20"]["role"],"row_header")
        for v in ("4.6","3","0.2"):
            self.assertEqual(values[v]["role"],"data")
            self.assertEqual([cs[h]["text"] for h in values[v]["row_header_ids"]],["NT","20"])
        # Time and dose are legitimate numeric row axes in a leading block.
        xml=b"""<table><thead><tr><th>Year</th><th>Dose</th><th>Yield</th></tr></thead>
          <tbody><tr><td>2019</td><td>10</td><td>3</td></tr></tbody></table>"""
        t,=parse_xml_tables(xml)
        self.assertEqual([c["role"] for c in t["cells"] if c["section"]=="tbody"],["row_header","row_header","data"])

    def test_local_profile_and_complete_physical_neighbors(self):
        xml=b"""<table><thead><tr><th>Plot ID</th><th>Sampling scheme</th><th>Unit</th>
          <th>Mean mass (kg)</th><th>SE</th></tr></thead><tbody>
          <tr><td>1</td><td>paired</td><td>g</td><td>7.8</td><td>0.1</td></tr>
          <tr><td>2</td><td>random</td><td>mg</td><td>8.2</td><td>0.2</td></tr>
          </tbody></table>"""
        t,=parse_xml_tables(xml);b={c["id"]:c for c in t["cells"]}
        val=next(c for c in b.values() if c["text"]=="0.2")
        self.assertEqual([b[i]["text"] for i in val["row_header_ids"]],["2","random","mg"])
        self.assertIn("inferred_row_header",val["flags"])
        self.assertEqual(val["semantic_evidence"],"review_required")
        context=t["groups"][0]["row_contexts"][val["row_context_ids"][0]]
        self.assertEqual([b[i]["text"] for i in context["cell_ids"]],["2","random","mg","8.2","0.2"])
        self.assertEqual(b[context["cell_ids"][0]]["role_evidence"],"named_identifier")
        self.assertEqual(b[context["cell_ids"][1]]["role_evidence"],"repeated_qualitative_prefix")
        self.assertEqual([b[j]["text"] for j in b[context["cell_ids"][3]]["column_header_ids"]],["Mean mass (kg)"])

    def test_unnamed_numeric_stubs_remain_candidates(self):
        t,=parse_xml_tables(b"""<table><thead><tr><th/><th>Mass (kg)</th><th>SE</th></tr></thead><tbody>
          <tr><td>0</td><td>8.1</td><td>0.2</td></tr><tr><td>20</td><td>9.1</td><td>0.3</td></tr></tbody></table>""")
        by={c["id"]:c for c in t["cells"]}
        v=next(c for c in by.values() if c["text"]=="0.3")
        self.assertFalse(v["row_header_ids"])
        self.assertEqual([by[i]["text"] for i in v["candidate_row_header_ids"]],["20"])
        self.assertEqual(v["semantic_evidence"],"physical_only")
        self.assertEqual(len(t["groups"][0]["row_contexts"][v["row_context_ids"][0]]["cell_ids"]),3)


if __name__=="__main__":
    unittest.main()

