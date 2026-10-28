# SPDX-License-Identifier: LGPL-2.1-or-later
import importlib.util
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gcode_export import export
from ocl_worker import sample

ENGINE = ROOT / "engine/target/release/rustcam-engine.exe"


class MachiningTests(unittest.TestCase):
    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory()
        self.root = Path(self.workspace.name)
        self.config = dict(line.split("=", 1) for line in (ROOT / "examples/facing.request").read_text().splitlines())

    def tearDown(self):
        self.workspace.cleanup()

    def run_engine(self, **changes):
        request = dict(self.config, **{key: str(value) for key, value in changes.items()})
        return subprocess.run([str(ENGINE)], input="".join(f"{k}={v}\n" for k,v in request.items()),
                              capture_output=True, text=True, timeout=30)

    def grid(self, heights, rows=1, dy=1):
        path = self.root / "heights.bin"
        path.write_bytes(b"RCHMAP01" + struct.pack("<6d", len(heights), rows, 10, 10, 1, dy)
                         + struct.pack(f"<{len(heights)*rows}d", *(heights*rows)))
        return path

    def test_facing_connects_rows_without_replunging(self):
        result = self.run_engine(bottom=-1, stepdown=1)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(sum(line.startswith("G1 Z") for line in lines), 1)
        self.assertEqual(sum(line.startswith("G0 Z") for line in lines), 2)
        # Every scan has one cut and adjacent scans are joined at the outside edge.
        self.assertIn("G1 Y3.000000 F500.000000", lines)

    def test_pocket_splits_at_protected_island(self):
        path = self.grid([-3, -3, 2, -3, -3])
        result = self.run_engine(heightmap=path, bottom=-1, stepdown=1)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("G1 X11.000000", result.stdout)
        self.assertIn("G0 X13.000000", result.stdout)
        self.assertNotIn("G1 X14.000000 F500.000000\nG1", result.stdout)
        self.assertEqual(result.stdout.count("G1 Z-1.000000"), 2)
        parallel = self.run_engine(heightmap=path, bottom=-1, stepdown=1, threads=4)
        self.assertEqual(result.stdout, parallel.stdout)

    def test_pocket_multiple_workers_preserve_exact_order(self):
        path = self.grid([-3, -3, 2, -3, -3], rows=600, dy=0.1)
        serial = self.run_engine(heightmap=path, bottom=-2, stepdown=1, stepover=0.1, threads=1)
        parallel = self.run_engine(heightmap=path, bottom=-2, stepdown=1, stepover=0.1, threads=4)
        self.assertEqual(serial.returncode, 0, serial.stderr)
        self.assertEqual(parallel.returncode, 0, parallel.stderr)
        self.assertIn("workers=4", parallel.stderr)
        self.assertEqual(serial.stdout, parallel.stdout)

    def test_blocked_pocket_and_bad_grid_are_rejected(self):
        result = self.run_engine(heightmap=self.grid([2, 2, 2]), bottom=-1, stepdown=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No accessible", result.stderr)
        path = self.grid([-3, -3])
        path.write_bytes(path.read_bytes()[:-1])
        self.assertNotEqual(self.run_engine(heightmap=path).returncode, 0)

    def test_native_ocl_plane_height_and_rust_roughing(self):
        config = {key: float(value) for key, value in self.config.items()}
        config.update(xmax=20, ymax=20, diameter=2, stepover=2, top=3,
                      bottom=-1, clearance=5, stepdown=1, threads=2)
        mesh = self.root / "plane.mesh"
        mesh.write_bytes(b"RCAMMESH" + struct.pack("<Q", 2) + struct.pack("<18d",
                        0,0,0, 20,0,0, 20,20,0, 0,0,0, 20,20,0, 0,20,0))
        grid = self.root / "sample.bin"
        sample(dict(config=config, sampling=1, tolerance=0.01, model_top=0,
                    mesh=str(mesh), heightmap=str(grid)))
        header = 64 if grid.read_bytes()[:8] == b"RCHMAP02" else 56
        values = struct.unpack(f"<{(grid.stat().st_size-header)//8}d", grid.read_bytes()[header:])
        self.assertTrue(all(abs(value - 0.01) < 1e-8 for value in values))
        result = self.run_engine(**{key: int(value) if key in ("threads", "memory_mb") else value for key,value in config.items()}, heightmap=grid)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("G1 Z-1.000000", result.stdout)  # Protected model is not cut.

    def test_export_profiles_and_atomic_failure(self):
        source = self.root / "motions.txt"
        source.write_text(self.run_engine(bottom=-1, stepdown=1).stdout)
        target = self.root / "output.nc"
        for profile in ("LinuxCNC", "GRBL"):
            count = export(source, target, profile=profile, rpm=6000, tool=2, clearance=5)
            code = target.read_text()
            self.assertGreater(count, 0)
            self.assertIn("S6000 M3", code)
            self.assertTrue(code.endswith("M5\nM9\nM2\n"))
            self.assertEqual("T2 M6" in code, profile == "LinuxCNC")
            self.assertNotIn("G0 Z5.000000\nG0 Z5.000000", code)
        before = target.read_bytes()
        source.write_text("G1 XNaN\n")
        with self.assertRaises(ValueError):
            export(source, target, profile="GRBL", rpm=6000, tool=2, clearance=5)
        self.assertEqual(target.read_bytes(), before)
        self.assertFalse(list(self.root.glob(".rustcam-export-*")))

    def test_facing_patterns_angles_and_finish_step(self):
        zigzag = self.run_engine(bottom=-1, stepdown=1, pattern="ZigZag", angle=45)
        offset = self.run_engine(bottom=-1, stepdown=1, pattern="Offset")
        line = self.run_engine(bottom=-1, stepdown=1, pattern="Line", angle=45)
        for result in (zigzag, offset, line):
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(zigzag.stdout, offset.stdout)
        self.assertGreater(line.stdout.count("G0 Z"), zigzag.stdout.count("G0 Z"))
        finished = self.run_engine(bottom=-2.5, stepdown=1, finish_step=0.2)
        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assertIn("G1 Z-2.300000", finished.stdout)
        self.assertIn("G1 Z-2.500000", finished.stdout)
        reverse = self.run_engine(bottom=-1, stepdown=1, pattern="Offset", cut_mode="Conventional")
        self.assertEqual(reverse.returncode, 0, reverse.stderr)
        self.assertNotEqual(offset.stdout, reverse.stdout)

    def test_ocl_offset_and_rotated_pocket(self):
        config = {key: float(value) for key, value in self.config.items()}
        config.update(xmax=20, ymax=20, diameter=2, stepover=2, top=3,
                      bottom=-1, clearance=5, stepdown=1, threads=2)
        mesh = self.root / "plane.mesh"
        mesh.write_bytes(b"RCAMMESH" + struct.pack("<Q", 2) + struct.pack("<18d",
                        0,0,0, 20,0,0, 20,20,0, 0,0,0, 20,20,0, 0,20,0))
        for pattern, angle in (("ZigZag", 45), ("Line", 30)):
            config.update(pattern=pattern, angle=angle)
            grid = self.root / "sample.bin"
            sample(dict(config=config, sampling=1, tolerance=0.01, model_top=0,
                        mesh=str(mesh), heightmap=str(grid)))
            args = {key: int(value) if key in ("threads", "memory_mb") else value for key,value in config.items()}
            result = self.run_engine(**args, heightmap=grid)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("G1 Z-1.000000", result.stdout)

    def test_offset_cannot_fall_back_to_square_grid_boundaries(self):
        heights = [-3.0] * 81
        for row in range(3, 6):
            for col in range(3, 6):
                heights[row * 9 + col] = 2.0
        grid = self.root / "island.bin"
        grid.write_bytes(b"RCHMAP01" + struct.pack("<6d", 9, 9, 10, 10, 1, 1) + struct.pack("<81d", *heights))
        result = self.run_engine(heightmap=grid, bottom=-1, stepdown=1, pattern="Offset", stepover=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("native CAD contours", result.stderr)

    def test_full_circle_export_and_bad_arc_rejection(self):
        source = self.root / "arcs.txt"
        source.write_text("G0 Z5\nG0 X12 Y10\nG1 Z-1 F100\nG3 X12 Y10 I-2 J0 F500\nG3 X12 Y10 I-2 J0 F500\n")
        target = self.root / "arcs.nc"
        export(source, target, profile="GRBL", rpm=6000, tool=1, clearance=5)
        self.assertEqual(target.read_text().count("G3 X12 Y10 I-2 J0 F500"), 2)
        before = target.read_bytes()
        source.write_text("G0 Z5\nG0 X12 Y10\nG1 Z-1 F100\nG3 X25 Y10 I-2 J0 F500\n")
        with self.assertRaisesRegex(ValueError,"arc radius"):
            export(source, target, profile="GRBL", rpm=6000, tool=1, clearance=5)
        self.assertEqual(target.read_bytes(), before)

    def test_facing_center_and_edge_are_distinct(self):
        center = self.run_engine(pattern="Offset", start_at="Center", bottom=-1, stepdown=1)
        edge = self.run_engine(pattern="Offset", start_at="Edge", bottom=-1, stepdown=1)
        self.assertEqual(center.returncode,0,center.stderr)
        self.assertEqual(edge.returncode,0,edge.stderr)
        self.assertNotEqual(center.stdout,edge.stdout)
        self.assertIn("G1 Z-1.000000",center.stdout)


if __name__ == "__main__":
    unittest.main()
