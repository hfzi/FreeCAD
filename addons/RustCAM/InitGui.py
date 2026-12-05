# SPDX-License-Identifier: LGPL-2.1-or-later
import FreeCADGui
import PathGui  # Register CAM view providers before documents are restored.
import freecam_native_data  # Make saved operation proxy classes available on restore.
import freecam_native  # Register saved Python view classes before document loading.
from FreeCADGui import Workbench


class RustCAMWorkbench(Workbench):
    MenuText = "FreeCAM"
    ToolTip = "Rust CAM operations, multi-axis previews and Simulation Studio"

    def __init__(self):
        import rustcam_gui

        self.__class__.Icon = str(rustcam_gui.ROOT / "Resources" / "icons" / "rustcam.svg")

    def Initialize(self):
        import rustcam_job

        rustcam_job.register()
        self.appendToolbar("FreeCAM Job", rustcam_job.JOB_COMMANDS)
        self.appendToolbar("FreeCAM Tools", rustcam_job.TOOL_COMMANDS)
        self.appendToolbar("FreeCAM Operations", rustcam_job.OP_COMMANDS)
        self.appendToolbar("FreeCAM Simulation", rustcam_job.SIM_COMMANDS)
        self.appendToolbar("FreeCAM Output", ["RustCAM_Post"])
        self.appendMenu("FreeCAM", rustcam_job.COMMANDS)

    def ContextMenu(self, recipient):
        import rustcam_job

        self.appendContextMenu("FreeCAM", rustcam_job.COMMANDS)

    def GetClassName(self):
        return "Gui::PythonWorkbench"


FreeCADGui.addWorkbench(RustCAMWorkbench())
