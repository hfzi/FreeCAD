// SPDX-License-Identifier: LGPL-2.1-or-later
//! Validate and emit native CAM line/arc contours, preserving their ordering.
use crate::{depth_at, Config, Plan};
use std::{
    fmt::Write as FmtWrite,
    fs::File,
    io::{BufReader, Read, Write},
    sync::mpsc,
    thread,
};

struct Segment {
    code: u8,
    x: f64,
    y: f64,
    i: f64,
    j: f64,
}
struct Contour {
    z: f64,
    x: f64,
    y: f64,
    segments: Vec<Segment>,
}

fn integer(r: &mut impl Read) -> Result<usize, String> {
    let mut b = [0; 8];
    r.read_exact(&mut b).map_err(|e| e.to_string())?;
    usize::try_from(u64::from_le_bytes(b)).map_err(|_| "Contour count overflow".into())
}
fn number(r: &mut impl Read) -> Result<f64, String> {
    let mut b = [0; 8];
    r.read_exact(&mut b).map_err(|e| e.to_string())?;
    let v = f64::from_le_bytes(b);
    if !v.is_finite() || v.abs() > 1e9 {
        Err("Invalid native contour number".into())
    } else {
        Ok(v)
    }
}
fn within(c: &Config, x: f64, y: f64) -> bool {
    x >= c.xmin - 1e-5 && x <= c.xmax + 1e-5 && y >= c.ymin - 1e-5 && y <= c.ymax + 1e-5
}

fn validate_arc(c: &Config, start: (f64, f64), s: &Segment) -> Result<(), String> {
    let r = s.i.hypot(s.j);
    let center = (start.0 + s.i, start.1 + s.j);
    if r < 1e-8 || (s.x - center.0).hypot(s.y - center.1).abs() - r > 1e-4 {
        return Err("Invalid native arc radius".into());
    }
    if ((s.x - center.0).hypot(s.y - center.1) - r).abs() > 1e-4 {
        return Err("Inconsistent native arc endpoints".into());
    }
    let a = (-s.j).atan2(-s.i);
    let b = (s.y - center.1).atan2(s.x - center.0);
    let tau = std::f64::consts::TAU;
    let mut sweep = if s.code == 3 {
        (b - a).rem_euclid(tau)
    } else {
        (a - b).rem_euclid(tau)
    };
    if (s.x - start.0).hypot(s.y - start.1) < 1e-8 {
        sweep = tau;
    }
    for k in 0..4 {
        let t = k as f64 * std::f64::consts::FRAC_PI_2;
        let d = if s.code == 3 {
            (t - a).rem_euclid(tau)
        } else {
            (a - t).rem_euclid(tau)
        };
        if d <= sweep + 1e-9 && !within(c, center.0 + r * t.cos(), center.1 + r * t.sin()) {
            return Err("Native arc leaves stock bounds".into());
        }
    }
    Ok(())
}

pub fn generate(c: &Config, path: &str, out: &mut impl Write) -> Result<Plan, String> {
    let mut plan = c.plan()?;
    if !matches!(c.pattern.as_str(), "Offset" | "ZigZag" | "Line") {
        return Err("Unsupported native contour pattern".into());
    }
    let file = File::open(path).map_err(|e| e.to_string())?;
    let size = file.metadata().map_err(|e| e.to_string())?.len();
    if size > (c.memory_mb * 1024 * 1024 / 2) as u64 {
        return Err("Native contours exceed RAM budget".into());
    }
    let mut input = BufReader::new(file);
    let mut magic = [0; 8];
    input.read_exact(&mut magic).map_err(|e| e.to_string())?;
    if &magic != b"RCAREA01" {
        return Err("Invalid native contour header".into());
    }
    let count = integer(&mut input)?;
    if count == 0 || count > crate::MAX_STROKES || count as u64 > size / 40 {
        return Err("Invalid native contour count".into());
    }
    let mut contours = Vec::with_capacity(count);
    let mut total = 0usize;
    let mut previous_layer = 0;
    for index in 0..count {
        let layer = integer(&mut input)?;
        let z = number(&mut input)?;
        let x = number(&mut input)?;
        let y = number(&mut input)?;
        if layer >= plan.layers
            || index > 0 && layer < previous_layer
            || (z - depth_at(c, layer)).abs() > 1e-6
            || !within(c, x, y)
        {
            return Err("Invalid native contour plane/start".into());
        }
        previous_layer = layer;
        let n = integer(&mut input)?;
        total = total.checked_add(n).ok_or("Contour overflow")?;
        if n == 0 || total > crate::MAX_STROKES || n as u64 > size / 33 {
            return Err("Native contour too large".into());
        }
        let mut segments = Vec::with_capacity(n);
        let mut current = (x, y);
        for _ in 0..n {
            let mut code = [0];
            input.read_exact(&mut code).map_err(|e| e.to_string())?;
            let s = Segment {
                code: code[0],
                x: number(&mut input)?,
                y: number(&mut input)?,
                i: number(&mut input)?,
                j: number(&mut input)?,
            };
            if !(1..=3).contains(&s.code) || !within(c, s.x, s.y) {
                return Err("Invalid native motion".into());
            }
            if s.code != 1 {
                validate_arc(c, current, &s)?;
            } else if s.i != 0.0 || s.j != 0.0 {
                return Err("Linear motion cannot contain arc offsets".into());
            }
            current = (s.x, s.y);
            segments.push(s);
        }
        contours.push(Contour { z, x, y, segments });
    }
    let mut extra = [0];
    if input.read(&mut extra).map_err(|e| e.to_string())? != 0 {
        return Err("Trailing native contour data".into());
    }
    plan.workers = plan.workers.min((count / 16).max(1));
    plan.rows = count;
    plan.layers = 1;
    let chunk = ((c.memory_mb * 1024 * 1024 / 4 / plan.workers) / 1024).clamp(1, 128);
    // Individual native contours can have many segments; rendezvous channels
    // bound in-flight results and each worker enforces its own output budget.
    let limit = c.memory_mb * 1024 * 1024 / 4 / plan.workers;
    let tasks = (count + chunk - 1) / chunk;
    let err = |e: std::io::Error| e.to_string();
    writeln!(
        out,
        "(FreeCAM - native CAM curves)\nG21\nG90\nG17\nG91.1\nG0 Z{:.6}",
        c.clearance
    )
    .map_err(err)?;
    thread::scope(|scope| -> Result<(), String> {
        let mut receivers = Vec::new();
        let mut handles = Vec::new();
        for worker in 0..plan.workers {
            let (tx, rx) = mpsc::sync_channel::<Result<String, String>>(0);
            receivers.push(rx);
            let data = &contours;
            let p = &plan;
            handles.push(scope.spawn(move || {
                for task in (worker..tasks).step_by(p.workers) {
                    let mut text = String::new();
                    let mut failure = false;
                    for contour in &data[task * chunk..((task + 1) * chunk).min(count)] {
                        writeln!(&mut text, "G0 X{:.6} Y{:.6}", contour.x, contour.y).unwrap();
                        if let Some(safe) = c.safe_height {
                            if safe < c.clearance {
                                writeln!(&mut text, "G0 Z{safe:.6}").unwrap();
                            }
                        }
                        writeln!(&mut text, "G1 Z{:.6} F{:.6}", contour.z, c.plunge).unwrap();
                        for s in &contour.segments {
                            if s.code == 1 {
                                writeln!(&mut text, "G1 X{:.6} Y{:.6} F{:.6}", s.x, s.y, c.feed)
                                    .unwrap();
                            } else {
                                writeln!(
                                    &mut text,
                                    "G{} X{:.6} Y{:.6} I{:.6} J{:.6} F{:.6}",
                                    s.code, s.x, s.y, s.i, s.j, c.feed
                                )
                                .unwrap();
                            }
                            if text.len() > limit {
                                failure = true;
                                break;
                            }
                        }
                        writeln!(&mut text, "G0 Z{:.6}", c.clearance).unwrap();
                        if failure {
                            break;
                        }
                    }
                    if tx
                        .send(if failure {
                            Err("Native contour output exceeds working budget".into())
                        } else {
                            Ok(text)
                        })
                        .is_err()
                    {
                        return;
                    }
                }
            }));
        }
        for task in 0..tasks {
            let text = receivers[task % plan.workers]
                .recv()
                .map_err(|_| "Contour worker failed")??;
            out.write_all(text.as_bytes()).map_err(err)?;
        }
        for handle in handles {
            handle.join().map_err(|_| "Contour worker failed")?;
        }
        Ok(())
    })?;
    writeln!(out, "(End preview)").map_err(err)?;
    Ok(plan)
}
