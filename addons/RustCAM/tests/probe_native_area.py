import FreeCAD as A
import Part
import Path
import json
from pathlib import Path as FilePath

result = {}
model = Part.makeBox(60,50,20).cut(Part.makeSphere(18,A.Vector(30,25,20)))
z = 8.0
removal = Part.makeBox(62,52,25,A.Vector(-1,-1,0)).cut(model)
plane = Part.makePlane(62,52,A.Vector(-1,-1,z))
area = Path.Area(Fill=0, Coplanar=0, FitArcs=True, Accuracy=0.01,
                 PocketMode=2, ToolRadius=2.5, PocketStepover=2,
                 FromCenter=False, SectionCount=-1)
area.setPlane(plane)
area.add(removal)
faces = Part.makeFace(removal.slice(A.Vector(0,0,1),z), "Part::FaceMakerBullseye").Faces
result['checks'] = []
sections = []
for face in faces:
    a = Path.Area(Fill=0, Coplanar=0, FitArcs=True, Accuracy=0.01, PocketMode=2, ToolRadius=2.5, PocketStepover=2, FromCenter=True)
    a.setPlane(plane)
    a.add(face)
    if a.getShape().Wires:
        result['checks'].append(face.extrude(A.Vector(0,0,25-z)).common(model).Volume)
        sections.append(a)
result['sections'] = len(sections)
result['wires'] = []
for section in sections:
    shape = section.getShape()
    for wire in shape.Wires:
        p = Path.fromShapes(shapes=[wire], arc_plane=1, orientation=1,
                            preamble=False, feedrate=500, feedrate_v=100)
        result['wires'].append(dict(edges=len(wire.Edges), curves=[type(e.Curve).__name__ for e in wire.Edges],
                                    bbox=[wire.BoundBox.XMin,wire.BoundBox.XMax],gcode=p.toGCode()))
FilePath('D:/.code/FreeCAD/addons/RustCAM/tests/probe-native-area.json').write_text(json.dumps(result,indent=2))
print(json.dumps(result))
