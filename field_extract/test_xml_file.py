"""The standalone CLI must retain parser evidence and never overwrite a source or existing output."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from . import xml_file
from .xml_native import parse_xml_tables


class SingleXml(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.source = self.folder / "测试.xml"
        self.out = self.folder / "tables.jsonl"

    def invoke(self, target=None):
        message = io.StringIO()
        with contextlib.redirect_stderr(message):
            code = xml_file.main([str(self.source), "--out", str(target or self.out)])
        return code, message.getvalue()

    def test_mixed_statuses_complete_payload_and_hash(self):
        raw = """<article><front><article-meta>
        <article-id pub-id-type="doi">10.1234/AbC</article-id>
        </article-meta></front><table-wrap id="t"><label>表 1</label><table>
        <thead><tr><th>Site</th><th>Mean</th></tr></thead>
        <tbody><tr><th scope="row">NA</th><td>0.5<xref rid="n" ref-type="fn"><sup>a</sup></xref></td></tr></tbody>
        </table><table-wrap-foot><fn id="n"><p>Wet weight</p></fn></table-wrap-foot></table-wrap>
        <table-wrap id="img"><graphic href="image.jpg"/></table-wrap>
        <sub-article><front><article-meta><article-id pub-id-type="doi">10.9999/sub</article-id>
        </article-meta></front></sub-article>
        <back><ref-list><ref><pub-id pub-id-type="doi">10.9999/citation</pub-id></ref></ref-list></back>
        </article>""".encode()
        self.source.write_bytes(raw)
        code, message = self.invoke()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(message)["status_counts"], {"structured":1, "image_only":1})
        rows = [json.loads(line) for line in self.out.read_text("utf8").splitlines()]
        self.assertEqual([r["table"] for r in rows], parse_xml_tables(raw))
        self.assertEqual([r["ordinal"] for r in rows], [1, 2])
        for r in rows:
            self.assertEqual(r["sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(r["xml"], self.source.name)
            self.assertEqual(r["region"], "")
            self.assertEqual((r["doi"], r["doi_status"]), ("10.1234/AbC", "explicit"))

    def test_article_doi_uses_only_owned_metadata(self):
        article = b"""<article><item-info><doi>10.1234/AbC</doi></item-info>
        <tail><reference><doi>10.2345/reference</doi></reference></tail></article>"""
        self.assertEqual(xml_file.article_doi(article), ("10.1234/AbC", "explicit"))
        retrieval = b"""<full-text-retrieval-response xmlns:p="http://prismstandard.org/namespaces/basic/2.0/">
        <coredata><p:doi>https://doi.org/10.1234/ABC</p:doi></coredata>
        <originalText><doc><serial-item>""" + article + b"</serial-item></doc></originalText></full-text-retrieval-response>"
        self.assertEqual(xml_file.article_doi(retrieval), ("10.1234/ABC", "explicit"))
        self.assertEqual(xml_file.article_doi(retrieval.replace(b"10.1234/ABC", b"10.1234/other")),
                         ("", "conflict"))
        self.assertEqual(xml_file.article_doi(article.replace(b"10.1234/AbC", b"unusable")),
                         ("", "invalid"))
        self.assertEqual(xml_file.article_doi(b"<article><sub-article>" + article +
                                              b"</sub-article><ref><doi>10.1234/ref</doi></ref></article>"),
                         ("", "missing"))

    def test_no_container_and_no_grid_are_distinct(self):
        self.source.write_text("<article/>", encoding="utf8")
        code, message = self.invoke()
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(message)["tables"], 0)
        self.assertEqual(self.out.read_bytes(), b"")
        self.source.write_text('<article><table-wrap><graphic href="a"/></table-wrap></article>', encoding="utf8")
        target = self.folder / "image.jsonl"
        code, message = self.invoke(target)
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(message)["status_counts"], {"image_only":1})
        self.assertEqual(json.loads(target.read_text("utf8"))["table"]["status"], "image_only")

    def test_failures_leave_existing_files_intact(self):
        raw = b"<article/>"
        self.source.write_bytes(raw)
        self.assertEqual(self.invoke(self.source)[0], 1)
        self.assertEqual(self.source.read_bytes(), raw)
        self.out.write_bytes(b"previous run")
        self.assertEqual(self.invoke()[0], 1)
        self.assertEqual(self.out.read_bytes(), b"previous run")
        invalid_out = self.folder / "invalid.jsonl"
        self.source.write_bytes(b"<table>")
        self.assertEqual(self.invoke(invalid_out)[0], 1)
        self.assertFalse(invalid_out.exists())

    def test_serialization_failure_publishes_nothing(self):
        self.source.write_text("<table><tr><td>3</td></tr></table>", encoding="utf8")
        with patch.object(xml_file.json, "dump", side_effect=OSError("disk full")):
            self.assertEqual(self.invoke()[0], 1)
        self.assertEqual(list(self.folder.iterdir()), [self.source])


if __name__ == "__main__":
    unittest.main()

