# SPDX-License-Identifier: LGPL-2.1-or-later
"""Isolated native OpenCAMLib sampling; no FreeCAD document or GUI access."""
import json
import math
import os
from pathlib import Path
import struct
import sys
import time


def sample(job):
    try:
        import opencamlib as ocl
    except ImportError:
        import ocl
    c = job["config"]
    if any(not math.isfinite(float(v)) or abs(float(v)) > 1e9 for v in c.values() if isinstance(v, (float, int))):
        raise ValueError("Invalid numeric configuration")
    if c["stepover"] <= 0 or c["stepover"] > c["diameter"] or c["stepdown"] <= 0 or c["bottom"] >= c["top"]:
        raise ValueError("Invalid steps, tool or depths")
    if c["feed"] <= 0 or c["plunge"] <= 0 or not 16 <= c["memory_mb"] <= 4096 or not 0 <= c["threads"] <= 256:
        raise ValueError("Invalid feed or resource budget")
    budget = int(c["memory_mb"]) * 1024 * 1024
    sampling = float(job["sampling"])
    tolerance = float(job["tolerance"])
    pattern = c.get("pattern", "ZigZag")
    if pattern == "Offset":
        raise ValueError("Offset uses the native CAM CAD worker; a sampled height map is not an Offset boundary")
    angle = float(c.get("angle", 0)) if pattern != "Offset" else 0.0
    radial = float(job.get("radial_stock", 0))
    if radial < 0 or not math.isfinite(radial):
        raise ValueError("Invalid radial stock to leave")
    if not 0.01 <= sampling <= c["diameter"] or not 0.001 <= tolerance <= 1:
        raise ValueError("Sampling must be 0.01..tool diameter; tolerance 0.001..1 mm")
    if c["clearance"] <= job["model_top"]:
        raise ValueError("Clearance must exceed the entire selected model")
    # Inflate a cylindrical cutter by half a sample plus mesh tolerance. Every
    # point between adjacent samples is covered by at least one tested disk.
    if pattern == "Offset":
        sampling = min(sampling, c["stepover"])
    inflation = sampling / 2 + tolerance + radial
    margin = c["diameter"] / 2 + inflation
    x0, x1 = c["xmin"] + margin, c["xmax"] - margin
    y0, y1 = c["ymin"] + margin, c["ymax"] - margin
    if x1 <= x0 or y1 <= y0:
        raise ValueError("Tool does not fit inside the pocket stock bounds")
    cos, sin = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    projected = [(cos*x+sin*y, -sin*x+cos*y) for x,y in ((x0,y0),(x1,y0),(x0,y1),(x1,y1))]
    u0,u1 = min(p[0] for p in projected), max(p[0] for p in projected)
    v0,v1 = min(p[1] for p in projected), max(p[1] for p in projected)
    nx = math.ceil((u1 - u0) / sampling) + 1
    ny = math.ceil((v1 - v0) / (sampling if pattern == "Offset" else c["stepover"])) + 1
    if pattern == "Offset" and nx * ny * 256 > budget // 2:
        raise ValueError("Offset grid exceeds RAM budget; increase sampling or RAM")
    if nx * ny * 8 + 56 > budget // 2:
        raise ValueError("Height map exceeds RAM budget: increase sampling or RAM")
    dx, dy = (u1 - u0) / (nx - 1), (v1 - v0) / (ny - 1)
    surface = ocl.STLSurf()
    with open(job["mesh"], "rb") as stream:
        if stream.read(8) != b"RCAMMESH":
            raise ValueError("Invalid mesh")
        triangles, = struct.unpack("<Q", stream.read(8))
        if triangles * 1024 > budget:
            raise ValueError("Mesh exceeds estimated OCL working budget; increase tolerance or RAM")
        for _ in range(triangles):
            v = struct.unpack("<9d", stream.read(72))
            surface.addTriangle(ocl.Triangle(ocl.Point(*v[0:3]), ocl.Point(*v[3:6]), ocl.Point(*v[6:9])))
    cutter = ocl.CylCutter(c["diameter"] + 2 * inflation,
                           max(100.0, c["clearance"] - c["bottom"] + 10))
    threads = min(256, int(c["threads"]) or os.cpu_count() or 1)
    batch_size = max(256, min(32768, budget // 2048))
    start = time.perf_counter()
    with open(job["heightmap"], "wb") as output:
        output.write(b"RCHMAP02" + struct.pack("<7d", nx, ny, u0, v0, dx, dy, angle))
        for first in range(0, nx * ny, batch_size):
            batch = ocl.BatchDropCutter()
            batch.setSTL(surface)
            batch.setCutter(cutter)
            batch.setThreads(threads)
            valid = []
            for index in range(first, min(first + batch_size, nx * ny)):
                u, v = u0 + index % nx * dx, v0 + index // nx * dy
                x, y = cos*u-sin*v, sin*u+cos*v
                inside = x0-1e-8 <= x <= x1+1e-8 and y0-1e-8 <= y <= y1+1e-8
                valid.append(inside)
                if inside:
                    batch.appendPoint(ocl.CLPoint(x, y, c["bottom"]))
            if any(valid):
                batch.run()
            points = batch.getCLPoints() if any(valid) else []
            if len(points) != sum(valid):
                raise RuntimeError("Incomplete OCL sampling")
            iterator = iter(points)
            for inside in valid:
                value = next(iterator).z + tolerance if inside else c["clearance"]
                if not math.isfinite(value):
                    raise RuntimeError("Nonfinite OCL height")
                # Keep material for the mesh's vertical approximation error too.
                output.write(struct.pack("<d", value))
    print(f"OCL: triangles={triangles} samples={nx*ny} threads={threads} seconds={time.perf_counter()-start:.3f}", file=sys.stderr)


if __name__ == "__main__":
    try:
        sample(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    except Exception as error:
        print(f"3D pocket: {error}", file=sys.stderr)
        sys.exit(1)
