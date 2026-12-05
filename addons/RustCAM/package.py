# SPDX-License-Identifier: LGPL-2.1-or-later
"""Build allowlisted install and GitHub source archives, without local user data."""
import hashlib,json,zipfile,xml.etree.ElementTree as ET
from pathlib import Path
root=Path(__file__).resolve().parent
metadata=ET.parse(root/'package.xml').getroot()
version=next(node.text for node in metadata if node.tag.rsplit('}',1)[-1]=='version')
out=root/'dist';out.mkdir(exist_ok=True)
runtime={p.relative_to(root).as_posix():p.read_bytes() for p in root.glob('*.py') if p.name not in ('ocl_worker.py','cad_offset_worker.py')}
for name in ('Init.py','InitGui.py','README.md','INSTALL.md','LICENSE','package.xml'):
    runtime[name]=(root/name).read_bytes()
for directory in ('Resources','machines'):
    for p in (root/directory).rglob('*'):
        if p.is_file() and p.suffix not in ('.pyc',):runtime[p.relative_to(root).as_posix()]=p.read_bytes()
for p in (root/'docs').glob('*.md'):
    if p.name in ('rust-raster.md','rust-strategies.md','freecam-simulation.md','multiaxis-and-machines.md','stock-analysis.md','local-keys-and-finishing.md','machine-motion.md'):runtime[p.relative_to(root).as_posix()]=p.read_bytes()
for name in ('rustcam-engine','freecam-sim','freecam-tridexel','freecam-surface','freecam-raster','freecam-planar','freecam-verify','freecam-machine','freecam-time'):
    path=root/'engine/target/release'/(name+'.exe')
    if not path.is_file():raise SystemExit('Missing release engine: '+str(path))
    runtime['bin/windows-x86_64/'+version+'/'+name+'.exe']=path.read_bytes()
# Compatibility names are byte-identical to the tested current stock engine.
for alias in ('freecam-studio','freecam-multiaxis'):
    runtime['bin/windows-x86_64/'+version+'/'+alias+'.exe']=runtime['bin/windows-x86_64/'+version+'/freecam-tridexel.exe']
source=dict(runtime)
for p in (root/'engine/src').rglob('*.rs'):source[p.relative_to(root).as_posix()]=p.read_bytes()
for name in ('Cargo.toml','Cargo.lock'):
    p=root/'engine'/name
    if p.is_file():source['engine/'+name]=p.read_bytes()
for p in (root/'tests').glob('test*.py'):
    if p.name in ('test_machining.py','test_native_offset.py'):continue
    source[p.relative_to(root).as_posix()]=p.read_bytes()
source['tests/benchmark_verify.py']=(root/'tests/benchmark_verify.py').read_bytes()
source['.gitignore']=(root/'.gitignore').read_bytes()
for label,files in (('windows-x64',runtime),('source',source)):
    manifest=dict(name='FreeCAM',version=version,platform='windows-x86_64',files={name:hashlib.sha256(data).hexdigest()for name,data in sorted(files.items())})
    files['release-manifest.json']=json.dumps(manifest,indent=2).encode()
    target=out/('FreeCAM-'+version+'-'+label+'.zip')
    with zipfile.ZipFile(target,'w',compression=zipfile.ZIP_DEFLATED)as archive:
        for name,data in sorted(files.items()):archive.writestr('FreeCAM/'+name,data)
    with zipfile.ZipFile(target)as archive:
        assert archive.testzip()is None
        assert all(not name.startswith(('FreeCAM/work/','FreeCAM/examples/motion-plans/'))and not name.lower().endswith(('.fcstd','.png','.gif','.brep'))for name in archive.namelist())
    target.with_suffix('.zip.sha256').write_text(hashlib.sha256(target.read_bytes()).hexdigest()+'  '+target.name+'\n')
    print(str(target)+' ('+str(target.stat().st_size)+' bytes)')
