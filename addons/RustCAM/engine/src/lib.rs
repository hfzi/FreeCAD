// SPDX-License-Identifier: LGPL-2.1-or-later
//! Rectangular facing tool-centre paths. No CAD objects cross the process boundary.
use std::{collections::BTreeMap, fmt::Write as FmtWrite, io::Write, sync::mpsc, thread};
pub mod contours;
mod facing;
pub mod pocket;

pub const MAX_STROKES: usize = 10_000_000;
const MAX_WORKERS: usize = 256;
const STROKE_BUDGET: usize = 512;

#[derive(Clone, Debug)]
pub struct Config {
    pub xmin: f64,
    pub xmax: f64,
    pub ymin: f64,
    pub ymax: f64,
    pub top: f64,
    pub bottom: f64,
    pub stepdown: f64,
    pub diameter: f64,
    pub stepover: f64,
    pub clearance: f64,
    pub feed: f64,
    pub plunge: f64,
    pub threads: usize,
    pub memory_mb: usize,
    pub heightmap: Option<String>,
    pub contours: Option<String>,
    pub start_at: String,
    pub pattern: String,
    pub angle: f64,
    pub conventional: bool,
    pub safe_height: Option<f64>,
    pub finish_step: f64,
}

#[derive(Debug)]
pub struct Plan {
    pub rows: usize,
    pub layers: usize,
    pub workers: usize,
    pub batch: usize,
}

impl Config {
    pub fn parse(input: &str) -> Result<Self, String> {
        let mut values = BTreeMap::new();
        for line in input.lines().filter(|line| !line.trim().is_empty()) {
            let (key, value) = line.split_once('=').ok_or("Expected key=value")?;
            if values.insert(key.trim(), value.trim()).is_some() {
                return Err(format!("Duplicate field: {key}"));
            }
        }
        fn float(values: &mut BTreeMap<&str, &str>, key: &str) -> Result<f64, String> {
            values
                .remove(key)
                .ok_or(format!("Missing {key}"))?
                .parse()
                .map_err(|_| format!("Invalid {key}"))
        }
        fn integer(values: &mut BTreeMap<&str, &str>, key: &str) -> Result<usize, String> {
            values
                .remove(key)
                .ok_or(format!("Missing {key}"))?
                .parse()
                .map_err(|_| format!("Invalid {key}"))
        }
        fn optional(
            values: &mut BTreeMap<&str, &str>,
            key: &str,
            default: f64,
        ) -> Result<f64, String> {
            values.remove(key).map_or(Ok(default), |v| {
                v.parse().map_err(|_| format!("Invalid {key}"))
            })
        }
        let result = Self {
            xmin: float(&mut values, "xmin")?,
            xmax: float(&mut values, "xmax")?,
            ymin: float(&mut values, "ymin")?,
            ymax: float(&mut values, "ymax")?,
            top: float(&mut values, "top")?,
            bottom: float(&mut values, "bottom")?,
            stepdown: float(&mut values, "stepdown")?,
            diameter: float(&mut values, "diameter")?,
            stepover: float(&mut values, "stepover")?,
            clearance: float(&mut values, "clearance")?,
            feed: float(&mut values, "feed")?,
            plunge: float(&mut values, "plunge")?,
            threads: integer(&mut values, "threads")?,
            memory_mb: integer(&mut values, "memory_mb")?,
            heightmap: values.remove("heightmap").map(str::to_owned),
            contours: values.remove("contours").map(str::to_owned),
            start_at: values.remove("start_at").unwrap_or("Edge").to_owned(),
            pattern: values.remove("pattern").unwrap_or("ZigZag").to_owned(),
            angle: optional(&mut values, "angle", 0.0)?,
            conventional: match values.remove("cut_mode").unwrap_or("Climb") {
                "Climb" => false,
                "Conventional" => true,
                _ => return Err("Invalid cut mode".into()),
            },
            safe_height: values
                .remove("safe_height")
                .map(|v| v.parse().map_err(|_| "Invalid safe height".to_string()))
                .transpose()?,
            finish_step: optional(&mut values, "finish_step", 0.0)?,
        };
        if !values.is_empty() {
            return Err("Unknown request fields".into());
        }
        result.plan()?;
        Ok(result)
    }

    pub fn plan(&self) -> Result<Plan, String> {
        let numbers = [
            self.xmin,
            self.xmax,
            self.ymin,
            self.ymax,
            self.top,
            self.bottom,
            self.stepdown,
            self.diameter,
            self.stepover,
            self.clearance,
            self.feed,
            self.plunge,
            self.angle,
            self.finish_step,
            self.safe_height.unwrap_or(self.clearance),
        ];
        if numbers.iter().any(|v| !v.is_finite() || v.abs() > 1e9) {
            return Err("All numbers must be finite and within +/-1e9".into());
        }
        if self.xmax <= self.xmin || self.ymax <= self.ymin || self.bottom >= self.top {
            return Err("Expected positive XY extents and bottom < top".into());
        }
        if self.stepdown < 0.000001
            || self.diameter < 0.000001
            || self.stepover < 0.000001
            || self.stepover > self.diameter
            || self.feed <= 0.0
            || self.plunge <= 0.0
            || self.clearance <= self.top
        {
            return Err("Invalid tool, steps, feeds or clearance (must be above top)".into());
        }
        if !(16..=4096).contains(&self.memory_mb) || self.threads > MAX_WORKERS {
            return Err("memory_mb must be 16..4096; threads must be 0..256 (0=auto)".into());
        }
        if !["ZigZag", "Offset", "Line"].contains(&self.pattern.as_str())
            || self.finish_step < 0.0
            || self.finish_step > self.top - self.bottom
        {
            return Err("Invalid pattern or finish step down".into());
        }
        if !["Center", "Edge"].contains(&self.start_at.as_str())
            || self.contours.is_some() && self.heightmap.is_some()
        {
            return Err("Invalid StartAt or conflicting geometry inputs".into());
        }
        let safe = self.safe_height.unwrap_or(self.clearance);
        if safe < self.top || safe > self.clearance {
            return Err("Retract must be between start depth and clearance".into());
        }
        let rows_f = if self.pattern == "Offset" {
            (((self.xmax - self.xmin + self.diameter).min(self.ymax - self.ymin) / 2.0)
                / self.stepover)
                .ceil()
                + 1.0
        } else {
            let (_, span) = facing::frame(self);
            (span / self.stepover).ceil() + if facing::oblique(self) { 0.0 } else { 1.0 }
        };
        let layers_f = ((self.top - self.bottom - self.finish_step) / self.stepdown).ceil()
            + if self.finish_step > 0.0 { 1.0 } else { 0.0 };
        if rows_f * layers_f > MAX_STROKES as f64 {
            return Err(format!(
                "Plan exceeds {MAX_STROKES} strokes; increase steps"
            ));
        }
        let rows = rows_f as usize;
        let layers = layers_f as usize;
        let count = rows.checked_mul(layers).ok_or("Plan overflow")?;
        let available = thread::available_parallelism().map_or(1, |n| n.get());
        let requested = if self.threads == 0 {
            available
        } else {
            self.threads
        };
        // Small jobs use fewer threads: scheduling should not cost more than the work.
        let workers = requested.clamp(1, MAX_WORKERS).min((count / 256).max(1));
        // Reserve half the budget for in-flight buffers/allocator overhead. Thread stacks and
        // FreeCAD's path representation are outside this working-data budget.
        let capacity = self.memory_mb * 1024 * 1024 / 2 / STROKE_BUDGET;
        let batch = capacity.min(262_144).min(count);
        Ok(Plan {
            rows,
            layers,
            workers,
            batch,
        })
    }
}

pub fn depth_at(c: &Config, layer: usize) -> f64 {
    let rough_bottom = c.bottom + c.finish_step;
    let rough_layers = ((c.top - rough_bottom) / c.stepdown).ceil() as usize;
    if layer >= rough_layers {
        c.bottom
    } else {
        (c.top - (layer + 1) as f64 * c.stepdown).max(rough_bottom)
    }
}

#[derive(Debug, PartialEq)]
struct Stroke {
    x0: f64,
    x1: f64,
    y: f64,
    z: f64,
}

fn stroke(c: &Config, p: &Plan, index: usize) -> Stroke {
    let row = index % p.rows;
    let layer = index / p.rows;
    let left = c.xmin - c.diameter / 2.0;
    let right = c.xmax + c.diameter / 2.0;
    let (x0, x1) = if row % 2 == 0 {
        (left, right)
    } else {
        (right, left)
    };
    Stroke {
        x0,
        x1,
        y: (c.ymin + row as f64 * c.stepover).min(c.ymax),
        z: (c.top - (layer + 1) as f64 * c.stepdown).max(c.bottom),
    }
}

pub fn generate(c: &Config, out: &mut impl Write) -> Result<Plan, String> {
    if c.pattern != "ZigZag"
        || c.angle.rem_euclid(360.0).abs() > 1e-10
        || c.conventional
        || c.safe_height.is_some()
        || c.finish_step > 0.0
    {
        return facing::generate(c, out);
    }
    let p = c.plan()?;
    let count = p.rows * p.layers;
    let write_error = |e: std::io::Error| e.to_string();
    writeln!(out, "(RustCAM rectangular facing PREVIEW - mm, world XY)").map_err(write_error)?;
    writeln!(out, "G21\nG90\nG17\nG0 Z{:.6}", c.clearance).map_err(write_error)?;
    thread::scope(|scope| -> Result<(), String> {
        let mut handles = Vec::new();
        let mut receivers = Vec::new();
        for worker in 0..p.workers {
            // Rendezvous channels prevent an early worker accumulating later results.
            let (sender, receiver) = mpsc::sync_channel::<String>(0);
            receivers.push(receiver);
            let plan = &p;
            handles.push(scope.spawn(move || {
                for start in (0..count).step_by(plan.batch) {
                    let end = (start + plan.batch).min(count);
                    let chunk = (end - start + plan.workers - 1) / plan.workers;
                    let lo = (start + worker * chunk).min(end);
                    let hi = (lo + chunk).min(end);
                    // Formatting is parallel too: it dominates simple facing geometry.
                    // Validated numeric ranges keep every stroke below 512 bytes.
                    let mut text = String::with_capacity((hi - lo) * STROKE_BUDGET);
                    for index in lo..hi {
                        let s = stroke(c, plan, index);
                        if index % plan.rows == 0 {
                            if index > 0 {
                                writeln!(&mut text, "G0 Z{:.6}", c.clearance).unwrap();
                            }
                            writeln!(
                                &mut text,
                                "G0 X{:.6} Y{:.6}\nG1 Z{:.6} F{:.6}",
                                s.x0, s.y, s.z, c.plunge
                            )
                            .unwrap();
                        } else {
                            // Connect at the outside X endpoint, rather than retracting
                            // and plunging again for every adjacent scan line.
                            writeln!(&mut text, "G1 Y{:.6} F{:.6}", s.y, c.feed).unwrap();
                        }
                        writeln!(&mut text, "G1 X{:.6} F{:.6}", s.x1, c.feed).unwrap();
                    }
                    if sender.send(text).is_err() {
                        return; // Writer failed or cancelled; no blocked producer remains.
                    }
                }
            }));
        }
        for _ in (0..count).step_by(p.batch) {
            // Ordered receives ensure byte-identical output at every thread count.
            for receiver in &receivers {
                let text = receiver.recv().map_err(|_| "Worker disconnected")?;
                out.write_all(text.as_bytes()).map_err(write_error)?;
            }
        }
        for handle in handles {
            handle.join().map_err(|_| "Worker panicked")?;
        }
        Ok(())
    })?;
    writeln!(out, "G0 Z{:.6}\n(End preview)", c.clearance).map_err(write_error)?;
    Ok(p)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn config() -> Config {
        Config {
            xmin: 0.0,
            xmax: 50.0,
            ymin: 0.0,
            ymax: 200.0,
            top: 0.0,
            bottom: -2.5,
            stepdown: 1.0,
            diameter: 6.0,
            stepover: 0.5,
            clearance: 5.0,
            feed: 500.0,
            plunge: 100.0,
            threads: 1,
            memory_mb: 16,
            heightmap: None,
            contours: None,
            start_at: "Edge".into(),
            pattern: "ZigZag".into(),
            angle: 0.0,
            conventional: false,
            safe_height: None,
            finish_step: 0.0,
        }
    }
    #[test]
    fn parallel_is_identical_and_actually_uses_workers() {
        let mut c = config();
        let mut serial = Vec::new();
        generate(&c, &mut serial).unwrap();
        c.threads = 4;
        let mut parallel = Vec::new();
        assert_eq!(generate(&c, &mut parallel).unwrap().workers, 4);
        assert_eq!(serial, parallel);
    }
    #[test]
    fn covers_boundaries_and_clamps_final_depth() {
        let c = config();
        let p = c.plan().unwrap();
        let first = stroke(&c, &p, 0);
        let last = stroke(&c, &p, p.rows * p.layers - 1);
        assert_eq!(
            first,
            Stroke {
                x0: -3.0,
                x1: 53.0,
                y: 0.0,
                z: -1.0
            }
        );
        assert_eq!(last.y, 200.0);
        assert_eq!(last.z, -2.5);
        assert_eq!(stroke(&c, &p, 1).x0, 53.0);
    }
    #[test]
    fn rejects_invalid_and_excessive_work() {
        for value in [f64::NAN, f64::INFINITY, 0.0, -1.0, 7.0] {
            let mut c = config();
            c.stepover = value;
            assert!(c.plan().is_err());
        }
        let mut c = config();
        c.clearance = c.top;
        assert!(c.plan().is_err());
        c = config();
        c.stepdown = 0.000001;
        assert!(c.plan().is_err());
        c = config();
        c.memory_mb = 0;
        assert!(c.plan().is_err());
    }
    #[test]
    fn bounded_batches_preserve_continuity() {
        let mut c = config();
        c.ymax = 2000.0;
        c.bottom = -100.0;
        let p = c.plan().unwrap();
        assert!(p.batch < p.rows * p.layers);
        assert!(p.batch * STROKE_BUDGET <= c.memory_mb * 1024 * 1024 / 2);
        assert!(stroke(&c, &p, p.batch).z >= c.bottom);
    }
    #[test]
    fn io_failure_is_reported() {
        struct Broken;
        impl Write for Broken {
            fn write(&mut self, _: &[u8]) -> std::io::Result<usize> {
                Err(std::io::Error::new(std::io::ErrorKind::Other, "disk full"))
            }
            fn flush(&mut self) -> std::io::Result<()> {
                Ok(())
            }
        }
        assert!(generate(&config(), &mut Broken)
            .unwrap_err()
            .contains("disk full"));
    }

    #[test]
    fn midstream_failure_stops_all_persistent_workers() {
        struct Limited(usize);
        impl Write for Limited {
            fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
                if self.0 == 0 {
                    return Err(std::io::Error::new(std::io::ErrorKind::Other, "disk full"));
                }
                let count = bytes.len().min(self.0);
                self.0 -= count;
                Ok(count)
            }
            fn flush(&mut self) -> std::io::Result<()> {
                Ok(())
            }
        }
        let mut c = config();
        c.ymax = 1000.0;
        c.bottom = -9.0;
        c.threads = 4;
        assert!(generate(&c, &mut Limited(1000))
            .unwrap_err()
            .contains("disk full"));
    }

    #[test]
    fn protocol_rejects_duplicate_unknown_missing_and_nonfinite_fields() {
        let input = include_str!("../../examples/facing.request");
        assert!(Config::parse(input).is_ok());
        assert!(Config::parse(&format!("{input}\nxmin=5")).is_err());
        assert!(Config::parse(&format!("{input}\nunknown=5")).is_err());
        assert!(Config::parse(&input.replace("feed=500", "feed=NaN")).is_err());
        assert!(Config::parse(&input.replace("threads=0", "threads=-1")).is_err());
        assert!(Config::parse("").is_err());
    }

    #[test]
    fn streamed_multiple_batches_have_identical_bytes() {
        #[derive(Default)]
        struct Digest {
            hash: u64,
            lines: usize,
        }
        impl Write for Digest {
            fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
                for &byte in bytes {
                    self.hash = self.hash.wrapping_mul(31).wrapping_add(byte as u64);
                    self.lines += usize::from(byte == b'\n');
                }
                Ok(bytes.len())
            }
            fn flush(&mut self) -> std::io::Result<()> {
                Ok(())
            }
        }
        let mut c = config();
        c.ymax = 1000.0;
        c.bottom = -9.0;
        let p = c.plan().unwrap();
        assert!(p.rows * p.layers > p.batch);
        let mut a = Digest::default();
        generate(&c, &mut a).unwrap();
        c.threads = 4;
        let mut b = Digest::default();
        generate(&c, &mut b).unwrap();
        assert_eq!(a.hash, b.hash);
        assert_eq!(a.lines, p.rows * p.layers * 2 + p.layers * 2 + 6);
    }
}
