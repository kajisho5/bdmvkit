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
                forced: false,
            }).collect();
            titles.push(Title {
                id: n.to_string(), clip: t.clip.clone(), fps: (Num::Int(t.fps.0), Num::Int(t.fps.1)),
                chapters: t.chapters.clone(), audio, subtitles, end, prohibit: t.prohibit.clone(),
                popup: self.popup(n).is_some(),
                popup_buttons: self.popup(n).map_or(vec![], |p| p.1.iter().map(button).collect()),
                hold: false,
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
            });
        }
        let first_menu = self.menus.first().map(|m| format!("menu:{}", m.id));
        Ok(Program {
            titles, playlists: self.playlists.clone(), menus,
            first_play: if truthy(&self.first_play) { self.first_play.clone() } else { first_menu },
            title_key: self.title_key.clone(), fps: None, video: "1080".into(), transitions: vec![],
        })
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
    let pids: Vec<i64> = m2ts::stream_pids(&t.clip, m2ts::PMT_PID)?.iter().map(|p| p.0).collect();
    let want = (0..t.audio.len()).map(|k| ("audio", AUDIO_PID, k))
        .chain((0..t.subtitles.len()).map(|k| ("subtitle", PG_PID, k)));
    for (kind, first, k) in want {
        let pid = first + k as i64;
        if !pids.contains(&pid) {
            return bdmv(format!("title {n}: {kind} track {} is not in {} (no stream with PID {pid:#06x})", k + 1, t.clip));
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
