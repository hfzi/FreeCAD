# SPDX-License-Identifier: LGPL-2.1-or-later
"""Exact CAD sections + the same Path.Area Offset kernel used by CAM.

Executed in FreeCADCmd, never in the interactive document's GUI thread.
Writes bounded line/arc records for Rust; never copies a native rapid move.
"""
import json
import math
import os
from pathlib import Path as FilePath
import struct
import time


def depths(c):
    total = c["top"] - c["bottom"]
    finish = c.get("finish_step", 0.0)
    if not 0 <= finish <= total or c["stepdown"] <= 0:
        raise ValueError("Invalid depth parameters")
    rough = math.ceil((total - finish) / c["stepdown"])
    if rough > min(1_000_000, int(c["memory_mb"])*1024*1024//512):
        raise ValueError("Too many Offset depth layers")
    values = [max(c["bottom"] + finish, c["top"] - (i + 1) * c["stepdown"]) for i in range(rough)]
    if finish:
        values.append(c["bottom"])
    return values


def run(job):
    import FreeCAD as App
    import Part
    import Path
    c = job["config"]
    tolerance = float(job["tolerance"])
    radial = float(job.get("radial_stock", 0))
    if not 0.001 <= tolerance <= 1 or radial < 0 or not math.isfinite(radial):
        raise ValueError("Invalid geometry tolerance or stock allowance")
    if c.get("start_at", "Edge") not in ("Center", "Edge"):
        raise ValueError("Invalid StartAt")
    if c["diameter"] <= 0 or not 0 < c["stepover"] <= c["diameter"]:
        raise ValueError("Invalid tool diameter or step over")
    budget = int(c["memory_mb"]) * 1024 * 1024
    model_file = FilePath(job["brep"])
    if model_file.stat().st_size > budget // 2:
        raise ValueError("CAD model exceeds working-data budget")
    model = Part.Shape()
    model.read(str(model_file))
    if model.isNull() or not model.Solids:
        raise ValueError("Offset requires a solid final model")
    if c["clearance"] <= max(model.BoundBox.ZMax, c["top"]):
        raise ValueError("Clearance must exceed model and stock")
    heights = depths(c)
    lower = min(c["bottom"], model.BoundBox.ZMin) - max(1, tolerance * 10)
    upper = max(c["top"], model.BoundBox.ZMax) + max(1, tolerance * 10)
    stock = Part.makeBox(c["xmax"]-c["xmin"], c["ymax"]-c["ymin"], upper-lower,
                         App.Vector(c["xmin"], c["ymin"], lower))
    removal = stock.cut(model)
    if job.get("region"):
        footprint = Part.Shape()
        footprint.read(str(job["region"]))
        volumes = []
        for face in footprint.Faces:
            if not isinstance(face.Surface, Part.Plane) or face.BoundBox.ZLength > 1e-6:
                raise ValueError("Selected face must be horizontal and planar")
            base = face.copy()
            base.translate(App.Vector(0, 0, lower - base.BoundBox.ZMin))
            volumes.append(base.extrude(App.Vector(0, 0, upper-lower)))
        if not volumes:
            raise ValueError("Selected region is empty")
        region = volumes[0]
        for volume in volumes[1:]:
            region = region.fuse(volume)
        removal = (stock if job.get("facing") or job.get("operation") == "profile" else removal).common(region)

    output_file = FilePath(job["contours"])
    count = arcs = 0
    started = time.perf_counter()
    with output_file.open("wb+") as output:
        output.write(b"RCAREA01" + struct.pack("<Q", 0))
        for layer, z in enumerate(heights):
            wires = removal.slice(App.Vector(0,0,1), z)
            if not wires:
                continue
            faces = Part.makeFace(wires, "Part::FaceMakerBullseye").Faces
            faces.sort(key=lambda face: (face.BoundBox.XMin, face.BoundBox.YMin))
            for face in faces:
                # Parameters match Path.Op.PocketBase.areaOpAreaParams.
                area = Path.Area(Fill=0, Coplanar=0, PocketMode={"Offset": 2, "ZigZag": 1, "Line": 5}[c.get("pattern", "Offset")], Angle=c.get("angle", 0), SectionCount=-1,
                                 FitArcs=True, Accuracy=tolerance, ToolRadius=c["diameter"]/2,
                                 PocketStepover=c["stepover"], PocketExtraOffset=radial+tolerance,
                                 FromCenter=c.get("start_at", "Edge") == "Center")
                area.setPlane(face)
                area.add(face)
                if job.get("operation") == "profile":
                    # OCCT supplies exact offset curves; Rust validates and emits
                    # depth/feed/retract motions through the same contour protocol.
                    distance=c["diameter"]/2 + radial + tolerance
                    paths = face.makeOffset2D(-distance, join=0, fill=False)
                    if paths.isNull()or paths.BoundBox.XLength<face.BoundBox.XLength:
                        paths=face.makeOffset2D(distance,join=0,fill=False)
                    if paths.isNull()or paths.BoundBox.XLength<face.BoundBox.XLength:
                        raise ValueError("External profile offset could not be constructed")
                else:
                    paths = area.getShape()
                if not paths.Wires:
                    continue
                # This first implementation supports upward-accessible pockets.
                # Reject undercuts rather than passing a cylinder through an overhang.
                prism = face.extrude(App.Vector(0,0,upper-z))
                if job.get("operation") != "profile" and not job.get("facing") and prism.common(model).Volume > max(1e-6, tolerance**3):
                    raise ValueError("This region contains an overhang/undercut; vertical Offset cannot reach it")
                # makePocket preserves CAM's FromCenter ordering for every region.
                for wire in paths.Wires:
                    path = Path.fromShapes(shapes=[wire], arc_plane=1,
                                           orientation=1 if c.get("cut_mode", "Climb") == "Climb" else 0,
                                           preamble=False, feedrate=c["feed"], feedrate_v=c["plunge"],
                                           deflection=tolerance)
                    start = None
                    segments = []
                    for command in path.Commands:
                        if command.Name not in ("G1", "G2", "G3"):
                            continue
                        p = command.Parameters
                        if start is None:
                            if command.Name != "G1" or "X" not in p or "Y" not in p:
                                raise ValueError("Native contour did not provide a start point")
                            start = (p["X"], p["Y"])
                            continue
                        if abs(p.get("Z", z)-z) > 1e-6:
                            raise ValueError("Native contour left its section plane")
                        segments.append((int(command.Name[1:]), p["X"], p["Y"], p.get("I",0), p.get("J",0)))
                    if start is None or not segments:
                        continue
                    output.write(struct.pack("<Q3dQ", layer, z, *start, len(segments)))
                    for segment in segments:
                        output.write(struct.pack("<B4d", *segment))
                        arcs += segment[0] in (2,3)
                    count += 1
                    if output.tell() > budget // 2 or count > 1_000_000:
                        raise ValueError("Native contours exceed working-data budget")
        if not count:
            raise ValueError("No accessible Offset region at these depths")
        output.seek(8)
        output.write(struct.pack("<Q", count))
    return dict(ok=True, contours=count, arcs=arcs, layers=len(heights),
                seconds=round(time.perf_counter()-started, 4), backend="CAM Path.Area")


if __name__ == "__main__" or "RUSTCAM_GEOMETRY_JOB" in os.environ:
    job = json.loads(FilePath(os.environ["RUSTCAM_GEOMETRY_JOB"]).read_text(encoding="utf-8"))
    try:
        result = run(job)
    except Exception as error:
        result = dict(ok=False, error=str(error))
    FilePath(job["status"]).write_text(json.dumps(result), encoding="utf-8")
    print(json.dumps(result))
