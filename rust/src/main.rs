//! The `bdmvkit` command: `contract` and `--version` as the Python
//! package's command gives them, and the ported layers as the test driver
//! `tests/parity_cli.py` gives them:
//!
//!   bdmvkit scan CLIP.m2ts [--video-pid N]
//!   bdmvkit pids CLIP.m2ts
//!   bdmvkit retype CLIP.m2ts PID TYPE [PID TYPE ...] [--chunk BYTES]
//!
//! A BdmvError or an OSError is printed as `bdmvkit: ...` (exit status 1);
//! an exception Python would not catch, as a traceback's last line. The
//! Python command's `encode`, `build` and `plan` are not ported.

use std::io::Write;
use std::process::ExitCode;

use bdmvkit::errors::{Error, Result};
use bdmvkit::m2ts;

const VERSION: &str = env!("CARGO_PKG_VERSION");
const PROG: &str = "bdmvkit";
const USAGE: &str = "[-h] [--version] {encode,build,plan,contract} ...";

const USAGES: &[(&str, &str)] = &[
    ("scan", "scan [-h] [--video-pid VIDEO_PID] clip"),
    ("pids", "pids [-h] clip"),
    ("retype", "retype [-h] [--chunk CHUNK] clip pid_type [pid_type ...]"),
];

fn usage_error(usage: &str, msg: &str) -> ExitCode {
    eprintln!("usage: {PROG} {usage}\n{PROG}: error: {msg}");
    ExitCode::from(2)
}

/// The Python command (bdmvkit/__main__.py): `contract [--json]` and
/// `--version`; its other commands are not ported.
fn bdmvkit_main(args: &[String]) -> ExitCode {
    let mut command = None;
    for a in args {
        match a.as_str() {
            "--version" if command.is_none() => {
                println!("bdmvkit {VERSION}");
                return ExitCode::SUCCESS;
            }
            "-h" | "--help" => {
                println!("usage: {PROG} {USAGE}\n\nBlu-ray (BDMV) authoring.");
                return ExitCode::SUCCESS;
            }
            "--json" if command == Some("contract") => {}
            "contract" if command.is_none() => command = Some("contract"),
            "encode" | "build" | "plan" if command.is_none() => {
                eprintln!("{PROG}: {a} is not ported to Rust; the Python package has it");
                return ExitCode::from(2);
            }
            other if command.is_none() && !other.starts_with('-') => {
                return usage_error(USAGE, &format!("argument command: invalid choice: '{other}'"));
            }
            other => return usage_error(USAGE, &format!("unrecognized arguments: {other}")),
        }
    }
    if command.is_none() {
        return usage_error(USAGE, "the following arguments are required: command");
    }
    print!("{}", bdmvkit::contract::CONTRACT);
    ExitCode::SUCCESS
}

/// int(text) as argparse's type=int reads it (decimal, with a sign,
/// underscores between digits and spaces around).
fn py_int(text: &str) -> Option<i64> {
    let t = text.trim();
    let (neg, digits) = match t.as_bytes().first() {
        Some(b'-') => (true, &t[1..]),
        Some(b'+') => (false, &t[1..]),
        _ => (false, t),
    };
    if digits.is_empty() || digits.starts_with('_') || digits.ends_with('_') || digits.contains("__") {
        return None;
    }
    let clean: String = digits.chars().filter(|c| *c != '_').collect();
    if !clean.bytes().all(|c| c.is_ascii_digit()) {
        return None;
    }
    let v: i64 = clean.parse().ok()?;
    Some(if neg { -v } else { v })
}

enum Parsed {
    Scan { clip: String, video_pid: i64 },
    Pids { clip: String },
    Retype { clip: String, pairs: Vec<i64>, chunk: i64 },
}

/// The driver's command line, as its argparse parser reads it.
fn parse_args(args: &[String]) -> std::result::Result<Parsed, String> {
    let command = args[0].as_str();
    let options: &[&str] = match command {
        "scan" => &["--video-pid"],
        "retype" => &["--chunk"],
        _ => &[],
    };
    let mut values: Vec<(String, String)> = Vec::new();
    let mut positional: Vec<String> = Vec::new();
    let mut rest = args[1..].iter();
    let mut only_positional = false;
    while let Some(a) = rest.next() {
        if !only_positional && a == "--" {
            only_positional = true;
            continue;
        }
        let negative_number = a.starts_with('-') && py_int(a).is_some();
        if only_positional || !a.starts_with('-') || a == "-" || negative_number {
            positional.push(a.clone());
            continue;
        }
        let (name, inline) = match a.split_once('=') {
            Some((n, v)) if n.starts_with("--") => (n.to_string(), Some(v.to_string())),
            _ => (a.clone(), None),
        };
        if !options.contains(&name.as_str()) {
            return Err(format!("unrecognized arguments: {a}"));
        }
        let value = match inline {
            Some(v) => v,
            None => match rest.next() {
                Some(v) if !(v.starts_with('-') && py_int(v).is_none() && v != "-") => v.clone(),
                _ => return Err(format!("argument {name}: expected one argument")),
            },
        };
        values.push((name, value));
    }
    let int_of = |name: &str, default: i64| -> std::result::Result<i64, String> {
        match values.iter().rev().find(|(n, _)| n == name) {
            Some((_, v)) => py_int(v).ok_or_else(|| format!("argument {name}: invalid int value: '{v}'")),
            None => Ok(default),
        }
    };
    match command {
        "scan" | "pids" => {
            if positional.is_empty() {
                return Err("the following arguments are required: clip".into());
            }
            if positional.len() > 1 {
                return Err(format!("unrecognized arguments: {}", positional[1..].join(" ")));
            }
            let clip = positional.remove(0);
            if command == "scan" {
                Ok(Parsed::Scan { clip, video_pid: int_of("--video-pid", m2ts::VIDEO_PID)? })
            } else {
                Ok(Parsed::Pids { clip })
            }
        }
        _ => {
            if positional.len() < 2 {
                let missing = if positional.is_empty() { "clip, pid_type" } else { "pid_type" };
                return Err(format!("the following arguments are required: {missing}"));
            }
            let clip = positional.remove(0);
            let mut pairs = Vec::new();
            for v in &positional {
                pairs.push(py_int(v).ok_or_else(|| format!("argument pid_type: invalid int value: '{v}'"))?);
            }
            Ok(Parsed::Retype { clip, pairs, chunk: int_of("--chunk", 1 << 22)? })
        }
    }
}

fn scan(clip: &str, video_pid: i64) -> Result<String> {
    let s = m2ts::scan_m2ts(clip, video_pid)?;
    let mut out = vec![
        format!("packets {}", s.packets),
        format!("first_pts {}", s.first_pts),
        format!("end_pts {}", s.end_pts),
        format!("pcr_pid {}", s.pcr_pid),
        format!("entries {}", s.entries.len()),
    ];
    out.extend(s.entries.iter().map(|(pts, spn, size)| format!("{pts} {spn} {size}")));
    Ok(out.join("\n"))
}

fn pids(clip: &str) -> Result<String> {
    let out: Vec<String> = m2ts::stream_pids(clip, m2ts::PMT_PID)?
        .iter()
        .map(|(pid, t)| format!("{pid:#06x} {t:#04x}"))
        .collect();
    Ok(out.join("\n"))
}

fn retype(clip: &str, pairs: &[i64], chunk: i64) -> Result<String> {
    if pairs.len() % 2 != 0 {
        return Err(Error::Bdmv("a PID and a stream type each".into()));
    }
    let types: Vec<(i64, i64)> = pairs.chunks(2).map(|p| (p[0], p[1])).collect();
    m2ts::set_stream_types(clip, &types, m2ts::PMT_PID, chunk)?;
    Ok(String::new())
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.is_empty() || !USAGES.iter().any(|u| u.0 == args[0]) {
        return bdmvkit_main(&args);
    }
    let usage = USAGES.iter().find(|u| u.0 == args[0]).unwrap().1;
    if args[1..].iter().take_while(|a| *a != "--").any(|a| a == "-h" || a == "--help") {
        println!("usage: {PROG} {usage}");
        return ExitCode::SUCCESS;
    }
    let parsed = match parse_args(&args) {
        Ok(p) => p,
        Err(msg) => return usage_error(usage, &msg),
    };
    let result = match parsed {
        Parsed::Scan { clip, video_pid } => scan(&clip, video_pid),
        Parsed::Pids { clip } => pids(&clip),
        Parsed::Retype { clip, pairs, chunk } => retype(&clip, &pairs, chunk),
    };
    match result {
        Ok(text) => {
            if !text.is_empty() {
                let mut out = std::io::stdout().lock();
                let _ = writeln!(out, "{text}");
            }
            ExitCode::SUCCESS
        }
        Err(Error::Uncaught(kind, msg)) => {
            eprintln!(
                "Traceback (most recent call last):\n  (the Rust implementation stands in for Python's traceback)\n{kind}: {msg}"
            );
            ExitCode::from(1)
        }
        Err(e) => {
            eprintln!("{PROG}: {e}");
            ExitCode::from(1)
        }
    }
}
