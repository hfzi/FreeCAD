# SPDX-License-Identifier: LGPL-2.1-or-later
import FreeCADGui
from FreeCADGui import Workbench


class RustCAMWorkbench(Workbench):
    MenuText = "RustCAM"
    ToolTip = "Rust facing, OpenCAMLib 3D pocket roughing and G-code export"

    def __init__(self):
        import rustcam_gui

        self.__class__.Icon = str(rustcam_gui.ROOT / "Resources" / "icons" / "rustcam.svg")

    def Initialize(self):
        import rustcam_job

        rustcam_job.register()
        self.appendToolbar("RustCAM Job", rustcam_job.JOB_COMMANDS)
        self.appendToolbar("RustCAM Tools", rustcam_job.TOOL_COMMANDS)
        self.appendToolbar("RustCAM Operations", rustcam_job.OP_COMMANDS)
        self.appendToolbar("RustCAM Output", ["RustCAM_Post"])
        self.appendMenu("RustCAM", rustcam_job.COMMANDS)

    def ContextMenu(self, recipient):
        import rustcam_job

        self.appendContextMenu("RustCAM", rustcam_job.COMMANDS)

    def GetClassName(self):
        return "Gui::PythonWorkbench"


FreeCADGui.addWorkbench(RustCAMWorkbench())
