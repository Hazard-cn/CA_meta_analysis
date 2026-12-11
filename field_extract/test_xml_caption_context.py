"""Isolated scope tests for XML captions and notes. No external data required."""
from copy import deepcopy
import unittest

from field_extract.xml_caption_context import caption_context


def sample(caption="", headers=(), linked=(), notes=(), kind="plus_minus", **overrides):
    table = {"table_id": "t1", "caption": caption,
             "notes": [{"id": "", "kind": "legend", "text": text} for text in notes]}
    value = {"role": "data", "field_purpose": "unclassified_data", "value": {"kind": kind},
             "axis_paths": {"column": [{"id": f"h{i}", "text": h} for i, h in enumerate(headers)]},
             "footnotes": [{"reference": f"n{i}", "targets": [{"text": text}]} for i, text in enumerate(linked)]}
    value.update(overrides)
    original = deepcopy((table, value))
    result = caption_context({"table": table}, value)
    assert original == (table, value)
    return result


class TestCaptionContext(unittest.TestCase):
    def test_caption_chemistry_and_local_period(self):
        c = sample("Nitrate content (mg N kg dry soil−1 ± SE) in the 0–20 cm layer.",
                   ["June/July 2009", "Treatment A"])
        self.assertEqual(("mg N kg dry soil−1", "0–20 cm", "June/July 2009", "SE"),
                         tuple(c[k] for k in ("unit", "depth", "period", "error_type")))
        self.assertTrue(all(e["source_id"] and e["text"] and e["accepted"] for e in c["evidence"]))

    def test_mixed_units_require_matching_groups(self):
        caption = "Total carbon and nitrogen (t ha−1) and potential denitrification (μg N g−1 h−1) ± SE."
        self.assertEqual("t ha−1", sample(caption, ["Total nitrogen"])["unit"])
        self.assertEqual("μg N g−1 h−1", sample(caption, ["Potential denitrification"])["unit"])
        self.assertIsNone(sample(caption, ["Site 1"])["unit"])
        self.assertIsNone(sample(caption, ["Total nitrogen (kg ha−1)"])["unit"])

    def test_direct_header_conflicts_with_caption(self):
        c = sample("Yield (t ha−1 ± SE) at 0–20 cm depth in 2014.",
                   ["2013", "Yield (kg ha−1)", "0–10 cm", "± SD"])
        for field in ("unit", "depth", "period", "error_type"):
            self.assertIsNone(c[field])
            self.assertIn(f"context_{field}_conflict", c["flags"])

    def test_error_type_needs_explicit_matching_notation(self):
        self.assertIsNone(sample("Mean and standard error in the sample.")["error_type"])
        self.assertIsNone(sample("Values ± SE", kind="scalar")["error_type"])
        self.assertIsNone(sample("Means ± SD for soil and ± SE for grain")["error_type"])
        self.assertIsNone(sample("The values in parentheses are standard errors.")["error_type"])
        c = sample(kind="parenthesized", notes=["The values in parentheses are standard errors."])
        self.assertEqual("SE", c["error_type"])
        self.assertEqual("SD", sample(notes=["Values are means ± standard deviation."])["error_type"])
        self.assertIsNone(sample("Means ± SD", linked=["Values are means ± SE."])["error_type"])

    def test_linked_note_does_not_spread_between_columns(self):
        c = sample("Soil measurements", ["Soil C stock (t ha−1)"],
                   ["a At 0–40 cm depth, recalculated according to Smith et al. (2014)."])
        self.assertEqual("0–40 cm", c["depth"])
        self.assertIsNone(c["period"])
        table = {"caption": "Soil", "notes": [{"id": "n", "kind": "table-footnote",
                                             "text": "a At 0–40 cm depth. Means ± SD."}]}
        v = {"value": {"kind": "plus_minus"}}
        self.assertIsNone(caption_context({"table": table}, v)["depth"])
        v["footnotes"] = [{"reference": "n", "targets": table["notes"] * 2}]
        result = caption_context({"table": table}, v)
        self.assertIsNone(result["error_type"])
        self.assertIn("context_unresolved_note_reference", result["flags"])

    def test_specific_exception_in_linked_note(self):
        note = "b At 0–25 cm soil layer; particle fractions shown as percentages; tunnels at 25 cm depth."
        a = sample("Soil properties (±SE when available)", ["Porosity (m3 100 m−3)"], [note])
        self.assertEqual("0–25 cm", a["depth"])
        self.assertEqual("m3 100 m−3", a["unit"])
        self.assertEqual("25 cm", sample(headers=["Tunnels"], linked=[note])["depth"])
        self.assertEqual("%", sample(headers=["Particle fractions", "Clay (<2 μm)"], linked=[note])["unit"])

    def test_mixed_depth_and_temperature(self):
        caption = "Water contents (VWC) at 0–6 cm depth, soil temperature at 5 cm depth, and gas flux."
        self.assertEqual("0–6 cm", sample(caption, ["VWC", "(%)"])["depth"])
        self.assertEqual("5 cm", sample(caption, ["Temperature", "(°C)"])["depth"])
        self.assertIsNone(sample(caption, ["Gas flux"])["depth"])

    def test_no_fabricated_year_or_standard_error(self):
        c = sample("Seasonal rate (kg ha−1 yr−1).", ["Year 2"])
        self.assertEqual("Year 2", c["period"])
        self.assertIsNone(c["error_type"])
        c = sample("Depth, 0-15 cm depth", ["SOC (%)"], notes=["NS = non-significant."])
        self.assertEqual("0-15 cm", c["depth"])
        self.assertIsNone(c["error_type"])

    def test_particle_size_and_test_statistics_are_not_results_units(self):
        self.assertIsNone(sample(headers=["Aggregate size (mm)", "<2.50"])["unit"])
        self.assertIsNone(sample("Correlation coefficients", ["Soil C (%)"])["unit"])
        self.assertIsNone(sample("Means ± SE", ["CV (± %)"])["error_type"])
        self.assertIsNone(sample("Means ± SE", field_purpose="descriptor")["error_type"])

    def test_source_mismatch_and_repeated_year(self):
        with self.assertRaises(ValueError):
            sample(table_id="wrong")
        cols = [{"id": str(i), "text": text, "column_headers": [{"text": "Treatment"}]}
                for i, text in enumerate(["2008", "2008–09"])]
        c = sample(headers=["Yield (kg ha−1)"], axis_paths={"row": [cols[0]]},
                   row_contexts=[{"cells": cols}])
        self.assertIsNone(c["period"])
        cols[1]["col_end"] = 3
        c = sample(axis_paths={"row": [cols[1]]}, col_start=4,
                   row_contexts=[{"cells": cols, "row_headers": [cols[1]]}])
        self.assertEqual("2008–09", c["period"])

    def test_explicit_subdepth_and_particle_sizes(self):
        c = sample(headers=["Soil bulk density (g cm−3)", "5–10 cm"],
                   linked=["b At 0–20 cm soil layer; particles reported as percentages."])
        self.assertEqual("5–10 cm", c["depth"])
        self.assertEqual("g cm−3", c["unit"])
        self.assertTrue(any(e["field"] == "depth" and not e["accepted"]
                            for e in c["evidence"]))
        c = sample(headers=["Aggregate size (mm)", "0.2–2 mm"])
        self.assertIsNone(c["unit"])
        self.assertIsNone(c["depth"])

    def test_unit_in_depth_descriptor_has_two_source_cells(self):
        h = {"id": "dh", "text": "Sampling depth (cm)"}
        stub = {"id": "d1", "text": "10–20", "column_headers": [h]}
        c = sample(headers=["Clay (%)"], row_contexts=[
            {"named_descriptors": [{"name": "Depth", "cell": stub}]}])
        self.assertEqual("10–20 cm", c["depth"])
        self.assertEqual("%", c["unit"])
        e, = [x for x in c["evidence"] if x["field"] == "depth"]
        self.assertEqual(("d1", "dh"), (e["source_id"], e["header_id"]))
