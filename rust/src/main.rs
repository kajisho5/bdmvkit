//! The `bdmvkit` command: `contract` and `--version` as the Python
//! package's command gives them, and the ported layers as the test driver
//! `tests/parity_cli.py` gives them:
//!
//!   bdmvkit scan CLIP.m2ts [--video-pid N]
//!   bdmvkit pids CLIP.m2ts
//!   bdmvkit retype CLIP.m2ts PID TYPE [PID TYPE ...] [--chunk BYTES]
//!   bdmvkit program SPEC.json OUT [--move]
//!   bdmvkit sup SPEC.json OUT
//!   bdmvkit readsup FILE.sup
//!   bdmvkit ig SPEC.json OUT
//!   bdmvkit readclpi FILE.clpi
//!   bdmvkit cutclip CLIP.m2ts FILE.clpi FIRST END OUT.m2ts
//!   bdmvkit shiftsup FILE.sup BY OUT.sup
//!
//! A BdmvError or an OSError is printed as `bdmvkit: ...` (exit status 1);
//! an exception Python would not catch, as a traceback's last line. The
//! Python command's `encode`, `build`, `plan` and `contract` are here too.

use std::io::Write;
use std::process::ExitCode;

use bdmvkit::clip::read_clpi;
use bdmvkit::cut::cut_clip;
use bdmvkit::disc::{self, Disc, DiscTitle, MenuArgs, MenuButton, TrackSpec};
use bdmvkit::encode;
use bdmvkit::errors::{open, os_error, uncaught, Error, Result};
use bdmvkit::formats::Fps;
use bdmvkit::json::{self, Json};
use bdmvkit::igs;
use bdmvkit::m2ts;
use bdmvkit::nav;
use bdmvkit::pgs;
use bdmvkit::plan;
use bdmvkit::playlist::StreamEntry;
use bdmvkit::program::{Audio, Button, Menu, Playlist, PlaylistItem, Program, ReadyPiece, Subtitle, Title};
use bdmvkit::py::{repr_str, Num};

const VERSION: &str = env!("CARGO_PKG_VERSION");
const PROG: &str = "bdmvkit";
const USAGE: &str = "[-h] [--version] {encode,build,plan,contract} ...";

const USAGES: &[(&str, &str)] = &[
    ("scan", "scan [-h] [--video-pid VIDEO_PID] clip"),
    ("pids", "pids [-h] clip"),
    ("retype", "retype [-h] [--chunk CHUNK] clip pid_type [pid_type ...]"),
    ("program", "program [-h] [--move] spec out"),
    ("sup", "sup [-h] spec out"),
    ("readsup", "readsup [-h] sup"),
    ("ig", "ig [-h] spec out"),
    ("readclpi", "readclpi [-h] clpi"),
    ("cutclip", "cutclip [-h] clip clpi first end out"),
    ("shiftsup", "shiftsup [-h] sup by out"),
    ("encodeclip", "encodeclip [-h] spec"),
    ("disc", "disc [-h] [--move] [--fast] spec out"),
];

fn usage_error(usage: &str, msg: &str) -> ExitCode {
    eprintln!("usage: {PROG} {usage}\n{PROG}: error: {msg}");
    ExitCode::from(2)
}

/// The Python command (bdmvkit/__main__.py): `encode`, `build`, `plan`,
/// `contract [--json]` and `--version`.
fn bdmvkit_main(args: &[String]) -> ExitCode {
    let mut command = None;
    for (k, a) in args.iter().enumerate() {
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
            "plan" if command.is_none() => return plan_main(&args[k + 1..]),
            "encode" if command.is_none() => return encode_main(&args[k + 1..]),
            "build" if command.is_none() => return build_main(&args[k + 1..]),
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

const PLAN_USAGE: &str = "plan [-h] [--disc {bd25,bd50}] [--mode {titles,chapters}] [--floor FLOOR] \
[--audio AUDIO] [--duration DURATION] [--reserve RESERVE] chapters";
const ENCODE_USAGE: &str = "encode [-h] [--fps FPS] [--chapters CHAPTERS] [--fast] source clip";
const BUILD_USAGE: &str = "build [-h] [--fast] disc out";

/// argparse's test for an argument that is a negative number, not an option.
fn negative_number(a: &str) -> bool {
    let Some(rest) = a.strip_prefix('-') else { return false };
    let (int, frac) = match rest.split_once('.') {
        Some((i, f)) => (i, Some(f)),
        None => (rest, None),
    };
    let digits = |t: &str| t.bytes().all(|c| c.is_ascii_digit());
    match frac {
        None => !int.is_empty() && digits(int),
        Some(f) => !f.is_empty() && digits(int) && digits(f),
    }
}

/// A sub-command's option values and positional arguments.
type Args = (Vec<Option<String>>, Vec<String>);

/// A sub-command's arguments as argparse reads them: `options` (name,
/// whether it takes a value; a flag's value is "" when given) and the
/// positional arguments, in order. None: -h was given. An error starting
/// "unrecognized" is the whole command's parser's.
fn argparse(args: &[String], options: &[(&str, bool)], positionals: &[&str])
            -> std::result::Result<Option<Args>, String> {
    // the option an argument names: exact, or a unique abbreviation (`--fl`, `--flo=6M`)
    let option_of = |a: &str| -> std::result::Result<Option<(usize, Option<String>)>, String> {
        if !a.starts_with('-') || a.len() == 1 {
            return Ok(None);
        }
        let (name, inline) = match a.split_once('=') {
            Some((n, v)) => (n, Some(v.to_string())),
            None => (a, None),
        };
        if let Some(k) = options.iter().position(|o| o.0 == name) {
            return Ok(Some((k, inline)));
        }
        if name.starts_with("--") {
            let hits: Vec<usize> = (0..options.len()).filter(|k| options[*k].0.starts_with(name)).collect();
            if hits.len() > 1 {
                return Err(format!("ambiguous option: {name}"));
            }
            if let Some(k) = hits.first() {
                return Ok(Some((*k, inline)));
            }
        }
        Ok(None)
    };
    let is_option_like = |a: &str| a.starts_with('-') && a.len() > 1 && !negative_number(a) && !a.contains(' ');
    let mut values: Vec<Option<String>> = vec![None; options.len()];
    let mut positional: Vec<String> = Vec::new();
    let mut extras: Vec<String> = Vec::new();
    let mut only_positional = false;
    let mut k = 0;
    while k < args.len() {
        let a = &args[k];
        k += 1;
        if only_positional {
            positional.push(a.clone());
            continue;
        }
        if a == "--" {
            only_positional = true;
            continue;
        }
        if a == "-h" || a == "--help" || (a.len() > 2 && "--help".starts_with(a.as_str())) {
            return Ok(None);
        }
        match option_of(a)? {
            Some((o, inline)) if !options[o].1 => {
                if let Some(v) = inline {
                    return Err(format!("argument {}: ignored explicit argument {}", options[o].0, repr_str(&v)));
                }
                values[o] = Some(String::new());
            }
            Some((o, inline)) => {
                let value = match inline {
                    Some(v) => v,
                    None => match args.get(k) {
                        Some(v) if !(is_option_like(v) || v == "--") => {
                            k += 1;
                            v.clone()
                        }
                        _ => return Err(format!("argument {}: expected one argument", options[o].0)),
                    },
                };
                values[o] = Some(value);
            }
            None if is_option_like(a) => extras.push(a.clone()),
            None => positional.push(a.clone()),
        }
    }
    if positional.len() < positionals.len() {
        return Err(format!("the following arguments are required: {}", positionals[positional.len()..].join(", ")));
    }
    extras.extend(positional.drain(positionals.len()..));
    if !extras.is_empty() {
        return Err(format!("unrecognized arguments: {}", extras.join(" ")));
    }
    Ok(Some((values, positional)))
}

/// What a sub-command's parser gives, or the exit status for -h or an error.
fn parsed(usage: &str, r: std::result::Result<Option<Args>, String>) -> std::result::Result<Args, ExitCode> {
    match r {
        Ok(Some(v)) => Ok(v),
        Ok(None) => {
            println!("usage: {PROG} {usage}");
            Err(ExitCode::SUCCESS)
        }
        // (the parser of the whole command reports what the sub-command's leaves)
        Err(msg) if msg.starts_with("unrecognized") => Err(usage_error(USAGE, &msg)),
        Err(msg) => Err(usage_error(usage, &msg)),
    }
}

/// How the Python command ends on an error: BdmvError, OSError, KeyError
/// and ValueError (with its kinds) as `bdmvkit: ...`, anything else as a
/// traceback.
fn command_error(e: Error) -> ExitCode {
    match e {
        Error::Uncaught("ValueError" | "UnicodeDecodeError" | "KeyError" | "json.decoder.JSONDecodeError", msg) => {
            eprintln!("{PROG}: {msg}");
        }
        Error::Uncaught(kind, msg) => eprintln!(
            "Traceback (most recent call last):\n  (the Rust implementation stands in for Python's traceback)\n{kind}: {msg}"
        ),
        e => eprintln!("{PROG}: {e}"),
    }
    ExitCode::from(1)
}

/// The Python command's `plan`: the plan as JSON on stdout, its warnings on
/// stderr, exit status 1 when a title is below its floor or the disc is full.
fn plan_main(args: &[String]) -> ExitCode {
    let options = [("--disc", true), ("--mode", true), ("--floor", true), ("--audio", true), ("--duration", true),
                   ("--reserve", true)];
    let (values, positional) = match parsed(PLAN_USAGE, argparse(args, &options, &["chapters"]).and_then(|r| {
        if let Some((v, _)) = &r {
            for (o, choices) in [(0, ["bd25", "bd50"]), (1, ["titles", "chapters"])] {
                if let Some(x) = &v[o] {
                    if !choices.contains(&x.as_str()) {
                        return Err(format!("argument {}: invalid choice: {}", options[o].0, repr_str(x)));
                    }
                }
            }
            if let Some(x) = &v[5] {
                if bdmvkit::py::parse_float(x).is_none() {
                    return Err(format!("argument --reserve: invalid float value: {}", repr_str(x)));
                }
            }
        }
        Ok(r)
    })) {
        Ok(v) => v,
        Err(code) => return code,
    };
    let [disc, mode, floor, audio, duration, reserve]: [Option<String>; 6] = values.try_into().unwrap();
    let run = || -> Result<Json> {
        let duration = match duration.filter(|d| !d.is_empty()) {
            Some(d) => Some(plan::seconds(&Json::Str(d))?),
            None => None,
        };
        let sessions = plan::read_chapters(&positional[0], duration)?;
        plan::plan_disc(&sessions, disc.as_deref().unwrap_or("bd50"), mode.as_deref().unwrap_or("titles"),
                        floor.map(Json::Str).as_ref(), &Json::Str(audio.unwrap_or("192k".into())),
                        reserve.map_or(0.03, |r| bdmvkit::py::parse_float(&r).unwrap()))
    };
    match run() {
        Ok(plan) => {
            println!("{}", json::dumps_unicode(&plan));
            if let Some(Json::Arr(ws)) = plan.get("warnings") {
                for w in ws {
                    eprintln!("{PROG}: note: {}", json::py_str(w));
                }
            }
            let ok = plan.get("all_above_floor") == Some(&Json::Bool(true)) && plan.get("fits") == Some(&Json::Bool(true));
            ExitCode::from(if ok { 0 } else { 1 })
        }
        Err(e) => command_error(e),
    }
}

/// __main__._fps: "num/den" (or "num") as ints.
fn fps_of(text: &str) -> Result<(i64, i64)> {
    let (num, den) = text.split_once('/').unwrap_or((text, ""));
    let num = bdmvkit::py::int_of(num)?;
    Ok((num, if den.is_empty() { 1 } else { bdmvkit::py::int_of(den)? }))
}

/// The Python command's `encode`: a source encoded into a clip.
fn encode_main(args: &[String]) -> ExitCode {
    let options = [("--fps", true), ("--chapters", true), ("--fast", false)];
    let (values, positional) = match parsed(ENCODE_USAGE, argparse(args, &options, &["source", "clip"])) {
        Ok(v) => v,
        Err(code) => return code,
    };
    let run = || -> Result<()> {
        let fps = fps_of(values[0].as_deref().unwrap_or("24000/1001"))?;
        // __main__._times
        let chapters = match values[1].as_deref().filter(|t| !t.is_empty()) {
            None => vec![0.0],
            Some(text) => {
                let mut out = Vec::new();
                for t in text.split(',').filter(|t| !bdmvkit::py::strip(t).is_empty()) {
                    match bdmvkit::py::parse_float(t) {
                        Some(x) => out.push(x),
                        None => return uncaught("ValueError", format!("could not convert string to float: {}",
                                                                      repr_str(t))),
                    }
                }
                out
            }
        };
        encode::encode_clip(&positional[0], &positional[1], fps, &chapters, &[encode::AudioTrack::of_source("ac3", 2)],
                            &[], bdmvkit::formats::MAX_VIDEO_BPS, values[2].is_some(), None)
    };
    match run() {
        Ok(()) => {
            println!("{}", positional[1]);
            ExitCode::SUCCESS
        }
        Err(e) => command_error(e),
    }
}

/// The Python command's `build`: a BDMV folder from a disc's JSON.
fn build_main(args: &[String]) -> ExitCode {
    let (values, positional) = match parsed(BUILD_USAGE, argparse(args, &[("--fast", false)], &["disc", "out"])) {
        Ok(v) => v,
        Err(code) => return code,
    };
    match build(&positional[0], &positional[1], false, values[0].is_some()) {
        Ok(text) => {
            println!("{text}");
            ExitCode::SUCCESS
        }
        Err(e) => command_error(e),
    }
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
    Program { spec: String, out: String, move_clips: bool },
    Sup { spec: String, out: String },
    ReadSup { sup: String },
    ReadClpi { clpi: String },
    CutClip { clip: String, clpi: String, first: i64, end: i64, out: String },
    ShiftSup { sup: String, by: i64, out: String },
    Ig { spec: String, out: String },
    EncodeClip { spec: String },
    Disc { spec: String, out: String, move_clips: bool, fast: bool },
}

/// The driver's command line, as its argparse parser reads it.
fn parse_args(args: &[String]) -> std::result::Result<Parsed, String> {
    let command = args[0].as_str();
    let options: &[&str] = match command {
        "scan" => &["--video-pid"],
        "retype" => &["--chunk"],
        "program" => &["--move"],
        "disc" => &["--move", "--fast"],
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
        if name == "--move" || name == "--fast" {
            if let Some(v) = inline {
                return Err(format!("argument {name}: ignored explicit argument '{v}'"));
            }
            values.push((name, String::new()));
            continue;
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
        "cutclip" | "shiftsup" => {
            let names: &[&str] =
                if command == "cutclip" { &["clip", "clpi", "first", "end", "out"] } else { &["sup", "by", "out"] };
            if positional.len() < names.len() {
                return Err(format!("the following arguments are required: {}", names[positional.len()..].join(", ")));
            }
            if positional.len() > names.len() {
                return Err(format!("unrecognized arguments: {}", positional[names.len()..].join(" ")));
            }
            let int = |k: usize| py_int(&positional[k])
                .ok_or_else(|| format!("argument {}: invalid int value: '{}'", names[k], positional[k]));
            let text = |k: usize| positional[k].clone();
            Ok(if command == "cutclip" {
                Parsed::CutClip { clip: text(0), clpi: text(1), first: int(2)?, end: int(3)?, out: text(4) }
            } else {
                Parsed::ShiftSup { sup: text(0), by: int(1)?, out: text(2) }
            })
        }
        "readsup" | "readclpi" | "encodeclip" => {
            let what = match command { "readsup" => "sup", "readclpi" => "clpi", _ => "spec" };
            if positional.is_empty() {
                return Err(format!("the following arguments are required: {what}"));
            }
            if positional.len() > 1 {
                return Err(format!("unrecognized arguments: {}", positional[1..].join(" ")));
            }
            let arg = positional.remove(0);
            Ok(match command {
                "readsup" => Parsed::ReadSup { sup: arg },
                "readclpi" => Parsed::ReadClpi { clpi: arg },
                _ => Parsed::EncodeClip { spec: arg },
            })
        }
        "program" | "sup" | "ig" | "disc" => {
            if positional.len() < 2 {
                let missing = if positional.is_empty() { "spec, out" } else { "out" };
                return Err(format!("the following arguments are required: {missing}"));
            }
            if positional.len() > 2 {
                return Err(format!("unrecognized arguments: {}", positional[2..].join(" ")));
            }
            let (spec, out) = (positional[0].clone(), positional[1].clone());
            Ok(match command {
                "sup" => Parsed::Sup { spec, out },
                "ig" => Parsed::Ig { spec, out },
                "disc" => Parsed::Disc { spec, out, move_clips: values.iter().any(|(n, _)| n == "--move"),
                                         fast: values.iter().any(|(n, _)| n == "--fast") },
                _ => Parsed::Program { spec, out, move_clips: values.iter().any(|(n, _)| n == "--move") },
            })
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

// -- the JSON of `program`, read as the driver's _program reads it -------------------

fn key_error<T>(key: &str) -> Result<T> {
    uncaught("KeyError", repr_str(key))
}

fn type_error<T>(what: &str) -> Result<T> {
    uncaught("TypeError", format!("unexpected JSON for {what}"))
}

fn req<'a>(o: &'a Json, key: &str) -> Result<&'a Json> {
    match o.get(key) {
        Some(v) => Ok(v),
        None => key_error(key),
    }
}

/// A value that may be left out or null.
fn opt<'a>(o: &'a Json, key: &str) -> Option<&'a Json> {
    o.get(key).filter(|v| **v != Json::Null)
}

fn string(v: &Json, what: &str) -> Result<String> {
    match v {
        Json::Str(s) => Ok(s.clone()),
        _ => type_error(what),
    }
}

fn opt_str(o: &Json, key: &str) -> Result<Option<String>> {
    opt(o, key).map(|v| string(v, key)).transpose()
}

fn int(v: &Json, what: &str) -> Result<i64> {
    match v {
        Json::Int(i) => Ok(*i),
        Json::Bool(b) => Ok(*b as i64),
        _ => type_error(what),
    }
}

fn opt_int(o: &Json, key: &str) -> Result<Option<i64>> {
    opt(o, key).map(|v| int(v, key)).transpose()
}

fn num(v: &Json, what: &str) -> Result<Num> {
    match v {
        Json::Int(i) => Ok(Num::Int(*i)),
        Json::Float(x) => Ok(Num::Float(*x)),
        _ => type_error(what),
    }
}

fn flag(o: &Json, key: &str, default: bool) -> bool {
    o.get(key).map_or(default, |v| v.truthy())
}

fn list<'a>(o: &'a Json, key: &str) -> Result<&'a [Json]> {
    match o.get(key) {
        None => Ok(&[]),
        Some(Json::Arr(a)) => Ok(a),
        Some(_) => type_error(key),
    }
}

fn strings(o: &Json, key: &str) -> Result<Vec<String>> {
    list(o, key)?.iter().map(|v| string(v, key)).collect()
}

fn fps(v: Option<&Json>) -> Result<Option<Fps>> {
    match v {
        None | Some(Json::Null) => Ok(None),
        Some(Json::Arr(a)) if a.len() == 2 => Ok(Some((num(&a[0], "fps")?, num(&a[1], "fps")?))),
        Some(_) => type_error("fps"),
    }
}

fn button(b: &Json) -> Result<Button> {
    Ok(Button {
        id: string(req(b, "id")?, "id")?,
        action: opt_str(b, "action")?,
        audio: opt_int(b, "audio")?,
        subtitle: opt_int(b, "subtitle")?,
        transition: opt_str(b, "transition")?,
        override_: opt_str(b, "override")?,
    })
}

fn audio_tracks(t: &Json, key: &str) -> Result<Vec<Audio>> {
    let mut audio = Vec::new();
    for a in list(t, key)? {
        audio.push(Audio {
            coding: int(req(a, "coding")?, "coding")?,
            channels: match a.get("channels") { Some(v) => int(v, "channels")?, None => 2 },
            lang: match a.get("lang") { Some(v) => string(v, "lang")?, None => "und".into() },
            default: flag(a, "default", false),
            rate: match a.get("rate") { Some(v) => int(v, "rate")?, None => 48000 },
        });
    }
    Ok(audio)
}

fn ready_piece(r: &Json) -> Result<ReadyPiece> {
    let mut streams = Vec::new();
    for s in array(req(r, "streams")?, "streams")? {
        match array(s, "streams")? {
            [pid, attributes] => streams.push(StreamEntry {
                pid: int(pid, "streams")?, attributes: bdmvkit::py::fromhex(&string(attributes, "streams")?)?,
            }),
            _ => return type_error("streams"),
        }
    }
    Ok(ReadyPiece {
        clip: string(req(r, "clip")?, "clip")?,
        clpi: read_file(&string(req(r, "clpi")?, "clpi")?)?,
        streams,
        first: int(req(r, "first")?, "first")?,
        end: int(req(r, "end")?, "end")?,
        connection: opt_int(r, "connection")?.unwrap_or(1),
    })
}

fn read_program(spec: &Json) -> Result<Program> {
    let mut titles = Vec::new();
    let Json::Arr(ts) = req(spec, "titles")? else { return type_error("titles") };
    for t in ts {
        let id = string(req(t, "id")?, "id")?;
        let ready = list(t, "ready")?;
        let clip = if ready.is_empty() { string(req(t, "clip")?, "clip")? } else { opt_str(t, "clip")?.unwrap_or_default() };
        let ready = ready.iter().map(ready_piece).collect::<Result<Vec<_>>>()?;
        // (what a title of ready clips does not say is the last clip's own)
        let uhd = matches!(spec.get("video"), Some(Json::Str(v)) if v == "2160");
        let own = ready.last().map(|last| nav::ready_picture(last, if uhd { "2160" } else { "1080" }));
        let fps = match t.get("fps") {
            None => own.and_then(|o| o.0).unwrap_or((Num::Int(24000), Num::Int(1001))),
            v => match fps(v)? {
                Some(f) => f,
                None => return type_error("a title's fps"),
            },
        };
        let chapters = match t.get("chapters") {
            None => vec![Num::Float(0.0)],
            Some(Json::Arr(a)) => a.iter().map(|c| num(c, "chapters")).collect::<Result<_>>()?,
            Some(_) => return type_error("chapters"),
        };
        let audio = audio_tracks(t, "audio")?;
        let color_space = opt_str(t, "color_space")?;
        let mut subtitles = Vec::new();
        for s in list(t, "subtitles")? {
            subtitles.push(Subtitle {
                lang: match s.get("lang") { Some(v) => string(v, "lang")?, None => "und".into() },
                default: flag(s, "default", false),
                forced: flag(s, "forced", false),
            });
        }
        titles.push(Title {
            id, clip, fps, chapters, audio, subtitles,
            end: opt_str(t, "end")?,
            prohibit: strings(t, "prohibit")?,
            popup: flag(t, "popup", false),
            popup_buttons: list(t, "popup_buttons")?.iter().map(button).collect::<Result<_>>()?,
            hold: flag(t, "hold", false),
            angles: strings(t, "angles")?,
            tail: opt_str(t, "tail")?,
            tail_audio: match t.get("tail_audio") {
                Some(v) if !matches!(v, Json::Null) => Some(audio_tracks(t, "tail_audio")?),
                _ => None,
            },
            video: opt_str(t, "video")?,
            ts_rate: opt_int(t, "ts_rate")?,
            dynamic_range: match (t.get("dynamic_range"), &color_space) {
                (Some(v), _) => string(v, "dynamic_range")?,
                (None, None) => own.map_or("sdr", |o| o.1).into(),
                (None, _) => "sdr".into(),
            },
            color_space: match (t.get("dynamic_range"), color_space) {
                (None, None) => own.and_then(|o| o.2).map(String::from),
                (_, space) => space,
            },
            ready,
        });
    }
    let mut playlists = Vec::new();
    for p in list(spec, "playlists")? {
        let id = string(req(p, "id")?, "id")?;
        let Json::Arr(items) = req(p, "items")? else { return type_error("items") };
        let mut out = Vec::new();
        for i in items {
            out.push(PlaylistItem {
                title: string(req(i, "title")?, "title")?,
                first: match i.get("first") { Some(v) => int(v, "first")?, None => 1 },
                last: opt_int(i, "last")?,
            });
        }
        playlists.push(Playlist {
            id, items: out,
            order: match p.get("order") { Some(v) => string(v, "order")?, None => "sequential".into() },
            end: opt_str(p, "end")?,
        });
    }
    let mut menus = Vec::new();
    for m in list(spec, "menus")? {
        let id = string(req(m, "id")?, "id")?;
        let clip = string(req(m, "clip")?, "clip")?;
        let Json::Arr(bs) = req(m, "buttons")? else { return type_error("buttons") };
        menus.push(Menu {
            id, clip,
            buttons: bs.iter().map(button).collect::<Result<_>>()?,
            fps: fps(m.get("fps"))?,
            default: opt_str(m, "default")?,
            still: flag(m, "still", true),
            still_time: opt_int(m, "still_time")?,
            loop_point: opt(m, "loop_point").map(|v| num(v, "loop_point")).transpose()?,
            loop_: opt_int(m, "loop")?,
            end: opt_str(m, "end")?,
            music: flag(m, "music", false),
            prohibit: strings(m, "prohibit")?,
            dynamic_range: match m.get("dynamic_range") { Some(v) => string(v, "dynamic_range")?, None => "sdr".into() },
        });
    }
    let mut transitions = Vec::new();
    match spec.get("transitions") {
        None => {}
        Some(Json::Obj(items)) => {
            for (k, v) in items {
                transitions.push((k.clone(), string(v, "transitions")?));
            }
        }
        Some(_) => return type_error("transitions"),
    }
    Ok(Program {
        titles, playlists, menus,
        first_play: opt_str(spec, "first_play")?,
        title_key: opt_str(spec, "title_key")?,
        fps: fps(spec.get("fps"))?,
        video: match spec.get("video") { Some(v) => string(v, "video")?, None => "1080".into() },
        transitions,
    })
}

// -- the JSON of `build`, read as bdmvkit/__main__.py reads it ------------------------

/// The text of a JSON file as json.load(open(path, encoding="utf-8")) reads it.
fn read_json_text(path: &str) -> Result<Json> {
    let text = plan::read_text(path)?;
    if text.starts_with('\u{feff}') {
        return uncaught("json.decoder.JSONDecodeError",
                        "Unexpected UTF-8 BOM (decode using utf-8-sig): line 1 column 1 (char 0)");
    }
    json::parse(&text)
}

/// o.get(key) of a dict, with its default.
fn get_or<'a>(o: &'a Json, key: &str, default: &'a Json) -> Result<&'a Json> {
    match o {
        Json::Obj(_) => Ok(o.get(key).unwrap_or(default)),
        _ => type_error("a dict"),
    }
}

fn opt_string(v: &Json, what: &str) -> Result<Option<String>> {
    match v {
        Json::Null => Ok(None),
        v => string(v, what).map(Some),
    }
}

/// An int, or a bool (an int in Python), or None.
fn opt_number(v: &Json, what: &str) -> Result<Option<i64>> {
    match v {
        Json::Null => Ok(None),
        v => int(v, what).map(Some),
    }
}

fn array<'a>(v: &'a Json, what: &str) -> Result<&'a [Json]> {
    match v {
        Json::Arr(a) => Ok(a),
        _ => type_error(what),
    }
}

/// int(value) of a JSON value.
fn py_int_of(v: &Json, what: &str) -> Result<i64> {
    match v {
        Json::Int(i) => Ok(*i),
        Json::Bool(b) => Ok(*b as i64),
        Json::Float(x) if x.is_nan() => uncaught("ValueError", "cannot convert float NaN to integer"),
        Json::Float(x) if x.is_infinite() => uncaught("OverflowError", "cannot convert float infinity to integer"),
        Json::Float(x) => Ok(x.trunc() as i64),
        Json::Str(s) => bdmvkit::py::int_of(s),
        _ => type_error(what),
    }
}

/// os.path.dirname
fn dirname(p: &str) -> String {
    let i = p.rfind('/').map_or(0, |i| i + 1);
    let head = &p[..i];
    if !head.is_empty() && head.chars().any(|c| c != '/') {
        head.trim_end_matches('/').to_string()
    } else {
        head.to_string()
    }
}

fn build(disc_path: &str, out: &str, move_clips: bool, fast: bool) -> Result<String> {
    let spec = read_json_text(disc_path)?;
    disc::check_description(&spec)?;
    let base = dirname(&nav::abspath(disc_path));
    // file(name): a path beside the JSON file, or None
    let file = |v: Option<&Json>| -> Result<Option<String>> {
        match v {
            Some(v) if v.truthy() => Ok(Some(nav::join(&base, &string(v, "a file")?))),
            _ => Ok(None),
        }
    };
    let buttons = |v: &Json| -> Result<Vec<MenuButton>> {
        let mut out = Vec::new();
        for b in array(v, "buttons")? {
            let id = string(req(b, "id")?, "id")?;
            let x = py_int_of(req(b, "x")?, "x")?;
            let y = py_int_of(req(b, "y")?, "y")?;
            let selected = file(Some(req(b, "selected")?))?;
            let activated = file(b.get("activated"))?;
            let normal = file(b.get("normal"))?;
            let action = opt_string(get_or(b, "action", &Json::Null)?, "action")?;
            let mut nav = Vec::new();
            match b.get("nav") {
                None => {}
                Some(Json::Obj(items)) => {
                    for (k, v) in items {
                        nav.push((k.clone(), string(v, "nav")?));
                    }
                }
                Some(_) => return type_error("nav"),
            }
            out.push(MenuButton {
                id, x, y, selected, activated, normal, action, nav,
                auto: b.get("auto").is_some_and(|v| v.truthy()),
                audio: opt_number(get_or(b, "audio", &Json::Null)?, "audio")?,
                subtitle: opt_number(get_or(b, "subtitle", &Json::Null)?, "subtitle")?,
                override_: opt_string(get_or(b, "override", &Json::Null)?, "override")?,
            });
        }
        Ok(out)
    };
    let fps_default = Json::Str("24000/1001".into());
    let mut d = Disc::new(opt_string(get_or(&spec, "first_play", &Json::Null)?, "first_play")?,
                          opt_string(get_or(&spec, "title_key", &Json::Null)?, "title_key")?);
    let empty = Json::Arr(vec![]);
    let titles = array(get_or(&spec, "titles", &empty)?, "titles")?;
    let default_audio = Json::Arr(vec![Json::Arr(vec![Json::Str("ac3".into()), Json::Int(2), Json::Str("und".into())])]);
    for t in titles {
        let clip = nav::join(&base, &string(req(t, "clip")?, "clip")?);
        let fps = fps_of(&json::py_str(get_or(t, "fps", &fps_default)?))?;
        let chapters = match t.get("chapters") {
            None => vec![Num::Int(0)],
            Some(c) => array(c, "chapters")?.iter().map(|c| match c {
                Json::Bool(b) => Ok(Num::Int(*b as i64)),
                c => num(c, "chapters"),
            }).collect::<Result<_>>()?,
        };
        // [tuple(a) for a in audio]: each a list, or a str (its characters)
        let mut tracks: Vec<Vec<Json>> = Vec::new();
        for a in array(get_or(t, "audio", &default_audio)?, "audio")? {
            tracks.push(match a {
                Json::Arr(v) => v.clone(),
                Json::Str(s) => s.chars().map(|c| Json::Str(c.to_string())).collect(),
                _ => return type_error("audio"),
            });
        }
        let subtitles = array(get_or(t, "subtitles", &empty)?, "subtitles")?.iter()
            .map(|s| opt_string(s, "subtitles")).collect::<Result<Vec<_>>>()?;
        let end = opt_string(get_or(t, "end", &Json::Null)?, "end")?;
        let default_audio_track = opt_number(get_or(t, "default_audio", &Json::Null)?, "default_audio")?;
        let default_subtitle = opt_number(get_or(t, "default_subtitle", &Json::Null)?, "default_subtitle")?;
        let prohibit = array(get_or(t, "prohibit", &empty)?, "prohibit")?.iter()
            .map(|s| string(s, "prohibit")).collect::<Result<Vec<_>>>()?;
        let forced_subtitle = opt_number(get_or(t, "forced_subtitle", &Json::Null)?, "forced_subtitle")?;
        let angles = array(get_or(t, "angles", &empty)?, "angles")?.iter()
            .map(|a| Ok(nav::join(&base, &string(a, "angles")?))).collect::<Result<Vec<_>>>()?;
        // Disc.add_title's checks, in its order
        if encode::format_of(fps).is_none() {
            return Err(Error::Bdmv(format!("{}/{} fps has no Blu-ray format", fps.0, fps.1)));
        }
        let mut audio = Vec::new();
        for a in &tracks {
            if a.len() < 3 {
                return uncaught("ValueError", format!("not enough values to unpack (expected at least 3, got {})", a.len()));
            }
            let codec = match &a[0] {
                Json::Str(s) if disc::codec(s).is_some() => s.clone(),
                Json::Arr(_) | Json::Obj(_) => return type_error("a codec"),
                other => {
                    let names: Vec<&str> = disc::CODECS.iter().map(|c| c.0).collect();
                    return Err(Error::Bdmv(format!("unknown audio codec {} ({})", json::py_repr(other), names.join(", "))));
                }
            };
            if a.len() > 4 {
                return uncaught("TypeError", format!("rate_code() takes from 1 to 2 positional arguments but {} were given",
                                                     a.len() - 2));
            }
            let rate = a.get(3).map(|r| int(r, "rate")).transpose()?;
            bdmvkit::formats::rate_code(disc::codec(&codec).unwrap(), rate.unwrap_or(48000))?;
            audio.push(TrackSpec { codec, channels: int(&a[1], "channels")?, lang: opt_string(&a[2], "a language")?, rate });
        }
        d.add_title(DiscTitle { clip, fps, chapters, audio, subtitles, end, default_audio: default_audio_track,
                                default_subtitle, prohibit, forced_subtitle, angles })?;
    }
    for p in array(get_or(&spec, "playlists", &empty)?, "playlists")? {
        let id = string(req(p, "id")?, "id")?;
        let items = req(p, "items")?;
        let order = string(get_or(p, "order", &Json::Str("sequential".into()))?, "order")?;
        let end = opt_string(get_or(p, "end", &Json::Null)?, "end")?;
        if d.playlists.iter().any(|x| x.id == id) {
            return Err(Error::Bdmv(format!("there is a playlist {} already", repr_str(&id))));
        }
        let mut out = Vec::new();
        for it in array(items, "items")? {
            out.push(match it {
                Json::Int(_) | Json::Bool(_) => (json::py_str(it), None, None),
                Json::Arr(v) if v.len() <= 3 => {
                    let at = |k: usize| v.get(k).unwrap_or(&Json::Null);
                    let first = if at(1).truthy() { Some(int(at(1), "first")?) } else { None };
                    (json::py_str(at(0)), first, opt_number(at(2), "last")?)
                }
                Json::Arr(_) => return uncaught("ValueError", "too many values to unpack (expected 3)"),
                _ => return type_error("a playlist item"),
            });
        }
        d.add_playlist(id, out, order, end)?;
    }
    for (n, t) in titles.iter().enumerate() {
        if t.get("popup").is_some_and(|v| v.truthy()) {
            let popup = req(t, "popup")?;
            if !matches!(popup, Json::Obj(_)) {
                return type_error("popup");
            }
            let bs = buttons(req(popup, "buttons")?)?;
            d.add_popup(n + 1, bs, opt_string(get_or(popup, "default", &Json::Null)?, "default")?)?;
        }
    }
    for m in array(get_or(&spec, "menus", &empty)?, "menus")? {
        let id = string(req(m, "id")?, "id")?;
        let Some(background) = file(Some(req(m, "background")?))? else { return type_error("background") };
        let bs = buttons(req(m, "buttons")?)?;
        let fps = fps_of(&json::py_str(get_or(m, "fps", &fps_default)?))?;
        let opt_num = |key: &str| -> Result<Option<Num>> {
            match get_or(m, key, &Json::Null)? {
                Json::Null => Ok(None),
                v => num(v, key).map(Some),
            }
        };
        d.add_menu(MenuArgs {
            id, background, buttons: bs, fps,
            default: opt_string(get_or(m, "default", &Json::Null)?, "default")?,
            loop_: opt_number(get_or(m, "loop", &Json::Null)?, "loop")?,
            end: opt_string(get_or(m, "end", &Json::Null)?, "end")?,
            prohibit: array(get_or(m, "prohibit", &empty)?, "prohibit")?.iter()
                .map(|s| string(s, "prohibit")).collect::<Result<Vec<_>>>()?,
            seconds: opt_num("seconds")?,
            music: file(m.get("music"))?,
            loop_point: opt_num("loop_point")?,
            still: m.get("still").is_some_and(|v| v.truthy()),
        })?;
    }
    let play_all = get_or(&spec, "play_all", &Json::Bool(true))?.truthy();
    let res = d.write(out, move_clips, play_all, fast)?;
    let chapters: Vec<String> = res.chapters.iter().map(|c| c.to_string()).collect();
    Ok(format!("{out}: {} title(s), {} menu(s), chapters [{}]", res.titles, res.menus, chapters.join(", ")))
}

/// The driver's `encodeclip`: encode.encode_clip with every option.
fn encodeclip(spec_path: &str) -> Result<String> {
    let spec = read_json(spec_path)?;
    let source = string(req(&spec, "source")?, "source")?;
    let out = string(req(&spec, "out")?, "out")?;
    let fps = match spec.get("fps") {
        Some(Json::Arr(v)) if v.len() == 2 => (int(&v[0], "fps")?, int(&v[1], "fps")?),
        Some(_) => return type_error("fps"),
        None => (24000, 1001),
    };
    let chapters = list(&spec, "chapters")?.iter().map(|c| num(c, "chapters").map(|n| n.f()))
        .collect::<Result<Vec<f64>>>()?;
    let channels = opt_int(&spec, "channels")?.unwrap_or(2);
    let tracks = match spec.get("audio") {
        None => vec![encode::AudioTrack::of_source("ac3", channels)],
        Some(Json::Str(codec)) => vec![encode::AudioTrack::of_source(codec, channels)],
        Some(Json::Arr(a)) => a.iter().map(|t| Ok(encode::AudioTrack {
            source: opt_str(t, "source")?,
            codec: opt_str(t, "codec")?.unwrap_or_else(|| "ac3".into()),
            channels: opt_int(t, "channels")?.unwrap_or(2),
            stream: opt_int(t, "stream")?.unwrap_or(0),
            bitrate: opt_int(t, "bitrate")?,
        })).collect::<Result<Vec<_>>>()?,
        Some(_) => return type_error("audio"),
    };
    let bitrate = opt(&spec, "bitrate").map(|b| num(b, "bitrate")).transpose()?;
    encode::encode_clip(&source, &out, fps, &chapters, &tracks, &strings(&spec, "sups")?,
                        opt_int(&spec, "max_bps")?.unwrap_or(bdmvkit::formats::MAX_VIDEO_BPS),
                        flag(&spec, "fast", false), bitrate)?;
    Ok(out)
}

fn read_json(path: &str) -> Result<Json> {
    let data = read_file(path)?;
    let text = bdmvkit::py::decode_utf8(&data)?;
    if text.starts_with('\u{feff}') {
        return uncaught("json.decoder.JSONDecodeError",
                        "Unexpected UTF-8 BOM (decode using utf-8-sig): line 1 column 1 (char 0)");
    }
    json::parse(text)
}

fn read_file(path: &str) -> Result<Vec<u8>> {
    use std::io::Read;
    let mut data = Vec::new();
    open(path)?.read_to_end(&mut data).map_err(|e| os_error(&e, path))?;
    Ok(data)
}

fn write_file(path: &str, data: &[u8]) -> Result<()> {
    std::fs::write(path, data).map_err(|e| os_error(&e, path))
}

/// list[k] of a JSON list.
fn item(v: &Json, k: usize, what: &str) -> Result<i64> {
    match v {
        Json::Arr(a) => match a.get(k) {
            Some(x) => int(x, what),
            None => uncaught("IndexError", "list index out of range"),
        },
        _ => type_error(what),
    }
}

fn frame_size(spec: &Json) -> Result<(i64, i64)> {
    match spec.get("size") {
        None => Ok((1920, 1080)),
        Some(v) => Ok((item(v, 0, "size")?, item(v, 1, "size")?)),
    }
}

fn sup(spec_path: &str, out: &str) -> Result<String> {
    let spec = read_json(spec_path)?;
    let size = frame_size(&spec)?;
    let Json::Arr(cues) = req(&spec, "cues")? else { return type_error("cues") };
    let mut times = Vec::new();
    for c in cues {
        times.push((num(req(c, "start")?, "start")?, num(req(c, "end")?, "end")?));
    }
    let spans = pgs::timeline(&times);
    let mut frames = Vec::new();
    for c in cues {
        if let Some(rgba) = c.get("rgba") {
            let pic = pgs::indexed(&read_file(&string(rgba, "rgba")?)?, size.0)?;
            let fill = match c.get("fill") { Some(v) => string(v, "fill")?, None => "#FFFFFF".into() };
            let outline = match c.get("outline") { Some(v) => string(v, "outline")?, None => "#000000".into() };
            frames.push((pic, pgs::palette(&fill, &outline)?));
        } else {
            let pic = match opt(c, "picture") {
                None => None,
                Some(p) => {
                    let idx = read_file(&string(p, "picture")?)?;
                    Some(pgs::Pic { idx, w: int(req(c, "w")?, "w")?, h: int(req(c, "h")?, "h")?,
                                    x: int(req(c, "x")?, "x")?, y: int(req(c, "y")?, "y")? })
                }
            };
            let mut colours = Vec::new();
            for k in list(c, "colours")? {
                let Json::Arr(vs) = k else { return type_error("colours") };
                colours.push(vs.iter().map(|v| int(v, "colours")).collect::<Result<Vec<i64>>>()?);
            }
            frames.push((pic, pgs::picture_palette(&colours)?));
        }
    }
    let mut pictures = Vec::new();
    for (span, (pic, entries)) in spans.iter().zip(frames) {
        if let Some((a, b)) = span {
            pictures.push((*a, *b, pic, entries));
        }
    }
    let data = pgs::sup(&pictures, size, flag(&spec, "forced", false))?;
    write_file(out, &data)?;
    let mut lines: Vec<String> =
        spans.iter().map(|s| s.map_or("-".into(), |(a, b)| format!("{a} {b}"))).collect();
    lines.push(format!("pictures {}", pictures.iter().filter(|p| p.2.is_some()).count()));
    Ok(lines.join("\n"))
}

fn readsup(path: &str) -> Result<String> {
    let data = read_file(path)?;
    let flags = pgs::forced_flags(&data)?;
    let mut out = vec![format!("forced {}", flags.iter().map(|f| if *f { "1" } else { "0" }).collect::<String>())];
    for (pts, pics, pal) in pgs::decode(&data)? {
        out.push(format!("{pts} objects {} palette {}", pics.len(), pal.len()));
        for (x, y, w, h, px) in pics {
            out.push(format!("  {x} {y} {w} {h} {:08x}", bdmvkit::py::zlib_crc32(&px)));
        }
        for (k, v) in pal {
            out.push(format!("  {k}: {}", v.iter().map(|b| b.to_string()).collect::<Vec<_>>().join(" ")));
        }
    }
    Ok(out.join("\n"))
}

fn ig(spec_path: &str, out: &str) -> Result<String> {
    let spec = read_json(spec_path)?;
    let Json::Arr(bs) = req(&spec, "buttons")? else { return type_error("buttons") };
    let mut buttons = Vec::new();
    for b in bs {
        let id = string(req(b, "id")?, "id")?;
        let (x, y) = (int(req(b, "x")?, "x")?, int(req(b, "y")?, "y")?);
        let (w, h) = (int(req(b, "w")?, "w")?, int(req(b, "h")?, "h")?);
        let selected = read_file(&string(req(b, "selected")?, "selected")?)?;
        let activated = opt_str(b, "activated")?.map(|p| read_file(&p)).transpose()?;
        let normal = opt_str(b, "normal")?.map(|p| read_file(&p)).transpose()?;
        let commands = strings(b, "commands")?.iter().map(|c| bdmvkit::py::fromhex(c)).collect::<Result<Vec<_>>>()?;
        let nav = match b.get("nav") {
            None => Vec::new(),
            Some(Json::Obj(kv)) => kv.iter().map(|(k, v)| Ok((k.clone(), string(v, "nav")?))).collect::<Result<Vec<_>>>()?,
            Some(_) => return type_error("nav"),
        };
        buttons.push(igs::Button { id, x, y, w, h, selected, activated, normal, commands, nav,
                                   auto: flag(b, "auto", false) });
    }
    let size = frame_size(&spec)?;
    let frame_rate = int(req(&spec, "frame_rate")?, "frame_rate")?;
    let default = opt_str(&spec, "default")?;
    let options = igs::Options {
        frame_rate, default: default.as_deref(), popup: flag(&spec, "popup", false),
        button_offset: opt_int(&spec, "button_offset")?.unwrap_or(0),
        follow_selection: flag(&spec, "follow_selection", false), size,
    };
    let data = igs::ig_stream(&buttons, &options)?;
    write_file(out, &data)?;
    Ok(format!("buttons {} bytes {}", buttons.len(), data.len()))
}

fn hex(data: &[u8]) -> String {
    data.iter().map(|b| format!("{b:02x}")).collect()
}

fn readclpi(path: &str) -> Result<String> {
    let c = read_clpi(&read_file(path)?)?;
    let (a, s, p) = c.sequences;
    let mut out = vec![
        format!("version {} rate {} packets {}", String::from_utf8_lossy(&c.version), c.ts_rate, c.packets),
        format!("sequences {a} {s} {p} pcr {:#06x} pmt {:#06x}", c.pcr_pid, c.pmt_pid),
        format!("from {} to {}", c.start, c.end),
        format!("{} {}", hex(&c.kind), hex(&c.ts_type)),
        hex(&c.program),
    ];
    out.extend(c.streams.iter().map(|s| format!("{:#06x} {} {} {}", s.pid, s.kind().unwrap_or("-"), hex(s.lang()),
                                                hex(&s.attributes))));
    out.extend(c.entries.iter().map(|(pts, spn, code)| format!("{pts} {spn} {code}")));
    Ok(out.join("\n"))
}

fn cutclip(clip: &str, clpi: &str, first: i64, end: i64, out: &str) -> Result<String> {
    let mut seen = Vec::new();
    let made = cut_clip(clip, &read_file(clpi)?, first, end, out, &mut |done, of| {
        seen.push(format!("{done} of {of}"));
        Ok(())
    })?;
    write_file(&format!("{out}.clpi"), &made.clpi)?;
    seen.insert(0, format!("packets {} from {} to {}", made.packets, made.start, made.end));
    Ok(seen.join("\n"))
}

fn shiftsup(path: &str, by: i64, out: &str) -> Result<String> {
    let data = pgs::shift(&read_file(path)?, by)?;
    write_file(out, &data)?;
    Ok(format!("bytes {}", data.len()))
}

fn write_program(spec_path: &str, out_dir: &str, move_clips: bool) -> Result<String> {
    let spec = read_json(spec_path)?;
    let program = read_program(&spec)?;
    let written = nav::write_program(&program, out_dir, move_clips)?;
    let chapters: Vec<String> = written.chapters.iter().map(|c| c.to_string()).collect();
    Ok(format!("titles {}\nplaylists {}\nchapters {}\ntailed {}", written.titles, written.playlists.join(" "),
               chapters.join(" "), nav::tailed(&program)?.join(" ")))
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
        Parsed::Program { spec, out, move_clips } => write_program(&spec, &out, move_clips),
        Parsed::Sup { spec, out } => sup(&spec, &out),
        Parsed::ReadSup { sup } => readsup(&sup),
        Parsed::ReadClpi { clpi } => readclpi(&clpi),
        Parsed::CutClip { clip, clpi, first, end, out } => cutclip(&clip, &clpi, first, end, &out),
        Parsed::ShiftSup { sup, by, out } => shiftsup(&sup, by, &out),
        Parsed::Ig { spec, out } => ig(&spec, &out),
        Parsed::EncodeClip { spec } => encodeclip(&spec),
        Parsed::Disc { spec, out, move_clips, fast } => build(&spec, &out, move_clips, fast),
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
