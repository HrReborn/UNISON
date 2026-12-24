import io
from pathlib import Path
import sys
import unittest

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "demo"))
from cad_importers import extract_parts_from_image_bytes


class RasterTests(unittest.TestCase):
    def setUp(self):
        self.image = Image.new("L", (400, 240), 235)
        self.draw = ImageDraw.Draw(self.image)

    def read(self, **kwargs):
        buf = io.BytesIO()
        self.image.save(buf, "PNG")
        return extract_parts_from_image_bytes(buf.getvalue(), "scan.png", **kwargs)[0]["parts"]

    def test_background_and_open_lines_are_not_plates(self):
        self.draw.point((25, 25), 0)
        self.assertEqual(self.read(), [])
        self.draw.line((20, 25, 350, 25), 0)
        self.assertEqual(self.read(), [])
        self.draw.rectangle((15, 40, 375, 195), outline=0, width=3)
        self.draw.rectangle((195, 35, 196, 45), fill=235)
        self.assertEqual(self.read(), [])

    def test_nested_outlines_are_holes_not_duplicate_parts(self):
        self.draw.rectangle((25, 20, 365, 210), outline=0, width=2)
        self.draw.ellipse((55, 65, 125, 135), outline=0, width=2)
        self.draw.ellipse((250, 65, 320, 135), outline=0, width=2)
        part, = self.read()
        self.assertEqual(len(part["holes"]), 2)
        self.assertTrue(part["needs_calibration"])
        self.assertTrue(part["review_reasons"])

    def test_silhouette_crop_does_not_create_cutting_edges(self):
        self.draw.rectangle((25, 20, 365, 210), fill=0)
        self.draw.ellipse((55, 65, 125, 135), fill=235)
        part, = self.read()
        self.assertEqual(len(part["holes"]), 1)
        self.assertEqual(self.read(crop_bbox_norm=[.5, 0, 1, 1]), [])
