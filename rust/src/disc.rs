//! A BDMV folder from encoded clips (bdmvkit/disc.py): titles, playlists,
//! menus and pop-up menus, the menus' clips encoded with ffmpeg, then the
//! navigation written as nav::write_program writes it.

use std::cell::Cell;

use crate::encode::{self, format_of, TempDir, HEIGHT, WIDTH};
use crate::errors::{bdmv, uncaught, Result};
use crate::formats::{self, AUDIO_PID, PG_PID};
use crate::hdmv;
use crate::igs;
use crate::m2ts;
use crate::nav::{self, join, Navigation};
use crate::program::{self, parse_action, Audio, Playlist, PlaylistItem, Program, Subtitle, Title};
use crate::py::{repr_str, Num};

/// formats.CODECS, in its order
pub const CODECS: [(&str, i64); 5] = [("ac3", formats::CODING_AC3), ("lpcm", formats::CODING_LPCM),
                                      ("dts", formats::CODING_DTS), ("dtshd", formats::CODING_DTSHD),
                                      ("dtshd_ma", formats::CODING_DTSHD_MA)];

/// formats.LANGS: ISO 639-1 -> ISO 639-2/B
const LANGS: [(&str, &str); 40] = [
    ("ar", "ara"), ("bg", "bul"), ("ca", "cat"), ("cs", "cze"), ("da", "dan"), ("de", "ger"),
    ("el", "gre"), ("en", "eng"), ("es", "spa"), ("et", "est"), ("fa", "per"), ("fi", "fin"),
    ("fr", "fre"), ("he", "heb"), ("hi", "hin"), ("hr", "hrv"), ("hu", "hun"), ("id", "ind"),
    ("is", "ice"), ("it", "ita"), ("ja", "jpn"), ("ko", "kor"), ("lt", "lit"), ("lv", "lav"),
    ("ms", "may"), ("nl", "dut"), ("no", "nor"), ("pl", "pol"), ("pt", "por"), ("ro", "rum"),
    ("ru", "rus"), ("sk", "slo"), ("sl", "slv"), ("sr", "srp"), ("sv", "swe"), ("th", "tha"),
    ("tr", "tur"), ("uk", "ukr"), ("vi", "vie"), ("zh", "chi"),
];

pub fn codec(name: &str) -> Option<i64> {
    CODECS.iter().find(|c| c.0 == name).map(|c| c.1)
}

/// disc._lang: a language as the disc writes it (ISO 639-2).
pub fn lang(code: Option<&str>) -> String {
    let code = code.unwrap_or("").to_lowercase();
    if code.chars().count() == 3 && code.chars().all(char::is_alphabetic) {
        return code;
    }
    LANGS.iter().find(|l| l.0 == code).map_or("und", |l| l.1).to_string()
}

/// A sound track as Disc.add_title takes it: (codec, channels, language[, rate]).
#[derive(Clone, Debug)]
pub struct TrackSpec {
    pub codec: String,
    pub channels: i64,
    pub lang: Option<String>,
    pub rate: Option<i64>,
}

#[derive(Clone, Debug)]
pub struct DiscTitle {
    pub clip: String,
    pub fps: (i64, i64),
    pub chapters: Vec<Num>,
    pub audio: Vec<TrackSpec>,
    pub subtitles: Vec<Option<String>>,
    pub end: Option<String>,
    pub default_audio: Option<i64>,
    pub default_subtitle: Option<i64>,
    pub prohibit: Vec<String>,
    pub forced_subtitle: Option<i64>,
    /// clips of angles 2, 3 ...
    pub angles: Vec<String>,
}

#[derive(Clone, Debug, Default)]
pub struct MenuButton {
    pub id: String,
    pub x: i64,
    pub y: i64,
    pub selected: Option<String>,
    pub activated: Option<String>,
    pub normal: Option<String>,
    pub action: Option<String>,
    pub nav: Vec<(String, String)>,
    pub auto: bool,
    pub audio: Option<i64>,
    pub subtitle: Option<i64>,
    pub override_: Option<String>,
}

#[derive(Debug)]
pub struct DiscMenu {
    pub id: String,
    pub background: String,
    pub buttons: Vec<MenuButton>,
    pub fps: (i64, i64),
    pub default: Option<String>,
    pub loop_: Option<i64>,
    pub end: Option<String>,
    pub prohibit: Vec<String>,
    pub seconds: Option<Num>,
    pub music: Option<String>,
    pub loop_point: Option<Num>,
    pub still: bool,
    /// disc._motion's answer, asked once
    motion: Cell<Option<bool>>,
}

/// The arguments of Disc.add_menu.
pub struct MenuArgs {
    pub id: String,
    pub background: String,
    pub buttons: Vec<MenuButton>,
    pub fps: (i64, i64),
    pub default: Option<String>,
    pub loop_: Option<i64>,
    pub end: Option<String>,
    pub prohibit: Vec<String>,
    pub seconds: Option<Num>,
    pub music: Option<String>,
    pub loop_point: Option<Num>,
    pub still: bool,
}

fn truthy(s: &Option<String>) -> bool {
    s.as_deref().is_some_and(|s| !s.is_empty())
}

#[derive(Default)]
pub struct Disc {
    pub titles: Vec<DiscTitle>,
    pub menus: Vec<DiscMenu>,
    pub playlists: Vec<Playlist>,
    /// title number -> (buttons, default), kept sorted by number
    pub popups: Vec<(usize, Vec<MenuButton>, Option<String>)>,
    pub first_play: Option<String>,
    pub title_key: Option<String>,
}

pub struct Written {
    pub titles: usize,
    pub menus: usize,
    pub chapters: Vec<usize>,
}

/// int <= int, or the TypeError Python gives for a default that is not one.
fn track_number(name: &str, k: Option<i64>, n: usize) -> Result<()> {
    match k {
        Some(k) if !(1 <= k && k <= n as i64) => bdmv(format!("{name} {k}: the title has {n} such tracks")),
        _ => Ok(()),
    }
}

impl Disc {
    pub fn new(first_play: Option<String>, title_key: Option<String>) -> Disc {
        Disc { first_play, title_key, ..Default::default() }
    }

    /// Disc.add_title
    pub fn add_title(&mut self, t: DiscTitle) -> Result<usize> {
        if format_of(t.fps).is_none() {
            return bdmv(format!("{}/{} fps has no Blu-ray format", t.fps.0, t.fps.1));
        }
        for a in &t.audio {
            let Some(coding) = codec(&a.codec) else {
                let names: Vec<&str> = CODECS.iter().map(|c| c.0).collect();
                return bdmv(format!("unknown audio codec {} ({})", repr_str(&a.codec), names.join(", ")));
            };
            formats::rate_code(coding, a.rate.unwrap_or(48000))?;
        }
        if t.audio.is_empty() {
            return bdmv("a title needs at least one audio track");
        }
        track_number("default_audio", t.default_audio, t.audio.len())?;
        track_number("default_subtitle", t.default_subtitle, t.subtitles.len())?;
        track_number("forced_subtitle", t.forced_subtitle, t.subtitles.len())?;
        let chapters = if t.chapters.is_empty() { vec![Num::Float(0.0)] } else { t.chapters.clone() };
        self.titles.push(DiscTitle { chapters, ..t });
        Ok(self.titles.len())
    }

    /// Disc.add_playlist: items (title, first, last), first 0 or None made 1.
    pub fn add_playlist(&mut self, id: String, items: Vec<(String, Option<i64>, Option<i64>)>, order: String,
                        end: Option<String>) -> Result<()> {
        if self.playlists.iter().any(|p| p.id == id) {
            return bdmv(format!("there is a playlist {} already", repr_str(&id)));
        }
        let items = items.into_iter()
            .map(|(title, first, last)| PlaylistItem { title, first: first.filter(|f| *f != 0).unwrap_or(1), last })
            .collect();
        self.playlists.push(Playlist { id, items, order, end });
        Ok(())
    }

    /// Disc.add_menu
    pub fn add_menu(&mut self, m: MenuArgs) -> Result<()> {
        if format_of(m.fps).is_none() {
            return bdmv(format!("{}/{} fps has no Blu-ray format", m.fps.0, m.fps.1));
        }
        if self.menus.iter().any(|x| x.id == m.id) {
            return bdmv(format!("there is a menu {} already", repr_str(&m.id)));
        }
        if m.buttons.is_empty() {
            return bdmv(format!("menu {} needs at least one button", repr_str(&m.id)));
        }
        if let Some(lp) = m.loop_point {
            if lp.f() < 0.0 {
                return bdmv(format!("menu {}: loop point {lp} before the start", repr_str(&m.id)));
            }
            if m.still {
                return bdmv(format!("menu {}: a still menu does not play again, so it has no loop point",
                                    repr_str(&m.id)));
            }
        }
        self.menus.push(DiscMenu {
            id: m.id, background: m.background, buttons: m.buttons, fps: m.fps, default: m.default, loop_: m.loop_,
            end: m.end, prohibit: m.prohibit, seconds: m.seconds, music: m.music, loop_point: m.loop_point,
            still: m.still, motion: Cell::new(None),
        });
        Ok(())
    }

    /// Disc.add_popup
    pub fn add_popup(&mut self, title: usize, buttons: Vec<MenuButton>, default: Option<String>) -> Result<()> {
        if !(1 <= title && title <= self.titles.len()) {
            return bdmv(format!("there is no title {title}"));
        }
        if buttons.is_empty() {
            return bdmv(format!("title {title}: a pop-up menu needs at least one button"));
        }
        self.popups.retain(|p| p.0 != title);
        self.popups.push((title, buttons, default));
        self.popups.sort_by_key(|p| p.0);
        Ok(())
    }

    fn popup(&self, n: usize) -> Option<&(usize, Vec<MenuButton>, Option<String>)> {
        self.popups.iter().find(|p| p.0 == n)
    }

    /// Disc.program: the disc as a Program; with `probe`, menu backgrounds
    /// are read to tell videos from pictures.
    pub fn program(&self, play_all: bool, probe: bool) -> Result<Program> {
        let n_titles = self.titles.len();
        let mut titles = Vec::new();
        for (n, t) in self.titles.iter().enumerate().map(|(k, t)| (k + 1, t)) {
            let end = if truthy(&t.end) {
                t.end.clone()
            } else if play_all && n < n_titles {
                Some(format!("title:{}", n + 1))
            } else {
                None
            };
            let audio = t.audio.iter().enumerate().map(|(k, a)| Audio {
                coding: codec(&a.codec).unwrap(),
                channels: a.channels,
                lang: lang(a.lang.as_deref()),
                default: Some(k as i64 + 1) == t.default_audio,
                rate: a.rate.unwrap_or(48000),
            }).collect();
            let subtitles = t.subtitles.iter().enumerate().map(|(k, l)| Subtitle {
                lang: lang(l.as_deref()),
                default: Some(k as i64 + 1) == t.default_subtitle,
                forced: Some(k as i64 + 1) == t.forced_subtitle,
            }).collect();
            titles.push(Title {
                id: n.to_string(), clip: t.clip.clone(), fps: (Num::Int(t.fps.0), Num::Int(t.fps.1)),
                chapters: t.chapters.clone(), audio, subtitles, end, prohibit: t.prohibit.clone(),
                popup: self.popup(n).is_some(),
                popup_buttons: self.popup(n).map_or(vec![], |p| p.1.iter().map(button).collect()),
                hold: false,
                angles: t.angles.clone(),
                tail: None,
                tail_audio: None,
                video: None,
                ts_rate: None,
                dynamic_range: "sdr".into(),
                color_space: None,
                ready: vec![],
            });
        }
        let mut menus = Vec::new();
        for m in &self.menus {
            let still = m.still || !(truthy(&m.music) || (probe && motion(m)?));
            let still_time = if still && m.loop_.is_some() {
                Some(1.max(round_int(seconds(m)?)?))
            } else {
                None
            };
            menus.push(program::Menu {
                id: m.id.clone(), clip: String::new(), buttons: m.buttons.iter().map(button).collect(),
                fps: Some((Num::Int(m.fps.0), Num::Int(m.fps.1))), default: m.default.clone(), still, still_time,
                loop_point: if still { None } else { m.loop_point }, loop_: m.loop_, end: m.end.clone(),
                music: truthy(&m.music), prohibit: m.prohibit.clone(),
                dynamic_range: "sdr".into(),
            });
        }
        let first_menu = self.menus.first().map(|m| format!("menu:{}", m.id));
        Ok(Program {
            titles, playlists: self.playlists.clone(), menus,
            first_play: if truthy(&self.first_play) { self.first_play.clone() } else { first_menu },
            title_key: self.title_key.clone(), fps: None, video: "1080".into(), transitions: vec![],
        })
    }

    /// Disc._check_overwritten: nav::check_overwritten for all that write
    /// does: the menus' clips and those with a pop-up menu are made in
    /// `out_dir` before write_program puts the others there.
    fn check_overwritten(&self, out_dir: &str) -> Result<()> {
        let mut plan: Vec<(&str, Option<usize>)> = Vec::new();
        let n = self.titles.len();
        for (k, m) in self.menus.iter().enumerate() {
            plan.extend([("", Some(n + 1 + k)), (&m.background, None)]);
            plan.extend(m.music.as_deref().filter(|x| !x.is_empty()).map(|x| (x, None)));
        }
        for (n, ..) in &self.popups {
            plan.extend([("", Some(*n)), (&self.titles[n - 1].clip, None)]);
        }
        plan.extend(self.titles.iter().enumerate().filter(|(k, _)| self.popup(k + 1).is_none())
                    .map(|(k, t)| (t.clip.as_str(), Some(k + 1))));
        plan.extend(self.titles.iter().flat_map(|t| &t.angles).enumerate()
                    .map(|(k, a)| (a.as_str(), Some(n + self.menus.len() + 1 + k))));
        nav::check_overwritten(&plan, out_dir)
    }

    /// Disc.write: the BDMV folder in `out_dir`, the menus' clips encoded.
    pub fn write(&self, out_dir: &str, move_clips: bool, play_all: bool, fast: bool) -> Result<Written> {
        if self.titles.is_empty() {
            return bdmv("a disc needs at least one title");
        }
        self.program(play_all, false)?.check()?; // (before any file is read)
        let mut prog = self.program(play_all, true)?;
        for (n, t) in self.titles.iter().enumerate() {
            check_streams(n + 1, t)?;
        }
        let nav_prog = prog.clone();
        let nav = Navigation::new(&nav_prog)?;
        self.check_overwritten(out_dir)?;
        nav::makedirs(&join(&join(out_dir, "BDMV"), "STREAM"))?;
        let stream = |k: usize| join(&join(&join(out_dir, "BDMV"), "STREAM"), &format!("{k:05}.m2ts"));
        for (k, m) in self.menus.iter().enumerate() {
            prog.menus[k].clip = stream(self.titles.len() + 1 + k);
            encode_menu(m, &prog.menus[k], &nav, fast)?;
        }
        for (n, buttons, default) in &self.popups {
            prog.titles[n - 1].clip = stream(*n);
            add_popup(&self.titles[n - 1], buttons, default.as_deref(), &prog.titles[n - 1], &nav)?;
        }
        let out = nav::write_program(&prog, out_dir, move_clips)?;
        Ok(Written { titles: self.titles.len(), menus: self.menus.len(), chapters: out.chapters })
    }
}

/// round(x) of a menu's length, with Python's errors for NaN and infinity.
fn round_int(x: f64) -> Result<i64> {
    if x.is_nan() {
        return uncaught("ValueError", "cannot convert float NaN to integer");
    }
    if x.is_infinite() {
        return uncaught("OverflowError", "cannot convert float infinity to integer");
    }
    Ok(crate::py::round(x))
}

/// disc._check_streams: the title's tracks are in its clip, with the PIDs
/// the playlist gives them.
fn check_streams(n: usize, t: &DiscTitle) -> Result<()> {
    let want: Vec<(&str, i64, usize)> = (0..t.audio.len()).map(|k| ("audio", AUDIO_PID, k))
        .chain((0..t.subtitles.len()).map(|k| ("subtitle", PG_PID, k))).collect();
    for clip in std::iter::once(&t.clip).chain(&t.angles) {
        let pids: Vec<i64> = m2ts::stream_pids(clip, m2ts::PMT_PID)?.iter().map(|p| p.0).collect();
        for &(kind, first, k) in &want {
            let pid = first + k as i64;
            if !pids.contains(&pid) {
                return bdmv(format!("title {n}: {kind} track {} is not in {clip} (no stream with PID {pid:#06x})",
                                    k + 1));
            }
        }
    }
    Ok(())
}

/// disc._motion: whether the menu's background is a video (asked once).
fn motion(m: &DiscMenu) -> Result<bool> {
    if let Some(v) = m.motion.get() {
        return Ok(v);
    }
    let v = encode::is_video(&m.background)?;
    m.motion.set(Some(v));
    Ok(v)
}

/// disc._seconds: the menu clip's length.
fn seconds(m: &DiscMenu) -> Result<f64> {
    if let Some(s) = m.seconds {
        return Ok(s.f());
    }
    if motion(m)? {
        return encode::media_seconds(&m.background);
    }
    match m.music.as_deref().filter(|s| !s.is_empty()) {
        Some(music) => encode::media_seconds(music),
        None => Ok(1.0),
    }
}

fn button(b: &MenuButton) -> program::Button {
    program::Button { id: b.id.clone(), action: b.action.clone(), audio: b.audio, subtitle: b.subtitle,
                      transition: None, override_: b.override_.clone() }
}

fn picture_path(p: &Option<String>) -> Result<&str> {
    match p.as_deref() {
        Some(p) => Ok(p),
        None => uncaught("TypeError", "expected str, bytes or os.PathLike object, not NoneType"),
    }
}

/// disc._ig_buttons: the buttons' pictures read, their commands the
/// navigation's (in a pop-up menu a button that only switches streams
/// closes the menu too).
fn ig_buttons(place: &str, buttons: &[MenuButton], program_buttons: &[program::Button], nav: &Navigation,
              popup: bool) -> Result<Vec<igs::Button>> {
    let mut out = Vec::new();
    for (b, pb) in buttons.iter().zip(program_buttons) {
        let (w, h, sel) = encode::picture(picture_path(&b.selected)?, None)?;
        if b.x < 0 || b.y < 0 || b.x + w > WIDTH || b.y + h > HEIGHT {
            return bdmv(format!("{place}: button {} ({w} x {h} at {}, {}) is not inside the {WIDTH} x {HEIGHT} frame",
                                repr_str(&b.id), b.x, b.y));
        }
        let act = match b.activated.as_deref().filter(|s| !s.is_empty()) {
            Some(p) => Some(encode::picture(p, Some((w, h)))?.2),
            None => None,
        };
        let nor = match b.normal.as_deref().filter(|s| !s.is_empty()) {
            Some(p) => Some(encode::picture(p, Some((w, h)))?.2),
            None => None,
        };
        let mut commands: Vec<Vec<u8>> = if truthy(&b.action) {
            nav.button(pb)?.iter().map(|c| c.to_vec()).collect()
        } else {
            vec![]
        };
        if popup && truthy(&b.action) && matches!(parse_action(b.action.as_deref().unwrap())?.0.as_str(), "audio" | "subtitle") {
            commands.push(hdmv::popup_off()?.to_vec());
        }
        out.push(igs::Button { id: b.id.clone(), x: b.x, y: b.y, w, h, selected: sel, activated: act, normal: nor,
                               commands, nav: b.nav.clone(), auto: b.auto });
    }
    Ok(out)
}

/// Disc._encode_menu: the menu's clip, its IG stream made and encoded with
/// its picture.
fn encode_menu(m: &DiscMenu, pm: &program::Menu, nav: &Navigation, fast: bool) -> Result<()> {
    let buttons = ig_buttons(&format!("menu {}", repr_str(&m.id)), &m.buttons, &pm.buttons, nav, false)?;
    let (_, frame_rate) = format_of(m.fps).unwrap();
    let work = TempDir::new()?;
    let sup = join(&work.0, "menu.sup");
    std::fs::write(&sup, b"").map_err(|e| crate::errors::os_error(&e, &sup))?;
    let data = igs::ig_stream(&buttons, &igs::Options {
        frame_rate, default: m.default.as_deref(), popup: false, button_offset: 0,
        follow_selection: nav.follows_selection(&m.id), size: (WIDTH, HEIGHT),
    })?;
    std::fs::write(&sup, data).map_err(|e| crate::errors::os_error(&e, &sup))?;
    let secs = seconds(m)?;
    let keys: Vec<f64> = m.loop_point.filter(|lp| lp.f() != 0.0).map(|lp| lp.f()).into_iter().collect();
    encode::encode_menu(&m.background, &sup, &pm.clip, m.fps, secs, fast, motion(m)?,
                        m.music.as_deref().filter(|s| !s.is_empty()), &keys)
}

/// Disc._add_popup: the title's clip with its pop-up menu's IG stream.
fn add_popup(t: &DiscTitle, buttons: &[MenuButton], default: Option<&str>, pt: &Title, nav: &Navigation) -> Result<()> {
    let (_, frame_rate) = format_of(t.fps).unwrap();
    let ig = ig_buttons(&format!("title {}'s pop-up menu", pt.id), buttons, &pt.popup_buttons, nav, true)?;
    let work = TempDir::new()?;
    let sup = join(&work.0, "popup.sup");
    std::fs::write(&sup, b"").map_err(|e| crate::errors::os_error(&e, &sup))?;
    let data = igs::ig_stream(&ig, &igs::Options {
        frame_rate, default, popup: true, button_offset: 0, follow_selection: false, size: (WIDTH, HEIGHT),
    })?;
    std::fs::write(&sup, data).map_err(|e| crate::errors::os_error(&e, &sup))?;
    encode::add_ig_stream(&t.clip, &sup, &pt.clip)
}

// -- a disc described as JSON (disc._check) -------------------------------------------------

use crate::json::Json;

/// disc._kind: what a JSON value is, in words.
fn kind(v: &Json) -> &'static str {
    match v {
        Json::Null => "null",
        Json::Bool(_) => "true or false",
        Json::Int(_) | Json::Float(_) => "a number",
        Json::Str(s) if s.is_empty() => "an empty string",
        Json::Str(_) => "a string",
        Json::Arr(_) => "a list",
        Json::Obj(_) => "an object",
    }
}

fn fail(where_: &str, what: &str, v: &Json) -> Result<()> {
    let k = match v {
        Json::Arr(a) if !a.is_empty() => format!("a list of {} value{}", a.len(), if a.len() > 1 { "s" } else { "" }),
        v => kind(v).to_string(),
    };
    bdmv(format!("the disc description: {where_} must be {what}, not {k}"))
}

fn number(v: &Json) -> bool {
    matches!(v, Json::Int(_) | Json::Float(_))
}
fn whole(v: &Json) -> bool {
    matches!(v, Json::Int(_))
}
fn text(v: &Json) -> bool {
    matches!(v, Json::Str(_))
}
fn name(v: &Json) -> bool {
    matches!(v, Json::Str(s) if !s.is_empty())
}
fn is_list(v: &Json) -> bool {
    matches!(v, Json::Arr(_))
}
fn number_or_text(v: &Json) -> bool {
    number(v) || text(v)
}
fn whole_or_text(v: &Json) -> bool {
    whole(v) || text(v)
}
fn null_or_text(v: &Json) -> bool {
    *v == Json::Null || text(v)
}
fn nav_ids(v: &Json) -> bool {
    matches!(v, Json::Obj(o) if o.iter().all(|(_, x)| text(x)))
}

type Check = fn(&Json) -> bool;
type Part = (Check, &'static str, bool);

/// values(): a list of `low` to parts.len() values, each a Part.
fn values(where_: &str, v: &Json, low: usize, what: &str, parts: &[Part]) -> Result<()> {
    let Json::Arr(a) = v else { return fail(where_, what, v) };
    if a.len() < low || a.len() > parts.len() {
        return fail(where_, what, v);
    }
    for (k, (x, (ok, part, null))) in a.iter().zip(parts).enumerate() {
        if !(*x == Json::Null && *null) && !ok(x) {
            return fail(&format!("{where_}[{k}]"), part, x);
        }
    }
    Ok(())
}

const TRACK: [Part; 4] = [(text, "a codec name", false), (whole, "a whole number", false),
                          (text, "a language code", true), (whole, "a whole number", false)];
const ITEM: [Part; 3] = [(whole_or_text, "a title number", false), (whole, "a whole number", true),
                         (whole, "a whole number", true)];

fn track(where_: &str, v: &Json) -> Result<()> {
    values(where_, v, 3, "[codec, channels, language] or [codec, channels, language, rate]", &TRACK)
}

fn item(where_: &str, v: &Json) -> Result<()> {
    if whole(v) {
        return Ok(());
    }
    values(where_, v, 1, "a title number or [title, first chapter, last chapter]", &ITEM)
}

fn json_button(where_: &str, v: &Json) -> Result<()> {
    check(where_, v, &BUTTON)?;
    program_only(where_, v, "Button", &["transition"])
}

/// disc._PROGRAM_ONLY: `keys` of the kind `kind`, which a program can have and
/// a disc description cannot, and which would do nothing; but for the values
/// that ask for nothing else than what is built.
fn program_only(where_: &str, o: &Json, kind: &str, keys: &[&str]) -> Result<()> {
    for key in keys {
        let Some(v) = o.get(key).filter(|v| v.truthy()) else { continue };
        let same = match v {
            Json::Str(s) => matches!((*key, s.as_str()), ("video", "1080") | ("dynamic_range", "sdr") |
                                                         ("color_space", "bt709")),
            Json::Int(i) => *key == "video" && *i == 1080,
            Json::Float(x) => *key == "video" && *x == 1080.0,
            _ => false,
        };
        if !same {
            let dot = if where_.is_empty() { "" } else { "." };
            return bdmv(format!("the disc description: {where_}{dot}{key} cannot be set in it; write such a disc with \
                                 bdmvkit.nav.write_program (program.{kind}.{key})"));
        }
    }
    Ok(())
}

/// What each value of a list must be.
enum Each {
    No,
    Is(Check, &'static str),
    Own(fn(&str, &Json) -> Result<()>),
}

/// (key, check, what it must be, whether null is allowed, each value)
type Field = (&'static str, Check, &'static str, bool, Each);

const LIST: (Check, &str, bool) = (is_list, "a list", false);
const FPS: &str = "a frame rate (\"24000/1001\")";

const TOP: [Field; 5] = [
    ("first_play", text, "an action", true, Each::No), ("title_key", text, "an action", true, Each::No),
    ("titles", LIST.0, LIST.1, false, Each::No), ("playlists", LIST.0, LIST.1, false, Each::No),
    ("menus", LIST.0, LIST.1, false, Each::No),
];
const BUTTON: [Field; 11] = [
    ("id", text, "a string", false, Each::No), ("x", number_or_text, "a number", false, Each::No),
    ("y", number_or_text, "a number", false, Each::No), ("selected", name, "a file name", false, Each::No),
    ("activated", text, "a file name", true, Each::No), ("normal", text, "a file name", true, Each::No),
    ("action", text, "an action", true, Each::No), ("nav", nav_ids, "an object of button ids", false, Each::No),
    ("audio", whole, "a whole number", true, Each::No), ("subtitle", whole, "a whole number", true, Each::No),
    ("override", text, "a string", true, Each::No),
];
const TITLE: [Field; 11] = [
    ("clip", name, "a file name", false, Each::No), ("fps", number_or_text, FPS, false, Each::No),
    ("chapters", LIST.0, LIST.1, false, Each::Is(number, "a number")),
    ("audio", LIST.0, LIST.1, false, Each::Own(track)),
    ("subtitles", LIST.0, LIST.1, false, Each::Is(null_or_text, "a language code")),
    ("end", text, "an action", true, Each::No), ("default_audio", whole, "a whole number", true, Each::No),
    ("default_subtitle", whole, "a whole number", true, Each::No),
    ("forced_subtitle", whole, "a whole number", true, Each::No),
    ("prohibit", LIST.0, LIST.1, false, Each::Is(text, "a key name")),
    ("angles", LIST.0, LIST.1, false, Each::Is(name, "a file name")),
];
const POPUP: [Field; 2] = [("buttons", LIST.0, LIST.1, false, Each::No),
                           ("default", text, "a button id", true, Each::No)];
const PLAYLIST: [Field; 4] = [
    ("id", text, "a string", false, Each::No), ("items", LIST.0, LIST.1, false, Each::Own(item)),
    ("order", text, "a string", false, Each::No), ("end", text, "an action", true, Each::No),
];
const MENU: [Field; 11] = [
    ("id", text, "a string", false, Each::No), ("background", name, "a file name", false, Each::No),
    ("buttons", LIST.0, LIST.1, false, Each::No), ("fps", number_or_text, FPS, false, Each::No),
    ("default", text, "a button id", true, Each::No), ("loop", whole, "a whole number", true, Each::No),
    ("end", text, "an action", true, Each::No), ("prohibit", LIST.0, LIST.1, false, Each::Is(text, "a key name")),
    ("seconds", number, "a number", true, Each::No), ("music", text, "a file name", true, Each::No),
    ("loop_point", number, "a number", true, Each::No),
];

fn each(where_: &str, v: &Json, how: &Each) -> Result<()> {
    let Json::Arr(a) = v else { return Ok(()) };
    for (k, x) in a.iter().enumerate() {
        let w = format!("{where_}[{k}]");
        match how {
            Each::No => {}
            Each::Is(ok, what) => {
                if !ok(x) {
                    return fail(&w, what, x);
                }
            }
            Each::Own(f) => f(&w, x)?,
        }
    }
    Ok(())
}

fn check(where_: &str, o: &Json, fields: &[Field]) -> Result<()> {
    if !matches!(o, Json::Obj(_)) {
        return fail(where_, "an object", o);
    }
    for (key, ok, what, null, elem) in fields {
        let w = if where_.is_empty() { key.to_string() } else { format!("{where_}.{key}") };
        let Some(v) = o.get(key) else { continue };
        if *v == Json::Null && *null {
            continue;
        }
        if !ok(v) {
            return fail(&w, what, v);
        }
        each(&w, v, elem)?;
    }
    Ok(())
}

fn list_of<'a>(o: &'a Json, key: &str) -> &'a [Json] {
    match o.get(key) {
        Some(Json::Arr(a)) => a,
        _ => &[],
    }
}

/// disc._check: the JSON types of a disc description, before anything is made.
pub fn check_description(spec: &Json) -> Result<()> {
    if !matches!(spec, Json::Obj(_)) {
        return bdmv(format!("the disc description must be an object, not {}", kind(spec)));
    }
    check("", spec, &TOP)?;
    let uhd = match spec.get("video") {
        Some(Json::Str(s)) => s == "2160",
        Some(Json::Int(i)) => *i == 2160,
        Some(Json::Float(x)) => *x == 2160.0,
        _ => false,
    };
    if uhd {
        return bdmv("the disc description: a disc of 2160 lines cannot be built from it, as bdmvkit's own encoder makes \
                     H.264 alone. Encode HEVC clips and write them with bdmvkit.nav.write_program (Program.video \
                     \"2160\")");
    }
    program_only("", spec, "Program", &["video", "transitions"])?;
    for (n, t) in list_of(spec, "titles").iter().enumerate() {
        check(&format!("titles[{n}]"), t, &TITLE)?;
        program_only(&format!("titles[{n}]"), t, "Title", &["video", "ts_rate", "dynamic_range", "color_space", "ready",
                                                           "tail", "tail_audio", "hold"])?;
        if let Some(p) = t.get("popup").filter(|p| p.truthy()) {
            check(&format!("titles[{n}].popup"), p, &POPUP)?;
            each(&format!("titles[{n}].popup.buttons"), p.get("buttons").unwrap_or(&Json::Arr(vec![])),
                 &Each::Own(json_button))?;
        }
    }
    for (n, p) in list_of(spec, "playlists").iter().enumerate() {
        check(&format!("playlists[{n}]"), p, &PLAYLIST)?;
    }
    for (n, m) in list_of(spec, "menus").iter().enumerate() {
        check(&format!("menus[{n}]"), m, &MENU)?;
        program_only(&format!("menus[{n}]"), m, "Menu", &["dynamic_range"])?;
        each(&format!("menus[{n}].buttons"), m.get("buttons").unwrap_or(&Json::Arr(vec![])), &Each::Own(json_button))?;
    }
    Ok(())
}
