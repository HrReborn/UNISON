from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "demo"))
import database
from part_review import reviewed_parts


class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Keep all generated quotes and task files in a disposable database.
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        for override in [patch.object(database, "DB_PATH", str(Path(cls.tmp.name) / "review.db")),
                         patch.object(database, "get_persistent_data_dir", return_value=cls.tmp.name)]:
            override.start()
            cls.addClassCleanup(override.stop)
        import app
        cls.api = app
        database.init_db()

    def setUp(self):
        self.part = dict(id="test", name="板", material="Q235B", quantity=2, status="confirmed",
                         thickness=10, outer=[[0, 0], [40, 0], [40, 30], [0, 30]],
                         holes=[], weight_kg=999, cut_length_mm=1)

    def nest(self, *parts):
        return self.api.run_nesting(self.api.NestRequest(
            parts=list(parts), sheet_width=160, sheet_height=100, margin=2, spacing=2))["groups"]

    def quote(self, parts, groups):
        return self.api.api_generate_quote_from_nesting(
            self.api.GenerateQuoteFromNestingRequest(parts=parts, groups=groups))["quotation"]

    def test_reject_unconfirmed_or_uncalibrated_on_both_paths(self):
        for change in (dict(status="pending"), dict(needs_calibration=True),
                       dict(scale_label="DWG 内嵌预览识别 (配置 ODA 可获 1:1 矢量)")):
            bad = {**self.part, **change}
            with self.assertRaises(HTTPException):
                self.nest(bad)
            with self.assertRaises(HTTPException):
                self.quote([bad], [])

    def test_confirmed_geometry_is_remeasured_for_pricing(self):
        parts = [self.part, dict(self.part, id="excluded", include_in_nesting=False, status="pending")]
        groups = self.nest(*parts)
        quote = self.quote(parts, groups)
        item, = quote["items"]
        self.assertEqual(item["quantity"], 2)
        self.assertEqual(item["unit_weight_kg"], .094)
        self.assertEqual(item["spec"], "40.0×30.0×10")
        with self.assertRaises(HTTPException):
            self.quote([dict(self.part, quantity=3)], groups)
        with self.assertRaises(HTTPException):
            self.quote([dict(self.part, thickness=11)], groups)

    def test_missing_material_price_is_not_replaced_with_mild_steel(self):
        part = dict(self.part, material="UNLISTED")
        with self.assertRaises(HTTPException) as caught:
            self.quote([part], self.nest(part))
        self.assertIn("UNLISTED", caught.exception.detail)

    def test_invalid_holes_cannot_reduce_billable_weight(self):
        hole = dict(type="circle", cx=10, cy=10, diameter=10)
        for holes in [[hole, hole], [dict(hole, cx=41)], [dict(hole, cx=5)],
                      [dict(type="polygon", points=[[15, 15], [60, 10], [20, 25]])]]:
            with self.assertRaises(ValueError):
                reviewed_parts([dict(self.part, holes=holes)])

    def test_embedded_dwg_thumbnails_stay_preview_only(self):
        drawings = list((Path(__file__).resolve().parents[1] / "图纸").glob("*.dwg"))
        self.assertEqual(len(drawings), 4)
        with patch("cad_importers.find_dwg_converter", return_value=None):
            session = self.api.load_samples_batch(self.api.LoadSamplesBatchRequest(
                filenames=[p.name for p in drawings]))
            self.assertFalse(session["parts"])
            self.assertTrue(all(f["preview_only"] for f in session["files"]))
            sid, fid = session["session_id"], session["files"][0]["file_id"]
            self.assertFalse(self.api.rotate_drawing_file(sid, fid, self.api.RotateFileRequest())["parts"])
            with self.assertRaises(HTTPException):
                self.api.extract_region_from_file(sid, fid, self.api.RegionExtractRequest(crop_bbox=[0, 0, 1, 1]))
