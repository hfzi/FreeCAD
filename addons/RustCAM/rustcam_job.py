# SPDX-License-Identifier: LGPL-2.1-or-later
"""Native CAM jobs/tools with RustCAM operations and a CAM-style Tasks editor."""
import hashlib
import json
from pathlib import Path
import tempfile

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

import rustcam_gui as engine_ui
from freecam_i18n import tr
from Path.Main.Gui.Job import ViewProvider as NativeJobView

ACTIVE_PANEL = None
JOB_COMMANDS = ["RustCAM_NewJob", "RustCAM_EditJob"]
TOOL_COMMANDS = ["RustCAM_NewToolbit", "RustCAM_AddTool", "RustCAM_ToolLibrary", "RustCAM_LibraryManager"]
OP_COMMANDS = ["RustCAM_Profile", "RustCAM_PocketShape", "RustCAM_Face", "FreeCAM_3DGroup", "FreeCAM_5AxisGroup"]
SIM_COMMANDS = ["FreeCAM_MachineSetup", "FreeCAM_OrientationKeys", "FreeCAM_StockAnalysis", "FreeCAM_RestMachining", "FreeCAM_Simulate", "FreeCAM_MachineSimulate", "FreeCAM_Example3Axis", "FreeCAM_Example5Axis", "FreeCAM_CollisionExample"]
COMMANDS = SIM_COMMANDS + ["Separator"] + JOB_COMMANDS + ["Separator"] + TOOL_COMMANDS + ["Separator"] + OP_COMMANDS + ["Separator", "RustCAM_Post"]


class RustJobView(NativeJobView):
    """The real CAM Job editor, with the supported RustCAM output profiles."""
    def openTaskPanel(self, activate=None):
        super().openTaskPanel(activate)
        # Keep the complete upstream Job output and machine controls.



def startup():
    import PathGui
    from Path import GuiInit
    from Path.Tool.camassets import cam_assets, ensure_assets_initialized
    GuiInit.Startup()
    Gui.addLanguagePath(":/translations")
    from freecam_i18n import install
    install()
    Gui.addIconPath(":/icons")
    ensure_assets_initialized(cam_assets)


def is_job(obj):
    return obj is not None and (getattr(obj,'RustCAMJob',False)or all(hasattr(obj,key)for key in('Operations','Model','Tools','Stock')))

def jobs():
    return [obj for obj in App.ActiveDocument.Objects if is_job(obj)]if App.ActiveDocument else []


def selected_job():
    from PathScripts.PathUtils import findParentJob
    for obj in Gui.Selection.getSelection():
        parent = obj if is_job(obj) else findParentJob(obj)
        if is_job(parent):
            return parent
    candidates = jobs()
    return candidates[0] if len(candidates) == 1 else None


def selected_operation():
    return next((obj for obj in Gui.Selection.getSelection()
                 if (getattr(obj, "RustCAMOperation", "") or getattr(obj,"FreeCAMNative",False)) and hasattr(obj, "ToolController")), None)


def ensure_idle():
    if Gui.Control.activeDialog():
        raise ValueError(tr("Close the current task panel with OK or Cancel first."))


def add_default_tool(job, diameter=6.0, edit=False, bit=None):
    from Path.Tool.Controller import Create
    tool = Create(name=f"TC: {bit.Label}" if bit is not None else f"TC: {diameter:g} mm Endmill",
                  tool=bit, toolNumber=job.Proxy.nextToolNumber())
    if bit is None:
        tool.Tool.Diameter = diameter
        tool.Tool.Label = f"{diameter:g} mm Endmill"
    tool.SpindleSpeed = 10000
    tool.HorizFeed = "500 mm/min"
    tool.VertFeed = "100 mm/min"
    job.Proxy.addToolController(tool)
    job.Document.recompute()
    if edit:
        Gui.activeDocument().setEdit(tool.Name)
    return tool


def create_job(models, template=None, edit=False):
    startup()
    from Path.Main.Gui.Job import Create
    job = Create(models, template, openTaskPanel=False)
    if job is None:
        raise RuntimeError(tr("The CAM Job could not be created."))
    job.addProperty("App::PropertyBool", "RustCAMJob", "RustCAM")
    job.addProperty("App::PropertyEnumeration", "RustPostProcessor", "Output")
    job.RustPostProcessor = ["LinuxCNC", "GRBL"]
    job.RustCAMJob = True
    job.setEditorMode("RustCAMJob", 1)
    job.ViewObject.Proxy.__class__ = RustJobView
    if not job.Tools.Group:
        add_default_tool(job)
    # Native Job templates can contain an unconfigured default controller.
    # Keep positive template values and supply usable defaults for empty ones.
    for index, tc in enumerate(job.Tools.Group, 1):
        if tc.ToolNumber <= 0:
            tc.ToolNumber = index
        if tc.SpindleSpeed <= 0:
            tc.SpindleSpeed = 10000
        if tc.HorizFeed.Value <= 0:
            tc.HorizFeed = "500 mm/min"
        if tc.VertFeed.Value <= 0:
            tc.VertFeed = "100 mm/min"
    if edit:
        Gui.activeDocument().setEdit(job.Name)
    return job


FIELDS = {"StartDepth": ("top", "App::PropertyDistance", "Depths"),
          "FinalDepth": ("bottom", "App::PropertyDistance", "Depths"),
          "StepDown": ("stepdown", "App::PropertyLength", "Depths"),
          "StepOver": ("stepover", "App::PropertyLength", "Operation"),
          "ClearanceHeight": ("clearance", "App::PropertyDistance", "Heights"),
          "SampleInterval": ("sampling", "App::PropertyLength", "Operation"),
          "GeometryTolerance": ("tolerance", "App::PropertyLength", "Operation"),
          "XMin": ("xmin", "App::PropertyDistance", "Base Geometry"),
          "XMax": ("xmax", "App::PropertyDistance", "Base Geometry"),
          "YMin": ("ymin", "App::PropertyDistance", "Base Geometry"),
          "YMax": ("ymax", "App::PropertyDistance", "Base Geometry")}
CAM_FIELDS = {"SafeHeight": ("safe_height", "App::PropertyDistance", "Heights"),
              "FinishDepth": ("finish_step", "App::PropertyLength", "Depths"),
              "ExtraOffset": ("radial_stock", "App::PropertyLength", "Operation"),
              "Angle": ("angle", "App::PropertyAngle", "Operation")}


def ensure_start_at(obj, default="Edge"):
    if not hasattr(obj, "StartAt"):
        obj.addProperty("App::PropertyEnumeration", "StartAt", "Pocket", "Start pocketing at center or boundary")
        obj.StartAt = ["Center", "Edge"]
        obj.StartAt = default
        return True
    return False


class OperationData:
    def __init__(self, obj):
        obj.Proxy = self

    def execute(self, obj):
        # Calculation is explicitly dispatched to background processes by Tasks.
        pass

    def dumps(self):
        return None

    def loads(self, state):
        pass

    def onDocumentRestored(self, obj):
        ensure_base_faces(obj)
        if ensure_start_at(obj) and hasattr(obj, "CalculationState"):
            obj.CalculationState = "Needs calculation"

    def opFeatures(self, obj):
        return 0

    def isToolSupported(self, obj, tool):
        return tool is not None and str(getattr(tool, "ShapeType", "")).lower() == "endmill"

    def getJob(self, obj):
        from PathScripts.PathUtils import findParentJob
        return findParentJob(obj)


class OperationView:
    def __init__(self, view):
        view.Proxy = self

    def getIcon(self):
        return str(engine_ui.ROOT / "Resources/icons/rustcam.svg")

    def doubleClicked(self, view):
        open_operation(view.Object)
        return True

    def setEdit(self, view, mode):
        open_operation(view.Object)
        return True

    def setupContextMenu(self, view, menu):
        menu.addAction("Edit operation", lambda: open_operation(view.Object))

    def dumps(self):
        return None

    def loads(self, state):
        pass



def ensure_base_faces(obj):
    if not hasattr(obj, "BaseFaces"):
        obj.addProperty("App::PropertyStringList", "BaseFaces", "Base", "Selected model faces; empty means whole model")


def selected_faces(job):
    """Read subelements before selecting the new operation destroys selection."""
    faces = []
    models = list(job.Model.Group)
    for selection in Gui.Selection.getSelectionEx():
        names = list(selection.SubElementNames)
        if not names:
            continue
        source = selection.Object
        matching = [model for model in models if source == model or source in getattr(model, "Objects", [])]
        if len(matching) != 1:
            raise ValueError("Seçili yüzey bu Job modeline ait değil.")
        for name in names:
            if not name.startswith("Face") or not name[4:].isdigit():
                raise ValueError("İşlem için modelin yüzeylerini seçin; kenar veya nokta desteklenmiyor.")
            if name not in faces:
                faces.append(name)
    return faces


def selected_region(obj, names=None):
    """Exact horizontal face footprints, including inner wires (islands)."""
    import Part
    names = list(getattr(obj, "BaseFaces", [])) if names is None else names
    if not names:
        return None
    faces = []
    for name in names:
        face = obj.Source.Shape.getElement(name)
        if face.ShapeType != "Face" or not isinstance(face.Surface, Part.Plane) or face.BoundBox.ZLength > 1e-6:
            raise ValueError("Seçili yüzey şu anda yatay düzlemsel olmalı; tüm modele geçilmedi.")
        faces.append(face)
    return Part.makeCompound(faces)


def create_operation(job, kind, base_faces=None):
    if kind not in ("facing", "pocket", "pocketshape", "profile"):
        raise ValueError("Unsupported RustCAM operation")
    if kind in ("profile", "pocketshape") and not base_faces:
        raise ValueError("Bu işlem için yatay düzlemsel yüzey seçin.")
    models = job.Model.Group
    if len(models) != 1:
        raise ValueError("Bu sürümde her RustCAM Job tek bir nihai model içermeli.")
    if not job.Tools.Group:
        raise ValueError("Önce bir Tool Controller ekleyin.")
    doc = job.Document
    doc.openTransaction("New FreeCAM operation")
    try:
        obj = doc.addObject("Path::FeaturePython", "RustFace" if kind == "facing" else "RustPocket3D")
        OperationData(obj)
        ensure_base_faces(obj)
        obj.BaseFaces = list(base_faces or [])
        ensure_start_at(obj, "Center")
        for prop_type, name, group in [
            ("App::PropertyString", "RustCAMOperation", "RustCAM"),
            ("App::PropertyLink", "Source", "Base"), ("App::PropertyLink", "ToolController", "Base"),
            ("App::PropertyBool", "Active", "Base"), ("App::PropertyString", "Parameters", "RustCAM"),
            ("App::PropertyString", "CalculationState", "RustCAM"), ("App::PropertyString", "InputFingerprint", "RustCAM"),
            ("App::PropertyString", "PathDigest", "RustCAM"),
            ("App::PropertyString", "CycleTime", "RustCAM"),
            ("App::PropertyInteger", "Threads", "Performance"), ("App::PropertyInteger", "MemoryMB", "Performance"),
        ]:
            obj.addProperty(prop_type, name, group)
        for name, (_, prop_type, group) in {**FIELDS, **CAM_FIELDS}.items():
            obj.addProperty("App::PropertyPercent" if name == "StepOver" else prop_type, name, group)
        for name, values in (("ClearingPattern", ["ZigZag", "Offset", "Line"]),
                             ("CutMode", ["Climb", "Conventional"]),
                             ("BoundaryShape", ["Boundbox", "Stock"]),
                             ("CoolantMode", ["None", "Flood", "Mist"])):
            obj.addProperty("App::PropertyEnumeration", name, "Operation")
            setattr(obj, name, values)
        obj.ClearingPattern = "ZigZag" if kind == "facing" else "Offset"
        obj.Angle = 45
        obj.RustCAMOperation = kind
        obj.Source = models[0]
        region = selected_region(obj)
        obj.ToolController = job.Tools.Group[0]
        obj.Active = True
        obj.MemoryMB = 64
        stock = job.Stock.Shape.BoundBox
        boundary = region.BoundBox if region is not None else stock
        for name in ("XMin", "XMax", "YMin", "YMax"):
            setattr(obj, name, getattr(boundary, name))
        obj.StartDepth = stock.ZMax
        obj.FinalDepth = region.BoundBox.ZMin if region is not None and region.BoundBox.ZMin < stock.ZMax else stock.ZMax - 1
        obj.StepDown = 0.5
        obj.StepOver = 50
        obj.ClearanceHeight = stock.ZMax + 5
        obj.SafeHeight = stock.ZMax + 2
        obj.SampleInterval = 0.5
        obj.GeometryTolerance = 0.05
        obj.CalculationState = "Not calculated"
        obj.Label = {"facing":"Mill Facing", "pocket":"3D Pocket", "pocketshape":"Pocket Shape", "profile":"Profile"}[kind]
        if kind == "profile":
            margin = float(obj.ToolController.Tool.Diameter)
            obj.XMin = stock.XMin-margin; obj.XMax=stock.XMax+margin
            obj.YMin = stock.YMin-margin; obj.YMax=stock.YMax+margin
        for name in ("RustCAMOperation", "Parameters", "InputFingerprint", "PathDigest", "CalculationState"):
            obj.setEditorMode(name, 1)
        job.Proxy.addOperation(obj)
        OperationView(obj.ViewObject)
        doc.recompute()
        doc.commitTransaction()
        return obj
    except Exception:
        doc.abortTransaction()
        raise


def tool_values(tc):
    if tc is None or tc.Tool is None:
        raise ValueError("Tool Controller veya kesici takım eksik.")
    if str(tc.Tool.ShapeType).lower() != "endmill":
        raise ValueError("Şimdilik yalnızca düz uçlu Endmill destekleniyor.")
    if str(tc.SpindleDir) != "Forward":
        raise ValueError("Bu sürüm M3 yönünü destekler; Tool Controller yönü Forward olmalı.")
    return {"diameter": float(tc.Tool.Diameter),
            "feed": float(tc.HorizFeed.getValueAs("mm/min")),
            "plunge": float(tc.VertFeed.getValueAs("mm/min")),
            "rpm": float(tc.SpindleSpeed), "tool": int(tc.ToolNumber)}


def validate_job(job, obj):
    if job is None or obj.Source not in job.Model.Group:
        raise ValueError("Operasyonun modeli Job içinde bulunmuyor.")
    if len(job.Model.Group) != 1:
        raise ValueError("Bu sürüm tek modelli, dikey Z eksenli Job destekler.")
    if str(job.JobType) not in ("2D", "2.5D"):
        raise ValueError("Bu sürüm üç eksenli frezeleme destekler; çok eksenli Job henüz eklenmedi.")
    for node in (job, job.Operations):
        if hasattr(node, "Placement") and not node.Placement.isIdentity():
            raise ValueError("Job/Operations dönüşümü henüz desteklenmiyor; 3 eksenli XY kullanın.")
    if obj.ToolController not in job.Tools.Group:
        raise ValueError("Tool Controller bu Job içinde değil.")
    if list(job.Fixtures) and len(job.Fixtures) != 1:
        raise ValueError("Şimdilik tek iş koordinatı (G54–G59) desteklenir.")
    selected_region(obj)  # Fail closed if a saved face reference becomes invalid.
    values = tool_values(obj.ToolController)
    if values["rpm"] <= 0 or values["feed"] <= 0 or values["plunge"] <= 0 or values["tool"] <= 0:
        raise ValueError("Takım numarası, mil devri ve ilerlemeleri sıfırdan büyük olmalı.")
    top = max(job.Stock.Shape.BoundBox.ZMax, obj.Source.Shape.BoundBox.ZMax)
    if float(obj.ClearanceHeight) <= top:
        raise ValueError("Clearance Height hem ham malzemenin hem modelin üstünde olmalı.")
    return values


def fingerprint_inputs(job, obj):
    values = validate_job(job, obj)
    def geometry(shape):
        # BREP flags and display caches can change on tessellation/save/restore.
        # Canonicalize the actual isolated mesh consumed by the OCL backend.
        vertices, facets = shape.copy(copyGeom=True, copyMesh=False).tessellate(float(obj.GeometryTolerance))
        def coordinate(value):
            return round(value, 8) or 0.0
        points = [tuple(coordinate(value) for value in (v.x, v.y, v.z)) for v in vertices]
        triangles = sorted(tuple(sorted(points[index] for index in facet)) for facet in facets)
        return hashlib.sha256(json.dumps(triangles, separators=(",", ":")).encode()).hexdigest()
    values = {key: round(value, 8) for key, value in values.items()}
    data = {"kernel": "RustCAM-0.4-native-offset", "kind": obj.RustCAMOperation, "source": obj.Source.Name, "base_faces": list(getattr(obj, "BaseFaces", [])),
            "stock": geometry(job.Stock.Shape), "shape": geometry(obj.Source.Shape),
            "tool": values, "parameters": {name: float(getattr(obj, name)) for name in {**FIELDS, **CAM_FIELDS}},
            "pattern": str(obj.ClearingPattern), "cut_mode": str(obj.CutMode), "boundary": str(obj.BoundaryShape),
            "start_at": str(obj.StartAt),
            "offset": list(job.Fixtures)}
    return data


def fingerprint(job, obj):
    return hashlib.sha256(json.dumps(fingerprint_inputs(job, obj), sort_keys=True).encode()).hexdigest()


class OperationTaskPanel:
    def __init__(self, obj):
        ensure_start_at(obj)
        ensure_base_faces(obj)
        from PathScripts.PathUtils import findParentJob
        self.obj, self.job = obj, findParentJob(obj)
        self.pending_accept = False
        self.pending_fingerprint = None
        self.tool_snapshots = {}
        self.cache = tempfile.TemporaryDirectory(prefix="rustcam-job-")
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(obj)
        self.backend = engine_ui.FacingDialog()
        self.backend.operation = obj
        self.backend.preserve_label = True
        self.backend.source = obj.Source
        self.backend.compute_destination = str(Path(self.cache.name) / "motions.txt")
        self.backend.mode.setCurrentIndex(0 if obj.RustCAMOperation == "facing" else 1)
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle(obj.Label)
        layout = QtWidgets.QVBoxLayout(self.form)
        label = QtWidgets.QLabel(f"{self.job.Label} / {obj.Label}")
        layout.addWidget(label)
        self.tabs = QtWidgets.QTabWidget()
        layout.addWidget(self.tabs)
        self.pages = {}
        for name in ("Base Geometry", "Depths", "Heights", "Operation", "Performance"):
            page = QtWidgets.QWidget()
            self.pages[name] = QtWidgets.QFormLayout(page)
            self.tabs.addTab(page, name)
        self.pages["Base Geometry"].addRow("Model", QtWidgets.QLabel(obj.Source.Label))
        self.controllers = QtWidgets.QComboBox()
        for tc in self.job.Tools.Group:
            self.controllers.addItem(tc.Label, tc.Name)
        self.controllers.setCurrentIndex(self.controllers.findData(obj.ToolController.Name))
        self.pages["Base Geometry"].addRow("Tool Controller", self.controllers)
        self.tool_info = QtWidgets.QLabel()
        self.tool_info.setWordWrap(True)
        self.pages["Base Geometry"].addRow(self.tool_info)
        for name, (key, _, group) in FIELDS.items():
            widget = self.backend.sampling if key == "sampling" else self.backend.tolerance if key == "tolerance" else self.backend.fields[key]
            widget.setValue(float(getattr(obj, name)))
            self.pages[group].addRow(name, widget)
        self.backend.threads.setValue(obj.Threads)
        self.backend.memory.setValue(obj.MemoryMB)
        self.pages["Performance"].addRow("Threads (0 = auto)", self.backend.threads)
        self.pages["Performance"].addRow("Working memory (MiB)", self.backend.memory)
        self.backend.preview.setChecked(True)
        layout.addWidget(self.backend.status)
        layout.addWidget(self.backend.run_button)
        self.backend.run_button.setText("Apply / Calculate")
        self.backend.run_button.clicked.disconnect()
        self.backend.run_button.clicked.connect(self.calculate)
        self.controllers.currentIndexChanged.connect(self.update_tool)
        self.backend.process.finished.connect(lambda *args: QtCore.QTimer.singleShot(0, self.calculated))
        self.backend.process.errorOccurred.connect(lambda *args: QtCore.QTimer.singleShot(0, self.calculated))
        self.update_tool()
        self.install_cam_pages()
        layout.removeWidget(self.backend.run_button)
        self.backend.run_button.setParent(self.backend)
        self.backend.run_button.hide()
        self.remember_applied()
        self.form.setMinimumWidth(300)

    def remember_applied(self):
        self.applied = {name: getattr(self.obj, name) for name in {**FIELDS, **CAM_FIELDS}}
        self.applied.update(ToolController=self.obj.ToolController, Threads=self.obj.Threads,
                            MemoryMB=self.obj.MemoryMB, CalculationState=self.obj.CalculationState,
                            Source=self.obj.Source, BaseFaces=list(self.obj.BaseFaces), ClearingPattern=str(self.obj.ClearingPattern),
                            CutMode=str(self.obj.CutMode), CoolantMode=str(self.obj.CoolantMode), BoundaryShape=str(self.obj.BoundaryShape), StartAt=str(self.obj.StartAt))
        for name in list(self.tool_snapshots):
            tc = self.obj.Document.getObject(name)
            if tc is not None:
                self.tool_snapshots[name] = self.tool_snapshot(tc)

    @staticmethod
    def tool_snapshot(tc):
        names = ("Tool", "ToolNumber", "Label", "SpindleSpeed", "SpindleDir", "HorizFeed", "VertFeed", "LeadInFeed", "LeadOutFeed",
                 "RampFeed", "NoEngagementFeed", "HorizRapid", "VertRapid")
        return {"properties": {name: getattr(tc, name) for name in names if hasattr(tc, name)},
                "expressions": [(name, value) for name, value in tc.ExpressionEngine if name in names]}

    def install_cam_pages(self):
        """Load CAM's actual .ui resources, preserving its translated labels and units."""
        from Path.Base.Gui.Util import QuantitySpinBox
        self.quantity_controls = {}
        self.cam_forms = {}
        for title, resource in (("Base Geometry", "PageBaseGeometryEdit.ui"), ("Depths", "PageDepthsEdit.ui"),
                                ("Heights", "PageHeightsEdit.ui"), ("Operation", "PageOpPocketFullEdit.ui")):
            form = Gui.PySideUic.loadUi(":/panels/" + resource)
            index = next(i for i in range(self.tabs.count()) if self.tabs.tabText(i) == title)
            old = self.tabs.widget(index)
            self.tabs.removeTab(index)
            old.setParent(self.backend)
            old.hide()
            self.tabs.insertTab(index, form, title)
            self.cam_forms[title] = form
        self.pending_source = self.obj.Source
        self.pending_faces = list(self.obj.BaseFaces)
        base = self.cam_forms["Base Geometry"]
        base.baseList.addItem(self.obj.Source.Label + (": " + ", ".join(self.pending_faces) if self.pending_faces else " (whole model)"))
        base.geometryImportList.hide()
        base.geometryImportButton.hide()
        def select_geometry():
            try:
                faces = selected_faces(self.job)
                models = [item for item in Gui.Selection.getSelection() if item in self.job.Model.Group]
                if not faces and not models:
                    raise ValueError("Job modelini veya işlenecek yüzeylerini seçin.")
                self.pending_source = self.job.Model.Group[0]
                selected_region(self.obj, faces)
                self.pending_faces = faces
                base.baseList.clear()
                base.baseList.addItem(self.pending_source.Label + (": " + ", ".join(faces) if faces else " (whole model)"))
            except Exception as error:
                self.backend.status.setText(str(error))
        def clear_geometry():
            self.pending_source = None
            self.pending_faces = []
            base.baseList.clear()
        base.addBase.clicked.connect(select_geometry)
        base.deleteBase.clicked.connect(clear_geometry)
        base.clearBase.clicked.connect(clear_geometry)
        for title, mapping in (("Depths", {"startDepth":"StartDepth", "finalDepth":"FinalDepth", "stepDown":"StepDown", "finishDepth":"FinishDepth"}),
                               ("Heights", {"clearanceHeight":"ClearanceHeight", "safeHeight":"SafeHeight"})):
            form = self.cam_forms[title]
            for widget_name, property_name in mapping.items():
                controller = QuantitySpinBox(getattr(form, widget_name), self.obj, property_name)
                controller.updateWidget()
                controller.widget.editingFinished.connect(controller.updateProperty)
                self.quantity_controls[property_name] = controller
        heights = self.cam_forms["Heights"]
        for name in ("startDepth", "startDepthLabel", "startDepthSet", "finalDepth", "finalDepthLabel", "finalDepthSet",
                     "stepDown", "stepDownLabel", "finishDepth", "finishDepthLabel", "groupBoxLinking", "resetDefaults"):
            if hasattr(heights, name):
                getattr(heights, name).hide()
        heights.workplane.clear()
        heights.workplane.addItem("XY")
        heights.workplane.setEnabled(False)
        depths = self.cam_forms["Depths"]
        def picked_z(property_name):
            for selection in Gui.Selection.getSelectionEx():
                if selection.PickedPoints:
                    self.quantity_controls[property_name].updateWidget(selection.PickedPoints[0].z)
                    return
            self.backend.status.setText("3B görünümde bir nokta seçin.")
        depths.startDepthSet.clicked.connect(lambda: picked_z("StartDepth"))
        depths.finalDepthSet.clicked.connect(lambda: picked_z("FinalDepth"))
        op = self.cam_forms["Operation"]
        op.clearingPattern.clear()
        op.clearingPattern.addItems([App.Qt.translate("CAM_Pocket", name) for name in ("ZigZag", "Offset", "Line")])
        for i, name in enumerate(("ZigZag", "Offset", "Line")):
            op.clearingPattern.setItemData(i, name)
        op.clearingPattern.setCurrentIndex(op.clearingPattern.findData(str(self.obj.ClearingPattern)))
        self.start_at = QtWidgets.QComboBox(op.widget)
        self.start_at.setObjectName("startAt")
        for name in ("Center", "Edge"):
            self.start_at.addItem(App.Qt.translate("CAM_Pocket", name), name)
        self.start_at.setCurrentIndex(self.start_at.findData(str(self.obj.StartAt)))
        self.start_at.setToolTip(App.Qt.translate("App::Property", "Start pocketing at center or boundary"))
        grid = op.widget.layout()
        shifted = []
        for index in range(grid.count()-1, -1, -1):
            row, column, rows, columns = grid.getItemPosition(index)
            if row >= 2:
                item = grid.takeAt(index)
                shifted.append((item, row+1, column, rows, columns))
        for item, row, column, rows, columns in shifted:
            grid.addItem(item, row, column, rows, columns)
        grid.addWidget(QtWidgets.QLabel(App.Qt.translate("CAM_Pocket", "Start at")), 2, 0)
        grid.addWidget(self.start_at, 2, 1)
        op.cutMode.clear()
        for name in ("Climb", "Conventional"):
            op.cutMode.addItem(App.Qt.translate("CAM_Pocket", name), name)
        op.cutMode.setCurrentIndex(op.cutMode.findData(str(self.obj.CutMode)))
        op.stepOver.setValue(round(float(self.obj.StepOver)))
        op.angle.setValue(float(self.obj.Angle))
        radial = QuantitySpinBox(op.extraOffset, self.obj, "ExtraOffset")
        radial.updateWidget()
        radial.widget.editingFinished.connect(radial.updateProperty)
        self.quantity_controls["ExtraOffset"] = radial
        for name in ("facingWidget", "threshold", "threshold_label", "thresholdToggle", "useOutline", "clearEdges",
                     "useRestMachining", "useStartPoint", "setStartPoint"):
            getattr(op, name).hide()
        if self.obj.RustCAMOperation == "facing":
            op.extraOffset.hide()
            op.extraOffset_label.hide()
            op.facingWidget.show()
            op.boundaryShape.clear()
            for name in ("Boundbox", "Stock"):
                op.boundaryShape.addItem(App.Qt.translate("CAM_Pocket", name), name)
            op.boundaryShape.setCurrentIndex(op.boundaryShape.findData(str(self.obj.BoundaryShape)))
        def pattern_changed():
            op.angle.setEnabled(op.clearingPattern.currentData() != "Offset")
            self.start_at.setEnabled(op.clearingPattern.currentData() == "Offset")
            self.backend.sampling.setEnabled(op.clearingPattern.currentData() != "Offset")
        op.clearingPattern.currentIndexChanged.connect(pattern_changed)
        pattern_changed()
        # Backend precision controls belong to Operation, not the default facing form.
        advanced = QtWidgets.QFormLayout()
        if isinstance(op.layout(), QtWidgets.QGridLayout):
            root_layout = op.layout()
            spacer = next((root_layout.itemAt(i) for i in range(root_layout.count()) if root_layout.itemAt(i).spacerItem() is not None), None)
            if spacer is not None:
                index = next(i for i in range(root_layout.count()) if root_layout.itemAt(i) == spacer)
                row, column, rows, columns = root_layout.getItemPosition(index)
                # takeAt transfers ownership; removeItem can invalidate a
                # PySide6 spacer wrapper before it can be inserted again.
                spacer = root_layout.takeAt(index)
                root_layout.addLayout(advanced, row, 0, 1, root_layout.columnCount())
                root_layout.addItem(spacer, row + 1, column, rows, columns)
            else:
                root_layout.addLayout(advanced, root_layout.rowCount(), 0, 1, root_layout.columnCount())
        else:
            op.layout().addLayout(advanced)
        if self.obj.RustCAMOperation == "pocket":
            advanced.addRow("Sample interval", self.backend.sampling)
            advanced.addRow("Geometry tolerance", self.backend.tolerance)
        tools = Gui.PySideUic.loadUi(":/panels/PageToolControllerEdit.ui")
        tools.toolController.clear()
        for tc in self.job.Tools.Group:
            tools.toolController.addItem(tc.Label, tc.Name)
        tools.toolController.setCurrentIndex(tools.toolController.findData(self.obj.ToolController.Name))
        self.controllers = tools.toolController
        self.controllers.currentIndexChanged.connect(self.update_tool)
        tools.coolantController.addItems(["None", "Flood", "Mist"])
        tools.coolantController.setCurrentText(str(self.obj.CoolantMode))
        tools.layout().addWidget(self.tool_info, tools.layout().rowCount(), 0, 1, tools.layout().columnCount())
        self.cam_forms["Tool Controller"] = tools
        self.tabs.insertTab(1, tools, "Tool Controller")
        self.update_tool()
        self.tabs.setCurrentWidget(op)

    def update_tool(self):
        tc = self.obj.Document.getObject(self.controllers.currentData())
        try:
            if tc is not None and tc.Name not in self.tool_snapshots:
                self.tool_snapshots[tc.Name] = self.tool_snapshot(tc)
            values = tool_values(tc)
            self.tool_info.setText(f"T{values['tool']} · Ø{values['diameter']:g} mm\n"
                                   f"Feed {values['feed']:g} mm/min · Plunge {values['plunge']:g} mm/min\n"
                                   f"Spindle {values['rpm']:g} rpm")
            tools_form = getattr(self, "cam_forms", {}).get("Tool Controller")
            if tools_form is not None and getattr(getattr(self, "tool_editor", None), "obj", None) != tc:
                from Path.Tool.Gui.Controller import ToolControllerEditor
                old = getattr(self, "tool_editor", None)
                tool_layout = tools_form.toolController.parentWidget().layout()
                if old is not None:
                    tool_layout.removeWidget(old.controller)
                    old.controller.setParent(None)
                    old.controller.deleteLater()
                    old.form.deleteLater()
                self.tool_editor = ToolControllerEditor(tc, False, self.update_tool, False, True)
                self.tool_editor.setupUi()
                tool_layout.addWidget(self.tool_editor.controller, tool_layout.rowCount(), 0, 1, tool_layout.columnCount())
                self.tool_editor.updateUi()
                self.tool_info.hide()
        except Exception as error:
            self.tool_info.setText(str(error))
            self.tool_info.show()

    def getStandardButtons(self):
        buttons = QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Apply | QtWidgets.QDialogButtonBox.Cancel
        return buttons.value

    def clicked(self, button):
        if button == QtWidgets.QDialogButtonBox.Apply:
            self.calculate()

    def inputs_to_object(self):
        if hasattr(self, "tool_editor"):
            self.tool_editor.updateToolController()
        self.obj.ToolController = self.obj.Document.getObject(self.controllers.currentData())
        self.obj.Source = self.pending_source
        self.obj.BaseFaces = list(self.pending_faces)
        self.backend.region_shape = selected_region(self.obj)
        self.backend.source = self.pending_source
        for controller in self.quantity_controls.values():
            controller.updateProperty()
        op = self.cam_forms["Operation"]
        self.obj.StepOver = op.stepOver.value()
        self.obj.ClearingPattern = op.clearingPattern.currentData()
        self.obj.StartAt = self.start_at.currentData()
        self.obj.CutMode = op.cutMode.currentData()
        self.obj.CoolantMode = self.cam_forms["Tool Controller"].coolantController.currentText()
        self.obj.Angle = op.angle.value()
        if self.obj.RustCAMOperation == "facing":
            self.obj.BoundaryShape = op.boundaryShape.currentData()
        bounds_source = self.job.Stock if self.obj.RustCAMOperation == "pocket" or self.obj.BoundaryShape == "Stock" else self.pending_source
        region = selected_region(self.obj)
        if region is not None:
            bounds_source = type("RegionBounds", (), {"Shape": region})()
        if bounds_source is not None:
            for name in ("XMin", "XMax", "YMin", "YMax"):
                setattr(self.obj, name, getattr(bounds_source.Shape.optimalBoundingBox(False, False), name))
        if self.obj.RustCAMOperation == "profile":
            margin=float(self.obj.ToolController.Tool.Diameter)/2+float(self.obj.ExtraOffset)+float(self.obj.GeometryTolerance)+0.001
            self.obj.XMin=float(self.obj.XMin)-margin;self.obj.XMax=float(self.obj.XMax)+margin
            self.obj.YMin=float(self.obj.YMin)-margin;self.obj.YMax=float(self.obj.YMax)+margin
        for name, (key, _, _) in FIELDS.items():
            widget = self.backend.sampling if key == "sampling" else self.backend.tolerance if key == "tolerance" else self.backend.fields[key]
            if name in ("SampleInterval", "GeometryTolerance"):
                setattr(self.obj, name, widget.value())
            elif name != "StepOver":
                widget.setValue(float(getattr(self.obj, name)))
        self.obj.Threads = self.backend.threads.value()
        self.obj.MemoryMB = self.backend.memory.value()

    def calculate(self):
        if self.backend.process.state() != QtCore.QProcess.NotRunning:
            return
        try:
            self.inputs_to_object()
            values = validate_job(self.job, self.obj)
            self.pending_inputs = fingerprint_inputs(self.job, self.obj)
            self.pending_fingerprint = hashlib.sha256(json.dumps(self.pending_inputs, sort_keys=True).encode()).hexdigest()
            self.obj.CalculationState = "Calculating"
            for key in ("diameter", "feed", "plunge"):
                self.backend.fields[key].setValue(values[key])
            self.backend.fields["stepover"].setValue(values["diameter"] * float(self.obj.StepOver) / 100.0)
            self.backend.engine_options = {"operation": str(self.obj.RustCAMOperation), "pattern": str(self.obj.ClearingPattern), "angle": float(self.obj.Angle),
                                          "start_at": str(self.obj.StartAt),
                                          "cut_mode": str(self.obj.CutMode), "safe_height": float(self.obj.SafeHeight),
                                          "finish_step": float(self.obj.FinishDepth)}
            self.backend.radial_stock = float(self.obj.ExtraOffset)
            self.backend.rpm.setValue(round(values["rpm"]))
            self.backend.tool.setValue(values["tool"])
            self.backend.start()
            if self.backend.process.state() == QtCore.QProcess.NotRunning:
                self.obj.CalculationState = "Calculation failed"
                self.pending_accept = False
        except Exception as error:
            self.obj.CalculationState = "Needs calculation"
            self.backend.status.setText(str(error))
            self.pending_accept = False

    def calculated(self):
        if self.backend.process.state() != QtCore.QProcess.NotRunning:
            return
        if not self.backend.status.text().startswith("Kaydedildi:"):
            self.obj.CalculationState = "Calculation failed"
            self.pending_accept = False
            return
        try:
            if not getattr(self.backend, "preview_updated", False) or not self.obj.Path.Size:
                raise ValueError("Önizleme sınırı aşıldı veya boş takım yolu üretildi.")
            current = fingerprint_inputs(self.job, self.obj)
            if hashlib.sha256(json.dumps(current, sort_keys=True).encode()).hexdigest() != self.pending_fingerprint:
                changed = [key for key in current if current[key] != self.pending_inputs[key]]
                raise ValueError("Girdiler işlem sırasında değişti; yeniden hesaplayın: " + ", ".join(changed))
            self.obj.InputFingerprint = self.pending_fingerprint
            self.obj.PathDigest = hashlib.sha256(self.obj.Path.toGCode().encode()).hexdigest()
            self.obj.CalculationState = "Ready"
            self.obj.Document.recompute()
            self.remember_applied()
            if self.pending_accept:
                self.finish()
        except Exception as error:
            self.backend.status.setText(str(error))
            self.obj.CalculationState = "Needs calculation"
            self.pending_accept = False

    def accept(self):
        if self.backend.process.state() != QtCore.QProcess.NotRunning:
            return False
        try:
            self.inputs_to_object()
            if self.obj.InputFingerprint and self.obj.InputFingerprint == fingerprint(self.job, self.obj):
                self.finish()
            else:
                self.pending_accept = True
                self.calculate()
        except Exception as error:
            self.backend.status.setText(str(error))
        return False

    def reject(self):
        if self.backend.process.state() != QtCore.QProcess.NotRunning:
            self.backend.reject()
            self.pending_accept = False
            return False
        for name, snapshot in self.tool_snapshots.items():
            tc = self.obj.Document.getObject(name)
            if tc is not None:
                for prop, _ in list(tc.ExpressionEngine):
                    if prop in snapshot["properties"]:
                        tc.setExpression(prop, None)
                for prop, value in snapshot["properties"].items():
                    setattr(tc, prop, value)
                for prop, expression in snapshot["expressions"]:
                    tc.setExpression(prop, expression)
        if hasattr(self, "tool_editor"):
            self.tool_editor.updateUi()
        if not self.obj.Path.Size:
            self.obj.Document.removeObject(self.obj.Name)
        else:
            for key, value in self.applied.items():
                setattr(self.obj, key, value)
        self.finish()
        return True

    def finish(self):
        global ACTIVE_PANEL
        self.backend.cleanup()
        self.backend.deleteLater()
        self.cache.cleanup()
        Gui.Control.closeDialog()
        ACTIVE_PANEL = None


def open_operation(obj):
    from freecam_native import edit
    return edit(obj)


def export_job(job, destination):
    if any(getattr(op,"FreeCAMSimulationOnly",False) and getattr(op,"Active",True) for op in job.Operations.Group):
        raise ValueError("Yönelimli yüzey önizlemesi simülasyon içindir; doğrulanmış 5 eksen CNC postu henüz yok.")
    from gcode_export import export
    import os
    operations = [op for op in job.Operations.Group if getattr(op, "Active", True)]
    if not operations:
        raise ValueError("Job içinde aktif operasyon yok.")
    if str(job.PostProcessorArgs).strip():
        raise ValueError("Bu sürüm ek PostProcessorArgs desteklemiyor; Job Edit / Output ayarını temizleyin.")
    profile_name = str(job.RustPostProcessor).lower()
    profile = {"linuxcnc": "LinuxCNC", "grbl": "GRBL"}.get(profile_name)
    if profile is None:
        raise ValueError("Job Edit / Output bölümünde linuxcnc veya grbl seçin.")
    entries = []
    tool_numbers = {}
    for obj in operations:
        if not hasattr(obj, "RustCAMOperation") or not hasattr(obj, "InputFingerprint"):
            raise ValueError(f"{obj.Label}: bu işte yalnızca FreeCAM operasyonları dışa aktarılabilir.")
        values = validate_job(job, obj)
        digest = hashlib.sha256(obj.Path.toGCode().encode()).hexdigest()
        if obj.CalculationState != "Ready" or not obj.InputFingerprint or obj.InputFingerprint != fingerprint(job, obj) or not obj.Path.Size or digest != obj.PathDigest:
            raise ValueError(f"{obj.Label}: model/takım/ayarlar değişmiş veya hesaplama eksik. Apply / Calculate kullanın.")
        identity = (obj.ToolController.Tool.Name, values["diameter"])
        if values["tool"] in tool_numbers and tool_numbers[values["tool"]] != identity:
            raise ValueError("Farklı kesici takımlar aynı takım numarasını kullanıyor.")
        tool_numbers[values["tool"]] = identity
        entries.append((obj, values))
    if profile == "GRBL" and len(tool_numbers) > 1:
        raise ValueError("GRBL için her takım ayrı Job/program olarak dışa aktarılmalı.")
    destination = Path(destination)
    fd, temporary = tempfile.mkstemp(prefix=".rustcam-job-", dir=destination.parent)
    try:
        with tempfile.TemporaryDirectory(prefix="rustcam-post-") as folder:
            with os.fdopen(fd, "w", encoding="ascii", newline="\n") as output:
                previous_values = None
                previous_coolant = None
                for index, (obj, values) in enumerate(entries):
                    source = Path(folder) / "source.txt"
                    processed = Path(folder) / "processed.nc"
                    source.write_text(obj.Path.toGCode(), encoding="ascii")
                    export(source, processed, profile=profile, rpm=round(values["rpm"]), tool=values["tool"],
                           clearance=float(obj.ClearanceHeight), offset=job.Fixtures[0] if job.Fixtures else "G54",
                           coolant=str(obj.CoolantMode))
                    tool_change = previous_values is not None and previous_values["tool"] != values["tool"]
                    coolant = str(obj.CoolantMode)
                    if tool_change:
                        output.write("M5\nM9\n")
                    elif index and previous_coolant != coolant:
                        output.write("M9\n")
                    output.write(f"(Operation {index + 1})\n")
                    with processed.open(encoding="ascii") as program:
                        lines = program
                        for line in lines:
                            line = line.rstrip("\r\n")
                            if line in ("M2", "M5", "M9"):
                                continue
                            if index:
                                if line.startswith("(") or line in ("G21 G90 G17 G94", "G21 G90 G17 G94 G91.1", "G40 G49 G80") or line in ("G54", "G55", "G56", "G57", "G58", "G59"):
                                    continue
                                if line.startswith("T") and not tool_change:
                                    continue
                                if line.startswith("S") and not tool_change and previous_values["rpm"] == values["rpm"]:
                                    continue
                                if line in ("M7", "M8") and not tool_change and previous_coolant == coolant:
                                    continue
                            output.write(line + "\n")
                    previous_values, previous_coolant = values, coolant
                output.write("M5\nM9\nM2\n")
        os.replace(temporary, destination)
        job.PostProcessorOutputFile = str(destination)
        return len(entries)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


class Command:
    def __init__(self, title, action, icon, activation="job", context="CAM_Job"):
        self.title, self.action, self.icon, self.activation = title, action, icon, activation
        self.context = context

    def GetResources(self):
        return {"MenuText": App.Qt.translate(self.context, self.title), "ToolTip": App.Qt.translate(self.context, self.title),
                "Pixmap": self.icon if self.icon.startswith("CAM_") else str(engine_ui.ROOT / "Resources/icons/rustcam.svg")}

    def IsActive(self):
        if self.activation == "always":
            return not Gui.Control.activeDialog()
        if App.ActiveDocument is None or Gui.Control.activeDialog():
            return False
        if self.activation == "document":
            return True
        if self.activation == "operation":
            return selected_operation() is not None
        return selected_job() is not None

    def Activated(self):
        try:
            ensure_idle()
            self.action()
        except Exception as error:
            App.Console.PrintError(f"FreeCAM: {error}\n")
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "FreeCAM", str(error))


def new_job_dialog():
    from Path.Main.Gui.JobDlg import JobCreate
    dialog = JobCreate()
    dialog.setupTemplate()
    dialog.setupModel()
    if dialog.exec_() == 1 and dialog.getModels():
        create_job(dialog.getModels(), dialog.getTemplate(), edit=True)


def edit_job():
    job = selected_job()
    Gui.activeDocument().setEdit(job.Name)


def tool_library():
    from Path.Tool.library.ui.dock import ToolBitLibraryDock
    ToolBitLibraryDock(selected_job(), askToolNumber=True).open()


def new_toolbit():
    from Path.Tool.toolbit.ui.cmd import CommandToolBitCreate
    CommandToolBitCreate().Activated()


def library_manager():
    from Path.Tool.library.ui.cmd import CommandLibraryEditorOpen
    CommandLibraryEditorOpen().Activated()


def add_tool():
    bit = next((item for item in Gui.Selection.getSelection() if hasattr(item, "ToolBitID") and hasattr(item, "Diameter")), None)
    add_default_tool(selected_job(), edit=True, bit=bit)


def new_operation(kind):
    job = selected_job()
    faces = selected_faces(job)
    obj = create_operation(job, kind, faces)
    Gui.Selection.clearSelection()
    Gui.Selection.addSelection(obj)
    open_operation(obj)


def move_operation(direction):
    obj, job = selected_operation(), selected_job()
    group = list(job.Operations.Group)
    index = group.index(obj)
    target = index + direction
    if 0 <= target < len(group):
        job.Document.openTransaction("Reorder FreeCAM operation")
        group[index], group[target] = group[target], group[index]
        job.Operations.Group = group
        job.Document.recompute()
        job.Document.commitTransaction()


def toggle_operation():
    obj = selected_operation()
    obj.Document.openTransaction("Toggle FreeCAM operation")
    obj.Active = not obj.Active
    obj.ViewObject.Visibility = obj.Active
    obj.Document.recompute()
    obj.Document.commitTransaction()


def post_dialog():
    job = selected_job()
    if any(getattr(op,'FreeCAMNative',False)and getattr(op,'Active',True)and not str(getattr(op,'FreeCAMStatus','')).startswith(('Ready','Partial'))for op in job.Operations.Group):
        raise ValueError(tr('Apply every active FreeCAM operation successfully before postprocessing.'))
    if any(getattr(op,'FreeCAMNative',False)and getattr(op,'Active',True)and str(getattr(op,'FreeCAMBackend','')).startswith(('Native','Rust regeneration'))for op in job.Operations.Group):
        raise ValueError(tr('Regenerate the operation with the independent Rust engine before postprocessing.'))
    if not getattr(job,'RustCAMJob',False)or any(getattr(op,'FreeCAMNative',False)or not getattr(op,'RustCAMOperation','')for op in job.Operations.Group):
        if any(getattr(op,'FreeCAMMotionMode',0)or getattr(op,'FreeCAMSimulationOnly',False)for op in job.Operations.Group if getattr(op,'Active',True)):
            raise ValueError(tr('Oriented Rust previews cannot be postprocessed.'))
        from Path.Post.Command import CommandPathPost
        Gui.Selection.clearSelection();Gui.Selection.addSelection(job)
        return CommandPathPost().Activated()
    destination, _ = QtWidgets.QFileDialog.getSaveFileName(Gui.getMainWindow(), "Post Process", "freecam-job.nc", "G-code (*.nc *.gcode *.tap)")
    if destination:
        count = export_job(job, destination)
        App.Console.PrintMessage(f"FreeCAM: {count} operation(s) exported to {destination}\n")


def simulate_job(simulation_kind="tool"):
    from freecam_simulation import open_simulation
    return open_simulation(selected_job(),simulation_kind)


def surface_finish(mode=0, pocket=False):
    from freecam_native import create
    return create('pocket'if pocket else'surface',mode,pocket)

def native_operation(kind):
    from freecam_native import create
    return create(kind)


def machine_example(axes, collision=False):
    from freecam_multiaxis import create_example
    from freecam_simulation import open_simulation
    job,op=create_example(axes,collision)
    return open_simulation(job,"machine")


def register():
    startup()
    commands = {
        "RustCAM_Profile": Command("Profile", lambda: native_operation("profile"), "CAM_Profile", context="CAM_Profile"),
        "RustCAM_PocketShape": Command("Pocket Shape", lambda: native_operation("pocketshape"), "CAM_Pocket", context="CAM_Pocket_Shape"),
        "FreeCAM_Surface3D": Command("3D Surface", lambda: surface_finish(0), "CAM_Surface", context="CAM_Surface"),
        "FreeCAM_Pocket5Axis": Command("5 Axis Pocket", lambda: surface_finish(2, True), "CAM_3DPocket"),
        "FreeCAM_Surface5Axis": Command("5 Axis Surface", lambda: surface_finish(2), "CAM_Surface"),
        "FreeCAM_SurfaceIndexed": Command("3+2 Surface", lambda: surface_finish(1), "CAM_Surface"),
        "FreeCAM_SurfaceFinish": Command("Surface", surface_finish, "CAM_Surface"),
        "FreeCAM_Example3Axis": Command("VF-2 / 3 Axis example", lambda: machine_example(3), "CAM_Job", "always"),
        "FreeCAM_Example5Axis": Command("UMC-750 / 5 Axis example", lambda: machine_example(5), "CAM_Job", "always"),
        "FreeCAM_CollisionExample": Command("Collision example", lambda: machine_example(5,True), "CAM_Simulator", "always"),
        "FreeCAM_MachineSetup": Command("Machine Setup",lambda:__import__('freecam_machine_gui').open_setup(),"CAM_Machine","operation","FreeCAM"),
        "FreeCAM_OrientationKeys": Command("Local Orientation Keys", lambda:__import__('freecam_keys_gui').open_editor(), "CAM_Surface", "operation", "FreeCAM"),
        "FreeCAM_StockAnalysis": Command("Machined Stock / Next Tool Map", lambda:__import__('freecam_stock_gui').open_analysis(selected_job()), "CAM_Simulator"),
        "FreeCAM_RestMachining": Command("Rest Machining", lambda:__import__('freecam_stock_gui').enable_rest(), "CAM_Pocket", "operation"),
        "FreeCAM_Simulate": Command("Tool Simulation", simulate_job, "CAM_Simulator",context="FreeCAM"),
        "FreeCAM_MachineSimulate": Command("Machine Simulation", lambda:simulate_job("machine"), "CAM_Machine",context="FreeCAM"),
        "RustCAM_NewJob": Command("New Job", new_job_dialog, "CAM_Job", "document"),
        "RustCAM_EditJob": Command("Job Edit", edit_job, "CAM_Job"),
        "RustCAM_AddTool": Command("Tool Controller", add_tool, "CAM_ToolController", context="CAM_ToolController"),
        "RustCAM_NewToolbit": Command("New Toolbit", new_toolbit, "CAM_ToolBit", "document", "CAM_ToolBitCreate"),
        "RustCAM_ToolLibrary": Command("Add Toolbit…", tool_library, "CAM_ToolTable", context="CAM_ToolBitDock"),
        "RustCAM_LibraryManager": Command("Toolbit Library Manager", library_manager, "CAM_ToolTable", "document", "CAM_ToolBitLibraryOpen"),
        "RustCAM_Face": Command("Face", lambda: native_operation("facing"), "CAM_Face", context="CAM_MillFace"),
        "RustCAM_Pocket3D": Command("3D Pocket", lambda: native_operation("pocket"), "CAM_3DPocket", context="CAM_Pocket3D"),
        "RustCAM_EditOperation": Command("Edit Operation", lambda: open_operation(selected_operation()), "CAM_Job", "operation"),
        "RustCAM_MoveUp": Command("Move Operation Up", lambda: move_operation(-1), "CAM_Job", "operation"),
        "RustCAM_MoveDown": Command("Move Operation Down", lambda: move_operation(1), "CAM_Job", "operation"),
        "RustCAM_Toggle": Command("Enable / Disable Operation", toggle_operation, "CAM_Job", "operation"),
        "RustCAM_Post": Command("Post Process", post_dialog, "CAM_Post"),
    }
    class OperationGroup:
        def __init__(self, title, commands):self.title,self.commands=title,commands
        def GetResources(self):return {"MenuText": tr(self.title), "ToolTip": tr(self.title), "Pixmap":"CAM_Surface"}
        def GetCommands(self):return self.commands
        def IsActive(self):return selected_job() is not None and not Gui.Control.activeDialog()
        def Activated(self,index):Gui.runCommand(self.commands[index])
        def GetDefaultCommand(self):return 0
        def GetGroupCommand(self):return True
    Gui.addCommand("FreeCAM_3DGroup", OperationGroup("3 Axis", ("RustCAM_Pocket3D","FreeCAM_Surface3D")))
    Gui.addCommand("FreeCAM_5AxisGroup", OperationGroup("5 Axis", ("FreeCAM_Pocket5Axis","FreeCAM_Surface5Axis","FreeCAM_SurfaceIndexed")))
    for name, command in commands.items():
        Gui.addCommand(name, command)
