"""Offline XMU workflow tests. All inputs and outputs live in temporary directories."""
from contextlib import redirect_stdout
import csv
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import handoff as h
import dispatch as d

BATCH = "B001-2026-12-11-01"
SI_NAME = "SI001-2026-12-11-01"
PILOT_NAME = "SI-PILOT-2026-12-11-01"
GRID = """<table-wrap id="t1"><label>Table 1</label><table>
<thead><tr><th>Treatment</th><th>Yield (kg)</th></tr></thead>
<tbody><tr><td>NT</td><td>7.6 &#177; 0.8</td></tr></tbody></table></table-wrap>"""
IMAGE = '<table-wrap id="t2"><label>Table 2</label><graphic href="img.png"/></table-wrap>'


class Handoff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.site = root / "repo/collaboration/xmu-xml"
        (self.site / "si").mkdir(parents=True)
        for name in ("tasks.csv", "si/tasks.csv", "si/receipt-template.csv"):
            shutil.copyfile(h.HERE / name, self.site / name)
        (self.site / "dispatch.csv").write_text(
            "order,issue,worker,batch,first,last,action,after\n"
            "XML-01,1,nnzphy,B001,1,3,resume,\n"
            "XML-02,1,nnzphy,B001,4,50,collect,XML-01\n"
            "SI-01,2,nnzphy,SI-PILOT,1,1,probe,\n", encoding="utf-8")
        for obj, key, val in [(h, "HERE", self.site), (h.xml, "HERE", self.site),
                              (h, "PRIVATE", root / "private")]:
            mock = patch.object(obj, key, val)
            mock.start()
            self.addCleanup(mock.stop)
        self.private = h.PRIVATE / BATCH
        self.private.mkdir(parents=True)
        self.tasks = list(h.queue("B001").values())
        self.pid = self.tasks[0]["paper_id"]
        self.quiet = redirect_stdout(io.StringIO())
        self.quiet.__enter__()
        self.addCleanup(self.quiet.__exit__, None, None, None)

    def test_authorized_probe_and_independent_release(self):
        import entitlement as e
        from unittest.mock import MagicMock
        job = "AUTH-01,5,nnzphy,AUTH,1,5,entitlement,"
        path = self.site / "dispatch.csv"
        path.write_text(path.read_text("utf-8").replace("collect,XML-01", "collect,") + job + "\n", "utf-8")
        jobs = d.orders()
        issues = [{"title": "[XMU XML] B001", "number": 1, "comments": 0},
                  {"title": "[XMU SI] SI-PILOT", "number": 2, "comments": 0},
                  {"title": "[XMU AUTH] AUTH-01", "number": 5, "comments": 0}]
        with patch.object(d, "pages", return_value=issues):
            states = {r["order"]: r["state"] for r in d.board(jobs)}
            self.assertEqual((states["XML-02"], states["AUTH-01"]), ("READY", "READY"))
        docs = [{"prism:doi": e.DOIS[2], "@status": "found", "entitled": True, "message": "SECRET"},
                {"prism:doi": e.DOIS[1], "@status": "found", "entitled": False}]
        obj = {"entitlement-response": {"document-entitlement": docs}}
        client = MagicMock()
        response = client.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps(obj).encode()
        with patch.object(e.http.client, "HTTPSConnection", client):
            report = e.probe("TEST-KEY")
            client.return_value.request.assert_called_once()
            url = client.return_value.request.call_args.args[1]
            self.assertTrue(all(doi in url for doi in e.DOIS))
            self.assertNotIn("TEST-KEY", url)
        self.assertTrue(e.valid_report(report))
        self.assertNotIn("SECRET", report)
        self.assertIn(e.DOIS[0] + " unknown unknown", report)
        self.assertIn(e.DOIS[1] + " found false", report)
        self.assertIn(e.DOIS[2] + " found true", report)
        docs.append(docs[0])
        self.assertNotIn("found true", e.summary(200, obj))
        self.assertNotIn("found false", e.summary(403, obj))
        self.assertFalse(e.valid_report(report.replace("HTTP 200", "HTTP 403")))
        self.assertFalse(e.valid_report(report + "\nextra"))
        msg = {"user": {"login": "other"}, "body": report}
        self.assertEqual(d.markers(jobs["AUTH-01"], [msg])[0], "")
        msg["user"]["login"] = "nnzphy"
        self.assertEqual(d.markers(jobs["AUTH-01"], [msg])[0], "REPORTED")

    def test_scoped_rollover_and_independent_si(self):
        path = self.site / "dispatch.csv"
        source = path.read_text("utf-8").replace("collect,XML-01", "collect,")
        source += ("AUTH-01,5,nnzphy,AUTH,1,5,entitlement,\n"
                   "XML-03,6,nnzphy,B002,1,50,series,covered:XML-02\n"
                   "XML-04,6,nnzphy,B003,1,50,series,covered:XML-03\n"
                   "SI-02,7,nnzphy,SI001,1,50,series,catalog:AUTH-01\n"
                   "SI-03,7,nnzphy,SI002,1,50,series,covered:SI-02\n")
        for bad in [source.replace("covered:XML-02", "covered:XML-01"),
                    source.replace("SI001,1,50", "SI001,1,49"),
                    source.replace("catalog:AUTH-01", "covered:XML-02")]:
            path.write_text(bad, "utf-8")
            with self.assertRaises(ValueError):
                d.orders()
        path.write_text(source, "utf-8")
        jobs = d.orders()
        issues = [{"number": n, "title": title, "comments": int(n in (1, 5))}
                  for n, title in [(1, "[XMU XML] B001"), (2, "[XMU SI] SI-PILOT"),
                                   (5, "[XMU AUTH] AUTH-01"), (6, "[XMU XML] B002-B038"),
                                   (7, "[XMU SI] SI001-SI034")]]
        issues.append({"number": 8, "title": "B001", "pull_request": {}})
        auth = {"user": {"login": "other"}, "body": d.SI_PROOF}
        comment = {"user": {"login": "nnzphy"}, "body": "XMU XML-02 SENT #8"}
        pull = {"user": {"login": "nnzphy"}, "base": {"ref": "main"}, "draft": False}
        api = {"issues": issues, "issues/1/comments": [comment], "issues/5/comments": [auth],
               "pulls/8": pull, "pulls/8/files": []}
        statuses = [{"paper_id": pid, "status": "local_only"} for pid in jobs["XML-02"]["ids"]]
        def run():
            def receipts(batch, *args):
                return {BATCH: (8, statuses, [])} if batch == "B001" else {}
            with patch.object(d, "github", side_effect=lambda p: api[p.split("?")[0]]), \
                    patch.object(d, "receipts", side_effect=receipts):
                return {row["order"]: row["state"] for row in d.board(jobs)}

        last = statuses.pop()
        self.assertEqual(run()["XML-03"], "WAIT")
        statuses.append(last)
        self.assertEqual(run()["XML-03"], "READY")
        self.assertEqual(run()["XML-04"], "WAIT")
        self.assertEqual(run()["SI-02"], "WAIT")
        pull["draft"] = True
        self.assertEqual(run()["XML-03"], "WAIT")
        auth["user"]["login"] = "nnzphy"
        auth["body"] = d.SI_PROOF[:-1] + "!"
        self.assertEqual(run()["SI-02"], "WAIT")
        auth["body"] = d.SI_PROOF
        self.assertEqual(run()["SI-02"], "READY")
        self.assertEqual(run()["SI-03"], "WAIT")
        issues.append({"number": 9, "title": "[XMU SI] SI001"})
        self.assertEqual(run()["SI-02"], "HOLD")

    def test_dispatch_orders(self):
        self.jobs = d.orders()
        self.assertEqual(len(self.jobs["XML-02"]["ids"]), 47)
        self.assertEqual(self.jobs["XML-01"]["ids"], [t["paper_id"] for t in self.tasks[:3]])
        self.assertEqual(self.jobs["SI-01"]["ids"], [h.PILOT])
        path = self.site / "dispatch.csv"
        original = path.read_text(encoding="utf-8")
        for old, new in [("4,50", "3,50"), ("4,50", "4,51"), ("collect,XML-01", "collect,XML-99"),
                         ("resume", "shell"), ("XML-02", "XML-01")]:
            path.write_text(original.replace(old, new), encoding="utf-8")
            with self.assertRaises(ValueError):
                d.orders()

    def test_dispatch_scope(self):
        self.jobs = d.orders()
        self.article(3)
        h.make(BATCH, self.private)
        d.verify(self.jobs["XML-02"], BATCH)
        with self.assertRaises(ValueError):
            d.verify(self.jobs["XML-01"], BATCH)
        with self.assertRaises(ValueError):
            d.verify(self.jobs["SI-01"], BATCH)

    def test_dispatch_comments(self):
        self.jobs = d.orders()
        def msg(name, body, n=1):
            return {"user": {"login": name}, "body": body, "id": n}

        trial = self.jobs["XML-01"]
        start = [msg("unknown", "XMU XML-01 CHECKED #3"),
                 msg("nnzphy", "XMU XML-01 START run command"),
                 msg("nnzphy", "XMU XML-02 START")]
        self.assertEqual(d.markers(trial, start), ("", None, False, None))
        start.extend([msg("nnzphy", "XMU XML-01 START\n说明", 101),
                      msg("nnzphy", "XMU XML-01 START", 102)])
        self.assertEqual(d.markers(trial, start), ("START", None, False, 101))
        start.extend([msg("nnzphy", "XMU XML-01 BLOCKED"), msg("nnzphy", "XMU XML-01 START", 103)])
        self.assertEqual(d.markers(trial, start)[0], "BLOCKED")
        start.extend([msg("nnzphy", "XMU XML-01 SENT #3"), msg("nnzphy", "XMU XML-01 ACCEPTED #3"),
                      msg("Hazard-cn", "XMU XML-01 ACCEPTED #4")])
        self.assertFalse(d.markers(trial, start)[2])
        self.assertTrue(d.markers(trial, start + [msg("Hazard-cn", "XMU XML-01 ACCEPTED #3")])[2])

    @unittest.skipUnless(h.ready(), "v2 source pending")
    def test_dispatch_public_round_trip(self):
        import base64
        import hashlib
        self.jobs = d.orders()

        def author(user="nnzphy"):
            return {"login": user}

        comments = []
        issues = [{"title": "[XMU XML] B001", "number": 1, "comments": 1},
                  {"title": "[XMU SI] SI-PILOT", "number": 2, "comments": 0}]
        pull = {"user": author(), "draft": False, "base": {"ref": "main"}, "merged_at": None}
        api = {"issues": issues, "issues/1/comments": comments, "pulls/3": pull, "pulls/3/files": []}

        def board():
            with patch.object(d, "github", side_effect=lambda p: api[p.split("?")[0]]):
                return [r["state"] for r in d.board(self.jobs)]

        self.assertEqual(board(), ["READY", "WAIT", "READY"])
        comments.append({"id": 40, "user": author(), "body": "XMU XML-02 START"})
        self.assertEqual(board(), ["READY", "WAIT", "READY"])
        comments.clear()
        issues.append({"title": "[XMU XML] B001", "number": 4, "comments": 0})
        self.assertEqual(board(), ["HOLD", "HOLD", "READY"])
        issues.pop()
        self.article(2)
        (self.private / "outcomes.csv").write_text("paper_id,status\n" + "".join(
            t["paper_id"] + ",no_access\n" for t in self.tasks[:2]), encoding="utf-8")
        h.make(BATCH, self.private)
        d.verify(self.jobs["XML-01"], BATCH)
        files = {}
        for path in h.paths(BATCH):
            raw = files[path] = path.read_bytes()
            sha = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
            api["git/blobs/" + sha] = {"content": base64.b64encode(raw).decode(), "size": len(raw),
                                       "encoding": "base64"}
            api["pulls/3/files"].append({"filename": d.ROOT + path.relative_to(self.site).as_posix(),
                                          "sha": sha, "status": "added"})
            path.unlink()
        comments.append({"body": "XMU XML-01 CHECKED #3", "user": author()})
        self.assertEqual(board(), ["REVIEW", "WAIT", "READY"])
        issues.append({"number": 3, "title": "receipt", "pull_request": {}})
        comments.clear()
        self.assertEqual(board(), ["REVIEW", "WAIT", "READY"])
        comments.append({"body": "XMU XML-01 SENT #3", "user": author()})
        self.assertEqual(board(), ["SENT", "WAIT", "READY"])
        comments[0]["body"] = "XMU XML-01 CHECKED #3"
        second = api["pulls/3/files"].pop()
        self.assertEqual(board(), ["REVIEW", "WAIT", "READY"])
        api["pulls/3/files"].append(second)
        pull["draft"] = True
        self.assertEqual(board(), ["REVIEW", "WAIT", "READY"])
        pull["draft"] = False
        self.assertEqual(board(), ["CHECKED", "READY", "READY"])
        issues.pop()
        for path, raw in files.items():
            path.write_bytes(raw)
        self.assertEqual(board(), ["REVIEW", "WAIT", "READY"])
        pull["merged_at"] = "2026-12-12T00:00:00Z"
        comments.append({"body": "XMU XML-01 ACCEPTED #3", "user": author("Hazard-cn")})
        self.assertEqual(board(), ["ACCEPTED", "READY", "READY"])
        api["pulls/3/files"][0]["sha"] = "a" * 40
        self.assertEqual(board(), ["REVIEW", "WAIT", "READY"])

    def article(self, index=0, body=GRID, doi=None):
        task = self.tasks[index]
        path = self.private / (task["paper_id"] + ".xml")
        path.write_text(f"""<article><front><article-meta>
            <article-id pub-id-type="doi">{doi or task['doi']}</article-id>
            <title-group><article-title>Test article</article-title></title-group>
            </article-meta></front><body><p>Study paragraph</p>{body}</body></article>""", encoding="utf8")
        return path

    @unittest.skipUnless(h.ready(), "v2 source pending")
    def test_end_to_end(self):
        self.article()
        self.article(1, IMAGE)
        self.article(2, "")
        self.article(3, GRID + IMAGE)
        (self.private / "outcomes.csv").write_text(
            "paper_id,status\n" + self.tasks[4]["paper_id"] + ",no_access\n", encoding="utf8")
        (self.private / "private.env").write_text("ignored", encoding="utf8")
        h.make(BATCH, self.private)
        checked = h.check(BATCH)
        files, tables, _ = checked
        self.assertEqual(len(files), 4)
        self.assertCountEqual([r["status"] for r in tables], ["structured", "unstructured", "no_tables", "mixed"])
        h.pack(BATCH, self.private, checked, True)
        archive = self.private / (BATCH + ".zip")
        h.verify(archive, BATCH, checked, True)
        with zipfile.ZipFile(archive) as z:
            self.assertIn(f"tables/{self.pid}/review.html", z.namelist())
            self.assertIn(self.pid + ".xml", z.namelist())
            self.assertFalse({"outcomes.csv", "private.env"}.intersection(z.namelist()))
        with self.assertRaises(ValueError):
            h.make(BATCH, self.private)
        with self.assertRaises(ValueError):
            h.pack(BATCH, self.private, checked, True)
        with zipfile.ZipFile(archive, "a") as z:
            z.writestr("extra.xml", "")
        with self.assertRaises(ValueError):
            h.verify(archive, BATCH, checked, True)

    @unittest.skipUnless(h.ready(), "v2 source pending")
    def test_xml_only_and_pdf_fallback(self):
        self.article()
        (self.private / "pdf").mkdir()
        (self.private / "pdf" / (self.pid + ".pdf")).write_bytes(b"invalid")
        h.make(BATCH, self.private)
        checked = h.check(BATCH)
        self.assertEqual(checked[1][0]["pdf_status"], "error")
        h.pack(BATCH, self.private, checked, False)
        with zipfile.ZipFile(self.private / (BATCH + ".zip")) as z:
            self.assertCountEqual(z.namelist(), [self.pid + ".xml", BATCH + ".csv", "tables/" + BATCH + ".csv"])

    def test_pending_then_convert(self):
        self.article()
        with patch("handoff.ready", return_value=False):
            h.make(BATCH, self.private)
            checked = h.check(BATCH)
            self.assertEqual(checked[1], [])
            with self.assertRaises(ValueError):
                h.pack(BATCH, self.private, checked, True)
            h.pack(BATCH, self.private, checked, False)
            with self.assertRaises(ValueError):
                h.convert(BATCH, self.private)
        if h.ready():
            h.convert(BATCH, self.private)
            self.assertEqual(h.check(BATCH)[1][0]["status"], "structured")

    def test_reject_wrong_doi_and_bad_attempt(self):
        self.article(doi="10.1234/not.this.doi")
        with self.assertRaises(ValueError):
            h.make(BATCH, self.private)
        for name in ("../" + BATCH, "B001-2026-02-31-01", "SI001-2026-12-11-00"):
            with self.assertRaises(ValueError):
                h.attempt(name)

    def test_declined_and_deferred(self):
        (self.private / "outcomes.csv").write_text(
            f"paper_id,status\n{self.pid},local_only\n", encoding="utf8")
        h.make(BATCH, self.private)
        checked = h.check(BATCH)
        h.pack(BATCH, self.private, checked, False)
        self.assertFalse(list(self.private.glob("*.zip")))
        self.assertFalse(h.paths(BATCH)[1].exists())
        out = io.StringIO()
        with redirect_stdout(out):
            h.todo("B001", 1)
        self.assertNotIn(self.pid, out.getvalue())
        self.assertIn(self.tasks[1]["paper_id"], out.getvalue())

    @unittest.skipUnless(h.ready(), "v2 source pending")
    def test_changed_article_or_table_blocks_pack(self):
        path = self.article()
        h.make(BATCH, self.private)
        checked = h.check(BATCH)
        (self.private / "tables" / self.pid / "values.csv").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            h.pack(BATCH, self.private, checked, True)
        path.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            h.pack(BATCH, self.private, checked, False)
        self.assertFalse(list(self.private.glob("*.zip")))

    @unittest.skipUnless(h.ready(), "v2 source pending")
    def test_no_missing_or_forged_conversion_rows(self):
        self.article()
        h.make(BATCH, self.private)
        files, tables, _ = h.check(BATCH)
        for changed in ([], tables * 2, [tables[0] | {"source_sha256": "a" * 64}],
                        [tables[0] | {"tables": "66"}], [tables[0] | {"pdf_located": "1"}]):
            with self.assertRaises(ValueError):
                h.validate_tables(changed, list(files.values()))

    @unittest.skipUnless(h.ready(), "v2 source pending")
    def test_failed_conversion_is_explicit(self):
        self.article()
        with patch("field_extract.xml_bundle.build_bundle", side_effect=ValueError("private detail")):
            h.make(BATCH, self.private)
        checked = h.check(BATCH)
        self.assertEqual(checked[1][0]["status"], "failed")
        self.assertNotIn("private detail", str(checked))
        h.pack(BATCH, self.private, checked, True)
        with zipfile.ZipFile(self.private / (BATCH + ".zip")) as z:
            self.assertNotIn("tables/errors.json", z.namelist())

    def test_manifest_packaging_with_synthetic_bundle(self):
        """Exercise the receipt/ZIP interface in isolation, even before v2 is installed."""
        source = self.article()
        with patch("handoff.ready", return_value=False):
            h.make(BATCH, self.private)
        files, _, _ = h.check(BATCH)
        row = files[source.name]
        folder = self.private / "tables" / self.pid
        folder.mkdir(parents=True)
        data = dict(bundle_version=2, source_name=source.name, source_sha256=row["sha256"],
                    table_count=2, table_status={"structured": 1, "image_only": 1},
                    paragraph_count=1, review_entries=1, raw_cells=4, value_export={"values": 2},
                    pdf={"identity": {"status": "verified"}, "table_status": {"located": 1, "excluded": 1}},
                    output_sha256={})
        for name in h.OUTPUTS | {"pdf_locations.json"}:
            raw = ("test " + name).encode()
            (folder / name).write_bytes(raw)
            data["output_sha256"][name] = h.digest(raw)
        manifest = json.dumps(data).encode()
        (folder / "manifest.json").write_bytes(manifest)
        record = h.summary(row, manifest)
        self.assertEqual((record["status"], record["pdf_located"]), ("mixed", "1"))
        h.write_csv(h.paths(BATCH)[1], h.FIELDS, [record])
        checked = h.check(BATCH)
        with self.assertRaises(ValueError):
            h.validate_tables([record | {"values": "999"}], [row])
        with self.assertRaises(ValueError):
            h.validate_tables([record | {"source_sha256": "0" * 64}], [row])
        bad = folder / "values.csv"
        bad.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            h.pack(BATCH, self.private, checked, True)
        bad.write_bytes(b"test values.csv")
        (folder / "not-for-zip.txt").write_bytes(b"ignored")
        h.pack(BATCH, self.private, checked, True)
        archive = self.private / (BATCH + ".zip")
        h.verify(archive, BATCH, checked, True)
        h.pack(BATCH, self.private, checked, False, tables_only=True)
        extra = self.private / (BATCH + "-tables.zip")
        h.verify(extra, BATCH, checked, False, tables_only=True)
        with zipfile.ZipFile(extra) as z:
            self.assertNotIn(source.name, z.namelist())
            self.assertIn("tables/" + self.pid + "/manifest.json", z.namelist())
        with zipfile.ZipFile(archive) as z:
            self.assertFalse(any("not-for-zip" in k for k in z.namelist()))
        with zipfile.ZipFile(archive, "a") as z:
            z.writestr("extra.xml", "")
        with self.assertRaises(ValueError):
            h.verify(archive, BATCH, checked, True)

    def test_si_retries_and_colliding_filenames(self):
        task = next(iter(h.queue("SI001").values()))
        pid = task["paper_id"]
        private = h.PRIVATE / SI_NAME
        rows = []
        for ref in ("mmc1", "mmc2"):
            (private / pid / ref).mkdir(parents=True)
            (private / pid / ref / "data.csv").write_text(ref, encoding="utf8")
            rows.append(dict.fromkeys(h.SI, "") | dict(paper_id=pid, doi=task["doi"], catalog_http="200",
                object_http="200", status="downloaded", route="elsevier_api", object_ref=ref, filename="data.csv"))
        rows.append(dict.fromkeys(h.SI, "") | dict(paper_id=pid, doi=task["doi"], catalog_http="200",
            object_http="429", status="retry", route="elsevier_api", object_ref="mmc3"))
        h.write_csv(private / "receipt.csv", h.SI, rows)
        h.make(SI_NAME, private)
        checked = h.check(SI_NAME)
        self.assertEqual(len(checked[0]), 2)
        out = io.StringIO()
        with redirect_stdout(out):
            h.todo("SI001", 1)
        self.assertIn("retry", out.getvalue())
        h.pack(SI_NAME, private, checked, False)
        h.verify(private / (SI_NAME + ".zip"), SI_NAME, checked, False)

    def test_installer_limits_files(self):
        import install_v2
        archive = self.private / "test.zip"
        dest = self.private / "fresh"
        dest.mkdir()
        self.assertEqual(len(set(install_v2.FILES)), 25)
        with zipfile.ZipFile(archive, "x") as z:
            for name in install_v2.FILES:
                z.writestr(name, "SAMPLE = 1\n")
            z.writestr("data/paper.xml", "<article/>")
            z.writestr("field_extract/other.py", "private = 1")
        with self.assertRaises(ValueError):
            install_v2.install(archive, dest)
        with patch.object(install_v2, "ARCHIVE", h.digest(archive.read_bytes())):
            self.assertEqual(install_v2.install(archive, dest), install_v2.FILES)
            self.assertEqual(install_v2.install(archive, dest), [])
            self.assertFalse((dest / "data").exists())
            self.assertFalse((dest / "field_extract/other.py").exists())
            (dest / install_v2.FILES[0]).write_bytes(b"preserve")
            with self.assertRaises(FileExistsError):
                install_v2.install(archive, dest)

    def test_si_and_pilot(self):
        with (self.site / "si/receipt-template.csv").open(encoding="utf-8-sig") as f:
            self.assertEqual(next(csv.reader(f)), h.SI)
        task = next(iter(h.queue("SI001").values()))
        pid = task["paper_id"]
        private = h.PRIVATE / SI_NAME
        (private / pid).mkdir(parents=True)
        (private / pid / "data.csv").write_bytes(b"column\n10\n")
        row = dict.fromkeys(h.SI, "") | dict(paper_id=pid, doi=task["doi"], catalog_http="200",
                   object_http="200", status="downloaded", route="elsevier_api", filename="data.csv")
        h.write_csv(private / "receipt.csv", h.SI, [row])
        h.make(SI_NAME, private)
        checked = h.check(SI_NAME)
        h.pack(SI_NAME, private, checked, False)
        with zipfile.ZipFile(private / (SI_NAME + ".zip")) as z:
            self.assertCountEqual(z.namelist(), [SI_NAME + ".csv", pid + "/data.csv"])
        pilot = row | dict(paper_id=h.PILOT, doi=h.PILOT_DOI, filename="mmc1.xlsx", status="pilot_match",
                           bytes="165872", sha256=h.PILOT_HASH)
        self.assertEqual(h.si_files([pilot], "SI-PILOT"), {})
        with self.assertRaises(ValueError):
            h.si_files([pilot | {"sha256": "0" * 64}], "SI-PILOT")
        for bad in ({"filename": "../data.csv"}, {"object_ref": "https://example.org"},
                    {"status": "no_access"}, {"object_http": "403"}, {"doi": "10.1234/wrong"}):
            with self.assertRaises(ValueError):
                h.si_files([row | bad], "SI001", private)


class PublishedDispatch(unittest.TestCase):
    def test_parallel_work_only_for_eligible_batches(self):
        xml = dict(issue="6", batch="B009", action="series")
        si = dict(issue="7", batch="SI001", action="series")
        polling = {"claim_poll_seconds": 180, "check_after_receipt": True}
        for state in ("READY", "START"):
            self.assertEqual(d.execution_options(xml, state),
                             {**polling, "target_download_workers": 8, "shared_min_interval_seconds": 0.505})
        for state in ("SENT", "CHECKED", "ACCEPTED"):
            self.assertEqual(d.execution_options(xml, state), {})
        for state in ("READY", "START", "SENT", "CHECKED", "ACCEPTED"):
            expected = {"public_si_search": ["article_page", "author_page", "external_database"]}
            if state in {"READY", "START"}:
                expected.update(polling)
            self.assertEqual(d.execution_options(si, state), expected)
        for state in ("WAIT", "HOLD", "BLOCKED", "REVIEW"):
            for job in (xml, si):
                self.assertEqual(d.execution_options(job, state), {})
        for job in (dict(xml, action="hold"), dict(si, action="probe"), dict(si, issue="2"),
                    dict(issue="5", batch="AUTH", action="entitlement")):
            self.assertEqual(d.execution_options(job, "READY"), {})

    def test_watch_separates_claims_from_existing_work(self):
        row = dict(issue=6, action="series", state="READY", covered=0, total=50)
        active = dict(row, issue=7, state="START")
        partial = dict(row, state="SENT", covered=20)
        blocked = dict(row, state="BLOCKED")
        other = dict(row, state="WAIT")
        rounds = [[row, active, other, dict(row, issue=1)], [partial], [blocked, dict(partial, covered=50)]]
        out = io.StringIO()
        with (patch.object(d, "current") as check, patch.object(d, "board", side_effect=rounds),
              patch.object(d.time, "monotonic", side_effect=[0, 12, 180, 191, 360]),
              patch.object(d.time, "sleep") as sleep, redirect_stdout(out)):
            d.watch({})
        self.assertEqual(check.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [168, 169])
        first, second, last = map(json.loads, out.getvalue().splitlines())
        self.assertEqual(first["claim_poll_seconds"], 180)
        self.assertEqual(first["ready"], [row])
        self.assertEqual(first["active"], [active])
        self.assertEqual(second["partial"], [partial])
        self.assertEqual(second["ready"], [])
        self.assertEqual(last["ready"], [])
        self.assertEqual(last["stopped"], [blocked])

    def test_failed_check_never_emits_partial_snapshot(self):
        def broken(jobs):
            yield dict(issue=6, action="series", state="READY")
            raise ValueError("Incomplete board")
        out = io.StringIO()
        with (patch.object(d, "current"), patch.object(d, "board", broken), redirect_stdout(out),
              self.assertRaisesRegex(ValueError, "Incomplete board")):
            d.watch({})
        self.assertEqual(out.getvalue(), "")

    def test_checked_in_orders_parse(self):
        self.assertIsInstance(d.orders(), dict)


if __name__ == "__main__":
    unittest.main()
