"""Synthetic Cartesian regressions; project PDFs and extraction CSVs are never edited."""
import copy
import csv
import hashlib
import json
import os
from pathlib import Path
import sys
import struct
import tempfile
import unittest
import zlib

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import digitize_xy_points as xy


def panel(pid="P1", direction="increasing", axis="x", scale="linear"):
    coords = [(10, 20, 0), (90, 20, 80), (10, 90, 0)] if axis == "x" else [(20, 10, 0), (20, 90, 80), (90, 10, 0)]
    if direction == "decreasing":
        coords = [(x, y, 80-v) for x, y, v in coords]
    if scale == "log":
        coords = [(x, y, 10**(v/40)) for x, y, v in coords]
    return dict(panel_id=pid, image="panels/source.png", sha256="1"*64, width=110, height=110,
                source_pdf_page=2, table_figure_id="Fig1."+pid, crop="not_applicable_soil", outcome="soil organic carbon concentration",
                coordinate_system="cartesian", value_axis=axis, axis_direction=direction, axis_scale=scale,
                anchors=[dict(x=x, y=y, value=v) for x, y, v in coords], pixel_error=1,
                axis_unit_raw="g kg-1", output_unit="g kg-1", unit_status="confirmed", unit_factor=1,
                unit_kind="absolute", output_unit_kind="absolute", unit_evidence="Axis label and caption explicitly g C/kg dry soil.",
                legend=[dict(series_id="NT", source_label="No tillage", visual_mapping="solid circle")],
                contexts=[dict(context_id="soil_2015", definition="Field soil sampled in 2015; fixed-depth concentration, not stock", positions=[dict(position_id="depth0_10", definition="0 to 10 cm soil layer")])],
                expected_point_ids=[pid+"-NT-top"])


def point(pid="P1", reader="reader1", mean=50, upper=60, lower=None, axis="x", kind="SD"):
    row = dict.fromkeys(xy.POINT_FIELDS, "")
    row.update(point_id=pid+"-NT-top", panel_id=pid, series_id="NT", context_id="soil_2015", position_id="depth0_10", reader_id=reader,
               mean_status="readable", uncertainty_status="readable", uncertainty_type=kind)
    for name, value in [("mean", mean), ("upper", upper), ("lower", lower)]:
        if value is not None:
            row[name+"_"+axis] = str(value)
            row[name+"_"+("y" if axis == "x" else "x")] = "50"
    if kind == "none":
        row.update(uncertainty_status="not_reported", upper_x="", upper_y="", lower_x="", lower_y="")
    return row


def cal(p=None):
    return dict(paper_id="SYNTHETIC", source_pdf_sha256="a"*64, panels=[p or panel()])


def double(first=None, second=None, spec=None, independent=None):
    first = first or point()
    second = second or dict(first, reader_id="reader2")
    spec = spec or cal()
    return xy.compute(spec, [first], independent or copy.deepcopy(spec), [second])[0]


def synthetic_png(width=110, height=110):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind+data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\x00" + b"\xff"*(width*3))*height)) + chunk(b"IEND", b""))


class XYComputationalTests(unittest.TestCase):
    def test_horizontal_soil_profile_preserves_depth_context_without_year_key(self):
        row = double()
        self.assertEqual(row["mean_value"], "40")
        self.assertEqual(row["uncertainty_value"], "10")
        self.assertEqual(row["position_id"], "depth0_10")
        self.assertNotIn("year", row)

    def test_vertical_downward_and_upward_numeric_axes(self):
        for direction, upper in [("increasing", 60), ("decreasing", 40)]:
            with self.subTest(direction=direction):
                row = double(first=point(axis="y", upper=upper), spec=cal(panel(axis="y", direction=direction)))
                self.assertAlmostEqual(float(row["mean_value"]), 40)
                self.assertAlmostEqual(float(row["uncertainty_value"]), 10)

    def test_horizontal_decreasing_axis(self):
        row = double(first=point(upper=40), spec=cal(panel(direction="decreasing")))
        self.assertEqual(row["uncertainty_value"], "10")

    def test_log_uncertainty_uses_each_endpoint_pixel_sensitivity(self):
        p = panel(scale="log")
        r = xy.read_one(point(mean=50, upper=90), p)
        value = xy.calibration(p)
        expected_low = value(89, 49) - value(51, 51)
        expected_high = value(91, 51) - value(49, 49)
        self.assertAlmostEqual(r["uncertainty_low"], expected_low)
        self.assertAlmostEqual(r["uncertainty_high"], expected_high)
        self.assertGreater(r["uncertainty_high"]-r["uncertainty"], 4)

    def test_no_error_bars_do_not_remove_mean(self):
        r = double(first=point(kind="none"))
        self.assertEqual(r["mean_usable"], "yes")
        self.assertEqual(r["uncertainty_type"], "none")
        self.assertEqual(r["uncertainty_value"], "")
        self.assertEqual(r["uncertainty_status"], "not_reported")

    def test_unknown_error_type_keeps_mean_without_converting_cap(self):
        r = double(first=point(kind="unclear"))
        self.assertEqual(r["mean_usable"], "yes")
        self.assertEqual(r["uncertainty_usable"], "no")
        self.assertEqual(r["uncertainty_type"], "unclear")
        self.assertEqual(r["uncertainty_value"], "")
        self.assertIn("uncertainty_type_unresolved", json.loads(r["precision_flags"]))

    def test_se_and_sem_remain_the_original_types(self):
        for kind in ("SE", "SEM"):
            r = double(first=point(kind=kind))
            self.assertEqual(r["uncertainty_type"], kind)
            self.assertEqual(r["uncertainty_value"], "10")

    def test_ci_keeps_two_absolute_asymmetric_endpoints(self):
        r = double(first=point(kind="CI95_lower_upper", lower=30, upper=80))
        self.assertEqual(r["mean_value"], "40")
        self.assertEqual(r["uncertainty_value"], "20;70")
        self.assertEqual(r["uncertainty_type"], "CI95_lower_upper")

    def test_ci_requires_both_endpoints(self):
        with self.assertRaisesRegex(ValueError, "both absolute"):
            double(first=point(kind="CI95_lower_upper"))

    def test_unresolved_unit_keeps_only_axis_reading(self):
        p = panel()
        p.update(axis_unit_raw="relative value (caption ambiguous)", output_unit="", unit_status="unresolved", unit_factor="", unit_kind="unknown", output_unit_kind="unknown")
        r = double(spec=cal(p))
        self.assertEqual(r["axis_mean_value"], "40")
        self.assertEqual(r["axis_uncertainty_value"], "10")
        self.assertEqual(r["mean_value"], "")
        self.assertEqual(r["uncertainty_value"], "")
        self.assertEqual(r["mean_usable"], "no")

    def test_percent_fraction_conversion_also_scales_error(self):
        p = panel()
        p.update(axis_unit_raw="%", output_unit="fraction", unit_kind="percent", output_unit_kind="fraction", unit_factor=.01)
        r = double(spec=cal(p))
        self.assertEqual(r["mean_value"], "0.4")
        self.assertEqual(r["uncertainty_value"], "0.1")

    def test_wrong_percent_factor_is_rejected(self):
        p = panel()
        p.update(axis_unit_raw="%", output_unit="fraction", unit_kind="percent", output_unit_kind="fraction", unit_factor=100)
        with self.assertRaisesRegex(ValueError, "Percent/fraction"):
            double(spec=cal(p))

    def test_unresolved_unit_cannot_leak_output_or_conversion(self):
        p = panel()
        p["unit_status"] = "unresolved"
        with self.assertRaisesRegex(ValueError, "Unresolved unit"):
            double(spec=cal(p))

    def test_multiplot_legends_are_panel_specific(self):
        p1, p2 = panel(), panel("P2")
        p2["legend"] = [dict(series_id="NT", source_label="No nitrogen", visual_mapping="hollow triangle")]
        spec = dict(cal(), panels=[p1, p2])
        first = [point(), point("P2")]
        rows = xy.compute(spec, first, copy.deepcopy(spec), [dict(r, reader_id="reader2") for r in first])
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["mean_usable"] == "yes" for r in rows))

    def test_independent_unit_legend_context_or_source_mismatch_rejected(self):
        patches = [("output_unit", "wrong"), ("axis_unit_raw", "%"), ("outcome", "total carbon"),
                   ("crop", "soybean"), ("source_pdf_page", 3), ("sha256", "b"*64),
                   ("legend", [dict(series_id="NT", source_label="Other treatment", visual_mapping="circle")]),
                   ("contexts", [dict(context_id="soil_2015", definition="Other time", positions=[dict(position_id="depth0_10", definition="10 to 20 cm")])])]
        for key, value in patches:
            second = cal()
            second["panels"][0][key] = value
            with self.subTest(field=key), self.assertRaisesRegex(ValueError, "semantic mismatch"):
                double(independent=second)

    def test_reader_id_changes_do_not_make_same_name_independent(self):
        with self.assertRaisesRegex(ValueError, "Distinct actual"):
            double(second=point(reader=" Reader1 "))

    def test_single_read_retains_candidates_only(self):
        r = xy.compute(cal(), [point()])[0]
        self.assertEqual(r["mean_status"], "single_read")
        self.assertEqual(r["first_axis_mean"], "40")
        self.assertEqual(r["mean_value"], "")

    def test_mean_disagreement_blocks_error_acceptance(self):
        r = double(second=point(reader="reader2", mean=70, upper=80))
        self.assertEqual(r["mean_status"], "cross_read_disagree")
        self.assertEqual(r["mean_value"], "")
        self.assertEqual(r["uncertainty_value"], "")

    def test_cap_disagreement_does_not_delete_mean(self):
        r = double(second=point(reader="reader2", upper=80))
        self.assertEqual(r["mean_usable"], "yes")
        self.assertEqual(r["uncertainty_status"], "cross_read_disagree")

    def test_unreadable_known_cap_stays_known_with_blank_value(self):
        other = point(reader="reader2", upper=None)
        other["uncertainty_status"] = "below_resolution"
        r = double(second=other)
        self.assertEqual(r["uncertainty_type"], "SD")
        self.assertEqual(r["mean_usable"], "yes")
        self.assertEqual(r["uncertainty_value"], "")

    def test_identical_or_inverted_cap_never_becomes_zero_sd(self):
        for upper in (50, 40):
            with self.subTest(upper=upper), self.assertRaisesRegex(ValueError, "bracket"):
                double(first=point(upper=upper))

    def test_symmetric_error_cannot_hide_asymmetric_endpoints(self):
        with self.assertRaisesRegex(ValueError, "Asymmetric"):
            double(first=point(lower=40, upper=80))

    def test_missing_context_and_missing_visual_position_fail(self):
        for field in ("context_id", "position_id", "series_id"):
            row = point()
            row[field] = "other"
            with self.subTest(field=field), self.assertRaises(ValueError):
                double(first=row)

    def test_point_id_cannot_mask_second_read_identity_change(self):
        row = point(reader="reader2")
        row["position_id"] = "depth10_20"
        with self.assertRaisesRegex(ValueError, "identity/type"):
            double(second=row)

    def test_inventory_cannot_silently_omit_a_visible_point(self):
        p = panel()
        p["expected_point_ids"].append("P1-NT-bottom")
        with self.assertRaisesRegex(ValueError, "inventory mismatch"):
            double(spec=cal(p))

    def test_polar_categorical_and_axis_direction_mismatch_are_explicit(self):
        for field, value in [("coordinate_system", "polar"), ("coordinate_system", "perspective_3d"), ("axis_scale", "categorical"), ("axis_direction", "decreasing"), ("value_axis", "y")]:
            p = panel()
            p[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                double(spec=cal(p))

    def test_nonfinite_and_outside_pixels_are_rejected(self):
        for x in ("NaN", "inf", "-1", "110"):
            row = point()
            row["mean_x"] = x
            with self.subTest(x=x), self.assertRaises(ValueError):
                double(first=row)

    def test_collinear_anchors_are_rejected(self):
        p = panel()
        p["anchors"] = [dict(x=x, y=20, value=x) for x in (10, 50, 90)]
        with self.assertRaisesRegex(ValueError, "affine"):
            double(spec=cal(p))

    def test_cap_overlap_flags_and_pixel_bounds_not_ci(self):
        row = point(upper=52)
        row["notes"] = "[precision:cap_grid_overlap] Cap joins reference line."
        r = double(first=row)
        self.assertIn("cap_grid_overlap", json.loads(r["precision_flags"]))
        self.assertIn("uncertainty_low_pixel_precision", json.loads(r["precision_flags"]))
        self.assertEqual(r["bounds_interpretation"], xy.BOUNDS_INTERPRETATION)


class XYBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="xy-reader-", dir=os.environ.get("CA_META_TEST_TMP"))
        self.root = Path(self.temp.name)
        self.source = self.root / "input"
        self.source.mkdir()
        (self.source / "panels").mkdir()
        (self.source / "panels/source.png").write_bytes(synthetic_png())
        p = panel()
        p["sha256"] = xy.digest(self.source / p["image"])
        self.cal = cal(p)
        for name in ("calibration.json", "second.json"):
            (self.source / name).write_text(json.dumps(self.cal), encoding="utf-8")
        for name, reader in [("first.csv", "reader1"), ("second.csv", "reader2")]:
            with (self.source / name).open("w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=xy.POINT_FIELDS)
                w.writeheader()
                w.writerow(point(reader=reader))
        self.out = self.root / "bundle"

    def tearDown(self):
        if self.root.parent != Path(self.temp.name).parent:
            raise RuntimeError("Unexpected cleanup directory")
        self.temp.cleanup()

    def create(self):
        return xy.create_bundle(self.source / "calibration.json", self.source / "first.csv", self.out, self.source / "second.csv", self.source / "second.json")

    def test_bundle_roundtrip_and_readonly_validation(self):
        self.create()
        before = {str(p.relative_to(self.out)): xy.digest(p) for p in self.out.rglob("*") if p.is_file()}
        self.assertEqual(xy.validate_bundle(self.out), [])
        rows = xy.load_values(self.out)
        self.assertEqual(rows[0]["mean_value"], "40")
        self.assertEqual(before, {str(p.relative_to(self.out)): xy.digest(p) for p in self.out.rglob("*") if p.is_file()})

    def test_rehashed_numeric_tamper_still_rejected(self):
        self.create()
        values = self.out / "generic_values.csv"
        rows = xy.load_values(self.out)
        rows[0]["mean_value"] = "400"
        with values.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=xy.VALUE_FIELDS)
            w.writeheader()
            w.writerows(rows)
        manifest = xy.read_json(self.out / "bundle_manifest.json")
        for entry in manifest["files"]:
            if entry["path"] == "generic_values.csv":
                entry["sha256"] = xy.digest(values)
        (self.out / "bundle_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.assertTrue(any("reproduce" in e for e in xy.validate_bundle(self.out)))

    def test_output_existing_or_within_inputs_rejected(self):
        self.create()
        with self.assertRaises(FileExistsError):
            self.create()
        with self.assertRaises(ValueError):
            xy.create_bundle(self.source / "calibration.json", self.source / "first.csv", self.source / "inside")

    def test_changed_source_image_is_rejected_before_output(self):
        (self.source / "panels/source.png").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.create()
        self.assertFalse(self.out.exists())

    def test_reused_bundle_requires_provenance(self):
        self.create()
        manifest = xy.read_json(self.out / "bundle_manifest.json")
        manifest["provenance_status"] = "reused_verified_source_digitization"
        (self.out / "bundle_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.assertTrue(xy.validate_bundle(self.out))
        manifest.update(source_generation_id="previous", source_bundle_manifest_sha256="b"*64, requires_source_rereview=True)
        (self.out / "bundle_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.assertEqual(xy.validate_bundle(self.out), [])

    def test_malformed_manifest_is_reported_not_raised(self):
        self.create()
        (self.out / "bundle_manifest.json").write_text("[]", encoding="utf-8")
        self.assertTrue(xy.validate_bundle(self.out))

    def test_source_pdf_hash_must_remain_valid(self):
        self.create()
        manifest = xy.read_json(self.out / "bundle_manifest.json")
        manifest["source_pdf_sha256"] = "not-a-hash"
        (self.out / "bundle_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.assertTrue(any("SHA256" in e for e in xy.validate_bundle(self.out)))

    def test_actual_png_dimensions_override_declared_metadata(self):
        image = self.source / "panels/source.png"
        image.write_bytes(synthetic_png(90, 110))
        self.cal["panels"][0]["sha256"] = xy.digest(image)
        for name in ("calibration.json", "second.json"):
            (self.source / name).write_text(json.dumps(self.cal), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "actual image metadata"):
            self.create()
        self.assertFalse(self.out.exists())

    def test_png_and_jpeg_dimensions_are_read_from_headers(self):
        image = self.source / "panels/source.png"
        self.assertEqual(xy.image_dimensions(image), (110, 110))
        jpeg = self.source / "header_fixture.jpg"
        # Minimal marker metadata fixture; not claimed to be a decoded photograph.
        jpeg.write_bytes(b"\xff\xd8\xff\xc0\x00\x0b\x08\x00\x50\x00\x64\x01\x01\x11\x00\xff\xd9")
        self.assertEqual(xy.image_dimensions(jpeg), (100, 80))


if __name__ == "__main__":
    unittest.main()
