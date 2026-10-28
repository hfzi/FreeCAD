# SPDX-License-Identifier: LGPL-2.1-or-later
"""Run with FreeCADCmd: exact circles, islands, ordering, arcs and undercuts."""
from pathlib import Path as FilePath
import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
import FreeCAD as App
import Part

ROOT = FilePath("D:/.code/FreeCAD/addons/RustCAM")
sys.path.insert(0, str(ROOT))
from cad_offset_worker import run
from gcode_export import export


def read_contours(path):
    data = path.read_bytes()
    assert data[:8] == b"RCAREA01"
    count, = struct.unpack_from("<Q", data, 8)
    offset = 16
    contours = []
    for _ in range(count):
        layer,z,x,y,n = struct.unpack_from("<Q3dQ", data, offset)
        offset += 40
        segments = []
        for _ in range(n):
            segments.append(struct.unpack_from("<B4d", data, offset))
            offset += 33
        contours.append(dict(layer=layer,z=z,x=x,y=y,segments=segments))
    assert offset == len(data)
    return contours


class NativeOffsetTests(unittest.TestCase):
    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory()
        self.folder = FilePath(self.workspace.name)
        self.config = dict(xmin=-1,xmax=61,ymin=-1,ymax=51,top=9,bottom=8,stepdown=1,
                           diameter=5,stepover=2,clearance=25,feed=500,plunge=100,
                           threads=4,memory_mb=64,pattern="Offset",start_at="Edge",cut_mode="Climb")
        self.stock = Part.makeBox(60,50,20)
        self.bowl = self.stock.cut(Part.makeSphere(18,App.Vector(30,25,20)))

    def tearDown(self):
        self.workspace.cleanup()

    def geometry(self, model=None, **config):
        c = dict(self.config, **config)
        brep = self.folder / "model.brep"
        (self.bowl if model is None else model).exportBrep(str(brep))
        target = self.folder / "contours.bin"
        result = run(dict(config=c,tolerance=.01,radial_stock=0,brep=str(brep),contours=str(target)))
        return c,target,result,read_contours(target)

    def engine(self, c, target):
        payload = "".join(f"{key}={value}\n" for key,value in dict(c,contours=str(target)).items())
        return subprocess.run([str(ROOT / "engine/target/release/rustcam-engine.exe")],
                              input=payload,text=True,capture_output=True,timeout=30)

    def test_selected_face_excludes_second_pocket_for_every_pattern(self):
        model = self.stock.cut(Part.makeCylinder(10, 10, App.Vector(15, 25, 10))).cut(
            Part.makeCylinder(10, 10, App.Vector(45, 25, 10)))
        face = next(f for f in model.Faces if f.BoundBox.ZLength < 1e-6
                    and abs(f.BoundBox.ZMin-10) < 1e-6 and f.CenterOfMass.x < 30)
        region_file = self.folder / "selected.brep"
        face.exportBrep(str(region_file))
        model_file = self.folder / "model.brep"
        model.exportBrep(str(model_file))
        for pattern in ("Offset", "ZigZag", "Line"):
            with self.subTest(pattern=pattern):
                config = dict(self.config, top=15, bottom=12, pattern=pattern)
                target = self.folder / "selected.bin"
                run(dict(config=config, tolerance=.01, brep=str(model_file), region=str(region_file), contours=str(target)))
                contours = read_contours(target)
                self.assertTrue(contours)
                for contour in contours:
                    points = [(contour["x"], contour["y"])] + [(v[1], v[2]) for v in contour["segments"]]
                    for x, y in points:
                        self.assertLessEqual(math.hypot(x-15, y-25), 10-config["diameter"]/2+.001)
                result = self.engine(config, target)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_facing_selected_face_keeps_hole_and_all_patterns(self):
        outer = Part.Wire(Part.makeCircle(12, App.Vector(20,25,10)))
        inner = Part.Wire(Part.makeCircle(4, App.Vector(20,25,10)))
        face = Part.makeFace([outer, inner], "Part::FaceMakerBullseye")
        region_file = self.folder / "ring.brep"
        face.exportBrep(str(region_file))
        model_file = self.folder / "model.brep"
        self.stock.exportBrep(str(model_file))
        for pattern in ("Offset", "ZigZag", "Line"):
            with self.subTest(pattern=pattern):
                config = dict(self.config, top=21, bottom=20.5, clearance=25, pattern=pattern)
                target = self.folder / "ring.bin"
                run(dict(config=config, tolerance=.01, brep=str(model_file), region=str(region_file), facing=True, contours=str(target)))
                contours = read_contours(target)
                self.assertTrue(contours)
                for contour in contours:
                    points = [(contour["x"], contour["y"])] + [(v[1], v[2]) for v in contour["segments"]]
                    for x,y in points:
                        radius = math.hypot(x-20, y-25)
                        self.assertLessEqual(radius, 12-config["diameter"]/2+.001)
                        self.assertGreaterEqual(radius, 4+config["diameter"]/2-.001)
                result = self.engine(config, target)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_bowl_is_circular_and_center_edge_reverse_ring_order(self):
        c,target,info,edge = self.geometry(start_at="Edge")
        self.assertGreater(info["arcs"],0)
        radii = [math.hypot(w["x"]-30,w["y"]-25) for w in edge]
        expected = math.sqrt(18**2-(20-8)**2)-2.5-.01
        self.assertAlmostEqual(radii[0],expected,places=4)
        self.assertEqual(radii,sorted(radii,reverse=True))
        result = self.engine(c,target)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue("G3 " in result.stdout or "G2 " in result.stdout)
        _,_,_,center = self.geometry(start_at="Center")
        inward = [math.hypot(w["x"]-30,w["y"]-25) for w in center]
        self.assertEqual(inward,sorted(inward))
        for a,b in zip(radii,reversed(inward)):
            self.assertAlmostEqual(a,b,places=5)

    def test_grbl_and_linuxcnc_keep_actual_arcs(self):
        c,target,_,_ = self.geometry()
        result = self.engine(c,target)
        self.assertEqual(result.returncode,0,result.stderr)
        source = self.folder / "path.txt"
        source.write_text(result.stdout)
        for profile in ("GRBL","LinuxCNC"):
            output = self.folder / f"{profile}.nc"
            export(source,output,profile=profile,rpm=8000,tool=1,clearance=25)
            code = output.read_text()
            self.assertIn("G91.1",code)
            self.assertTrue("G3 " in code or "G2 " in code)
            self.assertIn(" I",code)
            self.assertIn(" J",code)

    def test_island_tool_radius_is_preserved(self):
        cavity = Part.makeCylinder(15,10,App.Vector(30,25,10))
        island = Part.makeCylinder(4,10,App.Vector(30,25,10))
        model = self.stock.cut(cavity).fuse(island)
        c,target,info,contours = self.geometry(model,top=13,bottom=12)
        self.assertGreater(info["arcs"],0)
        for wire in contours:
            position = (wire["x"],wire["y"])
            for code,x,y,i,j in wire["segments"]:
                for point in (position,(x,y)):
                    radius = math.hypot(point[0]-30,point[1]-25)
                    self.assertGreaterEqual(radius,6.5-1e-5)
                    self.assertLessEqual(radius,12.5+1e-5)
                position = x,y
        result = self.engine(c,target)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_undercut_is_rejected(self):
        model = self.stock.cut(Part.makeSphere(18,App.Vector(30,25,10)))
        model = model.cut(Part.makeCylinder(8,20,App.Vector(30,25,10)))
        with self.assertRaisesRegex(ValueError,"overhang|undercut"):
            self.geometry(model,top=11,bottom=10)

    def test_rectangle_is_not_forced_into_a_circle(self):
        model = self.stock.cut(Part.makeBox(25,20,10,App.Vector(15,15,10)))
        c,target,_,contours = self.geometry(model,top=13,bottom=12)
        self.assertTrue(any(segment[0]==1 for wire in contours for segment in wire["segments"]))
        self.assertEqual(self.engine(c,target).returncode,0)

    def test_finish_depth_planes_match_rust(self):
        c,target,_,contours = self.geometry(top=12,bottom=8,stepdown=2,finish_step=.2)
        self.assertEqual(sorted({round(w["z"],6) for w in contours},reverse=True),[10,8.2,8])
        self.assertEqual(self.engine(c,target).returncode,0)

    def test_two_pockets_each_obey_center_and_edge(self):
        model = self.stock.cut(Part.makeCylinder(10,10,App.Vector(20,25,10)))
        model = model.cut(Part.makeCylinder(8,10,App.Vector(45,25,10)))
        for start in ("Center", "Edge"):
            _,_,_,contours = self.geometry(model,top=13,bottom=12,start_at=start)
            groups = {20:[],45:[]}
            for wire in contours:
                center = 20 if wire["x"] < 33 else 45
                groups[center].append(math.hypot(wire["x"]-center,wire["y"]-25))
            for radii in groups.values():
                self.assertGreater(len(radii),1)
                self.assertEqual(radii,sorted(radii,reverse=start=="Edge"))


if True:  # FreeCADCmd executes Python files in its shared console namespace.
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(NativeOffsetTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    (ROOT / "tests/native-offset-result.json").write_text(json.dumps(dict(ok=result.wasSuccessful(),
        tests=result.testsRun,failures=[text for _,text in result.failures],errors=[text for _,text in result.errors]),indent=2))
