"""Narrative-body scope, exact source coordinates and safe publication."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lxml import etree

from .xml_paragraphs import export_paragraphs, iter_paragraphs


ELSEVIER = """<full-text-retrieval-response xmlns="urn:retrieval"
 xmlns:ce="http://www.elsevier.com/xml/common/dtd" xmlns:xocs="urn:xocs">
 <originalText><xocs:doc><xocs:serial-item><article xmlns="http://www.elsevier.com/xml/ja/dtd">
 <item-info><ce:doi>10.1234/AbC</ce:doi></item-info>
 <head><ce:abstract><ce:simple-para>Excluded abstract</ce:simple-para></ce:abstract></head>
 <body><ce:sections><ce:section id="s2"><ce:label>2</ce:label>
 <ce:section-title>Materials and <ce:italic>methods</ce:italic></ce:section-title>
 <!-- not a sibling element --><?layout align?>
 <ce:section id="s2a"><ce:label>2.1</ce:label><ce:section-title>Study site</ce:section-title>
 <ce:para id="p1">CO<ce:inf>2</ce:inf> at 12<ce:hsp/>kg ha<ce:sup>−1</ce:sup>.
 <ce:cross-refs refid="t1 t2">Tables 1–2</ce:cross-refs> and <ce:cross-ref refid="t1">1</ce:cross-ref>.
 <ce:float-anchor refid="f1"/></ce:para>
 <ce:para>复核。</ce:para></ce:section></ce:section></ce:sections>
 <ce:acknowledgment><ce:para>Thanks</ce:para></ce:acknowledgment></body>
 <tail><ce:para>Reference</ce:para></tail></article>
 </xocs:serial-item></xocs:doc></originalText></full-text-retrieval-response>""".encode()


class Paragraphs(unittest.TestCase):
    def test_mixed_namespaces_locations_and_source_bytes(self):
        root = etree.fromstring(ELSEVIER)
        records = list(iter_paragraphs(ELSEVIER, "paper.xml"))
        self.assertEqual([s["ordinal"] for s in records], [1, 2])
        first = records[0]
        self.assertEqual(first["text"], "CO2 at 12 kg ha−1. Tables 1–2 and 1.")
        self.assertEqual(first["reference_ids"], ["t1", "t2", "f1"])
        self.assertEqual(first["xml_element_id"], "p1")
        self.assertIn("inline_script_markup", first["flags"])
        self.assertEqual(first["section_path"], ["Materials and methods", "Study site"])
        self.assertEqual([s["label"] for s in first["sections"]], ["2", "2.1"])
        for sec in first["sections"]:
            node, = root.xpath(sec["source_xpath"])
            self.assertEqual(node.get("id"), sec["id"])
        for rec in records:
            node, = root.xpath(rec["source_xpath"])
            self.assertEqual(rec["raw_xml"], etree.tostring(node, method="c14n", exclusive=True).decode())
            self.assertEqual(rec["sha256"], sha256(ELSEVIER).hexdigest())
            self.assertEqual((rec["doi"], rec["doi_status"]), ("10.1234/AbC", "explicit"))
            self.assertIsNone(rec["page"])

    def test_jats_embedded_objects_and_nested_lists(self):
        raw = b"""<article><front><abstract><p>Abstract</p></abstract></front>
        <body><p xml:id="p">Introductory paragraph.</p><sec><title>Methods</title>
        <p>We used<fig><caption><p>Figure text</p></caption></fig>four plots
        <table-wrap><table><tr><td><p>123</p></td></tr></table></table-wrap>per arm.
        <fn><p>Nested note</p></fn><xref ref-type="table" rid="t3">Table 3</xref>.</p>
        <p>Groups:<list><list-item><label>A</label><p>NT</p></list-item>
        <list-item><label>B</label><p>CT</p></list-item></list></p>
        <p><inline-formula><alternatives><tex-math>duplicate</tex-math>
        <math><mi>X</mi><annotation>again</annotation></math></alternatives></inline-formula></p>
        <p> </p></sec><ref-list><ref><p>Excluded reference</p></ref></ref-list></body>
        <sub-article><body><p>Excluded nested body</p></body></sub-article></article>"""
        rows = list(iter_paragraphs(raw))
        self.assertEqual([s["text"] for s in rows], [
            "Introductory paragraph.", "We used four plots per arm. Table 3.", "Groups:", "NT", "CT", "X"])
        self.assertEqual(rows[0]["xml_element_id"], "p")
        self.assertEqual(rows[0]["section_path"], [])
        self.assertEqual(rows[1]["reference_ids"], ["t3"])
        self.assertIn("embedded_nonprose_omitted", rows[1]["flags"])
        self.assertIn("nested_paragraph_separate", rows[2]["flags"])
        self.assertEqual([s["list_labels"] for s in rows[3:5]], [["A"], ["B"]])
        self.assertIn("math_markup", rows[5]["flags"])

    def test_stable_identity_does_not_depend_on_name_source_id_or_text_uniqueness(self):
        raw = b'<article><body><p id="p">Same</p><p id="p">Same</p></body></article>'
        a, b = [list(iter_paragraphs(raw, name)) for name in ("a.xml", "b.xml")]
        self.assertNotEqual(a[0]["paragraph_id"], a[1]["paragraph_id"])
        self.assertEqual([s["paragraph_id"] for s in a], [s["paragraph_id"] for s in b])
        changed = list(iter_paragraphs(raw + b" "))
        self.assertNotEqual(changed[0]["paragraph_id"], a[0]["paragraph_id"])

    def test_suppressed_entity_and_empty_body(self):
        data = b'<!DOCTYPE article [<!ENTITY test "hidden">]><article><body><p>A &test; B</p></body></article>'
        record, = iter_paragraphs(data)
        self.assertEqual(record["text"], "A &test; B")
        self.assertIn("unresolved_xml_entity", record["flags"])
        self.assertFalse(list(iter_paragraphs(b"<article><abstract><p>Only abstract</p></abstract></article>")))

    def test_atomic_export_and_fingerprint(self):
        with TemporaryDirectory() as tmp:
            source, dest = Path(tmp)/"paper.xml", Path(tmp)/"paragraphs.jsonl"
            source.write_bytes(ELSEVIER)
            with self.assertRaises(ValueError):
                export_paragraphs(source, source)
            with self.assertRaises(ValueError):
                export_paragraphs(source, dest, expected_sha256="different")
            with patch("field_extract.xml_paragraphs.json.dumps", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    export_paragraphs(source, dest)
            self.assertFalse(dest.exists())
            self.assertEqual(export_paragraphs(source, dest, expected_sha256=sha256(ELSEVIER).hexdigest()), 2)
            with self.assertRaises(FileExistsError):
                export_paragraphs(source, dest)
            self.assertEqual([json.loads(line) for line in dest.read_text("utf8").splitlines()],
                             list(iter_paragraphs(ELSEVIER, "paper.xml")))
            self.assertEqual(source.read_bytes(), ELSEVIER)
            bad = Path(tmp)/"bad.xml"
            bad.write_bytes(b"<article>")
            with self.assertRaises(etree.XMLSyntaxError):
                export_paragraphs(bad, Path(tmp)/"error.jsonl")
            self.assertFalse((Path(tmp)/"error.jsonl").exists())
            bad.write_bytes(b"<article/>")
            self.assertEqual(export_paragraphs(bad, Path(tmp)/"empty.jsonl"), 0)
            self.assertEqual((Path(tmp)/"empty.jsonl").read_bytes(), b"")


if __name__ == "__main__":
    unittest.main()
