"""DXF/DWG importer regression tests using small generated model spaces."""

import io
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import ezdxf
from ezdxf import units
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "demo"))
import cad_importers as cad


class DrawingImportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.doc = ezdxf.new(units=units.MM)
        self.model = self.doc.modelspace()

    def read_dxf(self, **options):
        path = self.folder / "plate.dxf"
        self.doc.saveas(path)
        return cad.extract_parts_from_dxf(str(path), **options)[0]

    def test_loose_lines_are_the_plate_not_a_frame_and_small_holes_survive(self):
        corners = [(0, 0), (100, 0), (100, 40), (0, 40)]
        for a, b in zip(corners, corners[1:] + corners[:1]):
            self.model.add_line(a, b)
        self.model.add_circle((15, 20), 1)
        self.model.add_circle((85, 20), 4)
        part, = self.read_dxf()["parts"]
        self.assertEqual((part["width_mm"], part["height_mm"]), (100, 40))
        self.assertEqual(sorted(h["diameter"] for h in part["holes"]), [2, 8])
        self.assertAlmostEqual(part["net_area_mm2"], 4000 - math.pi * 17, delta=0.05)
        self.assertAlmostEqual(part["cut_length_mm"], 280 + math.pi * 10, delta=0.05)

    def test_units_are_converted_before_contour_filtering(self):
        for unit, mm in [(units.IN, 25.4), (units.CM, 10), (units.M, 1000)]:
            with self.subTest(unit=unit):
                self.model.delete_all_entities()
                self.doc.units = unit
                self.model.add_lwpolyline([(0, 0), (2, 0), (2, 1), (0, 1)], close=True)
                self.model.add_circle((1, 0.5), 0.1)
                part, = self.read_dxf()["parts"]
                self.assertEqual((part["width_mm"], part["height_mm"]), (2 * mm, mm))
                hole, = part["holes"]
                self.assertEqual((hole["cx"], hole["cy"], hole["diameter"]), (mm, 0.5 * mm, 0.2 * mm))
                self.assertIn(units.decode(unit), part["scale_label"])

    def test_unspecified_drawing_units_require_calibration(self):
        self.doc.units = 0
        self.model.add_circle((0, 0), 10)
        part, = self.read_dxf()["parts"]
        self.assertTrue(part["needs_calibration"])
        self.assertIn("校准", part["scale_label"])
        self.assertTrue(any("单位" in s for s in part["review_reasons"]))

    def test_coincident_copies_are_deduplicated_but_a_thin_ring_is_not(self):
        for radius in [50, 49, 50, 49]:
            self.model.add_circle((0, 0), radius)
        part, = self.read_dxf()["parts"]
        hole, = part["holes"]
        self.assertEqual(hole["diameter"], 98)
        self.assertAlmostEqual(part["net_area_mm2"], 99 * math.pi, delta=0.5)

    def test_regular_octagon_is_not_changed_to_a_drilled_hole(self):
        self.model.add_circle((0, 0), 20)
        self.model.add_lwpolyline(
            [(5 * math.cos(i * math.pi / 4), 5 * math.sin(i * math.pi / 4)) for i in range(8)],
            close=True,
        )
        part, = self.read_dxf()["parts"]
        hole, = part["holes"]
        self.assertEqual(hole["type"], "polygon")
        self.assertEqual(len(hole["points"]), 8)

    def test_mirrored_insert_array_uses_world_coordinates_and_visible_layers(self):
        self.doc.linetypes.add("CENTER", pattern=[0.5, 0.25, -0.25])
        self.doc.layers.add("A", linetype="CENTER")
        self.doc.layers.add("B").off()
        self.doc.layers.add("C").freeze()
        block = self.doc.blocks.new("profile")
        block.add_lwpolyline([(0, 0), (30, 0), (30, 20), (0, 20)], close=True)
        block.add_circle((5, 8), 2)
        for layer in ("A", "B", "C"):
            block.add_circle((18, 10), 3, dxfattribs={"layer": layer})
        self.model.add_blockref(
            "profile", (0, 0), dxfattribs={"xscale": -1, "column_count": 2, "column_spacing": 50}
        )
        parts = self.read_dxf()["parts"]
        self.assertEqual(len(parts), 2)
        for part in parts:
            hole, = part["holes"]
            self.assertEqual((hole["cx"], hole["cy"], hole["diameter"]), (25, 8, 4))

    def test_clockwise_rotation_and_region_use_the_same_geometry(self):
        self.model.add_lwpolyline([(0, 0), (100, 0), (100, 40), (0, 40)], close=True)
        self.model.add_circle((15, 10), 2)
        self.model.add_circle((150, 20), 10)
        first, second = self.read_dxf(rotation=90)["parts"]
        self.assertLess(first["pdf_bbox"][3], second["pdf_bbox"][1])
        part, = self.read_dxf(rotation=90, crop_bbox_norm=first["pdf_bbox"])["parts"]
        self.assertEqual((part["width_mm"], part["height_mm"]), (40, 100))
        hole, = part["holes"]
        self.assertEqual((hole["cx"], hole["cy"]), (10, 85))

    def test_an_open_path_is_not_silently_joined(self):
        self.model.add_lwpolyline([(0, 0), (100, 0), (100, 40), (0, 40), (0, 0.2)])
        self.assertEqual(self.read_dxf()["parts"], [])
        self.model.add_circle((40, 20), 5)
        part, = self.read_dxf()["parts"]
        self.assertTrue(any("未闭合" in s for s in part["review_reasons"]))

    def test_native_arcs_and_lines_form_one_curved_profile(self):
        self.model.add_line((0, -10), (50, -10))
        self.model.add_arc((50, 0), 10, -90, 90)
        self.model.add_line((50, 10), (0, 10))
        self.model.add_arc((0, 0), 10, 90, 270)
        part, = self.read_dxf()["parts"]
        self.assertAlmostEqual(part["width_mm"], 70, delta=0.02)
        self.assertAlmostEqual(part["net_area_mm2"], 1000 + 100 * math.pi, delta=0.5)

    @patch.object(cad, "find_dwg_converter", return_value=None)
    def test_dwg_preview_never_creates_parts_even_if_it_contains_a_contour(self, _converter):
        path = self.folder / "input.dwg"
        for has_contour in (False, True):
            with self.subTest(has_contour=has_contour):
                png = io.BytesIO()
                image = Image.new("RGB", (128, 64), "white")
                if has_contour:
                    ImageDraw.Draw(image).rectangle((10, 10, 100, 50), fill="black")
                image.save(png, format="PNG")
                path.write_bytes(b"DWG" + png.getvalue())
                entry, = cad.parse_single_drawing_file(str(path), path.name, str(self.folder))
                self.assertTrue(entry["preview_only"])
                self.assertEqual(entry["parts"], [])
                result, preview, _ = cad.extract_parts_from_dwg(
                    str(path), rotation=90, crop_bbox_norm=[0, 0, 1, 1]
                )
                self.assertEqual(result["parts"], [])
                with Image.open(io.BytesIO(preview)) as rendered:
                    self.assertGreater(rendered.height, rendered.width)

    @patch.object(cad, "find_dwg_converter", return_value=("dwg2dxf", "test-converter"))
    def test_dwg_vector_path_keeps_units_rotation_and_crop(self, _converter):
        path = self.folder / "input.dwg"
        path.write_bytes(b"DWG")
        self.doc.units = units.IN
        self.model.add_lwpolyline([(0, 0), (2, 0), (2, 1), (0, 1)], close=True)
        self.model.add_circle((5, 0), 0.3)

        def convert(args, **_kwargs):
            self.doc.saveas(args[2])
            return subprocess.CompletedProcess(args, 0)

        with patch.object(cad.subprocess, "run", side_effect=convert):
            result, _, _ = cad.extract_parts_from_dwg(
                str(path), rotation=90, crop_bbox_norm=[0, 0, 1, 0.5]
            )
        part, = result["parts"]
        self.assertEqual((part["width_mm"], part["height_mm"]), (25.4, 50.8))
        self.assertIn("25.4", part["scale_label"])


if __name__ == "__main__":
    unittest.main()
