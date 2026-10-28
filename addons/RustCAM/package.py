# SPDX-License-Identifier: LGPL-2.1-or-later
"""Package sources and the Windows release engine without intermediate builds."""
import hashlib
from pathlib import Path
import zipfile

root = Path(__file__).resolve().parent
engine = root / "engine/target/release/rustcam-engine.exe"
if not engine.is_file():
    raise SystemExit("Build the Windows release engine first")
destination = root / "dist/FreeCAM-0.3.0-windows-x64.zip"
destination.parent.mkdir(exist_ok=True)
files = []
for source in root.rglob("*"):
    if not source.is_file():
        continue
    relative = source.relative_to(root)
    if any(part in ("dist", "target", "__pycache__") for part in relative.parts):
        continue
    if source.suffix == ".pyc" or source.name == ".gitignore":
        continue
    if source.suffix.lower() in (".fcstd1", ".fcbak") or ".fcstd." in source.name.lower():
        continue
    files.append(source)
files.append(engine)
with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
    for source in sorted(files):
        archive.write(source, "FreeCAM/" + source.relative_to(root).as_posix())
with zipfile.ZipFile(destination) as archive:
    assert archive.testzip() is None
digest = hashlib.sha256(destination.read_bytes()).hexdigest()
destination.with_suffix(".sha256").write_text(f"{digest}  {destination.name}\n")
print(f"{destination} ({destination.stat().st_size} bytes)")
