# SPDX-License-Identifier: LGPL-2.1-or-later
"""Qt main thread owns documents; QProcess owns the cancellable Rust worker."""
import json
import os
from pathlib import Path
import tempfile
import struct
import sys

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

_dialogs = []
ROOT = Path(__file__).resolve().parent


class FacingDialog(QtWidgets.QDialog):
    def __init__(self):
        super().__init__(Gui.getMainWindow())
        self.setWindowTitle("FreeCAM — Yüzey ve 3B cep boşaltma")
        self.setMinimumWidth(510)
        self.doc = App.ActiveDocument
        self.temp = None
        self.cancelled = False
        self.phase = "engine"
        self.workspace = None
        self.operation = None
        self.result_file = None
        self.process = QtCore.QProcess(self)
        self.process.finished.connect(self.worker_finished)
        self.process.errorOccurred.connect(self.process_error)
        self.process.started.connect(self.send_request)
        layout = QtWidgets.QVBoxLayout(self)
        note = QtWidgets.QLabel(
            "Yüzey: dikdörtgen alan üzerinde sürekli zikzak.\n"
            "3B cep: seçili nihai modelin ceplerini katman katman boşaltır.\n"
            "3B cep için düz uçlu, merkezden dalabilen freze kullanılır."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        controls = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(controls)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(controls)
        layout.addWidget(scroll)
        self.resize(610, 820)
        self.mode = QtWidgets.QComboBox()
        self.mode.addItems(["Yüzey frezeleme — Rust", "3B cep kaba boşaltma — OpenCAMLib + Rust"])
        form.addRow("Operasyon", self.mode)
        bounds = (0.0, 100.0, 0.0, 100.0, 0.0)
        selection = Gui.Selection.getSelection()
        selected = selection[0] if selection else None
        if selected is not None and hasattr(selected, "PreviewFile"):
            self.operation = selected
            self.result_file = Path(selected.PreviewFile)
            if getattr(selected, "RustCAMOperation", "") == "pocket":
                self.mode.setCurrentIndex(1)
        self.source = selected if selected is not None and hasattr(selected, "Shape") else getattr(selected, "Source", None)
        if self.source is not None and not self.source.Shape.isNull():
            box = self.source.Shape.BoundBox
            bounds = box.XMin, box.XMax, box.YMin, box.YMax, box.ZMax
        xmin, xmax, ymin, ymax, top = bounds
        defaults = [
            ("xmin", "X başlangıç (mm)", xmin), ("xmax", "X bitiş (mm)", xmax),
            ("ymin", "Y başlangıç (mm)", ymin), ("ymax", "Y bitiş (mm)", ymax),
            ("top", "Üst Z (mm)", top), ("bottom", "Son Z (mm)", top - 1),
            ("diameter", "Takım çapı (mm)", 6), ("stepover", "Yanal adım (mm)", 3),
            ("stepdown", "Derinlik adımı (mm)", 0.5),
            ("clearance", "Güvenli Z (mm)", top + 5),
            ("feed", "Kesme ilerlemesi (mm/dk)", 500),
            ("plunge", "Dalış ilerlemesi (mm/dk)", 100),
        ]
        self.fields = {}
        for name, label, value in defaults:
            widget = QtWidgets.QDoubleSpinBox()
            widget.setDecimals(6)
            widget.setRange(-1e9, 1e9)
            widget.setValue(value)
            self.fields[name] = widget
            form.addRow(label, widget)
        saved = {}
        if self.operation is not None:
            try:
                saved = json.loads(self.operation.Parameters)
                for key, widget in self.fields.items():
                    if key in saved:
                        widget.setValue(saved[key])
            except (ValueError, AttributeError):
                pass
        self.sampling = QtWidgets.QDoubleSpinBox()
        self.sampling.setRange(0.01, 100)
        self.sampling.setDecimals(3)
        self.sampling.setValue(saved.get("sampling", 0.5))
        form.addRow("3B örnekleme aralığı (mm)", self.sampling)
        self.tolerance = QtWidgets.QDoubleSpinBox()
        self.tolerance.setRange(0.001, 1)
        self.tolerance.setDecimals(3)
        self.tolerance.setValue(saved.get("tolerance", 0.05))
        form.addRow("3B ağ toleransı (mm)", self.tolerance)
        self.threads = QtWidgets.QSpinBox()
        self.threads.setRange(0, 256)
        self.threads.setSpecialValueText("Otomatik — kullanılabilir tüm çekirdekler")
        self.threads.setValue(saved.get("threads", 0))
        form.addRow("İş parçacığı", self.threads)
        self.memory = QtWidgets.QSpinBox()
        self.memory.setRange(16, 4096)
        self.memory.setValue(saved.get("memory_mb", 16))
        form.addRow("Rust çalışma verisi bütçesi (MiB)", self.memory)
        self.preview = QtWidgets.QCheckBox("Sonucu belgede göster (en fazla 100.000 hareket)")
        self.preview.setChecked(True)
        layout.addWidget(self.preview)
        self.status = QtWidgets.QLabel("Hazır")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.run_button = QtWidgets.QPushButton("Takım yolunu hesapla")
        self.run_button.clicked.connect(self.start)
        layout.addWidget(self.run_button)
        self.post = QtWidgets.QComboBox()
        self.post.addItems(["LinuxCNC", "GRBL"])
        form.addRow("G-code profili", self.post)
        self.rpm = QtWidgets.QSpinBox()
        self.rpm.setRange(1, 100000)
        self.rpm.setValue(10000)
        form.addRow("Mil devri (dev/dk)", self.rpm)
        self.tool = QtWidgets.QSpinBox()
        self.tool.setRange(1, 999)
        self.tool.setValue(1)
        form.addRow("Takım numarası", self.tool)
        self.offset = QtWidgets.QComboBox()
        self.offset.addItems([f"G{n}" for n in range(54, 60)])
        form.addRow("İş koordinatı", self.offset)
        self.export_button = QtWidgets.QPushButton("G-code dışa aktar (.nc)")
        self.export_button.setEnabled(self.result_file is not None and self.result_file.is_file())
        self.export_button.clicked.connect(self.export_gcode)
        layout.addWidget(self.export_button)
        self.close_button = QtWidgets.QPushButton("Kapat")
        self.close_button.clicked.connect(self.reject)
        layout.addWidget(self.close_button)

    def start(self):
        if self.mode.currentIndex()==1 or getattr(self,'source',None)is not None or getattr(self,'region_shape',None)is not None:
            raise RuntimeError('Legacy native CAM sampling is disabled. Use the FreeCAM operation commands.')
        executable = Path(os.environ.get("RUSTCAM_ENGINE", str(
            __import__('freecam_runtime').engine_path('rustcam-engine')
        )))
        if not executable.is_file():
            self.status.setText("Rust motoru bulunamadı. Önce engine klasöründe cargo build --release çalıştırın.")
            return
        self.engine = executable
        self.kind = "pocket" if self.mode.currentIndex() == 1 else "facing"
        if self.kind == "pocket" and self.source is None:
            self.status.setText("3B cep için cepleri ve kavisli tabanı içeren nihai katı modeli seçin.")
            return
        destination = getattr(self, "compute_destination", None)
        if destination is None:
            destination, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Takım yolu önizlemesini kaydet", "freecam-preview.txt", "Preview (*.txt)"
            )
        if not destination:
            return
        self.destination = Path(destination)
        self.request = {key: widget.value() for key, widget in self.fields.items()}
        self.preview_updated = False
        self.request.update(threads=self.threads.value(), memory_mb=self.memory.value())
        self.request.update(getattr(self, "engine_options", {}))
        self.want_preview = self.preview.isChecked()
        # Same directory permits atomic replacement after a successful worker exit.
        try:
            fd, name = tempfile.mkstemp(prefix=".rustcam-", suffix=".tmp", dir=self.destination.parent)
            os.close(fd)
        except OSError as error:
            self.status.setText(f"Çıktı dosyası oluşturulamadı: {error}")
            return
        self.temp = Path(name)
        self.cancelled = False
        self.phase = "engine"
        self.sampling_details = ""
        self.process.setStandardOutputFile(str(self.temp))
        self.process.setProgram(str(executable))
        self.process.setArguments([])
        if self.kind == "pocket" or getattr(self, "region_shape", None) is not None:
            try:
                self.prepare_pocket()
            except Exception as error:
                self.cleanup()
                self.status.setText(f"3B cep hazırlanamadı: {error}")
                return
        self.run_button.setEnabled(False)
        self.export_button.setEnabled(False)
        self.close_button.setText("İptal")
        self.status.setText("Rust motoru çalışıyor…")
        self.process.start()

    def send_request(self):
        if self.phase != "engine":
            self.process.closeWriteChannel()
            return
        data = "".join(f"{key}={value}\n" for key, value in self.request.items() if key != "operation")
        self.process.write(data.encode("utf-8"))
        self.process.closeWriteChannel()

    def cleanup(self):
        if self.temp is not None:
            self.temp.unlink(missing_ok=True)
            self.temp = None
        if self.workspace is not None:
            self.workspace.cleanup()
            self.workspace = None

    def prepare_pocket(self):
        self.workspace = tempfile.TemporaryDirectory(prefix="rustcam-pocket-")
        directory = Path(self.workspace.name)
        region = getattr(self, "region_shape", None)
        if self.request.get("pattern") == "Offset" or region is not None:
            brep = directory / "model.brep"
            self.source.Shape.exportBrep(str(brep))
            contours = directory / "contours.bin"
            self.geometry_status = directory / "status.json"
            job = dict(operation=self.request.get("operation", "pocket"), config=self.request.copy(), tolerance=self.tolerance.value(),
                       radial_stock=getattr(self, "radial_stock", 0.0), brep=str(brep),
                       contours=str(contours), status=str(self.geometry_status))
            if region is not None:
                region_path = directory / "region.brep"
                region.exportBrep(str(region_path))
                job["region"] = str(region_path)
                job["facing"] = self.kind == "facing"
            job_path = directory / "job.json"
            job_path.write_text(json.dumps(job), encoding="utf-8")
            executable = Path(App.getHomePath()) / "bin" / ("FreeCADCmd.exe" if os.name == "nt" else "FreeCADCmd")
            if not executable.is_file():
                raise RuntimeError("CAM Offset için FreeCADCmd bulunamadı.")
            environment = QtCore.QProcessEnvironment.systemEnvironment()
            environment.insert("RUSTCAM_GEOMETRY_JOB", str(job_path))
            environment.insert("OPENBLAS_NUM_THREADS", "1")
            self.process.setProcessEnvironment(environment)
            self.process.setProgram(str(executable))
            self.process.setArguments(["--user-cfg", str(directory / "user.cfg"), "--system-cfg", str(directory / "system.cfg"), str(ROOT / "cad_offset_worker.py")])
            self.request["contours"] = str(contours)
            self.phase = "native-offset"
            return
        mesh_path = directory / "model.mesh"
        heightmap = directory / "heights.bin"
        self.status.setText("Seçili model üçgenleniyor…")
        # Meshing can update OCCT flags/tolerances and caches. Never mesh the
        # document's shared shape in place; isolate it from the user's model.
        mesh_shape = self.source.Shape.copy(copyGeom=True, copyMesh=False)
        vertices, triangles = mesh_shape.tessellate(self.tolerance.value())
        if len(triangles) * 1024 > self.request["memory_mb"] * 1024 * 1024:
            raise ValueError("Model yoğun: RAM bütçesini veya ağ toleransını artırın.")
        with mesh_path.open("wb") as stream:
            stream.write(b"RCAMMESH" + struct.pack("<Q", len(triangles)))
            for triangle in triangles:
                stream.write(struct.pack("<9d", *(coordinate for index in triangle
                                                   for coordinate in (vertices[index].x, vertices[index].y, vertices[index].z))))
        job = dict(config=self.request.copy(), sampling=self.sampling.value(),
                   tolerance=self.tolerance.value(), model_top=self.source.Shape.BoundBox.ZMax,
                   mesh=str(mesh_path), heightmap=str(heightmap), radial_stock=getattr(self, "radial_stock", 0.0))
        job_path = directory / "job.json"
        job_path.write_text(json.dumps(job), encoding="utf-8")
        candidates = [Path(sys.prefix) / "python.exe", Path(sys.prefix) / "bin/python",
                      Path(App.getHomePath()).parent / "python.exe"]
        python = next((p for p in candidates if p.is_file()), None)
        if python is None:
            raise RuntimeError("OpenCAMLib içeren Python bulunamadı.")
        self.request["heightmap"] = str(heightmap)
        self.process.setProgram(str(python))
        self.process.setArguments([str(ROOT / "ocl_worker.py"), str(job_path)])
        self.phase = "sampling"

    def process_error(self, error):
        if error == QtCore.QProcess.FailedToStart:
            self.cleanup()
            self.run_button.setEnabled(True)
            self.close_button.setText("Kapat")
            self.status.setText(self.process.errorString())

    def worker_finished(self, code, exit_status):
        details = bytes(self.process.readAllStandardError()).decode("utf-8", errors="replace")
        if self.phase == "native-offset" and not self.cancelled and code == 0:
            try:
                result = json.loads(self.geometry_status.read_text(encoding="utf-8"))
                if not result.get("ok"):
                    raise RuntimeError(result.get("error", "CAM Offset başarısız."))
                details = f"CAM Offset: {result['contours']} contours, {result['arcs']} arcs, {result['seconds']} s\n"
            except Exception as error:
                code = 1
                details = str(error)
        if self.phase in ("sampling", "native-offset") and not self.cancelled and code == 0 and exit_status == QtCore.QProcess.NormalExit:
            self.sampling_details = details
            self.phase = "engine"
            self.process.setProgram(str(self.engine))
            self.process.setArguments([])
            self.status.setText("Rust: 3B cep katmanları hesaplanıyor…")
            self.process.start()
            return
        self.run_button.setEnabled(True)
        self.close_button.setText("Kapat")
        if self.cancelled or code != 0 or exit_status != QtCore.QProcess.NormalExit:
            self.cleanup()
            self.status.setText("İptal edildi." if self.cancelled else details or "Rust motoru durdu.")
            return
        try:
            os.replace(self.temp, self.destination)
            self.temp = None
            self.result_file = self.destination
            self.result_clearance = self.request["clearance"]
            self.export_button.setEnabled(True)
            message = f"Kaydedildi: {self.destination}\n{getattr(self, 'sampling_details', '')}{details}"
            if self.want_preview:
                if self.destination.stat().st_size > 8 * 1024 * 1024:
                    message += "\nBüyük sonuç dosyada tutuldu; arayüz önizlemesi atlandı."
                elif App.getDocument(self.doc.Name) is not self.doc:
                    message += "\nHedef belge kapatıldı; sonuç dosyada tutuldu."
                else:
                    message += self.add_preview()
            self.status.setText(message)
            self.cleanup()
        except Exception as error:
            self.cleanup()
            self.status.setText(f"Sonuç işlenemedi: {error}")

    def add_preview(self):
        import Path as CAMPath
        import PathGui  # Registers CAM's native view provider for Path::Feature.

        text = self.destination.read_text(encoding="ascii")
        if text.count("\n") > 100_000:
            return "\nÖnizleme hareket sınırını aşıyor; sonuç dosyada tutuldu."
        toolpath = CAMPath.Path(text)
        self.doc.openTransaction("FreeCAM facing preview")
        try:
            kind = self.request.get("operation", getattr(self, "kind", "facing"))
            obj = self.operation
            if obj is None:
                matches = [item for item in self.doc.Objects
                           if getattr(item, "RustCAMOperation", "") == kind and getattr(item, "Source", None) == self.source]
                obj = matches[-1] if matches else None
            if obj is None:
                obj = self.doc.addObject("Path::Feature", "RustCAMPocket" if kind == "pocket" else "RustCAMFacing")
            self.operation = obj
            if not getattr(self, "preserve_label", False):
                obj.Label = "FreeCAM — 3D Pocket" if kind == "pocket" else "FreeCAM — Facing"
            obj.Path = toolpath
            for property_type, name in [("App::PropertyString", "Parameters"), ("App::PropertyFile", "PreviewFile"),
                                        ("App::PropertyString", "RustCAMOperation"), ("App::PropertyLink", "Source")]:
                if not hasattr(obj, name):
                    obj.addProperty(property_type, name, "RustCAM")
            parameters = {key: value for key, value in self.request.items() if key not in ("heightmap", "contours")}
            parameters.update(sampling=self.sampling.value(), tolerance=self.tolerance.value())
            obj.Parameters = json.dumps(parameters, sort_keys=True)
            obj.RustCAMOperation = kind
            obj.Source = self.source
            obj.setEditorMode("Parameters", 1)
            obj.PreviewFile = str(self.destination)
            # Hide legacy 0.1 previews rather than deleting user document objects.
            for old in self.doc.Objects:
                if kind == "facing" and old != obj and old.Name.startswith("RustCAMFacing") and not getattr(old, "RustCAMOperation", ""):
                    try:
                        prior = json.loads(old.Parameters)
                        if all(prior.get(key) == self.request.get(key) for key in ("xmin", "xmax", "ymin", "ymax", "top", "bottom")):
                            old.ViewObject.Visibility = False
                    except (AttributeError, ValueError):
                        pass
            self.doc.recompute()
            self.doc.commitTransaction()
            self.preview_updated = True
            Gui.getDocument(self.doc.Name).activeView().fitAll()
            return "\nTakım yolu belgeye eklendi."
        except Exception:
            self.doc.abortTransaction()
            raise

    def export_gcode(self):
        if self.result_file is None:
            return
        destination, _ = QtWidgets.QFileDialog.getSaveFileName(self, "G-code dışa aktar", "rustcam.nc", "G-code (*.nc *.gcode *.tap)")
        if not destination:
            return
        try:
            from gcode_export import export
            clearance = getattr(self, "result_clearance", None)
            if clearance is None and self.operation is not None:
                clearance = json.loads(self.operation.Parameters)["clearance"]
            if clearance is None:
                raise ValueError("Önce takım yolunu hesaplayın.")
            count = export(self.result_file, destination, profile=self.post.currentText(),
                           rpm=self.rpm.value(), tool=self.tool.value(), clearance=clearance,
                           offset=self.offset.currentText())
            self.status.setText(f"G-code kaydedildi: {destination}\n{count} hareket — {self.post.currentText()}")
        except Exception as error:
            self.status.setText(f"G-code aktarılamadı: {error}")

    def reject(self):
        if self.process.state() != QtCore.QProcess.NotRunning:
            self.cancelled = True
            self.process.kill()
            self.status.setText("İptal ediliyor…")
            return
        self.cleanup()
        super().reject()
        if self in _dialogs:
            _dialogs.remove(self)


class FacingCommand:
    def GetResources(self):
        return {
            "Pixmap": str(ROOT / "Resources" / "icons" / "rustcam.svg"),
            "MenuText": "Yüzey / 3B cep ve G-code",
            "ToolTip": "Rust yüzey frezeleme, 3B cep kaba boşaltma ve G-code dışa aktarma",
        }

    def IsActive(self):
        return True

    def Activated(self):
        from freecam_native import create
        return create('facing')


def register():
    Gui.addCommand("RustCAM_Facing", FacingCommand())
