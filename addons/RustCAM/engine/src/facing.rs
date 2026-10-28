// SPDX-License-Identifier: LGPL-2.1-or-later
use crate::{depth_at, Config, Plan};
use std::{fmt::Write as FmtWrite, io::Write, sync::mpsc, thread};

pub(crate) fn oblique(c: &Config) -> bool {
    let (s, t) = c.angle.to_radians().sin_cos();
    s.abs() > 1e-10 && t.abs() > 1e-10
}
pub(crate) fn frame(c: &Config) -> (f64, f64) {
    let (s, t) = c.angle.to_radians().sin_cos();
    let r = if oblique(c) { c.diameter / 2.0 } else { 0.0 };
    let corners = [
        (c.xmin - c.diameter / 2.0, c.ymin - r),
        (c.xmax + c.diameter / 2.0, c.ymin - r),
        (c.xmin - c.diameter / 2.0, c.ymax + r),
        (c.xmax + c.diameter / 2.0, c.ymax + r),
    ];
    let lo = corners
        .iter()
        .map(|(x, y)| -s * x + t * y)
        .fold(f64::INFINITY, f64::min);
    let hi = corners
        .iter()
        .map(|(x, y)| -s * x + t * y)
        .fold(f64::NEG_INFINITY, f64::max);
    (lo, hi - lo)
}

fn scan(c: &Config, row: usize) -> Option<[(f64, f64); 2]> {
    let (s, t) = c.angle.to_radians().sin_cos();
    let (v0, span) = frame(c);
    let v = if oblique(c) {
        v0 + (row as f64 + 0.5) * span / (span / c.stepover).ceil()
    } else {
        (v0 + row as f64 * c.stepover).min(v0 + span)
    };
    let r = if oblique(c) { c.diameter / 2.0 } else { 0.0 };
    let origin = (-s * v, t * v);
    let mut lo = f64::NEG_INFINITY;
    let mut hi = f64::INFINITY;
    for (o, d, a, b) in [
        (
            origin.0,
            t,
            c.xmin - c.diameter / 2.0,
            c.xmax + c.diameter / 2.0,
        ),
        (origin.1, s, c.ymin - r, c.ymax + r),
    ] {
        if d.abs() < 1e-12 {
            if o < a - 1e-8 || o > b + 1e-8 {
                return None;
            }
        } else {
            let p = (a - o) / d;
            let q = (b - o) / d;
            lo = lo.max(p.min(q));
            hi = hi.min(p.max(q));
        }
    }
    if hi - lo < 1e-8 {
        return None;
    }
    let mut result = [
        (origin.0 + lo * t, origin.1 + lo * s),
        (origin.0 + hi * t, origin.1 + hi * s),
    ];
    if (c.pattern == "ZigZag" && row % 2 == 1) ^ c.conventional {
        result.reverse();
    }
    Some(result)
}

fn block(c: &Config, p: &Plan, index: usize) -> String {
    let row = index % p.rows;
    let layer = index / p.rows;
    let z = depth_at(c, layer);
    let mut text = String::new();
    let points = if c.pattern == "Offset" {
        let ring = if c.start_at == "Center" {
            p.rows - 1 - row
        } else {
            row
        };
        let inset = (ring as f64 * c.stepover)
            .min((c.xmax - c.xmin + c.diameter).min(c.ymax - c.ymin) / 2.0);
        let (a, b, d, e) = (
            c.xmin - c.diameter / 2.0 + inset,
            c.xmax + c.diameter / 2.0 - inset,
            c.ymin + inset,
            c.ymax - inset,
        );
        let mut points = vec![(a, d), (b, d), (b, e), (a, e), (a, d)];
        if (b - a).abs() < 1e-8 || (e - d).abs() < 1e-8 {
            points = vec![(a, d), (b, e)];
        }
        if c.conventional {
            points.reverse();
        }
        points
    } else {
        match scan(c, row) {
            Some(p) => p.to_vec(),
            None => return text,
        }
    };
    if c.pattern != "Offset"
        && points
            .windows(2)
            .all(|w| (w[0].0 - w[1].0).abs() + (w[0].1 - w[1].1).abs() < 1e-8)
    {
        return text;
    }
    let first_row = if c.pattern != "Offset" && scan(c, 0).is_none() {
        1
    } else {
        0
    };
    if row == first_row || c.pattern == "Line" {
        writeln!(
            &mut text,
            "G0 Z{:.6}\nG0 X{:.6} Y{:.6}",
            c.clearance, points[0].0, points[0].1
        )
        .unwrap();
        if let Some(safe) = c.safe_height {
            if safe < c.clearance {
                writeln!(&mut text, "G0 Z{safe:.6}").unwrap();
            }
        }
        writeln!(&mut text, "G1 Z{z:.6} F{:.6}", c.plunge).unwrap();
    } else {
        writeln!(
            &mut text,
            "G1 X{:.6} Y{:.6} F{:.6}",
            points[0].0, points[0].1, c.feed
        )
        .unwrap();
    }
    for point in &points[1..] {
        writeln!(
            &mut text,
            "G1 X{:.6} Y{:.6} F{:.6}",
            point.0, point.1, c.feed
        )
        .unwrap();
    }
    text
}

pub fn generate(c: &Config, out: &mut impl Write) -> Result<Plan, String> {
    let p = c.plan()?;
    let count = p.rows * p.layers;
    let err = |e: std::io::Error| e.to_string();
    writeln!(out, "(RustCAM Face - {})\nG21\nG90\nG17", c.pattern).map_err(err)?;
    let per_worker = ((c.memory_mb * 1024 * 1024 / 4 / p.workers) / 768).clamp(1, 4096);
    let tasks = (count + per_worker - 1) / per_worker;
    thread::scope(|scope| -> Result<(), String> {
        let mut receivers = Vec::new();
        let mut handles = Vec::new();
        for worker in 0..p.workers {
            let (tx, rx) = mpsc::sync_channel::<String>(0);
            receivers.push(rx);
            let plan = &p;
            handles.push(scope.spawn(move || {
                for task in (worker..tasks).step_by(plan.workers) {
                    let mut text = String::new();
                    let first = task * per_worker;
                    for i in first..(first + per_worker).min(count) {
                        text.push_str(&block(c, plan, i));
                    }
                    if tx.send(text).is_err() {
                        return;
                    }
                }
            }));
        }
        for task in 0..tasks {
            let text = receivers[task % p.workers]
                .recv()
                .map_err(|_| "Facing worker failed")?;
            out.write_all(text.as_bytes()).map_err(err)?;
        }
        for handle in handles {
            handle.join().map_err(|_| "Facing worker failed")?;
        }
        Ok(())
    })?;
    writeln!(out, "G0 Z{:.6}\n(End preview)", c.clearance).map_err(err)?;
    Ok(p)
}
