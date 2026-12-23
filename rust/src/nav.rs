//! A Program written as a BDMV folder: its titles, playlists and menus as
//! Blu-ray titles, the movie objects that play them, and the HDMV commands
//! every action turns into (bdmvkit/nav.py).

use crate::clip::{clpi, read_clpi, ClipInfo, Stream};
use crate::cut::{check_sequences, check_size, key_time};
use crate::errors::{bdmv, os_error, uncaught, Result};
use crate::formats::{self, video_codes, video_stream, Fps, VideoStream, AUDIO_PID, CODING_AC3, CODING_HEVC, DTS_CODINGS,
                     PMT_PID, VERSION_2160, VIDEO_PID};
use crate::hdmv::{self, add, goto, if_at_least, if_equal, if_not_equal, jump_object, jump_title, jump_title_reg, move_,
                  play_pl, play_pl_mark, resume, rnd, set_button, set_streams, set_subtitles, Cmd};
use crate::m2ts::{fill_last_unit, missing_packets, scan_m2ts, set_stream_types, stream_pids, ClipScan};
use crate::playlist::{mpls, Item, Still, Track};
use crate::program::{parse_action, transition_key, truthy, Arg, Audio, Menu, Played, Playlist, Program, ReadyPiece, Title,
                     TransitionKey};
use crate::py::{self, repr_str, Num};
use crate::uops::mask;

pub const LAST_MENU_REG: i64 = 1;
pub const ENTRY_REG: i64 = 2;
pub const LOOP_REG: i64 = 3;
pub const OVERRIDE_REG: i64 = 4;
pub const STREAMS_REG: i64 = 5;
pub const COUNT_REG: i64 = 6;
pub const PICK_REG: i64 = 7;
pub const PLAYED_REG: i64 = 8;

const PLAYS: [&str; 4] = ["title", "chapter", "playlist", "playall"];

pub const DIRS: [&str; 11] = ["BDMV/PLAYLIST", "BDMV/CLIPINF", "BDMV/STREAM", "BDMV/AUXDATA", "BDMV/BDJO", "BDMV/JAR",
                              "BDMV/META", "BDMV/BACKUP/PLAYLIST", "BDMV/BACKUP/CLIPINF", "BDMV/BACKUP/BDJO",
                              "CERTIFICATE/BACKUP"];

// -- paths and files, as Python's os.path and shutil handle them -------------------------

/// os.path.join(a, b) on POSIX.
pub fn join(a: &str, b: &str) -> String {
    if b.starts_with('/') {
        b.to_string()
    } else if a.is_empty() || a.ends_with('/') {
        format!("{a}{b}")
    } else {
        format!("{a}/{b}")
    }
}

/// os.path.abspath: the path made absolute and normalized (no symbolic
/// link followed).
pub fn abspath(p: &str) -> String {
    let full = if p.starts_with('/') {
        p.to_string()
    } else {
        let cwd = std::env::current_dir().map(|d| d.to_string_lossy().into_owned()).unwrap_or_default();
        join(&cwd, p)
    };
    let mut parts: Vec<&str> = Vec::new();
    for c in full.split('/') {
        match c {
            "" | "." => {}
            ".." => {
                parts.pop();
            }
            c => parts.push(c),
        }
    }
    let lead = if full.starts_with("//") && !full.starts_with("///") { "//" } else { "/" };
    format!("{lead}{}", parts.join("/"))
}

fn split(p: &str) -> (String, String) {
    let i = p.rfind('/').map_or(0, |i| i + 1);
    let (head, tail) = p.split_at(i);
    let trimmed = head.trim_end_matches('/');
    let head = if trimmed.is_empty() { head.to_string() } else { trimmed.to_string() };
    (head, tail.to_string())
}

/// os.makedirs(name, exist_ok=True).
pub fn makedirs(name: &str) -> Result<()> {
    let (mut head, mut tail) = split(name);
    if tail.is_empty() {
        (head, tail) = split(&head);
    }
    if !head.is_empty() && !tail.is_empty() && std::fs::metadata(&head).is_err() {
        match makedirs(&head) {
            Err(crate::errors::Error::Os(m)) if m.starts_with("[Errno 17]") => {}
            r => r?,
        }
        if tail == "." {
            return Ok(());
        }
    }
    if let Err(e) = std::fs::create_dir(name) {
        if !std::path::Path::new(name).is_dir() {
            return Err(os_error(&e, name));
        }
    }
    Ok(())
}

fn write_file(path: &str, data: &[u8]) -> Result<()> {
    std::fs::write(path, data).map_err(|e| os_error(&e, path))
}

/// nav._write: into BDMV and BDMV/BACKUP.
fn write_both(out_dir: &str, rel: &str, data: &[u8]) -> Result<()> {
    for base in ["BDMV", "BDMV/BACKUP"] {
        write_file(&join(&join(out_dir, base), rel), data)?;
    }
    Ok(())
}

/// shutil.copyfile(src, dst)
fn copyfile(src: &str, dst: &str) -> Result<()> {
    let mut from = crate::errors::open(src)?;
    let mut to = std::fs::File::create(dst).map_err(|e| os_error(&e, dst))?;
    std::io::copy(&mut from, &mut to).map_err(|e| os_error(&e, dst))?;
    Ok(())
}

/// shutil.move(src, dst) on one file system.
fn move_file(src: &str, dst: &str) -> Result<()> {
    let mut real = dst.to_string();
    if std::path::Path::new(dst).is_dir() {
        real = join(dst, src.trim_end_matches('/').rsplit('/').next().unwrap_or(src));
        if std::fs::symlink_metadata(&real).is_ok() {
            return uncaught("shutil.Error", format!("Destination path '{real}' already exists"));
        }
    }
    match std::fs::rename(src, &real) {
        Ok(()) => Ok(()),
        Err(e) if e.raw_os_error() == Some(18) => {
            copyfile(src, &real)?;
            std::fs::remove_file(src).map_err(|e| os_error(&e, src))
        }
        Err(e) => {
            let text = os_error(&e, src).to_string();
            let text = text.rsplit_once(": ").map_or(text.clone(), |(a, _)| a.to_string());
            Err(crate::errors::Error::Os(format!("{text}: {} -> {}", repr_str(src), repr_str(&real))))
        }
    }
}

// -- chapters and pieces -------------------------------------------------------------------

/// round(x), the int Python makes of a float (an error for inf and nan).
fn round_int(x: f64) -> Result<i64> {
    if x.is_nan() {
        return uncaught("ValueError", "cannot convert float NaN to integer");
    }
    if x.is_infinite() {
        return uncaught("OverflowError", "cannot convert float infinity to integer");
    }
    Ok(py::round(x))
}

/// round(t * 90000) of a number as Python holds it.
fn ticks(t: Num) -> Result<i64> {
    match t {
        Num::Int(i) => Ok(i * 90000),
        Num::Float(x) => round_int(x * 90000.0),
    }
}

/// The key frame nearest to `want` (the first of equals): min(keys, key=...).
fn nearest(keys: &[i64], want: i64) -> i64 {
    let mut best = keys[0];
    for &k in &keys[1..] {
        if (k - want).abs() < (best - want).abs() {
            best = k;
        }
    }
    best
}

/// nav.chapter_marks: chapter marks (45 kHz), each on the key frame nearest
/// to it, the first at the start of the clip.
pub fn chapter_marks(chapters: &[Num], scan: &ClipScan) -> Result<Vec<i64>> {
    let mut marks = vec![scan.first_pts.div_euclid(2)];
    let keys: Vec<i64> = scan.entries.iter().map(|e| e.0).collect();
    let mut later: Vec<Num> = chapters.iter().copied().filter(|c| c.f() > 0.0).collect();
    // (sorted() is stable; ints and floats compare by value)
    later.sort_by(|a, b| a.f().partial_cmp(&b.f()).unwrap_or(std::cmp::Ordering::Equal));
    for t in later {
        let want = scan.first_pts + ticks(t)?;
        let near = nearest(&keys, want);
        if near.div_euclid(2) > *marks.last().unwrap() {
            marks.push(near.div_euclid(2));
        }
    }
    Ok(marks)
}

/// An encoded clip as the playlists see it (nav.Piece).
#[derive(Clone, Debug)]
pub struct Piece {
    pub clip: String,
    pub video_format: i64,
    pub frame_rate: i64,
    pub audio: Vec<Track>,
    pub pg: Vec<String>,
    pub marks: Vec<i64>,
    pub end: i64,
    pub ig: bool,
    pub hold: bool,
    pub still: Still,
    pub uo: u64,
    /// clip names of angles 2, 3 ...
    pub angles: Vec<String>,
    /// the Piece played after it (with_tail)
    pub tail: Option<Box<Piece>>,
    /// its chapters are marks of the playlist (a tail's are not)
    pub marked: bool,
    /// the clip's coding and colours
    pub video: VideoStream,
    /// a title of clips used as they are: (clip name, ReadyPiece) of each
    /// (`marks` are then on the time line of the one that `places` names, 0
    /// the first)
    pub ready: Vec<(String, ReadyPiece)>,
    pub places: Vec<usize>,
}

/// list[i], with Python's negative indices and IndexError.
fn at(list: &[i64], i: i64) -> Result<i64> {
    let k = if i < 0 { i + list.len() as i64 } else { i };
    if k < 0 || k >= list.len() as i64 {
        return uncaught("IndexError", "list index out of range");
    }
    Ok(list[k as usize])
}

impl Piece {
    /// The PlayItem covering chapters first..last (1-based, inclusive).
    pub fn item(&self, first: i64, last: Option<i64>) -> Result<Item> {
        let start = at(&self.marks, first - 1)?;
        let stop = match last {
            Some(l) if l != 0 && l < self.marks.len() as i64 => at(&self.marks, l)?,
            _ => self.end,
        };
        Ok(Item {
            clip: self.clip.clone(),
            in_time: start,
            out_time: stop,
            video_format: self.video_format,
            frame_rate: self.frame_rate,
            audio: self.audio.clone(),
            pg: self.pg.clone(),
            ig: self.ig,
            still: self.still,
            uo: self.uo,
            angles: self.angles.clone(),
            video: self.video,
            streams: vec![],
            connection: 1,
        })
    }

    /// [(play item, the marks in it)] of chapters first..last.
    pub fn items(&self, first: i64, last: Option<i64>) -> Result<Vec<(Item, Vec<i64>)>> {
        let inside = |item: &Item, m: i64| item.in_time <= m && m < item.out_time;
        if self.ready.is_empty() {
            let item = self.item(first, last)?;
            let marks = self.marks.iter().copied().filter(|&m| self.marked && inside(&item, m)).collect();
            return Ok(vec![(item, marks)]);
        }
        let whole = self.item(first, last)?;
        let a = self.places[(first - 1).rem_euclid(self.places.len() as i64) as usize];
        let b = match last {
            Some(l) if l != 0 && l < self.marks.len() as i64 => self.places[l as usize],
            _ => self.ready.len() - 1,
        };
        let mut out = Vec::new();
        for (k, (name, piece)) in self.ready.iter().enumerate().take(b + 1).skip(a) {
            let mut item = whole.clone();
            item.clip = name.clone();
            item.in_time = if k == a { whole.in_time } else { piece.first };
            item.out_time = if k == b { whole.out_time } else { piece.end };
            item.streams = piece.streams.clone();
            // (joined as it says only to the clip before it, played to its end)
            item.connection = if k > a { piece.connection } else { 1 };
            // (a chapter may start with a clip, and the one before end there)
            if item.in_time < item.out_time {
                let marks = self.places.iter().zip(&self.marks).filter(|(p, m)| **p == k && inside(&item, **m))
                    .map(|(_, m)| *m).collect();
                out.push((item, marks));
            }
        }
        Ok(out)
    }
}

/// nav.parts_items: (items, marks) of a playlist of (piece, first, last).
pub fn parts_items(parts: &[(&Piece, i64, Option<i64>)]) -> Result<(Vec<Item>, Vec<(i64, i64)>)> {
    let mut split: Vec<(&Piece, i64, Option<i64>)> = Vec::new();
    if parts.iter().any(|(p, _, _)| p.hold) {
        // (a slideshow advanced by hand: one item per picture, each held)
        for &(piece, first, last) in parts {
            if piece.hold {
                let last = match last {
                    Some(l) if l != 0 => l,
                    _ => piece.marks.len() as i64,
                };
                for k in first..=last {
                    split.push((piece, k, Some(k)));
                }
            } else {
                split.push((piece, first, last));
            }
        }
    } else {
        split = parts.to_vec();
    }
    let mut items = Vec::new();
    let mut marks = Vec::new();
    for (piece, first, last) in split {
        for (mut item, inside) in piece.items(first, last)? {
            if piece.hold {
                item.still = Still::Mode(2);
            }
            marks.extend(inside.into_iter().map(|m| (items.len() as i64, m)));
            items.push(item);
        }
    }
    Ok((items, marks))
}

/// Whether an end action goes on to another title (or the same again).
fn goes_on(end: &Option<String>) -> Result<bool> {
    Ok(PLAYS.contains(&parse_action(truthy(end).unwrap_or("stop"))?.0.as_str()))
}

/// nav.with_tail: `parts` with the last title's tail after it, when what
/// plays goes on to a menu or a stop (`end`) and not to another title, and
/// when it plays that title to its end (not a slideshow, which is held).
pub fn with_tail<'b>(mut parts: Vec<(&'b Piece, i64, Option<i64>)>, end: &Option<String>)
                     -> Result<Vec<(&'b Piece, i64, Option<i64>)>> {
    let &(piece, _, last) = parts.last().expect("a playlist has parts");
    if let Some(tail) = &piece.tail {
        let cut = last.is_some_and(|l| l != 0 && l < piece.marks.len() as i64);
        if !piece.hold && !goes_on(end)? && !cut {
            parts.push((tail, 1, None));
        }
    }
    Ok(parts)
}

/// nav.tailed: the ids of the titles whose tail the disc plays (with_tail),
/// in the disc's order; the clips need not exist yet.
pub fn tailed(p: &Program) -> Result<Vec<String>> {
    let mut out: Vec<String> = Vec::new();
    for t in &p.titles {
        if !goes_on(&t.end)? {
            out.push(t.id.clone());
        }
    }
    if p.uses_playall() && !goes_on(&p.titles.last().unwrap().end)? {
        out.push(p.titles.last().unwrap().id.clone());
    }
    for x in &p.playlists {
        if x.order == "sequential" && !goes_on(&x.end)? {
            let it = x.items.last().expect("a playlist the program checked");
            let t = p.titles.iter().find(|t| t.id == it.title).expect("a title the program checked");
            // (a chapter starts at 0 whether it is listed or not: chapter_marks)
            let mut starts: Vec<f64> = t.chapters.iter().map(|c| c.f()).filter(|c| *c > 0.0).collect();
            starts.sort_by(f64::total_cmp);
            starts.dedup();
            if it.last.filter(|l| *l != 0).is_none_or(|l| l > starts.len() as i64) {
                out.push(t.id.clone());
            }
        }
    }
    Ok(p.titles.iter().filter(|t| out.contains(&t.id) && !t.hold).map(|t| t.id.clone()).collect())
}

// -- the navigation -----------------------------------------------------------------------

/// A Blu-ray title's id: a title's, playlist's or menu's, none (play
/// all), or a link transition's number.
#[derive(Clone, Debug, PartialEq)]
pub enum Ident {
    None,
    Str(String),
    Int(i64),
}

/// nav.Navigation: the disc's Blu-ray titles, the movie objects that play
/// them, and the commands an action turns into.
pub struct Navigation<'a> {
    pub program: &'a Program,
    pub titles: Vec<(&'static str, Ident, Option<String>)>,
    pub numbers: Vec<(String, i64)>,
    pub transitions: Vec<TransitionKey>,
    pub item_playlists: Vec<(String, Vec<i64>)>,
    pub first_play: i64,
    pub top_menu: i64,
    pub chapter_objects: Vec<((String, i64), i64)>,
    pub stream_links: bool,
    overrides: Vec<String>,
    entry_buttons: Vec<(String, Vec<String>)>,
}

fn key_of(kind: &str, ident: &Ident) -> String {
    match ident {
        Ident::Str(s) => format!("{kind}:{s}"),
        Ident::Int(i) => format!("{kind}:{i}"),
        Ident::None => kind.to_string(),
    }
}

impl<'a> Navigation<'a> {
    pub fn new(p: &'a Program) -> Result<Navigation<'a>> {
        let mut titles: Vec<(&'static str, Ident, Option<String>)> = Vec::new();
        titles.extend(p.titles.iter().map(|t| ("title", Ident::Str(t.id.clone()), t.end.clone())));
        titles.extend(p.playlists.iter().map(|x| ("playlist", Ident::Str(x.id.clone()), x.end.clone())));
        if p.uses_playall() {
            titles.push(("playall", Ident::None, p.titles.last().unwrap().end.clone()));
        }
        titles.extend(p.menus.iter().map(|m| ("menu", Ident::Str(m.id.clone()), None)));
        let transitions = p.link_transitions();
        titles.extend((1..=transitions.len() as i64).map(|k| ("transition", Ident::Int(k), None)));
        let mut numbers: Vec<(String, i64)> = Vec::new();
        for (n, (k, i, _)) in titles.iter().enumerate() {
            let key = key_of(k, i);
            match numbers.iter_mut().find(|(x, _)| *x == key) {
                Some(e) => e.1 = n as i64 + 1,
                None => numbers.push((key, n as i64 + 1)),
            }
        }
        let mut chapters: Vec<(String, i64)> = Vec::new();
        for a in p.actions() {
            let (kind, tid, n) = parse_action(&a)?;
            if let (true, Some(tid), Arg::Int(n)) = (kind == "chapter", tid, n) {
                if !chapters.contains(&(tid.clone(), n)) {
                    chapters.push((tid, n));
                }
            }
        }
        let mut item_playlists = Vec::new();
        let mut k = titles.len() as i64 + 1;
        for x in &p.playlists {
            if x.order != "sequential" {
                item_playlists.push((x.id.clone(), (k..k + x.items.len() as i64).collect()));
                k += x.items.len() as i64;
            }
        }
        let n = titles.len() as i64;
        let chapter_objects = chapters.into_iter().enumerate().map(|(k, key)| (key, n + 2 + k as i64)).collect();
        let mut stream_links = false;
        for b in p.buttons() {
            if (b.audio.is_some_and(|a| a != 0) || b.subtitle.is_some()) && truthy(&b.action).is_some()
                && PLAYS.contains(&parse_action(b.action.as_deref().unwrap())?.0.as_str()) {
                stream_links = true;
                break;
            }
        }
        Ok(Navigation {
            program: p,
            titles,
            numbers,
            transitions,
            item_playlists,
            first_play: n,
            top_menu: n + 1,
            chapter_objects,
            stream_links,
            overrides: p.overrides(),
            entry_buttons: p.entry_buttons()?,
        })
    }

    fn number(&self, key: &str) -> Option<i64> {
        self.numbers.iter().find(|(k, _)| k == key).map(|(_, n)| *n)
    }

    fn number_or_key_error(&self, key: &str) -> Result<i64> {
        match self.number(key) {
            Some(n) => Ok(n),
            None => uncaught("KeyError", repr_str(key)),
        }
    }

    pub fn menu_number(&self, menu_id: &str) -> Option<i64> {
        self.number(&format!("menu:{menu_id}"))
    }

    /// Commands that go where `action` says, or [] (stop, or nowhere).
    pub fn go(&self, action: Option<&str>) -> Result<Vec<Cmd>> {
        let action = action.filter(|a| !a.is_empty()).unwrap_or("stop");
        let (kind, ident, n) = parse_action(action)?;
        let ident_s = ident.clone().unwrap_or_default();
        if kind == "chapter" {
            let Arg::Int(c) = n else { unreachable!() };
            if c == 1 {
                return Ok(vec![jump_title(self.number_or_key_error(&format!("title:{ident_s}"))?)?]);
            }
            let obj = self.chapter_objects.iter().find(|((t, k), _)| *t == ident_s && *k == c).map(|(_, o)| *o);
            return match obj {
                Some(o) => Ok(vec![jump_object(o)?]),
                None => uncaught("KeyError", format!("({}, {c})", repr_str(&ident_s))),
            };
        }
        if kind == "lastmenu" {
            return Ok(if self.program.menus.is_empty() { vec![] } else { vec![jump_title_reg(LAST_MENU_REG)?] });
        }
        if kind == "resume" {
            return Ok(vec![resume()?]);
        }
        if kind == "menu" {
            if let Arg::Str(b) = &n {
                // that button selected: the menu's object picks it up (objects)
                let ids: Vec<&String> = self.program.menu(&ident_s).buttons.iter().map(|x| &x.id).collect();
                let k = ids.iter().position(|x| *x == b).unwrap() as i64;
                return Ok(vec![move_(ENTRY_REG, k)?, jump_title(self.number_or_key_error(&format!("menu:{ident_s}"))?)?]);
            }
        }
        let key = match &ident {
            Some(i) => format!("{kind}:{i}"),
            None => kind.clone(),
        };
        Ok(match self.number(&key) {
            Some(n) => vec![jump_title(n)?],
            None => vec![],
        })
    }

    /// A menu button's commands: its streams, then its action; or, with a
    /// link transition, the transition.
    pub fn button(&self, b: &crate::program::Button) -> Result<Vec<Cmd>> {
        if truthy(&b.transition).is_some() {
            let k = self.transitions.iter().position(|t| *t == transition_key(b)).unwrap() as i64 + 1;
            return Ok(vec![jump_title(self.number_or_key_error(&format!("transition:{k}"))?)?]);
        }
        self.link(b.action.as_deref(), b.override_.as_deref(), b.audio, b.subtitle)
    }

    pub fn link(&self, action: Option<&str>, override_: Option<&str>, audio: Option<i64>, subtitle: Option<i64>)
                -> Result<Vec<Cmd>> {
        let a = action.filter(|a| !a.is_empty()).unwrap_or("stop");
        let (kind, _, n) = parse_action(a)?;
        let mut cmds = Vec::new();
        let num = match n {
            Arg::Int(i) => Some(i),
            _ => None,
        };
        let audio = if kind == "audio" { num } else { audio };
        let sub = if kind == "subtitle" { num } else { subtitle };
        if audio.is_some_and(|a| a != 0) || sub.is_some() {
            cmds.push(set_streams(audio, sub)?);
            if PLAYS.contains(&kind.as_str()) {
                cmds.push(move_(STREAMS_REG, 1)?);
            }
        }
        if kind != "audio" && kind != "subtitle" {
            if let Some(o) = override_.filter(|o| !o.is_empty()) {
                // the title's object takes the override when it ends (_ends)
                let k = self.overrides.iter().position(|x| x == o).unwrap() as i64;
                cmds.push(move_(OVERRIDE_REG, k + 1)?);
            } else if !self.overrides.is_empty() && PLAYS.contains(&kind.as_str()) {
                cmds.push(move_(OVERRIDE_REG, 0)?);
            }
            cmds.extend(self.go(action)?);
        }
        Ok(cmds)
    }

    fn ends(&self, end: Option<&str>) -> Result<Vec<Cmd>> {
        let first = self.titles.len() as i64 + 2 + self.chapter_objects.len() as i64;
        let mut out = Vec::new();
        for k in 1..=self.overrides.len() as i64 {
            out.push(if_equal(OVERRIDE_REG, k)?);
            out.push(jump_object(first + k - 1)?);
        }
        out.extend(self.go(end)?);
        Ok(out)
    }

    fn entry(&self, menu: &Menu) -> Result<Vec<Cmd>> {
        if !self.entry_buttons.iter().any(|(m, _)| *m == menu.id) {
            return Ok(vec![]);
        }
        let default = match truthy(&menu.default) {
            Some(d) => match menu.buttons.iter().position(|b| b.id == d) {
                Some(k) => k as i64,
                None => return uncaught("ValueError", format!("{} is not in list", repr_str(d))),
            },
            None => 0,
        };
        Ok(vec![if_not_equal(ENTRY_REG, 0)?, set_button(None, Some(ENTRY_REG))?, if_equal(ENTRY_REG, 0)?,
                set_button(Some(default), None)?, move_(ENTRY_REG, 0)?])
    }

    /// Whether the menu's IG stream must take the selected button from the
    /// player (it is opened on a button).
    pub fn follows_selection(&self, menu_id: &str) -> bool {
        self.entry_buttons.iter().any(|(m, _)| m == menu_id)
    }

    fn start(&self, title: &Title) -> Result<Vec<Cmd>> {
        let keep = if self.stream_links { vec![move_(STREAMS_REG, 0)?] } else { vec![] };
        if title.subtitles.is_empty() {
            return Ok(keep);
        }
        let on = title.subtitles.iter().position(|s| s.default).map_or(0, |k| k as i64 + 1);
        let forced = title.subtitles.iter().position(|s| s.forced).map_or(0, |k| k as i64 + 1);
        let cmd = if on != 0 || forced == 0 { set_subtitles(on, true)? } else { set_subtitles(forced, false)? };
        if !keep.is_empty() {
            let mut out = vec![if_equal(STREAMS_REG, 0)?, cmd];
            out.extend(keep);
            return Ok(out);
        }
        Ok(vec![cmd])
    }

    fn picked(&self, pl: &Playlist, numbers: &[i64], base: i64) -> Result<Vec<Cmd>> {
        let n = numbers.len() as i64;
        let shuffle = pl.order == "shuffle";
        let mut cmds = vec![move_(COUNT_REG, 0)?];
        if shuffle {
            for k in 0..n {
                cmds.push(move_(PLAYED_REG + k, 0)?);
            }
        }
        let top = base + cmds.len() as i64;
        let size = if shuffle { 6 } else { 3 };
        let blocks = top + 3 + 2 * n + 1;
        let end = blocks + size * n;
        cmds.extend([if_at_least(COUNT_REG, n)?, goto(end)?, rnd(PICK_REG, n)?]);
        for k in 0..n {
            cmds.extend([if_equal(PICK_REG, k + 1)?, goto(blocks + size * k)?]);
        }
        cmds.push(goto(top)?);
        for (k, &number) in numbers.iter().enumerate() {
            let k = k as i64;
            if shuffle {
                cmds.extend([if_equal(PLAYED_REG + k, 1)?, goto(top + 2)?, move_(PLAYED_REG + k, 1)?]);
            }
            cmds.extend([play_pl(number)?, add(COUNT_REG, 1)?, goto(top)?]);
        }
        assert_eq!(base + cmds.len() as i64, end);
        Ok(cmds)
    }

    /// All movie objects. menus: {menu id: (still, loop mark)}.
    pub fn objects(&self, menus: &[(String, (bool, i64))]) -> Result<Vec<Vec<Cmd>>> {
        let p = self.program;
        let mut out = Vec::new();
        for (n, (kind, ident, end)) in self.titles.iter().enumerate() {
            let n = n as i64 + 1;
            if *kind == "transition" {
                let Ident::Int(k) = ident else { unreachable!() };
                let (_, action, override_, audio, subtitle) = &self.transitions[*k as usize - 1];
                let mut cmds = vec![play_pl(n)?];
                cmds.extend(self.link(action.as_deref(), override_.as_deref(), *audio, *subtitle)?);
                out.push(cmds);
                continue;
            }
            let id = match ident {
                Ident::Str(s) => s.as_str(),
                _ => "",
            };
            if *kind == "menu" {
                let (still, loop_mark) = menus.iter().find(|(m, _)| m == id).map_or((true, 0), |(_, v)| *v);
                let m = p.menu(id);
                let mut cmds = self.entry(m)?;
                cmds.push(move_(LAST_MENU_REG, n)?);
                if let Some(times) = m.loop_ {
                    cmds.extend([move_(LOOP_REG, 1)?, play_pl(n)?]);
                    let top = cmds.len() as i64;
                    let end = self.go(m.end.as_deref())?;
                    cmds.extend([if_at_least(LOOP_REG, times)?, goto(top + 5)?, add(LOOP_REG, 1)?,
                                 play_pl_mark(n, loop_mark)?, goto(top)?]);
                    cmds.extend(end);
                    out.push(cmds);
                    continue;
                }
                cmds.push(play_pl(n)?);
                if !still {
                    let at = cmds.len() as i64;
                    cmds.push(play_pl_mark(n, loop_mark)?);
                    cmds.push(goto(at)?);
                }
                out.push(cmds);
                continue;
            }
            let first = match *kind {
                "title" => p.title(id),
                "playlist" => p.title(&p.playlist(id).items[0].title),
                _ => &p.titles[0],
            };
            let ends = if *kind == "title" { self.ends(end.as_deref())? } else { self.go(end.as_deref())? };
            let start = self.start(first)?;
            if *kind == "playlist" {
                if let Some((_, numbers)) = self.item_playlists.iter().find(|(x, _)| x == id) {
                    let mut cmds = start.clone();
                    cmds.extend(self.picked(p.playlist(id), numbers, start.len() as i64)?);
                    cmds.extend(ends);
                    out.push(cmds);
                    continue;
                }
            }
            let mut cmds = start;
            cmds.push(play_pl(n)?);
            cmds.extend(ends);
            out.push(cmds);
        }
        // first play: the disc's starting sound track, once
        let aud = p.titles.iter()
            .find_map(|t| t.audio.iter().position(|a| a.default).map(|j| j as i64 + 1));
        let mut first = match aud {
            Some(a) => vec![set_streams(Some(a), None)?],
            None => vec![],
        };
        let go = self.go(p.first_play.as_deref())?;
        first.extend(if go.is_empty() { vec![jump_title(1)?] } else { go });
        out.push(first);
        let top = match truthy(&p.title_key) {
            Some(k) => Some(k.to_string()),
            None => p.menus.first().map(|m| format!("menu:{}", m.id)),
        };
        let go = self.go(top.as_deref())?;
        out.push(if go.is_empty() { vec![jump_title(1)?] } else { go });
        let mut objs = self.chapter_objects.clone();
        objs.sort_by_key(|(_, o)| *o);
        for ((tid, c), _) in objs {
            let t = p.title(&tid);
            let mut cmds = self.start(t)?;
            cmds.push(play_pl_mark(self.number_or_key_error(&format!("title:{tid}"))?, c - 1)?);
            cmds.extend(self.ends(t.end.as_deref())?);
            out.push(cmds);
        }
        for action in &self.overrides {
            let mut cmds = vec![move_(OVERRIDE_REG, 0)?];
            cmds.extend(self.go(Some(action))?);
            out.push(cmds);
        }
        Ok(out)
    }
}

/// nav._codes: the codes of pictures at `fps` of the kind `video`; `whose`
/// they are and `why` they have that rate, for the error when there are none.
fn codes(fps: Fps, video: &str, whose: String, why: &str) -> Result<(i64, i64)> {
    match video_codes(fps, video) {
        Some(c) => Ok(c),
        None => bdmv(format!("{whose}: {}/{} fps has no Blu-ray {video} format{why}", fps.0, fps.1)),
    }
}

/// nav._title_codes: the codes of a title's clips; of a title of ready clips,
/// those of its tail: the last of these clips' own, unless the title says
/// another rate or kind of picture. (`fps` is never missing here:
/// ready_picture gives what such a title takes when nobody says it.)
fn title_codes(t: &Title, p: &Program) -> Result<(i64, i64)> {
    if let (Some(last), None) = (t.ready.last(), truthy(&t.video)) {
        if ready_rate(last).is_some_and(|r| r.0.f() == t.fps.0.f() && r.1.f() == t.fps.1.f()) {
            let codes = ready_video(last)[1] as i64;
            return Ok((codes >> 4, codes & 15));
        }
    }
    codes(t.fps, truthy(&t.video).unwrap_or(&p.video), format!("title {}", repr_str(&t.id)), "")
}

/// nav._menu_codes; `fps`: the rate of the menus that say none.
fn menu_codes(m: &Menu, p: &Program, fps: Fps) -> Result<(i64, i64)> {
    let why = if m.fps.is_some() || p.fps.is_some() { "" } else {
        " (the first title's rate, as neither the menu nor the Program gives one: set Menu.fps or Program.fps)"
    };
    codes(m.fps.unwrap_or(fps), &p.video, format!("menu {}", repr_str(&m.id)), why)
}

/// nav._transition_codes: of the clip of the transition `name`.
fn transition_codes(name: &str, p: &Program, fps: Fps) -> Result<(i64, i64)> {
    let why = if p.fps.is_some() { "" } else {
        " (the first title's rate, as the Program gives none: set Program.fps)"
    };
    codes(fps, &p.video, format!("transition {}", repr_str(name)), why)
}

/// What a title's clips (its own, its angles', its tail) say of themselves.
fn title_stream(t: &Title, p: &Program) -> Stream {
    Stream {
        video: video_stream(&p.video, &t.dynamic_range, t.color_space.as_deref()),
        ts_rate: t.ts_rate.unwrap_or(formats::ts_rate(&p.video)),
        version: formats::version(&p.video),
    }
}

/// ... a menu's, or a transition's of the menu's range
fn menu_stream(dynamic_range: &str, p: &Program) -> Stream {
    Stream {
        video: video_stream(&p.video, dynamic_range, None),
        ts_rate: formats::ts_rate(&p.video),
        version: formats::version(&p.video),
    }
}

/// nav._check_hevc: a disc of 2160 lines says its clips are HEVC: this one
/// must be.
fn check_hevc(clip: &str) -> Result<()> {
    let got = stream_pids(clip, PMT_PID)?.iter().find(|(p, _)| *p == VIDEO_PID).map(|(_, t)| *t as i64);
    if got == Some(CODING_HEVC) {
        return Ok(());
    }
    let what = got.map_or("no video".to_string(), |t| format!("video of stream type {t:#04x}"));
    bdmv(format!("{clip}: a disc of 2160 lines needs HEVC (stream type {CODING_HEVC:#04x}), and this clip has {what}"))
}

/// The dynamic range code of the title or menu the disc starts with.
fn first_range(played: &Played) -> i64 {
    match played {
        Played::Title(t) if !t.ready.is_empty() => ready_video(&t.ready[0])[2] as i64 >> 4,
        played => formats::dynamic_range_code(played.dynamic_range()).unwrap_or(0),
    }
}

/// What makes two ready clips the same clip on the disc.
fn ready_key(piece: &ReadyPiece) -> (String, &[u8]) {
    (abspath(&piece.clip), &piece.clpi)
}

/// The attributes of a checked ready clip's video.
fn ready_video(piece: &ReadyPiece) -> &[u8] {
    &piece.streams.iter().find(|s| s.kind() == Some("video")).expect("its video is listed").attributes
}

/// The rate of a ready clip, or None.
fn ready_rate(piece: &ReadyPiece) -> Option<Fps> {
    formats::rate_of(ready_video(piece)[1] as i64 & 15)
}

/// What the tail after the ready clip `last` is like when nobody says it (the
/// Python Title's fps, dynamic_range and color_space left out): the clip's
/// rate, and on a disc of 2160 lines (`video`) its dynamic range and, where
/// they do not say it, its colour space. (HDR10 is the one bdmvkit writes:
/// its picture is in what other kinds add to.)
pub fn ready_picture(last: &ReadyPiece, video: &str) -> (Option<Fps>, &'static str, Option<&'static str>) {
    let have = last.streams.iter().find(|s| s.kind() == Some("video")).map_or(&[][..], |s| &s.attributes);
    let colours = if video == "2160" { have.get(2).copied().unwrap_or(0) } else { 0 };
    (have.get(1).and_then(|c| formats::rate_of(*c as i64 & 15)), if colours >> 4 != 0 { "hdr10" } else { "sdr" },
     (colours & 15 == 2).then_some("bt2020"))
}

/// nav.check_ready: whether the ReadyPiece can go as it is on a disc of the
/// kind `video`: its ClipInfo, or an error that says why not. (What it is
/// made of is checked against its clip information, and that against the
/// clip; the clip itself is not read through.)
pub fn check_ready(piece: &ReadyPiece, video: &str) -> Result<ClipInfo> {
    let (info, path) = (read_clpi(&piece.clpi)?, &piece.clip);
    check_size(path, &info)?;
    if missing_packets(info.packets) != 0 {
        return bdmv(format!("{path} does not end on a whole aligned unit (32 packets), as a clip on a disc must; \
                             cut_clip over all of it makes one that does"));
    }
    check_sequences(path, &info)?;
    if !(info.start <= piece.first && piece.first < piece.end && piece.end <= info.end) {
        return bdmv(format!("{path}: from {} to {} (45 kHz) is not within the clip, which goes from {} to {}",
                            piece.first, piece.end, info.start, info.end));
    }
    let uhd = video == "2160";
    if (info.version == VERSION_2160) != uhd {
        let why = if uhd { "2160 lines has version 0300".to_string() }
                  else { format!("2160 lines cannot go on one of {video} as it is") };
        return bdmv(format!("{path}: its clip information is of version {}; a clip of a disc of {why}",
                            String::from_utf8_lossy(&info.version)));
    }
    for s in &piece.streams {
        let Some(have) = info.streams.iter().rfind(|h| h.pid == s.pid) else {
            return bdmv(format!("{path}: it has no stream {:#06x}", s.pid));
        };
        let coding = s.attributes[0];
        if have.attributes[0] != coding {
            return bdmv(format!("{path}: stream {:#06x} is of type {:#04x}, not {coding:#04x}", s.pid,
                                have.attributes[0]));
        }
        let format = s.attributes[1] >> 4;
        if s.kind() == Some("video") && ((coding as i64 == CODING_HEVC) != uhd || (format == 8) != uhd) {
            return bdmv(format!("{path}: its video (type {coding:#04x}, format {format}) cannot be on a disc of \
                                 {video}"));
        }
    }
    let mut f = crate::errors::open(path)?;
    for e in [info.entries[0], info.entries[info.entries.len() - 1]] {
        key_time(&mut f, e.1, path)?;
    }
    Ok(info)
}

fn ready_infos(title: &Title, video: &str) -> Result<Vec<ClipInfo>> {
    title.ready.iter().enumerate().map(|(k, piece)| match check_ready(piece, video) {
        Err(crate::errors::Error::Bdmv(m)) => bdmv(format!("title {}, ready clip {}: {m}", repr_str(&title.id), k + 1)),
        r => r,
    }).collect()
}

/// nav._ready_marks: the chapters of a title of ready clips: (which clip each
/// is in, its time there in 45 kHz), each on the key frame nearest to it or
/// where a clip starts to play, the first at the start of the title; one past
/// the end on the last key frame played, as in any title (chapter_marks).
fn ready_marks(title: &Title, infos: &[ClipInfo]) -> Result<(Vec<usize>, Vec<i64>)> {
    let (mut places, mut marks) = (vec![0], vec![title.ready[0].first]);
    let mut later: Vec<Num> = title.chapters.iter().copied().filter(|c| c.f() > 0.0).collect();
    later.sort_by(|a, b| a.f().partial_cmp(&b.f()).unwrap_or(std::cmp::Ordering::Equal));
    for t in later {
        // `want`: 90 kHz, on the time line of the clip it falls in
        let (mut k, mut want) = (0, ticks(t)?);
        while k + 1 < title.ready.len() && want >= 2 * (title.ready[k].end - title.ready[k].first) {
            want -= 2 * (title.ready[k].end - title.ready[k].first);
            k += 1;
        }
        let (piece, info) = (&title.ready[k], &infos[k]);
        want = (want + 2 * piece.first).min(2 * piece.end);
        let mut near = vec![(k, piece.first, 2 * piece.first)];
        // (an entry leaves out the low bits of its time: the nearest key frame
        // is one of the two entries before it or the one after)
        let i = info.entries.partition_point(|e| e.0 <= want);
        let mut f = crate::errors::open(&piece.clip)?;
        for e in &info.entries[i.saturating_sub(2)..(i + 1).min(info.entries.len())] {
            let pts = key_time(&mut f, e.1, &piece.clip)?;
            if piece.first < pts.div_euclid(2) && pts.div_euclid(2) < piece.end {
                near.push((k, pts.div_euclid(2), pts));
            }
        }
        if let Some(next) = title.ready.get(k + 1) {
            near.push((k + 1, next.first, 2 * piece.end));
        }
        // (min_by_key: the first of equals)
        let &(place, mark, _) = near.iter().min_by_key(|n| (n.2 - want).abs()).expect("the piece's start is one");
        if (place, mark) > (places[places.len() - 1], marks[marks.len() - 1]) {
            places.push(place);
            marks.push(mark);
        }
    }
    Ok((places, marks))
}

fn tail_audio(title: &Title) -> &[Audio] {
    title.tail_audio.as_deref().unwrap_or(&title.audio)
}

/// What makes two titles' tails the same clip on the disc: the file, its
/// video codes, its sound tracks, its colours and its transport rate.
type TailKey = (String, (i64, i64), Vec<Track>, VideoStream, i64);

fn tail_key(title: &Title, tail: &str, p: &Program) -> Result<TailKey> {
    let stream = title_stream(title, p);
    Ok((abspath(tail), title_codes(title, p)?, tail_audio(title).iter()
        .map(|a| Track { coding: a.coding, channels: a.channels, lang: a.lang.clone(), rate: Some(a.rate) })
        .collect(), stream.video, stream.ts_rate))
}

/// nav.audio_stream_types: [(PID, stream type)] the title's clip (or
/// `clip`, one of its angles' or its tail with the tracks `audio`) needs
/// changed so that its sound tracks are marked as the title declares them.
pub fn audio_stream_types(title: &Title, clip: Option<&str>, audio: Option<&[Audio]>) -> Result<Vec<(i64, i64)>> {
    let clip = clip.unwrap_or(&title.clip);
    let have = stream_pids(clip, PMT_PID)?;
    let mut out = Vec::new();
    for (k, a) in audio.unwrap_or(&title.audio).iter().enumerate() {
        let pid = AUDIO_PID + k as i64;
        let Some(got) = have.iter().find(|(p, _)| *p == pid).map(|(_, t)| *t as i64) else { continue };
        if got == a.coding {
            continue;
        }
        if DTS_CODINGS.contains(&got) && DTS_CODINGS.contains(&a.coding) {
            out.push((pid, a.coding));
        } else {
            return bdmv(format!("title {}: sound track {} has stream type {got:#04x} in {}, not the declared {:#04x}",
                                repr_str(&title.id), k + 1, clip, a.coding));
        }
    }
    Ok(out)
}

/// What nav.write_program returns.
pub struct Written {
    pub titles: usize,
    pub playlists: Vec<String>,
    pub chapters: Vec<usize>,
}

fn pieces_get<'b>(pieces: &'b [(String, Piece)], key: &str) -> Result<&'b Piece> {
    match pieces.iter().find(|(k, _)| k == key) {
        Some((_, p)) => Ok(p),
        None => uncaught("KeyError", repr_str(key)),
    }
}

fn pieces_set(pieces: &mut Vec<(String, Piece)>, key: String, piece: Piece) {
    match pieces.iter_mut().find(|(k, _)| *k == key) {
        Some(e) => e.1 = piece,
        None => pieces.push((key, piece)),
    }
}

/// nav._file: what tells one file from another, whatever the path to it.
#[derive(Clone, Debug, PartialEq)]
enum FileId {
    #[cfg(unix)]
    Inode(u64, u64),
    Path(String),
}

#[cfg(unix)]
fn file_id(path: &str) -> FileId {
    use std::os::unix::fs::MetadataExt;
    match std::fs::metadata(path) {
        Ok(m) => FileId::Inode(m.dev(), m.ino()),
        Err(_) => FileId::Path(abspath(path)),
    }
}

#[cfg(not(unix))]
fn file_id(path: &str) -> FileId {
    FileId::Path(std::fs::canonicalize(path).map_or_else(|_| abspath(path), |p| p.to_string_lossy().into_owned()))
}

/// The clip of the number `k` in `out_dir`.
fn stream_path(out_dir: &str, k: usize) -> String {
    join(&join(&join(out_dir, "BDMV"), "STREAM"), &format!("{k:05}.m2ts"))
}

/// nav.check_overwritten: an error when a clip of `plan`, [(a file, the
/// number it is written under in `out_dir`, or None when it is only read)] in
/// the order this happens, would be written over one that is still to be read.
pub(crate) fn check_overwritten(plan: &[(&str, Option<usize>)], out_dir: &str) -> Result<()> {
    let files: Vec<FileId> = plan.iter().map(|(src, _)| file_id(src)).collect();
    for (i, (_, number)) in plan.iter().enumerate() {
        let Some(k) = *number else { continue };
        let there = file_id(&stream_path(out_dir, k));
        if files[i] == there {
            continue;
        }
        if let Some(j) = files[i + 1..].iter().position(|f| *f == there) {
            return bdmv(format!("{} is in the folder this disc is written into, where the disc's own clip {k:05}.m2ts \
                                 would be written over it before it is read; write the disc into another folder",
                                plan[i + 1 + j].0));
        }
    }
    Ok(())
}

/// nav._plan: [(a clip of the program, the number it gets, whether it is used
/// as it is)], in the order they are written: the titles', the menus', the
/// transitions' (`transitions`), the angles', the tails' (`tails`), then the
/// later clips of titles of ready ones. A clip used as it is that several
/// pieces play is on the disc once.
fn plan<'a>(p: &'a Program, transitions: &[String], tails: &[&'a str]) -> Vec<(&'a str, usize, bool)> {
    let mut out: Vec<(&str, usize, bool)> = Vec::new();
    let mut seen: Vec<(String, &[u8])> = Vec::new();
    let mut new = |piece: &'a ReadyPiece| {
        let key = ready_key(piece);
        let new = !seen.contains(&key);
        if new {
            seen.push(key);
        }
        new
    };
    for (k, t) in p.titles.iter().enumerate() {
        match t.ready.first() {
            None => out.push((&t.clip, k + 1, false)),
            Some(piece) if new(piece) => out.push((&piece.clip, k + 1, true)),
            Some(_) => {}
        }
    }
    let mut k = p.titles.len();
    let others = p.menus.iter().map(|m| m.clip.as_str())
        .chain(transitions.iter().map(|key| p.transitions.iter().find(|(n, _)| n == key).unwrap().1.as_str()))
        .chain(p.titles.iter().flat_map(|t| t.angles.iter().map(|a| a.as_str())))
        .chain(tails.iter().copied());
    for src in others {
        k += 1;
        out.push((src, k, false));
    }
    for piece in p.titles.iter().flat_map(|t| &t.ready) {
        if new(piece) {
            k += 1;
            out.push((&piece.clip, k, true));
        }
    }
    out
}

/// nav.write_program: `program` as the BDMV folder in `out_dir`; the clips
/// go into BDMV/STREAM (moved, or copied when `move_clips` is false; those
/// used as they are too, Title::ready: a caller whose clips are another
/// disc's own wants them copied, as Python does unless it is told).
/// `out_dir` is another folder than that of a disc the clips are on: a clip
/// that would be written over one still to be read is refused, before
/// anything is written.
pub fn write_program(p: &Program, out_dir: &str, move_clips: bool) -> Result<Written> {
    p.check()?;
    let infos: Vec<Vec<ClipInfo>> = p.titles.iter().map(|t| ready_infos(t, &p.video)).collect::<Result<_>>()?;
    let fps = p.fps.or_else(|| ready_rate(p.titles[0].ready.first()?)).unwrap_or(p.titles[0].fps);
    let mut transition_names: Vec<String> = p.link_transitions().into_iter().filter_map(|k| k.0).collect();
    transition_names.sort();
    transition_names.dedup();
    // (every rate, before a clip is moved)
    for t in p.titles.iter().filter(|t| truthy(&t.tail).is_some() || t.ready.is_empty()) {
        title_codes(t, p)?;
    }
    for m in &p.menus {
        menu_codes(m, p, fps)?;
    }
    for name in &transition_names {
        transition_codes(name, p, fps)?;
    }
    let stream = |name: &str| join(&join(&join(out_dir, "BDMV"), "STREAM"), &format!("{name}.m2ts"));
    // each clip played after a title, with the first title that has it
    let mut tails: Vec<(TailKey, &Title, &str)> = Vec::new();
    for t in &p.titles {
        if let Some(tail) = truthy(&t.tail) {
            let key = tail_key(t, tail, p)?;
            if !tails.iter().any(|(k, ..)| *k == key) {
                tails.push((key, t, tail));
            }
        }
    }
    // a clip used more than once is copied for all but its last use (moved
    // then, with `move_clips`), and not moved at all when one use is in place
    let sources = plan(p, &transition_names, &tails.iter().map(|(_, _, tail)| *tail).collect::<Vec<_>>());
    check_overwritten(&sources.iter().map(|(src, k, _)| (*src, Some(*k))).collect::<Vec<_>>(), out_dir)?;
    if p.video == "2160" {
        for (src, ..) in sources.iter().filter(|(_, _, ready)| !ready) {
            check_hevc(src)?;
        }
    }
    let mut ready_at = Vec::new();
    for t in &p.titles {
        ready_at.push(if t.ready.is_empty() { None } else { Some(ready_marks(t, &infos[ready_at.len()])?) });
    }
    for d in DIRS {
        makedirs(&join(out_dir, d))?;
    }
    let in_place: Vec<FileId> = sources.iter().map(|(_, k, _)| file_id(&stream_path(out_dir, *k))).collect();
    let uses = std::cell::RefCell::new(sources.iter().map(|(src, ..)| file_id(src)).collect::<Vec<_>>());
    let put = |src: &str, name: &str| -> Result<String> {
        let dest = stream(name);
        let full = file_id(src);
        let mut uses = uses.borrow_mut();
        let k = uses.iter().position(|s| *s == full).unwrap();
        uses.remove(k);
        let last_use = !uses.contains(&full);
        if full != file_id(&dest) {
            if move_clips && last_use && !in_place.contains(&full) {
                move_file(src, &dest)?
            } else {
                copyfile(src, &dest)?
            }
        }
        Ok(dest)
    };
    let place = |src: &str, name: &str, ts_rate: i64| -> Result<String> {
        let dest = put(src, name)?;
        fill_last_unit(&dest, ts_rate)?;
        Ok(dest)
    };
    // the clip's scan, with the null packets place() fills its last unit with
    let scanned = |src: &str| -> Result<ClipScan> {
        let mut scan = scan_m2ts(src, VIDEO_PID)?;
        scan.packets += missing_packets(scan.packets);
        Ok(scan)
    };
    let clpi_path = |name: &str| format!("CLIPINF/{name}.clpi");
    // the name of a ready clip on the disc: that of the first use of it, else
    // `name`, under which it is then written
    let mut ready_names: Vec<((String, Vec<u8>), String)> = Vec::new();
    let mut ready_clip = |piece: &ReadyPiece, name: &str| -> Result<String> {
        if let Some((_, n)) = ready_names.iter().find(|(k, _)| k.0 == abspath(&piece.clip) && k.1 == piece.clpi) {
            return Ok(n.clone());
        }
        ready_names.push(((abspath(&piece.clip), piece.clpi.clone()), name.to_string()));
        write_both(out_dir, &clpi_path(name), &piece.clpi)?;
        put(&piece.clip, name)?;
        Ok(name.to_string())
    };
    let mut pieces: Vec<(String, Piece)> = Vec::new();
    let mut chapters = Vec::new();
    let mut spans: Vec<(i64, i64)> = Vec::new();
    for (n, t) in p.titles.iter().enumerate() {
        let name = format!("{:05}", n + 1);
        if let Some((places, marks)) = ready_at[n].take() {
            let codes = ready_video(&t.ready[0])[1] as i64;
            chapters.push(marks.len());
            spans.push((0, 0));
            pieces_set(&mut pieces, t.id.clone(), Piece {
                clip: ready_clip(&t.ready[0], &name)?, video_format: codes >> 4, frame_rate: codes & 15, audio: vec![],
                pg: vec![], marks, end: t.ready[t.ready.len() - 1].end, ig: false, hold: false, still: Still::Mode(0),
                uo: mask(&t.prohibit), angles: vec![], tail: None, marked: true, video: formats::H264, ready: vec![],
                places,
            });
            continue;
        }
        let scan = scanned(&t.clip)?;
        spans.push((scan.first_pts, scan.end_pts));
        let (video_format, frame_rate) = title_codes(t, p)?;
        let stream = title_stream(t, p);
        let audio: Vec<Track> = t.audio.iter()
            .map(|a| Track { coding: a.coding, channels: a.channels, lang: a.lang.clone(), rate: Some(a.rate) })
            .collect();
        let pg: Vec<String> = t.subtitles.iter().map(|s| s.lang.clone()).collect();
        let marks = chapter_marks(&t.chapters, &scan)?;
        chapters.push(marks.len());
        let names: Vec<String> = t.prohibit.clone();
        pieces_set(&mut pieces, t.id.clone(), Piece {
            clip: name.clone(), video_format, frame_rate, audio: audio.clone(), pg: pg.clone(), marks,
            end: scan.end_pts.div_euclid(2), ig: t.popup, hold: t.hold, still: Still::Mode(0), uo: mask(&names),
            angles: vec![], tail: None, marked: true, video: stream.video, ready: vec![], places: vec![],
        });
        let types = audio_stream_types(t, None, None)?;
        write_both(out_dir, &clpi_path(&name), &clpi(&scan, video_format, frame_rate, &audio, &pg, t.popup, &stream)?)?;
        let dest = place(&t.clip, &name, stream.ts_rate)?;
        if !types.is_empty() {
            set_stream_types(&dest, &types, PMT_PID, 1 << 22)?;
        }
    }
    for a in p.actions() {
        let (kind, tid, c) = parse_action(&a)?;
        if kind == "chapter" {
            let tid = tid.unwrap_or_default();
            let k = p.titles.iter().position(|t| t.id == tid).unwrap();
            if let Arg::Int(c) = c {
                if c > chapters[k] as i64 {
                    return bdmv(format!("{}: title {} has fewer chapters", repr_str(&a), repr_str(&tid)));
                }
            }
        }
    }
    for pl in &p.playlists {
        for it in &pl.items {
            let n = chapters[p.titles.iter().position(|t| t.id == it.title).unwrap()] as i64;
            for (place, c) in [("start", Some(it.first)), ("end", it.last)] {
                if let Some(c) = c.filter(|c| *c > n) {
                    return bdmv(format!("playlist {}: title {} has {n} chapter(s), so an item cannot {place} at \
                                         chapter {c}", repr_str(&pl.id), repr_str(&it.title)));
                }
            }
        }
    }
    let mut loops: Vec<(String, (bool, i64))> = Vec::new();
    for (k, m) in p.menus.iter().enumerate() {
        let name = format!("{:05}", p.titles.len() + 1 + k);
        let scan = scanned(&m.clip)?;
        let (video_format, frame_rate) = menu_codes(m, p, fps)?;
        let stream = menu_stream(&m.dynamic_range, p);
        let audio = if m.music {
            vec![Track { coding: CODING_AC3, channels: 2, lang: "und".into(), rate: None }]
        } else {
            vec![]
        };
        let mut marks = vec![scan.first_pts.div_euclid(2)];
        if let Some(lp) = m.loop_point.filter(|x| x.f() != 0.0) {
            // the second time round the menu plays from its loop point
            let want = scan.first_pts + ticks(lp)?;
            let keys: Vec<i64> = scan.entries.iter().map(|e| e.0).collect();
            marks.push(nearest(&keys, want).div_euclid(2));
        }
        let still = if m.still {
            match m.still_time.filter(|s| *s != 0) {
                Some(s) => Still::Timed(1, s),
                None => Still::Mode(2),
            }
        } else {
            Still::Mode(0)
        };
        let n_marks = marks.len() as i64;
        pieces_set(&mut pieces, format!("menu:{}", m.id), Piece {
            clip: name.clone(), video_format, frame_rate, audio: audio.clone(), pg: vec![], marks,
            end: scan.end_pts.div_euclid(2), ig: true, hold: false, still, uo: mask(&m.prohibit),
            angles: vec![], tail: None, marked: true, video: stream.video, ready: vec![], places: vec![],
        });
        match loops.iter_mut().find(|(i, _)| *i == m.id) {
            Some(e) => e.1 = (m.still, n_marks - 1),
            None => loops.push((m.id.clone(), (m.still, n_marks - 1))),
        }
        write_both(out_dir, &clpi_path(&name), &clpi(&scan, video_format, frame_rate, &audio, &[], true, &stream)?)?;
        place(&m.clip, &name, stream.ts_rate)?;
    }
    let first = p.titles.len() + p.menus.len() + 1;
    for (k, key) in transition_names.iter().enumerate() {
        let name = format!("{:05}", first + k);
        let src = &p.transitions.iter().find(|(n, _)| n == key).unwrap().1;
        let scan = scanned(src)?;
        let (video_format, frame_rate) = transition_codes(key, p, fps)?;
        // (a clip between a menu and what its button starts: of the menu's range)
        let stream = menu_stream(&p.transition_menus(key)[0].dynamic_range, p);
        let audio = vec![Track { coding: CODING_AC3, channels: 2, lang: "und".into(), rate: None }];
        pieces_set(&mut pieces, key.clone(), Piece {
            clip: name.clone(), video_format, frame_rate, audio: audio.clone(), pg: vec![],
            marks: vec![scan.first_pts.div_euclid(2)], end: scan.end_pts.div_euclid(2), ig: false, hold: false,
            still: Still::Mode(0), uo: 0, angles: vec![], tail: None, marked: true, video: stream.video, ready: vec![], places: vec![],
        });
        write_both(out_dir, &clpi_path(&name), &clpi(&scan, video_format, frame_rate, &audio, &[], false, &stream)?)?;
        place(src, &name, stream.ts_rate)?;
    }
    // the angles' clips, after all the others: each its own clip with the
    // title's streams, over the same span of picture times as angle 1
    let mut k = first + transition_names.len();
    for (t, &(first_pts, end_pts)) in p.titles.iter().zip(&spans) {
        for (i, src) in t.angles.iter().enumerate() {
            let name = format!("{k:05}");
            k += 1;
            let scan = scanned(src)?;
            if (scan.first_pts, scan.end_pts) != (first_pts, end_pts) {
                let s = |x: i64| format!("{:.3}", x as f64 / 90000.0);
                return bdmv(format!("title {}: angle {} ({src}) has pictures from {} s to {} s, angle 1 from {} s \
                                     to {} s; the angles of a title must start and end together", repr_str(&t.id),
                                    i + 2, s(scan.first_pts), s(scan.end_pts), s(first_pts), s(end_pts)));
            }
            let piece = pieces_get(&pieces, &t.id)?.clone();
            let stream = title_stream(t, p);
            write_both(out_dir, &clpi_path(&name),
                       &clpi(&scan, piece.video_format, piece.frame_rate, &piece.audio, &piece.pg, false, &stream)?)?;
            let types = audio_stream_types(t, Some(src), None)?;
            let dest = place(src, &name, stream.ts_rate)?;
            if !types.is_empty() {
                set_stream_types(&dest, &types, PMT_PID, 1 << 22)?;
            }
            if let Some(e) = pieces.iter_mut().find(|(key, _)| *key == t.id) {
                e.1.angles.push(name);
            }
        }
    }
    // the tails' clips, after the angles: one for all the titles that share it
    let mut placed = Vec::new();
    for (key, t, src) in &tails {
        let name = format!("{k:05}");
        k += 1;
        let scan = scanned(src)?;
        let (video_format, frame_rate) = title_codes(t, p)?;
        let stream = title_stream(t, p);
        write_both(out_dir, &clpi_path(&name), &clpi(&scan, video_format, frame_rate, &key.2, &[], false, &stream)?)?;
        let types = audio_stream_types(t, Some(src), Some(tail_audio(t)))?;
        let dest = place(src, &name, stream.ts_rate)?;
        if !types.is_empty() {
            set_stream_types(&dest, &types, PMT_PID, 1 << 22)?;
        }
        placed.push((name, scan.first_pts, scan.end_pts));
    }
    for t in &p.titles {
        if let Some(tail) = truthy(&t.tail) {
            let key = tail_key(t, tail, p)?;
            let (name, first_pts, end_pts) = &placed[tails.iter().position(|(x, ..)| *x == key).unwrap()];
            if let Some((_, piece)) = pieces.iter_mut().find(|(id, _)| *id == t.id) {
                piece.tail = Some(Box::new(Piece {
                    clip: name.clone(), video_format: key.1.0, frame_rate: key.1.1,
                    audio: key.2.clone(), pg: vec![], marks: vec![first_pts.div_euclid(2)],
                    end: end_pts.div_euclid(2), ig: false, hold: false, still: Still::Mode(0), uo: piece.uo,
                    angles: vec![], tail: None, marked: false, video: key.3, ready: vec![], places: vec![],
                }));
            }
        }
    }
    // the second and later clips of titles made of ready ones, after the tails
    for t in &p.titles {
        for piece in &t.ready {
            let next = format!("{k:05}");
            let name = ready_clip(piece, &next)?;
            if name == next {
                k += 1;
            }
            if let Some((_, at)) = pieces.iter_mut().find(|(id, _)| *id == t.id) {
                at.ready.push((name, piece.clone()));
            }
        }
    }
    let version = formats::version(&p.video);
    let nav = Navigation::new(p)?;
    for (n, (kind, ident, end)) in nav.titles.iter().enumerate() {
        let id = match ident {
            Ident::Str(s) => s.clone(),
            _ => String::new(),
        };
        let parts: Vec<(&Piece, i64, Option<i64>)> = match *kind {
            "title" => vec![(pieces_get(&pieces, &id)?, 1, None)],
            "playlist" => {
                let mut v = Vec::new();
                for it in &p.playlist(&id).items {
                    v.push((pieces_get(&pieces, &it.title)?, it.first, it.last));
                }
                v
            }
            "menu" => vec![(pieces_get(&pieces, &format!("menu:{id}"))?, 1, None)],
            "transition" => {
                let Ident::Int(k) = ident else { unreachable!() };
                let name = nav.transitions[*k as usize - 1].0.clone().unwrap_or_default();
                vec![(pieces_get(&pieces, &name)?, 1, None)]
            }
            _ => {
                let mut v = Vec::new();
                for t in &p.titles {
                    v.push((pieces_get(&pieces, &t.id)?, 1, None));
                }
                v
            }
        };
        let in_order = *kind != "playlist" || p.playlist(&id).order == "sequential";
        let parts = if PLAYS.contains(kind) && in_order { with_tail(parts, end)? } else { parts };
        let (items, marks) = parts_items(&parts)?;
        // a title's or a menu's keys are off for its whole playlist
        let whole = match *kind {
            "title" => pieces_get(&pieces, &id)?.uo,
            "menu" => pieces_get(&pieces, &format!("menu:{id}"))?.uo,
            _ => 0,
        };
        write_both(out_dir, &format!("PLAYLIST/{:05}.mpls", n + 1), &mpls(&items, &marks, whole, version)?)?;
    }
    for (pid, numbers) in &nav.item_playlists {
        for (it, n) in p.playlist(pid).items.iter().zip(numbers) {
            let (items, marks) = parts_items(&[(pieces_get(&pieces, &it.title)?, it.first, it.last)])?;
            write_both(out_dir, &format!("PLAYLIST/{n:05}.mpls"), &mpls(&items, &marks, 0, version)?)?;
        }
    }
    let first_piece = pieces_get(&pieces, &p.titles[0].id)?;
    let interactive: Vec<i64> = nav.titles.iter().enumerate()
        .filter(|(_, (k, _, _))| *k == "menu").map(|(n, _)| n as i64 + 1).collect();
    let objects: Vec<i64> = (0..nav.titles.len() as i64).collect();
    let range = first_range(&p.plays_first()?);
    write_both(out_dir, "index.bdmv", &hdmv::index_bdmv(&objects, nav.first_play, nav.top_menu,
                                                       first_piece.video_format, first_piece.frame_rate,
                                                       &interactive, range, version)?)?;
    write_both(out_dir, "MovieObject.bdmv", &hdmv::movie_objects(&nav.objects(&loops)?, version)?)?;
    Ok(Written {
        titles: nav.titles.len(),
        playlists: (1..=nav.titles.len()).map(|n| format!("{n:05}.mpls")).collect(),
        chapters,
    })
}
