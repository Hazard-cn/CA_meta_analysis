"""Offline review must faithfully render source spans, holes and inert source strings."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from lxml import html

from .xml_file import extract_file
from .xml_review import write_review
from .xml_values import write_values


class SingleTableReview(unittest.TestCase):
    def inherited_fixture(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        xml, tables, values, review = (folder / name for name in ("paper.xml", "tables.jsonl", "values.jsonl", "review.html"))
        xml.write_text("""<article><table><thead><tr><th>Treatment</th><th>Yield</th></tr></thead>
             <tbody><tr><td>CT</td><td>5 ± 1</td></tr><tr><td>NT</td><td>3 ± 2</td></tr></tbody></table></article>""",
                       encoding="utf8")
        extract_file(xml, tables)
        write_values(tables, values)
        first, second = map(json.loads, values.read_text(encoding="utf8").splitlines())
        ids = {c["text"]: c["id"] for c in json.loads(tables.read_text(encoding="utf8"))["table"]["cells"]}
        bound = dict(field="group", value="CT", source_id=ids["CT"], source_ids=[ids["CT"], ids["Treatment"]],
                     text="CT", scope="repeated_row_block", accepted=True)
        pending = dict(field="period", value="2005", source_id="caption:1", scope="caption",
                       text="</script><img src=x onerror=alert(1)>", accepted="true")
        first.update(pdf_page=6, pdf_location_status="located", uncertainty_type="SE",
                     inherited_context=[bound, bound, pending,
                                        dict(field="error_type", value="SE", scope="table_note",
                                             source_id="note:1", text="Values are mean ± SE.", accepted=True)])
        for k in ("inherited_context", "uncertainty_type", "pdf_page", "pdf_location_status"):
            second.pop(k, None)
        second["value"].update(inherited_context=[dict(pending, accepted=False)], pdf_page=99,
                               pdf_location_status="partial", uncertainty_type="SD")
        values.write_text("".join(json.dumps(v) + "\n" for v in (first, second)), encoding="utf8")
        write_review(tables, review, values)
        return review, ids

    def test_accepted_and_pending_payload_is_inert(self):
        review, ids = self.inherited_fixture()
        doc = html.parse(str(review), html.HTMLParser(encoding="utf-8"))
        self.assertEqual(len(doc.xpath("//script")), 2)
        self.assertFalse(doc.xpath("//img|//script[@src]"))
        values = json.loads(doc.xpath("//script[@id='payload']/text()")[0])["values"]
        first, second = values[ids["5 ± 1"]], values[ids["3 ± 2"]]
        self.assertEqual(first["uncertainty_type"], "SE")
        self.assertEqual(first["pdf_page"], 6)
        self.assertEqual(second["pdf_location_status"], "partial")
        self.assertEqual(second["uncertainty_type"], "SD")
        self.assertNotIn("inherited_context", second["value"])
        self.assertIn("</script><img", second["inherited_context"][0]["text"])
        self.assertIs(second["inherited_context"][0]["accepted"], False)

    @unittest.skipUnless(os.getenv("XML_REVIEW_BROWSER"), "Set XML_REVIEW_BROWSER for the offline UI test")
    def test_context_links_separation_and_partial_page(self):
        import subprocess
        import playwright
        review, ids = self.inherited_fixture()
        script = r"""
const {chromium} = require(process.argv[2]);
const assert = require('node:assert/strict');
(async () => {
    const browser = await chromium.launch({executablePath:process.env.XML_REVIEW_BROWSER, headless:true});
    try {
        const p = await browser.newPage({offline:true});
        p.setDefaultTimeout(2500);
        const errors = [];
        p.on('pageerror', e => errors.push(String(e)));
        const [url, first, other, target] = process.argv.slice(3);
        await p.goto(url+'#'+first);
        const bound=p.locator('.contexts.bound'), pending=p.locator('.contexts.pending');
        assert.equal(await bound.locator('p').count(),2);
        assert.equal(await bound.locator('button').count(),2);
        assert.equal(await p.locator('img,.alert').count(),0);
        assert.ok((await pending.textContent()).includes('</script><img'));
        assert.ok(!(await bound.textContent()).includes('2005'));
        const info=await p.locator('#detail').innerText();
        assert.ok(info.includes('第 6 页') && !info.includes('未确认'));
        assert.equal((info.match(/误差类型/g)||[]).length,1);
        await bound.locator('button').first().click();
        await p.locator('button.selected[data-cell="'+target+'"]').waitFor();
        await p.goto(url+'#'+other);
        await p.locator('button.selected[data-cell="'+other+'"]').waitFor();
        const next=await p.locator('#detail').innerText();
        assert.ok(next.includes('仅部分匹配') && !next.includes('第 99 页') && next.includes('SD'));
        assert.equal(await bound.count(),0);
        assert.equal(await pending.count(),1);
        assert.deepEqual(errors,[]);
    } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        driver = Path(playwright.__file__).parent / "driver/package"
        subprocess.run(["node", "-", str(driver), review.as_uri(), ids["5 ± 1"], ids["3 ± 2"], ids["CT"]],
                       input=script.encode(), check=True, timeout=30)

    def test_source_cells_holes_and_safe_text(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            xml = folder / "test.xml"
            tables, values, review = (folder / name for name in ("tables.jsonl", "values.jsonl", "review.html"))
            xml.write_text("""<article><table><label>&lt;/script&gt;&lt;img src=x onerror=x&gt;</label>
              <tgroup cols="3"><colspec colname="a"/><colspec colname="b"/><colspec colname="c"/>
              <thead><row><entry>Site</entry><entry namest="b" nameend="c">Yield</entry></row></thead>
              <tbody><row><entry morerows="1">North</entry><entry/></row>
              <row><entry>2.5</entry><entry>3.3</entry></row></tbody></tgroup></table>
              <table-wrap><graphic href="http://invalid.example/image"/></table-wrap></article>""", encoding="utf8")
            extract_file(xml, tables)
            write_values(tables, values)
            write_review(tables, review, values)
            doc = html.parse(str(review), html.HTMLParser(encoding="utf-8"))
            self.assertEqual(len(doc.xpath("//section[@class='panel']")), 2)
            self.assertEqual(len(doc.xpath("//table[@class='physical']")), 1)
            self.assertEqual(doc.xpath("//th[@colspan='2']/button/text()"), ["Yield"])
            self.assertEqual(doc.xpath("//*[@rowspan='2']/button/text()"), ["North"])
            self.assertEqual(len(doc.xpath("//td[@class='absent']")), 1)
            self.assertEqual(len(doc.xpath("//button[@title='原件中的空单元格']")), 1)
            self.assertFalse(doc.xpath("//img|//script[@src]|//link"))
            self.assertEqual(len(doc.xpath("//script")), 2)
            self.assertIn("</script><img", doc.xpath("//h2/text()")[0])
            payload = json.loads(doc.xpath("//script[@id='payload']/text()")[0])
            selected = next(v for v in payload["values"].values() if v["raw_text"] == "2.5")
            self.assertEqual(selected["value"]["kind"], "scalar")
            keys = doc.xpath("//button[@data-cell]/@data-cell")
            self.assertEqual(set(keys), {c["id"] for c in payload["tables"][0]["cells"]})

    def test_reject_foreign_value_before_publication(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            tables, values, review = (folder / name for name in ("tables.jsonl", "values.jsonl", "review.html"))
            tables.write_text("", encoding="utf8")
            values.write_text('{"source_cell_id":"bad","sha256":"other"}\n', encoding="utf8")
            with self.assertRaisesRegex(ValueError, "数字记录的来源"):
                write_review(tables, review, values)
            self.assertFalse(review.exists())
            values.write_text("", encoding="utf8")
            write_review(tables, review, values)
            self.assertIn("未登记可读取", review.read_text(encoding="utf8"))
            with self.assertRaises(FileExistsError):
                write_review(tables, review, values)


if __name__ == "__main__":
    unittest.main()

