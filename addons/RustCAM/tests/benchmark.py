# SPDX-License-Identifier: LGPL-2.1-or-later
"""Repeatable engine throughput measurement, excluding FreeCAD and real disk I/O."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import statistics
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine/target/release" / ("rustcam-engine.exe" if os.name == "nt" else "rustcam-engine")


def windows_metrics(process):
    if os.name != "nt":
        return {}

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in (
                "peak_working_set", "working_set", "peak_paged", "paged",
                "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")]

    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    query = ctypes.windll.psapi.GetProcessMemoryInfo
    query.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    if not query(int(process._handle), ctypes.byref(counters), counters.cb):
        return {}
    return {"peak_working_set_mib": round(counters.peak_working_set / 1024**2, 2)}


def main():
    base = dict(line.split("=", 1) for line in (ROOT / "examples/facing.request").read_text().splitlines())
    base.update(ymax="1000", stepover="0.1", bottom="-100", stepdown="1")
    results = []
    for workers, memory in [(1, 256), (4, 256), (0, 256), (0, 16)]:
        times, peaks, details = [], [], ""
        for _ in range(3):
            request = dict(base, threads=str(workers), memory_mb=str(memory))
            payload = "".join(f"{key}={value}\n" for key, value in request.items()).encode()
            start = time.perf_counter()
            process = subprocess.Popen([str(ENGINE)], stdin=subprocess.PIPE,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            _, stderr = process.communicate(payload, timeout=60)
            elapsed = time.perf_counter() - start
            if process.returncode:
                raise RuntimeError(stderr.decode())
            metrics = windows_metrics(process)
            peaks.append(metrics.get("peak_working_set_mib"))
            times.append(elapsed)
            details = stderr.decode().strip()
        results.append(dict(requested_threads=workers, memory_budget_mib=memory,
                            median_seconds=round(statistics.median(times), 4),
                            peak_working_set_mib=max(p for p in peaks if p is not None) if any(p is not None for p in peaks) else None,
                            last_run=details))
    report = {
        "scope": "Rectangular facing; 1,000,100 strokes; stdout to null; 3 runs per setting. Includes process startup. Not a comparison with stock FreeCAD CAM.",
        "results": results,
    }
    destination = ROOT / "benchmark-results.json"
    destination.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
