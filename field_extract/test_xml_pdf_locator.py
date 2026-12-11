"""Offline tests for the joint XML and PDF locator. No archived articles needed."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

try:
    import fitz
except ImportError:
    fitz = None

from .xml_file import extract_file
from .xml_pdf_locator import locate_tables, _align, _body, _records


@unittest.skipUnless(fitz, "PyMuPDF is optional")
class LocatorTests(unittest.TestCase):
    doi = "10.1234/example.235"
    caption = "Measurements of seed yield before rainfall"

    def setUp(self):
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name)
        xml=self.root/"source.xml"
        xml.write_text(f"""<article><front><article-meta>
        <article-id pub-id-type="doi">{self.doi}</article-id></article-meta></front>
        <body><table-wrap id="t1"><label>Table 1</label>
        <caption><p>{self.caption}</p></caption><table>
        <thead><tr><th>Crop</th><th>Yield</th></tr></thead>
        <tbody><tr><td>Maize</td><td>2.1</td></tr>
        <tr><td>Wheat</td><td>5.4</td></tr></tbody>
        </table></table-wrap></body></article>""",encoding="utf-8")
        self.path=self.root/"tables.jsonl"
        extract_file(xml,self.path)
        self.records=_records(self.path)
        self.pdf=self.root/"test.pdf"

    def build_pdf(self,doi=None,printed=None,number=1,caption=None,
                  split=False,continued=False,duplicate=False,bottom=True,
                  hidden=False,rotated=False,value="5.4",first="2.1"):
        with fitz.open() as doc:
            doc.set_metadata({"subject":"doi:"+(self.doi if doi is None else doi)})
            page=doc.new_page()
            page.insert_text((60,35),"https://doi.org/"+(self.doi if printed is None else printed))
            def grid(page):
                def pos(x,y):
                    return (y,690-x) if rotated else (x,y)
                def write(y,string,secret=False):
                    page.insert_text(pos(60,y),string,rotate=90 if rotated else 0,
                                     render_mode=3 if secret else 0)
                write(110,f"Table {number}")
                write(127,caption or self.caption)
                page.draw_line(pos(60,136),pos(470,136))
                write(155,"Crop    Yield")
                write(172,"Maize   "+first)
                if not split:
                    write(189,"Wheat   "+value,hidden)
                if bottom:
                    page.draw_line(pos(60,199),pos(470,199))
            grid(page)
            if split or continued or duplicate:
                page=doc.new_page()
                if continued:
                    page.insert_text((60,40),"Table 1 (continued)")
                if split:
                    page.insert_text((60,60),"Wheat   "+value)
                if duplicate:
                    grid(page)
            doc.save(self.pdf)

    def test_both_input_styles_and_bounds(self):
        self.build_pdf()
        res=locate_tables(self.path,self.pdf)
        self.assertEqual(res,locate_tables(self.records,self.pdf))
        self.assertEqual(res["identity"]["status"],"verified")
        table,=res["tables"]
        self.assertEqual(table["pages"],[1])
        self.assertEqual(table["regions"][0]["grid_bbox"],[60.,136.,470.,199.])
        self.assertTrue(table["evidence"]["complete_grid_match"])

    def test_rotated_reading_direction(self):
        self.build_pdf(rotated=True)
        row,=locate_tables(self.records,self.pdf)["tables"]
        self.assertEqual(row["pages"],[1])
        self.assertEqual(row["regions"][0]["reading_direction"],[0,-1])
        self.assertEqual(row["regions"][0]["grid_bbox"],[136.,220.,199.,630.])

    def test_unconfirmed_never_yields_a_page(self):
        for options in (
                {"doi":"10.1234/different"}, {"printed":"10.1234/different"},
                {"number":2}, {"caption":self.caption.replace("before","after")},
                {"duplicate":True}, {"split":True}, {"continued":True},
                {"split":True,"continued":True}, {"bottom":False},
                {"hidden":True}, {"value":"5.1"}):
            with self.subTest(options=options):
                self.build_pdf(**options)
                t,=locate_tables(self.records,self.pdf)["tables"]
                self.assertEqual(t["pages"],[])
                self.assertEqual(t["regions"],[])
                self.assertNotEqual(t["status"],"located")

    def test_missing_conflicting_or_excluded_sources(self):
        self.build_pdf()
        for key,text in (("doi_status","conflict"),("doi",""),
                         ("sha256","invalid")):
            record=deepcopy(self.records[0])
            record[key]=text
            self.assertFalse(locate_tables([record],self.pdf)["tables"][0]["pages"])
        record=deepcopy(self.records[0])
        record["table"]["status"]="image_only"
        self.assertEqual(locate_tables([record],self.pdf)["tables"][0]["status"],"excluded")
        self.assertTrue(all(not t["pages"] for t in locate_tables(self.records*2,self.pdf)["tables"]))
        self.assertFalse(locate_tables([],self.pdf)["tables"])

    def test_moved_missing_and_added_numeric_signs(self):
        records=deepcopy(self.records)
        cell,=[c for c in records[0]["table"]["cells"] if c["text"]=="2.1"]
        cell["text"]="−2.1"
        for first,second,match in [("-2.1","5.4",True),("2.1","-5.4",False),
                                   ("+2.1","5.4",False),("2.1","5.4",False),
                                   ("-2.1","+5.4",False),("-2.1","5.40",False)]:
            with self.subTest(first=first,second=second):
                self.build_pdf(first=first,value=second)
                row,=locate_tables(records,self.pdf)["tables"]
                self.assertEqual(bool(row["pages"]),match)
                self.assertFalse(row["value_verified"])
        self.assertNotEqual(_body("1 23"),_body("12 3"))
        self.assertNotEqual(_body("1 -23"),_body("-1 23"))
        self.assertNotEqual(_body("3 ± 2"),_body("3 + 2"))

    def test_one_unmapped_letter_requires_a_unique_anchored_position(self):
        data={"mapped":"","shape":"","pdf_char":"\x02"}
        source="Clay<2μm)4662a"
        unknown=source.replace("μ","\x02")
        proof,=_align(source,unknown,[data],"grid")
        self.assertEqual(proof["xml_char"],"μ")
        self.assertEqual(proof["compact_index"],6)
        self.assertTrue(proof["glyph_unverified"])
        self.assertFalse(proof["value_verified"])
        for x,y in [(source,source.replace("μ","m")),(source,source.replace("μ","")),
                    (source,source.replace("μ","8")),("20°C","208C"),
                    (source+source,unknown+unknown),(source,unknown.replace("2","3")),
                    ("μabcdefghi","\x02abcdefghi"),("abcdefgμ","abcdefg\x02")]:
            self.assertIsNone(_align(x,y,[data]*y.count("\x02"),"grid"))
        for sign in "0a8²-+±°":
            self.assertIsNone(_align(source.replace("μ",sign),unknown,[data],"grid"))
        self.assertIsNone(_align(source,unknown,[],"grid"))
        self.assertIsNone(_align(source,unknown,[dict(data,mapped="β")],"grid"))

    def test_explicit_mapping_and_outline_have_priority(self):
        data={"mapped":"","shape":"horizontal_stroke","pdf_char":"\x04"}
        proof,=_align("kg-1","kg\x041",[data],"grid")
        self.assertEqual(proof["method"],"embedded_glyph_outline")
        self.assertIsNone(_align("kg+1","kg\x041",[data],"grid"))
        self.assertIsNone(_align("2×10","2\x0410",[data],"grid"))
        mapped,=_align("μm","\x04m",[dict(data,mapped="μ",shape="")],"caption")
        self.assertEqual(mapped["method"],"embedded_glyph_name")
        self.assertFalse(mapped["glyph_unverified"])

if __name__=="__main__":
    unittest.main()

