// SPDX-License-Identifier: LGPL-2.1-or-later
//! Constant-Z roughing against an OpenCAMLib cutter-envelope height map.
use crate::{Config, Plan};
use std::{
    fs::File,
    io::{BufReader, Read, Write},
    sync::mpsc,
    thread,
};

struct Grid {
    nx: usize,
    ny: usize,
    x: f64,
    y: f64,
    dx: f64,
    dy: f64,
    angle: f64,
    heights: Vec<f64>,
}

impl Grid {
    fn read(path: &str, budget: usize) -> Result<Self, String> {
        let file = File::open(path).map_err(|e| e.to_string())?;
        let size = file.metadata().map_err(|e| e.to_string())?.len();
        if size > (budget * 1024 * 1024 / 2) as u64 {
            return Err("Height map exceeds half the RAM budget".into());
        }
        let mut input = BufReader::new(file);
        let mut magic = [0; 8];
        input.read_exact(&mut magic).map_err(|e| e.to_string())?;
        if &magic != b"RCHMAP01" && &magic != b"RCHMAP02" {
            return Err("Invalid height map".into());
        }
        fn number(r: &mut impl Read) -> Result<f64, String> {
            let mut bytes = [0; 8];
            r.read_exact(&mut bytes).map_err(|e| e.to_string())?;
            let value = f64::from_le_bytes(bytes);
            if !value.is_finite() || value.abs() > 1e9 {
                return Err("Invalid height map number".into());
            }
            Ok(value)
        }
        let nx = number(&mut input)?;
        let ny = number(&mut input)?;
        if nx < 2.0 || ny < 1.0 || nx.fract() != 0.0 || ny.fract() != 0.0 {
            return Err("Invalid grid dimensions".into());
        }
        let (nx, ny) = (nx as usize, ny as usize);
        let count = nx.checked_mul(ny).ok_or("Grid overflow")?;
        let header = if &magic == b"RCHMAP02" { 64 } else { 56 };
        if count as u64 * 8 + header != size {
            return Err("Invalid height map size".into());
        }
        let x = number(&mut input)?;
        let y = number(&mut input)?;
        let dx = number(&mut input)?;
        let dy = number(&mut input)?;
        let angle = if header == 64 {
            number(&mut input)?
        } else {
            0.0
        };
        if dx <= 0.0 || dy <= 0.0 {
            return Err("Invalid grid spacing".into());
        }
        let mut heights = Vec::with_capacity(count);
        for _ in 0..count {
            heights.push(number(&mut input)?);
        }
        Ok(Self {
            nx,
            ny,
            x,
            y,
            dx,
            dy,
            angle,
            heights,
        })
    }
}

impl Grid {
    fn world(&self, col: usize, row: usize) -> (f64, f64) {
        let (s, c) = self.angle.to_radians().sin_cos();
        let x = self.x + col as f64 * self.dx;
        let y = self.y + row as f64 * self.dy;
        (c * x - s * y, s * x + c * y)
    }
}

pub fn generate(c: &Config, path: &str, out: &mut impl Write) -> Result<Plan, String> {
    let mut plan = c.plan()?;
    let grid = Grid::read(path, c.memory_mb)?;
    for row in 0..grid.ny {
        for col in 0..grid.nx {
            let (x, y) = grid.world(col, row);
            if grid.heights[row * grid.nx + col] < c.clearance
                && (x < c.xmin - 1e-6
                    || x > c.xmax + 1e-6
                    || y < c.ymin - 1e-6
                    || y > c.ymax + 1e-6)
            {
                return Err("Height map lies outside stock bounds".into());
            }
        }
    }
    if c.pattern == "Offset" {
        return Err(
            "Offset requires native CAD contours; recompute with the updated RustCAM workbench"
                .into(),
        );
    }
    if grid.heights.iter().any(|z| *z > c.clearance) {
        return Err("Clearance must exceed the entire model".into());
    }
    plan.rows = grid.ny;
    let count = grid.ny.checked_mul(plan.layers).ok_or("Task overflow")?;
    if count > crate::MAX_STROKES {
        return Err("Too many pocket scans".into());
    }
    plan.workers = plan.workers.min(count).max(1);
    let error = |e: std::io::Error| e.to_string();
    writeln!(
        out,
        "(RustCAM 3D pocket roughing - OCL cylindrical cutter envelope)\nG21\nG90\nG17\nG0 Z{:.6}",
        c.clearance
    )
    .map_err(error)?;
    // One bounded chunk per worker. Reuse threads, share one immutable height map.
    let cells = ((c.memory_mb * 1024 * 1024 / 4 / plan.workers) / 384).clamp(2, 4096);
    let chunks_per_row = (grid.nx - 1 + cells - 1) / cells;
    let tasks = count.checked_mul(chunks_per_row).ok_or("Task overflow")?;
    if tasks > crate::MAX_STROKES {
        return Err("Too many pocket chunks; increase sampling or stepdown".into());
    }
    thread::scope(|scope| -> Result<(), String> {
        let mut receivers = Vec::new();
        let mut handles = Vec::new();
        for worker in 0..plan.workers {
            let (tx, rx) = mpsc::sync_channel::<String>(0);
            receivers.push(rx);
            let g = &grid;
            handles.push(scope.spawn(move || {
                for task in (worker..tasks).step_by(plan.workers) {
                    let scan = task / chunks_per_row;
                    let part = task % chunks_per_row;
                    let layer = scan / g.ny;
                    let row = scan % g.ny;
                    let z = crate::depth_at(c, layer);
                    let from = part * cells;
                    let to = (from + cells).min(g.nx - 1);
                    let mut text = String::new();
                    let mut active = false;
                    let mut last = (0.0, 0.0);
                    let reverse = (c.pattern == "ZigZag" && row % 2 == 1) ^ c.conventional;
                    for cell in from..to {
                        let col = if !reverse { cell } else { g.nx - 2 - cell };
                        let safe = g.heights[row * g.nx + col].max(g.heights[row * g.nx + col + 1])
                            <= z + 1e-9;
                        if safe {
                            let (a, b) = if !reverse {
                                (col, col + 1)
                            } else {
                                (col + 1, col)
                            };
                            let (x0, y0) = g.world(a, row);
                            let target = g.world(b, row);
                            if !active {
                                use std::fmt::Write;
                                writeln!(&mut text, "G0 X{x0:.6} Y{y0:.6}",).unwrap();
                                if let Some(safe) = c.safe_height {
                                    if safe < c.clearance {
                                        writeln!(&mut text, "G0 Z{safe:.6}").unwrap();
                                    }
                                }
                                writeln!(&mut text, "G1 Z{z:.6} F{:.6}", c.plunge).unwrap();
                                active = true;
                            }
                            last = target;
                        }
                        if active && (!safe || cell + 1 == to) {
                            use std::fmt::Write;
                            writeln!(
                                &mut text,
                                "G1 X{:.6} Y{:.6} F{:.6}\nG0 Z{:.6}",
                                last.0, last.1, c.feed, c.clearance
                            )
                            .unwrap();
                            active = false;
                        }
                    }
                    if tx.send(text).is_err() {
                        return;
                    }
                }
            }));
        }
        let mut has_cut = false;
        for task in 0..tasks {
            let text = receivers[task % plan.workers]
                .recv()
                .map_err(|_| "Pocket worker disconnected")?;
            has_cut |= !text.is_empty();
            out.write_all(text.as_bytes()).map_err(error)?;
        }
        for handle in handles {
            handle.join().map_err(|_| "Pocket worker failed")?;
        }
        if has_cut {
            Ok(())
        } else {
            Err(
                "No accessible pocket at these depths; check selected final model, tool and bounds"
                    .into(),
            )
        }
    })?;
    writeln!(out, "G0 Z{:.6}\n(End preview)", c.clearance).map_err(error)?;
    Ok(plan)
}
