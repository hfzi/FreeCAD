# SPDX-License-Identifier: LGPL-2.1-or-later
"""Job orchestration contracts; real native UI/restore is covered by the macro."""
import hashlib
import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import PySide6

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.modules["PySide"] = PySide6
sys.modules["FreeCAD"] = types.SimpleNamespace(ActiveDocument=None)
sys.modules["FreeCADGui"] = types.SimpleNamespace()
sys.modules["rustcam_gui"] = types.SimpleNamespace(ROOT=ROOT)
native = types.ModuleType("Path.Main.Gui.Job")
native.ViewProvider = type("NativeJobView", (), {})
sys.modules["Path.Main.Gui.Job"] = native
spec = importlib.util.spec_from_file_location("rustcam_job", ROOT / "rustcam_job.py")
rc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rc)


def operation(number, x=10, active=True):
    text = f"G21\nG90\nG17\nG0 Z5.000000\nG0 X0 Y0\nG1 Z-1 F100\nG1 X{x} F500\nG0 Z5.000000\n"
    path = types.SimpleNamespace(Commands=[1], Size=1, toGCode=lambda: text)
    tool = types.SimpleNamespace(Tool=types.SimpleNamespace(Name=f"Endmill{number}"),
                                values=dict(tool=number, diameter=6, rpm=6000, feed=500, plunge=100))
    return types.SimpleNamespace(Label=f"Operation{number}", Active=active, RustCAMOperation="facing",
                                 InputFingerprint="expected", PathDigest=hashlib.sha256(text.encode()).hexdigest(),
                                 CalculationState="Ready", Path=path, ToolController=tool, ClearanceHeight=5,
                                 CoolantMode="Flood")


class JobExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.target = Path(self.temp.name) / "job.nc"
        self.first, self.second = operation(1), operation(2, x=20)
        self.job = types.SimpleNamespace(Operations=types.SimpleNamespace(Group=[self.first, self.second]),
            PostProcessorArgs="", RustPostProcessor="LinuxCNC", Fixtures=["G54"], PostProcessorOutputFile="")
        self.validation = patch.object(rc, "validate_job", side_effect=lambda job,obj: obj.ToolController.values)
        self.snapshot = patch.object(rc, "fingerprint", return_value="expected")
        self.validation.start()
        self.snapshot.start()

    def tearDown(self):
        self.validation.stop()
        self.snapshot.stop()
        self.temp.cleanup()

    def test_oriented_surface_previews_cannot_be_postprocessed(self):
        self.first.FreeCAMSimulationOnly=True
        with self.assertRaisesRegex(ValueError,"simülasyon"):
            rc.export_job(self.job,self.target)
        self.assertFalse(self.target.exists())

    def test_order_tool_changes_coolant_and_one_program_end(self):
        self.assertEqual(rc.export_job(self.job, self.target), 2)
        text = self.target.read_text()
        self.assertLess(text.index("T1 M6"), text.index("T2 M6"))
        self.assertEqual(text.splitlines().count("M2"), 1)
        self.assertEqual(text.splitlines().count("M8"), 2)
        self.job.Operations.Group.reverse()
        rc.export_job(self.job, self.target)
        text = self.target.read_text()
        self.assertLess(text.index("T2 M6"), text.index("T1 M6"))

    def test_disabled_operation_and_grbl_multiple_tools(self):
        self.job.RustPostProcessor = "GRBL"
        with self.assertRaises(ValueError):
            rc.export_job(self.job, self.target)
        self.second.Active = False
        self.assertEqual(rc.export_job(self.job, self.target), 1)
        self.assertNotIn(" M6", self.target.read_text())

    def test_same_tool_keeps_spindle_running_without_redundant_toolchange(self):
        self.second.ToolController = self.first.ToolController
        rc.export_job(self.job, self.target)
        lines = self.target.read_text().splitlines()
        self.assertEqual(lines.count("T1 M6"), 1)
        self.assertEqual(lines.count("S6000 M3"), 1)
        self.assertEqual(lines.count("M5"), 1)
        self.assertEqual(lines.count("M8"), 1)

    def test_stale_inputs_and_modified_path_cannot_replace_file(self):
        self.target.write_text("existing program")
        self.first.InputFingerprint = "old"
        with self.assertRaises(ValueError):
            rc.export_job(self.job, self.target)
        self.first.InputFingerprint = "expected"
        self.first.PathDigest = "modified"
        with self.assertRaises(ValueError):
            rc.export_job(self.job, self.target)
        self.assertEqual(self.target.read_text(), "existing program")


class SnapshotTests(unittest.TestCase):
    def test_preview_limit_cannot_relabel_an_old_path_as_new(self):
        class Status:
            value = "Kaydedildi: result; preview limit exceeded"
            def text(self):
                return self.value
            def setText(self, value):
                self.value = value
        panel = rc.OperationTaskPanel.__new__(rc.OperationTaskPanel)
        panel.obj = types.SimpleNamespace(Path=types.SimpleNamespace(Size=10), InputFingerprint="old", CalculationState="Calculating")
        panel.backend = types.SimpleNamespace(process=types.SimpleNamespace(state=lambda: rc.QtCore.QProcess.NotRunning),
                                             status=Status(), preview_updated=False)
        panel.pending_accept = False
        panel.calculated()
        self.assertEqual(panel.obj.InputFingerprint, "old")
        self.assertEqual(panel.obj.CalculationState, "Needs calculation")

    def test_mesh_order_is_irrelevant_but_geometry_and_pattern_are_not(self):
        class Shape:
            def __init__(self, reverse=False, changed=False):
                self.reverse, self.changed = reverse, changed

            def copy(self, **kwargs):
                return self

            def tessellate(self, tolerance):
                points = [types.SimpleNamespace(x=0.001 if self.changed else 0, y=0, z=0),
                          types.SimpleNamespace(x=10, y=0, z=0), types.SimpleNamespace(x=0, y=10, z=0)]
                return points, [(2,1,0) if self.reverse else (0,1,2)]

        shape = Shape()
        source = types.SimpleNamespace(Name="Model", Shape=shape)
        job = types.SimpleNamespace(Stock=types.SimpleNamespace(Shape=Shape()), Fixtures=["G54"])
        obj = types.SimpleNamespace(RustCAMOperation="pocket", Source=source, GeometryTolerance=.05,
                                    ClearingPattern="Offset", CutMode="Climb", BoundaryShape="Stock", StartAt="Edge")
        for name in {**rc.FIELDS, **rc.CAM_FIELDS}:
            if name != "GeometryTolerance":
                setattr(obj, name, 1.0)
        with patch.object(rc, "validate_job", return_value=dict(diameter=6, feed=500, plunge=100, rpm=6000, tool=1)):
            first = rc.fingerprint(job, obj)
            source.Shape = Shape(reverse=True)
            self.assertEqual(first, rc.fingerprint(job, obj))
            obj.ClearingPattern = "ZigZag"
            self.assertNotEqual(first, rc.fingerprint(job, obj))
            obj.ClearingPattern = "Offset"
            source.Shape = Shape(changed=True)
            self.assertNotEqual(first, rc.fingerprint(job, obj))



class FaceSelectionTests(unittest.TestCase):
    def test_original_and_job_clone_keep_subfaces_and_reject_edges(self):
        original = object()
        clone = types.SimpleNamespace(Objects=[original])
        job = types.SimpleNamespace(Model=types.SimpleNamespace(Group=[clone]))
        selection = types.SimpleNamespace(Object=original, SubElementNames=["Face2", "Face4", "Face2"])
        gui = types.SimpleNamespace(Selection=types.SimpleNamespace(getSelectionEx=lambda: [selection]))
        with patch.object(rc, "Gui", gui):
            self.assertEqual(rc.selected_faces(job), ["Face2", "Face4"])
            selection.Object = clone
            self.assertEqual(rc.selected_faces(job), ["Face2", "Face4"])
            selection.SubElementNames = ["Edge1"]
            with self.assertRaises(ValueError):
                rc.selected_faces(job)


class PocketLayoutTests(unittest.TestCase):
    def test_pocket_advanced_controls_preserve_live_spacer(self):
        # Exercise the exact layout block with real Qt ownership, without
        # requiring a running FreeCAD document or starting a toolpath worker.
        import ast
        import gc
        from PySide6 import QtWidgets
        application = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        tree = ast.parse((ROOT / "rustcam_job.py").read_text(encoding="utf-8"))
        panel = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "OperationTaskPanel")
        method = next(n for n in panel.body if isinstance(n, ast.FunctionDef) and n.name == "install_cam_pages")
        block = next(n for n in method.body if isinstance(n, ast.If) and "isinstance(op.layout()" in ast.unparse(n.test))
        code = compile(ast.Module(body=[block], type_ignores=[]), "pocket-layout", "exec")
        for with_spacer in (True, False):
            for _ in range(5):
                widget = QtWidgets.QWidget()
                layout = QtWidgets.QGridLayout(widget)
                layout.addWidget(QtWidgets.QLabel("Pocket"), 0, 0)
                if with_spacer:
                    layout.addItem(QtWidgets.QSpacerItem(20, 40, QtWidgets.QSizePolicy.Minimum,
                                   QtWidgets.QSizePolicy.Expanding), 1, 0, 1, 2)
                advanced = QtWidgets.QFormLayout()
                exec(code, {"op": widget, "advanced": advanced, "QtWidgets": QtWidgets})
                advanced.addRow("Tolerance", QtWidgets.QDoubleSpinBox())
                gc.collect()
                widget.resize(400, 300)
                layout.activate()
                self.assertEqual(layout.count(), 3 if with_spacer else 2)
                if with_spacer:
                    spacer = layout.itemAtPosition(2, 0).spacerItem()
                    self.assertIsNotNone(spacer)
                    self.assertGreaterEqual(spacer.sizeHint().height(), 0)
                widget.close()
        self.assertIsNotNone(application)


if __name__ == "__main__":
    unittest.main()
