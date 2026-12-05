# FreeCAM 0.14.6 — independent Rust CAM preview

FreeCAD supplies document objects, CAM-style task pages, OCCT geometry and display.
**Toolpath calculations do not call the original CAM executors, OpenCAMLib or
Path.Area. There is no native calculation fallback.**

## Implemented calculation paths

- Independent Rust Profile with compensated closed boundaries, holes, multiple
  depth/radial passes, finishing and contour ramping.
- Pocket, Pocket Shape and Facing: Line, ZigZag, Grid, Offset, linked-offset
  Helix and No clearing. Islands and split/disappearing regions are handled.
- Surface: planar Line, ZigZag, Grid, Circular, Offset and multiple depth passes.
- Conservative Rest Machining from actual prior vertical Rust cutter sweeps.
- Oriented Surface/Pocket previews and Tri-Dexel stock simulation remain Rust.

See the exact scope and limits in [strategy details](docs/rust-strategies.md).
Profile is horizontal 2.5D. Arbitrary open chains, rotational Surface scans,
special native ramp methods and full simultaneous 5-axis gouge avoidance are not
implemented. No native calculation fallback exists. Five-axis previews remain
simulation-only. Mesh and contour guards can leave additional material; results
are not asserted identical to native CAM or validated industrial CNC programs.

## Performance and cancellation

Surface mesh data is cached independently from sampling settings. The Rust process
runs outside the GUI; its progress dialog can cancel it without waiting for a
whole calculation. OCCT meshing and constructing/displaying FreeCAD Path objects
still take time and are not yet fully interruptible. Smaller sample/stepover
values mean more real work, even with Rust. The original task-panel Cancel also
avoids recomputation when rollback restores an unchanged valid input set.

See [installation](INSTALL.md) and [Rust raster implementation](docs/rust-raster.md).
The binary ZIP and source ZIP include Windows x64 Rust executables, with no user
model, private document, generated pose plan or diagnostic capture. Tested on
FreeCAD 27.1.0dev; other versions and platforms are not verified.

Build with x64 MSVC Build Tools and `cargo build --release` in `engine`, then
`python package.py`. Visual Studio IDE is not required. Internal RustCAM module
names remain for existing-document compatibility. English source strings use Qt
translation contexts; native task-page translations remain provided by FreeCAD.

Apply now calculates in the background (3 Axis and oriented previews). Continue
using the viewport while it runs; use **Cancel calculation** in FreeCAM extensions
to stop the current job. Phase and elapsed time appear in Calculation status.
Changed inputs discard stale results. Save your work and restart FreeCAD after
upgrading to load the new job controller. A brief initial snapshot pause can occur
with large documents; all heavy CAM and verification stages run in the worker.


## Remaining stock and rest machining

Use **Remaining Stock / Overcut Map** to compare simulated stock to the target, or **Rest Machining** on the later small-tool operation. Both integrate with background calculation. See [stock analysis and limits](docs/stock-analysis.md).


## Local orientation keys and cusp-height finish

Use **Local Orientation Keys** on a simultaneous 5 Axis operation, including from the simulation playhead. **Constant scallop finish** on a single-pass Surface adapts pass spacing to sampled curvature and requested cusp height. See [controls, supported strategies and limits](docs/local-keys-and-finishing.md).


## Configured machine kinematics and joint motion

Enable **Plan machine axes (TCP/RTCP)**, enter measured values in **Machine setup**, then Apply. Rust selects legal inverse branches and constructs a continuous joint trajectory with velocity, acceleration and jerk bounds. Simulation replays the same forward kinematics and timing. Examples remain unmeasured; five-axis posting remains blocked. See [setup, conventions and limitations](docs/machine-motion.md).

