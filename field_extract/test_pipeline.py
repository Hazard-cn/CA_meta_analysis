"""No-network regression checks for source identity, cost controls and restart behavior."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime,timezone
from pathlib import Path
from unittest.mock import patch

from . import provider
from .digitize import convert
from .export import CORE,bind,dictionary_id,resolve_table_row,validate
from .library import revise
from .supplements import source_units


class SourceTests(unittest.TestCase):
    def test_cell_sign_and_dispersion(self):
        v=["a","label","row","col",1,1,3,0.2,"3"]
        _,reasons=bind({"page":1},v,{"kind":"table"},{"page":1,"grid":[["−3 ± 0.3"]]},[""])
        self.assertIn("mean_not_in_cited_cell",reasons)
        self.assertIn("error_not_bound_to_cited_cell",reasons)

    def test_resolve_row_requires_unique_label_and_column(self):
        grid={"grid":[["class","Treatment"],["fine","4.2 a"],["coarse","4.2 a"]]}
        v=["x","Treatment","fine","Treatment",3,2,4.2,None,"4.2 a"]
        self.assertEqual(resolve_table_row(v,grid)[4],2)
        grid["grid"].append(["fine","4.2 a"])
        self.assertEqual(resolve_table_row(v,grid)[4],3)

    def test_supplement_coordinates_and_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/"sample.csv";f.write_text("Group,Carbon\nNT,3.2\nCT,2.1\n")
            record=dict(path=str(f),sha=hashlib.sha256(f.read_bytes()).hexdigest())
            units,issues=source_units(record)
            tab=next(iter(units.values()))
            self.assertEqual(issues,[])
            self.assertEqual(tab["grid"][1],["NT","3.2"])
            source=dict(kind="table");v=["NT","NT","NT","Carbon",2,2,3.2,None,"3.2"]
            self.assertEqual(bind({"page":1},v,source,tab,[""])[1],[])
            f.write_text("other")
            self.assertFalse(source_units(record)[0])

    def test_outcome_definitions(self):
        for dom,metric,code in [("SOC","organic C concentration","SC01"),("SOC","sequestration rate","SC03"),
            ("Yield","above-ground biomass","FP03"),("WUE","initial WUE (regression intercept)",""),
            ("MBC","microbial biomass carbon relative to total soil C",""),("SWC","cumulative infiltration","")]:
            with self.subTest(metric=metric):self.assertEqual(dictionary_id(dom,metric),code)

    def test_figure_coordinates(self):
        panel=dict(calibration=[[100,0],[900,4]],axis="x",series=[dict(arm="NT",legend="open circle",points=[["0–5cm",None,300,340]])])
        point=convert(panel)[0]
        self.assertEqual(point["mean"],1)
        self.assertAlmostEqual(point["error"],.2)
        panel["calibration"]=[[100,0],[100,5]]
        with self.assertRaises(ValueError):convert(panel)

    def test_foreign_key_validation(self):
        rows={k:[] for k in (*CORE,"pair_candidates")}
        rows["experiments"]=[dict(paper_id="unknown",experiment_id="E")]
        with self.assertRaises(ValueError):validate(rows)

    def test_revision_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/"source.json"
            revise(f,{"a":1});revise(f,{"a":2});revise(f,{"a":2})
            self.assertEqual([json.loads(p.read_text()) for p in (f.parent/"history/source").glob("*.json")],[{"a":1}])


class CostTests(unittest.TestCase):
    def test_off_peak(self):
        # UTC times on a Wednesday, checked against the Beijing weekday windows.
        def when(hour):return datetime(2026,12,9,hour,tzinfo=timezone.utc)
        self.assertFalse(provider.off_peak(when(2)))
        self.assertTrue(provider.off_peak(when(4)))
        self.assertFalse(provider.off_peak(when(6)))
        self.assertTrue(provider.off_peak(when(10)))

    def test_cap_and_offline_replay(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(provider,"LEDGER",Path(tmp)/"ledger.db"),patch.object(
                provider,"key_value",return_value="test-only"),patch.object(provider,"off_peak",return_value=True),patch.object(
                provider.requests,"post") as dispatch:
            with self.assertRaises(RuntimeError):provider.complete("p","s","prompt","input",100,0)
            dispatch.assert_not_called()
            reply=dispatch.return_value;reply.status_code=200
            reply.json.return_value={"id":"r","usage":{"prompt_tokens":10,"completion_tokens":3},
                                     "choices":[{"finish_reason":"stop","message":{"content":"{\"a\":1}"}}]}
            self.assertEqual(provider.complete("p","s","prompt","input",100,1),{"a":1})
            with patch.object(provider,"off_peak",return_value=False):
                self.assertEqual(provider.complete("p","s","prompt","input",100,0),{"a":1})
            dispatch.assert_called_once()
            with closing(sqlite3.connect(provider.LEDGER)) as db:
                self.assertEqual(db.execute("SELECT state,spent FROM calls").fetchall(),[("done",22)])


if __name__=="__main__":unittest.main()
