# SPDX-License-Identifier: LGPL-2.1-or-later
"""Streaming, atomic generic LinuxCNC/GRBL postprocessing of FreeCAM motions."""
import math
import os
from pathlib import Path
import re
import tempfile

NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)"
MOTION = re.compile(r"G[0123](?: [XYZFIJ]" + NUMBER + r")+")


def export(source, destination, *, profile, rpm, tool, clearance, offset="G54", coolant="None"):
    if profile not in ("LinuxCNC", "GRBL") or offset not in ("G54", "G55", "G56", "G57", "G58", "G59"):
        raise ValueError("Unknown postprocessor or work offset")
    if not 1 <= rpm <= 100000 or not 1 <= tool <= 999 or not math.isfinite(clearance):
        raise ValueError("Invalid spindle, tool or clearance")
    if coolant not in ("None", "Flood", "Mist"):
        raise ValueError("Unknown coolant mode")
    source, destination = Path(source), Path(destination)
    if source.resolve() == destination.resolve():
        raise ValueError("Export must use a different file from the calculation output")
    fd, temporary = tempfile.mkstemp(prefix=".rustcam-export-", dir=destination.parent)
    try:
        with os.fdopen(fd, "w", encoding="ascii", newline="\n") as output:
            output.write(f"(FreeCAM - {profile} - millimetres)\nG21 G90 G17 G94 G91.1\n")
            if profile == "LinuxCNC":
                output.write(f"G40 G49 G80\n{offset}\nT{tool} M6\n")
            else:
                output.write(f"{offset}\n(Tool {tool} - manual tool setup)\n")
            output.write(f"S{rpm} M3\n")
            if coolant != "None":
                output.write("M8\n" if coolant == "Flood" else "M7\n")
            count = 0
            cutting = False
            last = None
            position = {}
            with source.open(encoding="ascii") as input_file:
                for line in input_file:
                    line = line.strip()
                    if not line or line.startswith("(") and line.endswith(")") or line in ("G21", "G90", "G17", "G91.1"):
                        continue
                    if not MOTION.fullmatch(line):
                        raise ValueError(f"Unsupported motion: {line[:100]}")
                    tokens = line.split()[1:]
                    command = line.split()[0]
                    parameters = {token[0]: float(token[1:]) for token in tokens}
                    if len({token[0] for token in tokens}) != len(tokens):
                        raise ValueError("Duplicate axis/feed in motion")
                    for token in tokens:
                        number = float(token[1:])
                        if not math.isfinite(number) or abs(number) > 1e9 or token[0] == "F" and number <= 0:
                            raise ValueError("Invalid coordinate/feed")
                    target = dict(position, **{key:value for key,value in parameters.items() if key in "XYZ"})
                    if command in ("G2", "G3"):
                        if not {"X", "Y"}.issubset(position) or not ({"I", "J"} & parameters.keys()):
                            raise ValueError("Arc requires a known start point and incremental I/J center")
                        center = position["X"]+parameters.get("I",0), position["Y"]+parameters.get("J",0)
                        radius = math.hypot(parameters.get("I",0), parameters.get("J",0))
                        end_radius = math.hypot(target["X"]-center[0], target["Y"]-center[1])
                        if radius < 1e-8 or abs(radius-end_radius) > 1e-4:
                            raise ValueError("Inconsistent arc radius")
                        if abs(target.get("Z",0)-position.get("Z",0)) > 1e-7:
                            raise ValueError("Helical arcs are not supported by this operation")
                    elif "I" in parameters or "J" in parameters:
                        raise ValueError("Arc center offsets cannot be used on a linear move")
                    if line != last or command in ("G2", "G3"):
                        output.write(line + "\n")
                        count += 1
                    cutting |= command in ("G2", "G3") or command == "G1" and any(token.startswith(("X", "Y")) for token in tokens)
                    position = target
                    last = line
            if not cutting:
                raise ValueError("No cutting motions to export")
            retract = f"G0 Z{clearance:.6f}"
            if last != retract:
                output.write(retract + "\n")
            output.write("M5\nM9\nM2\n")
        os.replace(temporary, destination)
        return count
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
