// SPDX-License-Identifier: LGPL-2.1-or-later
use rustcam_engine::{generate, Config};
use std::{
    io::{self, Read, Write},
    time::Instant,
};

fn run() -> Result<(), String> {
    let mut request = String::new();
    io::stdin()
        .take(8193)
        .read_to_string(&mut request)
        .map_err(|e| e.to_string())?;
    if request.len() > 8192 {
        return Err("Request too large".into());
    }
    let config = Config::parse(&request)?;
    let start = Instant::now();
    let mut out = io::BufWriter::with_capacity(64 * 1024, io::stdout().lock());
    let plan = if let Some(path) = &config.contours {
        rustcam_engine::contours::generate(&config, path, &mut out)?
    } else if let Some(path) = &config.heightmap {
        rustcam_engine::pocket::generate(&config, path, &mut out)?
    } else {
        generate(&config, &mut out)?
    };
    out.flush().map_err(|e| e.to_string())?;
    eprintln!(
        "workers={} strokes={} batch={} elapsed_ms={}",
        plan.workers,
        plan.rows * plan.layers,
        plan.batch,
        start.elapsed().as_millis()
    );
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        eprintln!("RustCAM: {error}");
        std::process::exit(1);
    }
}
