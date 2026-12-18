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
//!
//! A BdmvError or an OSError is printed as `bdmvkit: ...` (exit status 1);
//! an exception Python would not catch, as a traceback's last line. The
//! Python command's `plan` is ported; `encode` and `build` are not.

use std::io::Write;
use std::process::ExitCode;

use bdmvkit::errors::{open, os_error, uncaught, Error, Result};
use bdmvkit::formats::Fps;
use bdmvkit::json::{self, Json};
use bdmvkit::igs;
use bdmvkit::m2ts;
use bdmvkit::nav;
use bdmvkit::pgs;
use bdmvkit::plan;
use bdmvkit::program::{Audio, Button, Menu, Playlist, PlaylistItem, Program, Subtitle, Title};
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
            "plan" if command.is_none() => {
                let at = args.iter().position(|x| x == "plan").unwrap();
                return plan_main(&args[at + 1..]);
            }
            "encode" | "build" if command.is_none() => {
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

const PLAN_USAGE: &str = "plan [-h] [--disc {bd25,bd50}] [--mode {titles,chapters}] [--floor FLOOR] \
[--audio AUDIO] [--duration DURATION] [--reserve RESERVE] chapters";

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

/// `bdmvkit plan ...`, its arguments read as argparse reads them.
fn plan_args(args: &[String]) -> std::result::Result<Option<[Option<String>; 7]>, String> {
    const OPTIONS: [&str; 6] = ["--disc", "--mode", "--floor", "--audio", "--duration", "--reserve"];
    // the option an argument names: exact, or a unique abbreviation (`--fl`, `--flo=6M`)
    let option_of = |a: &str| -> std::result::Result<Option<(usize, Option<String>)>, String> {
        if !a.starts_with('-') || a.len() == 1 {
            return Ok(None);
        }
        let (name, inline) = match a.split_once('=') {
            Some((n, v)) => (n, Some(v.to_string())),
            None => (a, None),
        };
        if let Some(k) = OPTIONS.iter().position(|o| *o == name) {
            return Ok(Some((k, inline)));
        }
        if name.starts_with("--") {
            let hits: Vec<usize> = (0..OPTIONS.len()).filter(|k| OPTIONS[*k].starts_with(name)).collect();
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
    let mut values: [Option<String>; 7] = Default::default();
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
            Some((o, inline)) => {
                let value = match inline {
                    Some(v) => v,
                    None => match args.get(k) {
                        Some(v) if !(is_option_like(v) || v == "--") => {
                            k += 1;
                            v.clone()
                        }
                        _ => return Err(format!("argument {}: expected one argument", OPTIONS[o])),
                    },
                };
                values[o + 1] = Some(value);
            }
            None if is_option_like(a) => extras.push(a.clone()),
            None => positional.push(a.clone()),
        }
    }
    if positional.is_empty() {
        return Err("the following arguments are required: chapters".into());
    }
    extras.extend(positional.drain(1..));
    if !extras.is_empty() {
        return Err(format!("unrecognized arguments: {}", extras.join(" ")));
    }
    for (o, choices) in [(1, ["bd25", "bd50"]), (2, ["titles", "chapters"])] {
        if let Some(v) = &values[o] {
            if !choices.contains(&v.as_str()) {
                return Err(format!("argument {}: invalid choice: {}", OPTIONS[o - 1], repr_str(v)));
            }
        }
    }
    if let Some(v) = &values[6] {
        if bdmvkit::py::parse_float(v).is_none() {
            return Err(format!("argument --reserve: invalid float value: {}", repr_str(v)));
        }
    }
    values[0] = Some(positional.remove(0));
    Ok(Some(values))
}

/// The Python command's `plan`: the plan as JSON on stdout, its warnings on
/// stderr, exit status 1 when a title is below its floor or the disc is full.
fn plan_main(args: &[String]) -> ExitCode {
    let values = match plan_args(args) {
        Ok(Some(v)) => v,
        Ok(None) => {
            println!("usage: {PROG} {PLAN_USAGE}");
            return ExitCode::SUCCESS;
        }
        // (the parser of the whole command reports what the plan parser leaves)
        Err(msg) if msg.starts_with("unrecognized") => return usage_error(USAGE, &msg),
        Err(msg) => return usage_error(PLAN_USAGE, &msg),
    };
    let [chapters, disc, mode, floor, audio, duration, reserve] = values;
    let run = || -> Result<Json> {
        let duration = match duration.filter(|d| !d.is_empty()) {
            Some(d) => Some(plan::seconds(&Json::Str(d))?),
            None => None,
        };
        let sessions = plan::read_chapters(chapters.as_deref().unwrap(), duration)?;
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
        // ValueError and its kinds are caught as BdmvError is
        Err(Error::Uncaught(kind, msg)) if matches!(kind, "ValueError" | "UnicodeDecodeError") => {
            eprintln!("{PROG}: {msg}");
            ExitCode::from(1)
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
    Ig { spec: String, out: String },
}

/// The driver's command line, as its argparse parser reads it.
fn parse_args(args: &[String]) -> std::result::Result<Parsed, String> {
    let command = args[0].as_str();
    let options: &[&str] = match command {
        "scan" => &["--video-pid"],
        "retype" => &["--chunk"],
        "program" => &["--move"],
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
        if name == "--move" {
            if inline.is_some() {
                return Err(format!("argument --move: ignored explicit argument '{}'", inline.unwrap()));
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
        "readsup" => {
            if positional.is_empty() {
                return Err("the following arguments are required: sup".into());
            }
            if positional.len() > 1 {
                return Err(format!("unrecognized arguments: {}", positional[1..].join(" ")));
            }
            Ok(Parsed::ReadSup { sup: positional.remove(0) })
        }
        "program" | "sup" | "ig" => {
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

fn read_program(spec: &Json) -> Result<Program> {
    let mut titles = Vec::new();
    let Json::Arr(ts) = req(spec, "titles")? else { return type_error("titles") };
    for t in ts {
        let id = string(req(t, "id")?, "id")?;
        let clip = string(req(t, "clip")?, "clip")?;
        let fps = match t.get("fps") {
            None => (Num::Int(24000), Num::Int(1001)),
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
        let mut audio = Vec::new();
        for a in list(t, "audio")? {
            audio.push(Audio {
                coding: int(req(a, "coding")?, "coding")?,
                channels: match a.get("channels") { Some(v) => int(v, "channels")?, None => 2 },
                lang: match a.get("lang") { Some(v) => string(v, "lang")?, None => "und".into() },
                default: flag(a, "default", false),
                rate: match a.get("rate") { Some(v) => int(v, "rate")?, None => 48000 },
            });
        }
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

fn write_program(spec_path: &str, out_dir: &str, move_clips: bool) -> Result<String> {
    let spec = read_json(spec_path)?;
    let written = nav::write_program(&read_program(&spec)?, out_dir, move_clips)?;
    let chapters: Vec<String> = written.chapters.iter().map(|c| c.to_string()).collect();
    Ok(format!("titles {}\nplaylists {}\nchapters {}", written.titles, written.playlists.join(" "),
               chapters.join(" ")))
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
        Parsed::Ig { spec, out } => ig(&spec, &out),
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
