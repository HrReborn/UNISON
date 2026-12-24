import io
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import pymupdf
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "demo"))
from cad_importers import read_pdf_page
from pdf_extractor import extract_parts_from_pdf, PT_TO_MM
from part_review import reviewed_parts
from dxf_exporter import export_single_part_dxf
from cad_importers import extract_parts_from_dxf


class VectorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = str(Path(temp.name) / "drawing.pdf")
        self.doc = pymupdf.open()
        self.addCleanup(self.doc.close)
        self.page = self.doc.new_page(width=500, height=300)

    def test_single_number_square_is_not_two_measurements(self):
        self.page.draw_rect((50, 60, 150, 160))
        self.page.insert_text((90, 45), "200")
        self.doc.save(self.path)
        part, = extract_parts_from_pdf(self.path)["parts"]
        self.assertTrue(part["needs_calibration"])
        self.assertAlmostEqual(part["width_mm"], 100 * PT_TO_MM, places=2)

    def test_rotated_page_crop_uses_preview_coordinates(self):
        self.page.draw_rect((30, 45, 125, 85))
        self.page.draw_circle((55, 55), 3)
        self.page.draw_rect((275, 95, 350, 195))
        self.page.set_rotation(90)
        self.doc.save(self.path)
        part, = extract_parts_from_pdf(self.path, crop_bbox_norm=[.7, .05, .88, .26])["parts"]
        self.assertEqual(part["pdf_bbox"], [.7167, .06, .85, .25])
        self.assertEqual(len(part["holes"]), 1)
        self.assertAlmostEqual(part["holes"][0]["cx"], 30 * PT_TO_MM, places=2)
        self.assertFalse(extract_parts_from_pdf(self.path, crop_bbox_norm=[0, 0, .76, .24])["parts"])

    def test_open_vector_is_not_reinterpreted_as_raster(self):
        self.page.draw_polyline([(50, 50), (100, 50), (100, 150), (50, 150)], closePath=False)
        self.doc.save(self.path)
        with patch("cad_importers.extract_parts_from_image_bytes") as fallback:
            self.assertEqual(read_pdf_page(self.path, "open.pdf", 0)[0]["parts"], [])
            fallback.assert_not_called()

    def test_scanned_pdf_can_still_fall_back(self):
        img = Image.new("L", (500, 300), 255)
        ImageDraw.Draw(img).rectangle((45, 40, 310, 200), outline=0, width=3)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        self.page.insert_image(self.page.rect, stream=buf.getvalue())
        self.doc.save(self.path)
        part, = read_pdf_page(self.path, "scan.pdf", 0)[0]["parts"]
        self.assertTrue(part["needs_calibration"])

    def test_thin_ring_and_crossing_leader(self):
        for r in (100, 98):
            self.page.draw_circle((130, 140), r)
        self.page.draw_line((20, 140), (260, 140))
        self.doc.save(self.path)
        part, = extract_parts_from_pdf(self.path)["parts"]
        hole, = part["holes"]
        self.assertAlmostEqual(hole["diameter"], 196 * PT_TO_MM, delta=.03)


class DrawingSamples(unittest.TestCase):
    """Real plotted drawings. This suite exercises the installed CPU OCR models."""
    def sample(self, prefix, **kwargs):
        path, = (ROOT / "图纸").glob(prefix + "*.pdf")
        return extract_parts_from_pdf(str(path), **kwargs)["parts"]

    def test_two_parts_with_independent_callouts(self):
        large, small = self.sample("12mm")
        for p, height, qty, holes in [(large, 454, 556, 4), (small, 90, 750, 2)]:
            self.assertEqual((p["quantity"], p["material"], p["thickness"]), (qty, "Q345R", 12))
            self.assertAlmostEqual(p["width_mm"], 50, delta=.12)
            self.assertAlmostEqual(p["height_mm"], height, delta=.12)
            self.assertEqual(len(p["holes"]), holes)
            for h in p["holes"]:
                self.assertAlmostEqual(h["diameter"], 14, delta=.1)
                self.assertAlmostEqual(h["cx"], 25, delta=.1)

    def test_arc_profile_does_not_absorb_dimension_extensions_or_title_cell(self):
        for angle in [0, 90, 180, 270]:
            p, = self.sample("厚25", rotation=angle)
            self.assertFalse(p["needs_calibration"])
            self.assertAlmostEqual(p["net_area_mm2"], 28643, delta=15)
            self.assertAlmostEqual(p["cut_length_mm"], 1290, delta=1)
            self.assertAlmostEqual(p["width_mm"], 569.9 if angle % 180 else 153.7, delta=.15)
            self.assertEqual((p["material"], p["quantity"], len(p["holes"])), ("Q355NB", 16, 0))

    def test_no_ocr_preserves_geometry_but_requires_calibration(self):
        with patch("pdf_extractor.drawing_labels", return_value=[]):
            p, = self.sample("厚25")
        self.assertTrue(p["needs_calibration"])
        self.assertTrue(p["review_reasons"])
        self.assertGreater(len(p["outer"]), 75)

    def test_diameter_label_is_not_a_hole(self):
        p, = self.sample("厚55")
        self.assertEqual((p["material"], p["quantity"], p["thickness"]), ("Q355D", 32, 55))
        self.assertAlmostEqual(p["width_mm"], 236, delta=.1)
        self.assertAlmostEqual(p["height_mm"], 354, delta=.1)
        hole, = p["holes"]
        self.assertAlmostEqual(hole["diameter"], 144, delta=.1)
        self.assertAlmostEqual(p["weight_kg"], 29.05, delta=.02)

    def test_tooth_profile_bolt_pattern_and_dxf_roundtrip(self):
        p, = self.sample("定子")
        self.assertAlmostEqual(p["width_mm"], 682, delta=.1)
        self.assertEqual(p["thickness"], 15)
        self.assertEqual(sum(h["type"] == "circle" for h in p["holes"]), 8)
        bore, = [h for h in p["holes"] if h["type"] != "circle"]
        radii = [math.hypot(x - 341, y - 341) for x, y in bore["points"]]
        self.assertEqual(sum(a < 260 <= b for a, b in zip(radii, radii[1:] + radii[:1])), 60)
        reviewed_parts([dict(p, status="confirmed")])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ring.dxf"
            path.write_bytes(export_single_part_dxf(p))
            reread, = extract_parts_from_dxf(str(path))[0]["parts"]
            self.assertEqual(len(reread["holes"]), 9)
            self.assertAlmostEqual(reread["net_area_mm2"], p["net_area_mm2"], delta=1)

    def test_projection_set_keeps_one_front_view(self):
        p, = self.sample("轮臂")
        self.assertEqual((p["width_mm"], p["height_mm"], p["thickness"]), (97, 244, 60))
        self.assertEqual((len(p["outer"]), len(p["holes"]), p["quantity"]), (8, 0, 2))
        self.assertEqual(p["net_area_mm2"], 97 * 194 + 67 * 50)
