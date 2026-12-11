"""Single-paper review links must identify one source cell without fallback."""
import csv
import json
import os
from pathlib import Path
import tempfile
import unittest

from lxml import html

from .xml_bundle import build_bundle
from .xml_review import write_review
from .xml_values import json_records


SAMPLE = """<article>
<table-wrap><label>Table 1</label><graphic href="img.png"/></table-wrap>
<table-wrap><label>Table 2</label><table>
<thead><tr><th rowspan="2">Treatment</th><th colspan="2">Maize</th><th rowspan="2">Season</th></tr>
<tr><th>Yield (kg/ha)</th><th>Biomass</th></tr></thead>
<tbody><tr><td>CT</td><td>7.5 / 9.1</td><td>10<xref ref-type="fn" rid="fn1">a</xref></td><td>Wet</td></tr>
</tbody></table>
<table-wrap-foot><fn id="fn1"><p>Dry matter.</p></fn><fn><p>Seasons are local.</p></fn></table-wrap-foot>
</table-wrap></article>"""


class ReviewLinks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        src = root / "test.xml"
        src.write_text(SAMPLE, encoding="utf8")
        out = root / "example"
        build_bundle(src, out)
        self.tables, self.values, self.review = (out / name for name in (
            "tables.jsonl", "values.jsonl", "review.html"))
        with (out / "review_queue.csv").open(encoding="utf-8-sig", newline="") as stream:
            self.row = next(row for row in csv.DictReader(stream) if row["raw_text"] == "7.5 / 9.1")

    def test_queue_id_matches_one_visible_origin_and_context(self):
        doc = html.parse(str(self.review), html.HTMLParser(encoding="utf8"))
        key = self.row["source_cell_id"]
        self.assertEqual(self.row["review_link"], "review.html#" + key)
        self.assertEqual(doc.xpath('//button[@data-cell=$key]/text()', key=key), ["7.5 / 9.1"])
        payload = json.loads(doc.xpath('//script[@id="payload"]/text()')[0])
        v = payload["values"][key]
        self.assertEqual(v["value"]["kind"], "compound_unresolved")
        self.assertEqual([d["cell"]["text"] for d in v["rows"][0]["named_descriptors"]], ["CT", "Wet"])
        self.assertTrue(any(n["text"] == "Seasons are local." for n in payload["tables"][1]["notes"]))

    def test_reject_duplicate_origins_or_mismatched_text(self):
        out = self.review.with_name("invalid.html")
        vals = list(json_records(self.values))
        vals[0]["raw_text"] = "unrelated"
        self.values.write_text(json.dumps(vals[0]), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "原文与来源格"):
            write_review(self.tables, out, self.values)
        self.tables.write_text(self.tables.read_text(encoding="utf8") * 2, encoding="utf8")
        with self.assertRaisesRegex(ValueError, "原格 ID 重复"):
            write_review(self.tables, out, self.values)
        self.assertFalse(out.exists())

    @unittest.skipUnless(os.getenv("XML_REVIEW_BROWSER"), "Set XML_REVIEW_BROWSER to a Chromium executable for the UI test")
    def test_offline_click_back_and_invalid_link(self):
        # Use the bundled JS driver directly so this test also runs where
        # Python's Windows asyncio loop cannot set up a local socket pair.
        import subprocess
        import playwright
        driver = Path(playwright.__file__).parent / "driver" / "package"
        script = r"""
const { chromium } = require(process.argv[2]);
const assert = require('node:assert/strict');
(async () => {
    const browser = await chromium.launch({executablePath:process.env.XML_REVIEW_BROWSER, headless:true});
    try {
        const page = await browser.newPage({offline:true});
        const errors = [];
        page.on('pageerror', e => errors.push(e.message));
        const url = process.argv[3];
        const key = process.argv[4];
        const selected = page.locator('.selected');
        const detail = page.locator('#detail');
        await page.goto(url + '#' + key);
        assert.equal(await page.locator('#choice').inputValue(), '1');
        assert.equal(await selected.textContent(), '7.5 / 9.1');
        assert.deepEqual(await page.locator('.axis').allTextContents(),
                         ['Treatment','Maize','Season','Yield (kg/ha)','CT','Wet']);
        const text = await detail.textContent();
        for (const s of ['复合格', 'Maize', 'Yield (kg/ha)', 'CT', 'Wet', '表级注释', 'Seasons are local.'])
            assert.ok(text.includes(s), s);
        assert.ok(!text.includes('引用的脚注 fn1'));
        await page.locator('.physical button', {hasText:'10a'}).click();
        await detail.getByText('引用的脚注 fn1', {exact:false}).first().waitFor();
        assert.ok(page.url().endsWith('#' + await selected.getAttribute('data-cell')));
        await page.goBack();
        await page.locator('.selected', {hasText:'7.5 / 9.1'}).waitFor();
        for (const fragment of ['#unrelated', '#%XYZ']) {
            await page.goto(url + fragment);
            await detail.getByText('链接未匹配', {exact:false}).first().waitFor();
            assert.equal(await page.locator('.panel:visible').count(), 0);
        }
        await page.selectOption('#choice', '0');
        await detail.getByText('本表没有可点击的来源格', {exact:false}).first().waitFor();
        assert.ok(page.url().endsWith('#sheet-0'));
        assert.deepEqual(errors, []);
    } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
        subprocess.run(["node", "-", str(driver), self.review.as_uri(), self.row["source_cell_id"]],
                       input=script.encode(), check=True, timeout=45)


if __name__ == "__main__":
    unittest.main()
