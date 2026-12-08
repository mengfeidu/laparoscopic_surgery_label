"""Contact-sheet geometry for the 2x2 / 4x4 / 8x8 baseline layouts."""

import io
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from run_baseline import GRID_LAYOUTS, build_contact_sheet


class TestGridLayouts(unittest.TestCase):
    def test_presets_pack_square_grids(self) -> None:
        self.assertEqual(GRID_LAYOUTS["2x2"]["frames_per_sheet"], 4)
        self.assertEqual(GRID_LAYOUTS["4x4"]["frames_per_sheet"], 16)
        self.assertEqual(GRID_LAYOUTS["8x8"]["frames_per_sheet"], 64)
        self.assertEqual(
            (GRID_LAYOUTS["4x4"]["tile_width"], GRID_LAYOUTS["4x4"]["tile_height"]),
            (384, 216),
        )

    def test_sheet_pixel_size(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp)
            frame = case_dir / "frame.jpg"
            Image.new("RGB", (64, 36), "red").save(frame, format="JPEG")
            rows = [{"image_path": "frame.jpg", "local_sec": 1.25, "sample_idx": 3}]
            for name, layout in GRID_LAYOUTS.items():
                raw = build_contact_sheet(
                    case_dir,
                    rows * min(3, layout["frames_per_sheet"]),
                    columns=layout["columns"],
                    tile_width=layout["tile_width"],
                    tile_height=layout["tile_height"],
                )
                with Image.open(io.BytesIO(raw)) as sheet:
                    cols = min(layout["columns"], 3)
                    expected_h = (layout["tile_height"] + 24) * (1 if 3 <= cols else 2)
                    self.assertEqual(sheet.size[0], cols * layout["tile_width"], name)
                    self.assertEqual(sheet.size[1], expected_h, name)


if __name__ == "__main__":
    unittest.main()
