# SPDX-License-Identifier: LGPL-2.1-or-later
"""Headless Qt/process tests; document rendering still needs real FreeCAD."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import PySide6
from PySide6 import QtCore, QtWidgets

ROOT = Path(__file__).resolve().parents[1]
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
doc = types.SimpleNamespace(Name="BridgeTest")
sys.modules["FreeCAD"] = types.SimpleNamespace(ActiveDocument=doc, getDocument=lambda name: doc)
sys.modules["FreeCADGui"] = types.SimpleNamespace(
    getMainWindow=lambda: None, Selection=types.SimpleNamespace(getSelection=lambda: [])
)
sys.modules["PySide"] = PySide6
spec = importlib.util.spec_from_file_location("rustcam_gui", ROOT / "rustcam_gui.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


def wait_for(predicate, timeout=10):
    end = time.monotonic() + timeout
    while not predicate():
        app.processEvents()
        if time.monotonic() > end:
            raise AssertionError("Qt process timed out")
        time.sleep(0.005)
    app.processEvents()


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.target = Path(self.temp.name) / "preview.txt"
        self.dialog = bridge.FacingDialog()
        self.dialog.preview.setChecked(False)
        self.file_picker = patch.object(QtWidgets.QFileDialog, "getSaveFileName",
                                       return_value=(str(self.target), ""))
        self.file_picker.start()

    def tearDown(self):
        self.dialog.reject()
        wait_for(lambda: self.dialog.process.state() == QtCore.QProcess.NotRunning)
        self.file_picker.stop()
        self.temp.cleanup()

    def run_worker(self):
        self.dialog.start()
        wait_for(lambda: self.dialog.run_button.isEnabled())

    def test_success_can_run_twice_without_duplicate_request(self):
        for _ in range(2):
            self.run_worker()
            text = self.target.read_text()
            self.assertIn("G21\nG90\nG17", text)
            self.assertTrue(text.endswith("(End preview)\n"))
            self.assertIn("workers=", self.dialog.status.text())
            self.assertFalse(list(self.target.parent.glob(".rustcam-*")))

    def test_invalid_request_keeps_existing_file(self):
        self.target.write_text("existing")
        self.dialog.fields["clearance"].setValue(-1)
        self.run_worker()
        self.assertEqual(self.target.read_text(), "existing")
        self.assertIn("Invalid", self.dialog.status.text())
        self.assertFalse(list(self.target.parent.glob(".rustcam-*")))

    def test_native_sampling_route_is_disabled(self):
        self.dialog.mode.setCurrentIndex(1)
        with self.assertRaisesRegex(RuntimeError,'native CAM sampling is disabled'):self.dialog.start()

    def test_cancel_keeps_existing_file(self):
        self.target.write_text("existing")
        self.dialog.fields["stepover"].setValue(0.0001)
        self.dialog.start()
        self.dialog.reject()
        wait_for(lambda: self.dialog.run_button.isEnabled())
        self.assertEqual(self.target.read_text(), "existing")
        self.assertFalse(list(self.target.parent.glob(".rustcam-*")))


class WorkbenchLoadTests(unittest.TestCase):
    def test_registration_in_freecad_separate_exec_namespace(self):
        registered = []

        class Workbench:
            def appendToolbar(self, name, commands):
                if not hasattr(self, "commands"):
                    self.commands = []
                self.commands.extend(commands)

            def appendMenu(self, name, commands):
                pass

        gui = types.SimpleNamespace(
            Workbench=Workbench,
            addWorkbench=registered.append,
            addCommand=lambda *args: None,
        )
        job_module = types.SimpleNamespace(register=lambda: None, COMMANDS=[
            "RustCAM_NewJob", "RustCAM_EditJob", "RustCAM_AddTool", "RustCAM_ToolLibrary", "Separator",
            "RustCAM_Face", "RustCAM_Pocket3D", "RustCAM_EditOperation", "RustCAM_MoveUp", "RustCAM_MoveDown",
            "RustCAM_Toggle", "Separator", "RustCAM_Post"])
        job_module.SIM_COMMANDS = ["FreeCAM_Simulate"]
        job_module.JOB_COMMANDS = ["RustCAM_NewJob", "RustCAM_EditJob"]
        job_module.TOOL_COMMANDS = ["RustCAM_AddTool", "RustCAM_ToolLibrary"]
        job_module.OP_COMMANDS = ["RustCAM_Face", "RustCAM_Pocket3D"]
        with patch.dict(sys.modules, {"FreeCADGui": gui, "rustcam_gui": bridge, "rustcam_job": job_module}):
            with patch.object(bridge, "Gui", gui):
                # FreeCAD executes InitGui.py with separate local/global namespaces.
                exec(compile((ROOT / "InitGui.py").read_text(encoding="utf-8"),
                             str(ROOT / "InitGui.py"), "exec"), {}, {})
                self.assertEqual(len(registered), 1)
                workbench = registered[0]
                workbench.Initialize()
                self.assertEqual(workbench.MenuText, "FreeCAM")
                self.assertTrue(Path(workbench.Icon).is_file())
                self.assertIn("RustCAM_NewJob", workbench.commands)
                self.assertIn("RustCAM_Pocket3D", workbench.commands)
                self.assertIn("RustCAM_Post", workbench.commands)
                self.assertIn("FreeCAM_Simulate", workbench.commands)


if __name__ == "__main__":
    unittest.main()
