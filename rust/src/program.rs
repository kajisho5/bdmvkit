//! What a disc holds and where each thing leads: the model nav.rs writes
//! (bdmvkit/program.py). Actions are strings, as there:
//!
//!   title:<id>  chapter:<id>:<n>  playlist:<id>  playall  menu:<id>
//!   menu:<id>:<button>  lastmenu  resume  audio:<n>  subtitle:<n>|off  stop

use crate::errors::{bdmv, Result};
use crate::formats::{color_space_code, dynamic_range_code, rate_code, Fps, AUDIO_PID, MAX_ANGLES, MAX_AUDIO_TRACKS,
                     PG_PID, TS_RATE, VIDEO_PID};
use crate::playlist::StreamEntry;
use crate::py::{int_of, repr_str, Num};
use crate::uops;

/// The third part of a parsed action: nothing, a number (a chapter or a
/// track), or a button id.
#[derive(Clone, Debug, PartialEq)]
pub enum Arg {
    None,
    Int(i64),
    Str(String),
}

/// program.parse_action: (kind, id, arg).
pub fn parse_action(s: &str) -> Result<(String, Option<String>, Arg)> {
    if ["stop", "playall", "resume", "lastmenu"].contains(&s) {
        return Ok((s.to_string(), None, Arg::None));
    }
    let (kind, rest) = s.split_once(':').unwrap_or((s, ""));
    match kind {
        "chapter" => {
            let (tid, n) = rest.rsplit_once(':').unwrap_or(("", rest));
            Ok(("chapter".into(), Some(tid.into()), Arg::Int(int_of(n)?)))
        }
        "audio" | "subtitle" => {
            let n = if rest == "off" { 0 } else { int_of(rest)? };
            Ok((kind.into(), None, Arg::Int(n)))
        }
        "menu" => {
            let (mid, button) = rest.split_once(':').unwrap_or((rest, ""));
            let b = if button.is_empty() { Arg::None } else { Arg::Str(button.into()) };
            Ok(("menu".into(), Some(mid.into()), b))
        }
        _ => Ok((kind.into(), Some(rest.into()), Arg::None)),
    }
}

/// A str that Python tests for truth: None and "" are false.
pub fn truthy(x: &Option<String>) -> Option<&str> {
    x.as_deref().filter(|s| !s.is_empty())
}

#[derive(Clone, Debug, PartialEq)]
pub struct Audio {
    pub coding: i64,
    pub channels: i64,
    pub lang: String,
    pub default: bool,
    pub rate: i64,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Subtitle {
    pub lang: String,
    pub default: bool,
    pub forced: bool,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Button {
    pub id: String,
    pub action: Option<String>,
    pub audio: Option<i64>,
    pub subtitle: Option<i64>,
    pub transition: Option<String>,
    pub override_: Option<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Title {
    pub id: String,
    pub clip: String,
    pub fps: Fps,
    pub chapters: Vec<Num>,
    pub audio: Vec<Audio>,
    pub subtitles: Vec<Subtitle>,
    pub end: Option<String>,
    pub prohibit: Vec<String>,
    pub popup: bool,
    pub popup_buttons: Vec<Button>,
    pub hold: bool,
    /// Clips of its angles 2, 3 ... (`clip` is angle 1).
    pub angles: Vec<String>,
    /// A clip played after it (some seconds of black and silence), where a
    /// menu or a stop follows (nav::with_tail).
    pub tail: Option<String>,
    /// The sound tracks of that clip (None: the title's own).
    pub tail_audio: Option<Vec<Audio>>,
    /// Its own kind of picture (None: the Program's `video`), one of
    /// title_video's: "1080p", 1080 lines progressive at 23.976, 50 or
    /// 59.94, for a player of AVCHD Progressive; "1080" or "720" too.
    pub video: Option<String>,
    /// Its clips' transport rate, bytes/s (None: formats::ts_rate).
    pub ts_rate: Option<i64>,
    /// "sdr" or "hdr10": on a disc of 2160 lines.
    pub dynamic_range: String,
    /// "bt709" or "bt2020" there (None: HDR10 bt2020, SDR bt709).
    pub color_space: Option<String>,
    /// The title is these clips, used as they are, one after the other, and
    /// has no `clip` (""), angles or pop-up menu. `chapters` count from its
    /// start over all of them. `audio` and `subtitles` say which track is the
    /// default or forced, one for each that the pieces list; fps, video,
    /// ts_rate, dynamic_range, color_space and tail_audio are its tail's
    /// (nav::ready_picture: the ones to give when nobody says them).
    pub ready: Vec<ReadyPiece>,
}

/// program.ReadyPiece: a clip that is on a disc already, or a part of one
/// (cut::cut_clip), used again as it is: a play item of its own in its title.
#[derive(Clone, Debug, PartialEq)]
pub struct ReadyPiece {
    /// The .m2ts, whole aligned units.
    pub clip: String,
    /// Its clip information, written byte for byte.
    pub clpi: Vec<u8>,
    /// Its video and the sound and subtitle tracks the title has, each kind
    /// in the title's order. What is not listed stays in the clip, and no
    /// player shows it.
    pub streams: Vec<StreamEntry>,
    /// Where it plays from (IN) and to (OUT): 45 kHz, on its own time line.
    pub first: i64,
    pub end: i64,
    /// connection_condition: 1, or 5 or 6 of a seamless join: for two clips
    /// that a disc plays one after the other so and that follow each other
    /// here too, neither of them cut in between (what such clips must fulfil
    /// is not checked).
    pub connection: i64,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Menu {
    pub id: String,
    pub clip: String,
    pub buttons: Vec<Button>,
    pub fps: Option<Fps>,
    pub default: Option<String>,
    pub still: bool,
    pub still_time: Option<i64>,
    pub loop_point: Option<Num>,
    pub loop_: Option<i64>,
    pub end: Option<String>,
    pub music: bool,
    pub prohibit: Vec<String>,
    /// "sdr" or "hdr10", its transitions' too: on a disc of 2160 lines.
    pub dynamic_range: String,
}

#[derive(Clone, Debug, PartialEq)]
pub struct PlaylistItem {
    pub title: String,
    pub first: i64,
    pub last: Option<i64>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Playlist {
    pub id: String,
    pub items: Vec<PlaylistItem>,
    pub order: String,
    pub end: Option<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Program {
    pub titles: Vec<Title>,
    pub playlists: Vec<Playlist>,
    pub menus: Vec<Menu>,
    pub first_play: Option<String>,
    pub title_key: Option<String>,
    pub fps: Option<Fps>,
    /// "1080", "720" or "2160" (Ultra HD Blu-ray: HEVC clips)
    pub video: String,
    /// name -> encoded .m2ts, in the dict's order
    pub transitions: Vec<(String, String)>,
}

/// What a button with a transition does: (transition, action, override,
/// audio, subtitle).
pub type TransitionKey = (Option<String>, Option<String>, Option<String>, Option<i64>, Option<i64>);

/// program.TITLE_VIDEO: the kinds of picture a title may have on a disc of
/// the kind `video` (none: there is no such disc).
pub fn title_video(video: &str) -> &'static [&'static str] {
    match video {
        "1080" | "720" => &["1080", "1080p", "720"],
        "2160" => &["2160"],
        _ => &[],
    }
}

/// A title or a menu.
pub enum Played<'a> {
    Title(&'a Title),
    Menu(&'a Menu),
}

impl Played<'_> {
    pub fn dynamic_range(&self) -> &str {
        match self {
            Played::Title(t) => &t.dynamic_range,
            Played::Menu(m) => &m.dynamic_range,
        }
    }
}

/// program._check_ready: a title of ready clips that cannot be written, as
/// far as it can be said without its files (nav::check_ready).
fn check_ready(title: &Title) -> Result<()> {
    let id = repr_str(&title.id);
    for (what, there) in [("a clip of its own", !title.clip.is_empty()),
                          ("a pop-up menu", title.popup || !title.popup_buttons.is_empty()),
                          ("pictures held until Next", title.hold), ("angles", !title.angles.is_empty())] {
        if there {
            return bdmv(format!("title {id} is made of clips used as they are; it cannot have {what} as well"));
        }
    }
    for (k, piece) in title.ready.iter().enumerate() {
        let place = format!("title {id}, ready clip {}", k + 1);
        if ![1, 5, 6].contains(&piece.connection) {
            return bdmv(format!("{place}: a connection of {}; it is 1, 5 or 6", piece.connection));
        }
        if k == 0 && piece.connection != 1 {
            return bdmv(format!("{place}: a connection of {}; the first clip joins none before it, so its own is 1",
                                piece.connection));
        }
        if !(0 <= piece.first && piece.first < piece.end && piece.end <= 0xFFFF_FFFF) {
            return bdmv(format!("{place}: from {} to {} (45 kHz) is not a span of time", piece.first, piece.end));
        }
        let (mut pids, mut sound, mut subtitles) = (Vec::new(), 0, 0);
        for s in &piece.streams {
            if s.attributes.len() != 5 {
                return bdmv(format!("{place}: stream {:#06x} has {} bytes of attributes, not 5", s.pid,
                                    s.attributes.len()));
            }
            let coding = s.attributes[0];
            // the PIDs of the streams a ready clip may list: the first and how many
            let (first, n) = match s.kind() {
                Some("video") => (VIDEO_PID, 1),
                Some("audio") => {
                    sound += 1;
                    (AUDIO_PID, MAX_AUDIO_TRACKS as i64)
                }
                Some(_) => {
                    subtitles += 1;
                    (PG_PID, 32)
                }
                None => {
                    return bdmv(format!("{place}: stream {:#06x} is of type {coding:#04x}; a clip used as it is lists \
                                         its video, sound tracks and picture subtitles (buttons lead into the disc \
                                         they come from)", s.pid));
                }
            };
            if !(first..first + n).contains(&s.pid) {
                return bdmv(format!("{place}: stream {:#06x} of type {coding:#04x} is not in the PIDs {first:#06x} to \
                                     {:#06x}", s.pid, first + n - 1));
            }
            if pids.contains(&s.pid) {
                return bdmv(format!("{place}: stream {:#06x} is listed twice", s.pid));
            }
            pids.push(s.pid);
        }
        if !pids.contains(&VIDEO_PID) {
            return bdmv(format!("{place}: its video (stream {VIDEO_PID:#06x}) is not listed"));
        }
        for (listed, what, tracks) in [(sound, "sound", title.audio.len()),
                                       (subtitles, "subtitle", title.subtitles.len())] {
            if listed != tracks {
                return bdmv(format!("{place} lists {listed} {what} track(s) and the title has {tracks}; a track a \
                                     viewer chose must be in every clip"));
            }
        }
    }
    Ok(())
}

pub fn transition_key(b: &Button) -> TransitionKey {
    (b.transition.clone(), b.action.clone(), b.override_.clone(), b.audio, b.subtitle)
}

impl Program {
    pub fn title(&self, tid: &str) -> &Title {
        self.titles.iter().find(|t| t.id == tid).expect("a title the program checked")
    }

    pub fn menu(&self, mid: &str) -> &Menu {
        self.menus.iter().find(|m| m.id == mid).expect("a menu the program checked")
    }

    pub fn playlist(&self, pid: &str) -> &Playlist {
        self.playlists.iter().find(|p| p.id == pid).expect("a playlist the program checked")
    }

    /// Every action of the disc (the truthy ones), in program.actions' order.
    pub fn actions(&self) -> Vec<String> {
        let mut out: Vec<Option<String>> = vec![self.first_play.clone(), self.title_key.clone()];
        for m in &self.menus {
            out.extend(m.buttons.iter().map(|b| b.action.clone()));
            out.extend(m.buttons.iter().map(|b| b.override_.clone()));
            if m.loop_.is_some() {
                out.push(m.end.clone());
            }
        }
        out.extend(self.titles.iter().map(|t| t.end.clone()));
        out.extend(self.playlists.iter().map(|p| p.end.clone()));
        for t in &self.titles {
            out.extend(t.popup_buttons.iter().map(|b| b.action.clone()));
            out.extend(t.popup_buttons.iter().map(|b| b.override_.clone()));
        }
        out.into_iter().flatten().filter(|a| !a.is_empty()).collect()
    }

    /// Every button: the menus', then the pop-up menus' of the titles.
    pub fn buttons(&self) -> Vec<&Button> {
        self.menus.iter().flat_map(|m| m.buttons.iter())
            .chain(self.titles.iter().flat_map(|t| t.popup_buttons.iter()))
            .collect()
    }

    pub fn uses_playall(&self) -> bool {
        self.actions().iter().any(|a| a == "playall")
    }

    /// End-action overrides buttons use, sorted.
    pub fn overrides(&self) -> Vec<String> {
        let mut out: Vec<String> = self.buttons().iter().filter_map(|b| truthy(&b.override_).map(String::from)).collect();
        out.sort();
        out.dedup();
        out
    }

    /// The transitions the disc plays, in menu and button order.
    pub fn link_transitions(&self) -> Vec<TransitionKey> {
        let mut out: Vec<TransitionKey> = Vec::new();
        for m in &self.menus {
            for b in &m.buttons {
                if truthy(&b.transition).is_some() && !out.contains(&transition_key(b)) {
                    out.push(transition_key(b));
                }
            }
        }
        out
    }

    /// The menus with a button that plays transition `name`.
    pub fn transition_menus(&self, name: &str) -> Vec<&Menu> {
        self.menus.iter().filter(|m| m.buttons.iter().any(|b| b.transition.as_deref() == Some(name))).collect()
    }

    /// program.plays_first: the title or menu the disc starts with.
    pub fn plays_first(&self) -> Result<Played<'_>> {
        let mut action = truthy(&self.first_play).unwrap_or("stop").to_string();
        if let ("lastmenu", Some(m)) = (action.as_str(), self.menus.first()) {
            // (no menu was shown yet: the player goes to the Top Menu)
            action = truthy(&self.title_key).map_or_else(|| format!("menu:{}", m.id), String::from);
        }
        let (kind, ident, _) = parse_action(&action)?;
        let id = ident.unwrap_or_default();
        Ok(match kind.as_str() {
            "menu" => Played::Menu(self.menu(&id)),
            "playlist" => Played::Title(self.title(&self.playlist(&id).items[0].title)),
            "title" | "chapter" => Played::Title(self.title(&id)),
            _ => Played::Title(&self.titles[0]),
        })
    }

    /// {menu id: button ids} that links open with that button selected.
    pub fn entry_buttons(&self) -> Result<Vec<(String, Vec<String>)>> {
        let mut out: Vec<(String, Vec<String>)> = Vec::new();
        for a in self.actions() {
            let (kind, mid, button) = parse_action(&a)?;
            if let (true, Some(mid), Arg::Str(b)) = (kind == "menu", mid, button) {
                match out.iter_mut().find(|(m, _)| *m == mid) {
                    Some((_, bs)) => bs.push(b),
                    None => out.push((mid, vec![b])),
                }
            }
        }
        Ok(out)
    }

    /// program.Program.check: a BdmvError for what cannot be written.
    pub fn check(&self) -> Result<()> {
        if self.titles.is_empty() {
            return bdmv("a disc needs at least one title");
        }
        let kinds: [(&str, Vec<&String>); 3] = [
            ("title", self.titles.iter().map(|x| &x.id).collect()),
            ("menu", self.menus.iter().map(|x| &x.id).collect()),
            ("playlist", self.playlists.iter().map(|x| &x.id).collect()),
        ];
        for (kind, ids) in &kinds {
            for i in ids {
                if ids.iter().filter(|x| *x == i).count() > 1 {
                    return bdmv(format!("there are two {kind}s {}", repr_str(i)));
                }
            }
        }
        let has_title = |i: &str| self.titles.iter().any(|t| t.id == i);
        for a in self.actions() {
            let (kind, ident, n) = parse_action(&a)?;
            let ident = ident.unwrap_or_default();
            let ok = match kind.as_str() {
                "stop" | "playall" | "resume" | "lastmenu" | "audio" | "subtitle" => true,
                "title" => has_title(&ident),
                "chapter" => has_title(&ident) && matches!(n, Arg::Int(k) if k >= 1),
                "playlist" => self.playlists.iter().any(|p| p.id == ident),
                "menu" => match self.menus.iter().find(|m| m.id == ident) {
                    Some(m) => match &n {
                        Arg::Str(b) => m.buttons.iter().any(|x| x.id == *b),
                        _ => true,
                    },
                    None => false,
                },
                _ => false,
            };
            if !ok {
                return bdmv(format!("{} leads nowhere on this disc", repr_str(&a)));
            }
        }
        for p in &self.playlists {
            if p.items.is_empty() {
                return bdmv(format!("playlist {} has no items", repr_str(&p.id)));
            }
            if !["sequential", "random", "shuffle"].contains(&p.order.as_str()) {
                return bdmv(format!("playlist {}: order {}", repr_str(&p.id), repr_str(&p.order)));
            }
            for it in &p.items {
                if !has_title(&it.title) {
                    return bdmv(format!("playlist {}: no title {}", repr_str(&p.id), repr_str(&it.title)));
                }
            }
        }
        for t in &self.titles {
            if t.audio.len() > MAX_AUDIO_TRACKS {
                return bdmv(format!("title {} has {} sound tracks; a Blu-ray title has at most {MAX_AUDIO_TRACKS}",
                                    repr_str(&t.id), t.audio.len()));
            }
            for (k, a) in t.audio.iter().enumerate().filter(|_| t.ready.is_empty()) {
                if let Err(crate::errors::Error::Bdmv(m)) = rate_code(a.coding, a.rate) {
                    return bdmv(format!("title {}, sound track {}: {m}", repr_str(&t.id), k + 1));
                }
            }
            if let (Some(_), Some(tail)) = (truthy(&t.tail), &t.tail_audio) {
                if tail.len() != t.audio.len() {
                    return bdmv(format!("title {}: its tail has {} sound tracks and the title {}; the track a \
                                         viewer chose must be in both", repr_str(&t.id), tail.len(), t.audio.len()));
                }
            }
            if !t.ready.is_empty() {
                check_ready(t)?;
            }
        }
        let names: Vec<&str> = uops::KEYS.iter().map(|(n, _)| *n).collect();
        for (id, prohibit) in self.titles.iter().map(|t| (&t.id, &t.prohibit))
            .chain(self.menus.iter().map(|m| (&m.id, &m.prohibit))) {
            for k in prohibit {
                if !uops::known(k) {
                    return bdmv(format!("{}: unknown key {} ({})", repr_str(id), repr_str(k), names.join(", ")));
                }
            }
        }
        for m in &self.menus {
            for b in &m.buttons {
                if let Some(tr) = truthy(&b.transition) {
                    if !self.transitions.iter().any(|(n, _)| n == tr) {
                        return bdmv(format!("menu {}, button {}: no transition {}", repr_str(&m.id),
                                            repr_str(&b.id), repr_str(tr)));
                    }
                }
            }
        }
        for t in &self.titles {
            for b in &t.popup_buttons {
                if truthy(&b.transition).is_some() {
                    return bdmv(format!("title {}: a pop-up menu's button ({}) cannot play a transition",
                                        repr_str(&t.id), repr_str(&b.id)));
                }
            }
        }
        for t in &self.titles {
            if t.angles.len() + 1 > MAX_ANGLES {
                return bdmv(format!("title {} has {} angles; a play item has at most {MAX_ANGLES} \
                                     (number_of_angles is 8 bits)", repr_str(&t.id), t.angles.len() + 1));
            }
            if !t.angles.is_empty() && t.popup {
                return bdmv(format!("title {}: a title with angles cannot have a pop-up menu (its buttons would \
                                     be in angle 1's clip alone)", repr_str(&t.id)));
            }
        }
        if title_video(&self.video).is_empty() {
            return bdmv(format!("video {}: a disc is \"1080\", \"720\" or \"2160\"", repr_str(&self.video)));
        }
        self.check_pictures()?;
        for t in &self.titles {
            for c in &t.chapters {
                if !finite(*c) {
                    return bdmv(format!("title {}: a chapter at {c} is not a time in seconds", repr_str(&t.id)));
                }
            }
            for lang in t.audio.iter().map(|a| &a.lang).chain(t.subtitles.iter().map(|s| &s.lang)) {
                if !(lang.len() == 3 && lang.bytes().all(|c| c.is_ascii_alphabetic())) {
                    return bdmv(format!("title {}: language {} is not a code of three letters (ISO 639-2)",
                                        repr_str(&t.id), repr_str(lang)));
                }
            }
        }
        for m in &self.menus {
            if let Some(d) = truthy(&m.default) {
                if !m.buttons.iter().any(|b| b.id == d) {
                    return bdmv(format!("menu {}: its default {} is not one of its buttons", repr_str(&m.id),
                                        repr_str(d)));
                }
            }
            if let Some(s) = m.still_time.filter(|s| !(0..=0xFFFF).contains(s)) {
                return bdmv(format!("menu {}: a still time of {s} s is outside 0 to 65535", repr_str(&m.id)));
            }
            if let Some(n) = m.loop_.filter(|n| !(0..=0xFFFF_FFFF).contains(n)) {
                return bdmv(format!("menu {}: a loop count of {n} is outside 0 to 4294967295", repr_str(&m.id)));
            }
            if let Some(lp) = m.loop_point.filter(|lp| !finite(*lp)) {
                return bdmv(format!("menu {}: a loop point at {lp} is not a time in seconds", repr_str(&m.id)));
            }
        }
        for p in &self.playlists {
            for it in &p.items {
                if it.first < 1 || it.last.is_some_and(|l| l < it.first) {
                    let last = it.last.map_or("the end".to_string(), |l| l.to_string());
                    return bdmv(format!("playlist {}: chapters {} to {last} of title {} are not a range \
                                         (chapters count from 1)", repr_str(&p.id), it.first, repr_str(&it.title)));
                }
            }
        }
        Ok(())
    }

    /// Program._check_pictures: a title's or menu's picture that this disc
    /// cannot have: its kind, its transport rate, its dynamic range.
    fn check_pictures(&self) -> Result<()> {
        let (kinds, uhd) = (title_video(&self.video), self.video == "2160");
        for t in &self.titles {
            if let Some(v) = t.video.as_deref().filter(|v| !kinds.contains(v)) {
                let names: Vec<String> = kinds.iter().map(|k| format!("\"{k}\"")).collect();
                return bdmv(format!("title {}: video {}: a title of a \"{}\" disc is {}", repr_str(&t.id), repr_str(v),
                                    self.video, names.join(" or ")));
            }
            // (2160 lines: up to what the 32-bit field holds; no public
            // description named in the README gives a maximum)
            let top = if uhd { 0xFFFF_FFFF } else { TS_RATE };
            if let Some(r) = t.ts_rate.filter(|r| !(1..=top).contains(r)) {
                return bdmv(format!("title {}: a transport rate of {r} bytes/s is outside 1 to {top}",
                                    repr_str(&t.id)));
            }
        }
        let things = self.titles.iter().map(|t| ("title", &t.id, &t.dynamic_range, t.color_space.as_deref()))
            .chain(self.menus.iter().map(|m| ("menu", &m.id, &m.dynamic_range, None)));
        for (kind, id, range, space) in things {
            let id = repr_str(id);
            if dynamic_range_code(range).is_none() {
                return bdmv(format!("{kind} {id}: dynamic range {} is not \"sdr\" or \"hdr10\"", repr_str(range)));
            }
            if let Some(s) = space.filter(|s| color_space_code(s).is_none()) {
                return bdmv(format!("{kind} {id}: colour space {} is not \"bt709\" or \"bt2020\"", repr_str(s)));
            }
            if !uhd && (range != "sdr" || space == Some("bt2020")) {
                return bdmv(format!("{kind} {id}: HDR10 and BT.2020 are for a disc of 2160 lines (video \"2160\"), \
                                     not \"{}\"", self.video));
            }
            if range == "hdr10" && space == Some("bt709") {
                return bdmv(format!("{kind} {id}: HDR10 is in BT.2020, not BT.709"));
            }
        }
        let mut names: Vec<&str> = self.menus.iter().flat_map(|m| m.buttons.iter())
            .filter_map(|b| truthy(&b.transition)).collect();
        names.sort();
        for name in names {
            let menus = self.transition_menus(name);
            if menus.iter().any(|m| m.dynamic_range != menus[0].dynamic_range) {
                return bdmv(format!("transition {}: SDR and HDR10 menus share it; each needs a clip of its own",
                                    repr_str(name)));
            }
        }
        Ok(())
    }
}

/// Whether a time is a number Python can round (not infinity or NaN).
fn finite(t: Num) -> bool {
    match t {
        Num::Int(_) => true,
        Num::Float(x) => x.is_finite(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn actions_parse_as_in_python() {
        assert_eq!(parse_action("menu:x:b").unwrap(), ("menu".into(), Some("x".into()), Arg::Str("b".into())));
        assert_eq!(parse_action("menu:x").unwrap(), ("menu".into(), Some("x".into()), Arg::None));
        assert_eq!(parse_action("chapter:a:b:3").unwrap(), ("chapter".into(), Some("a:b".into()), Arg::Int(3)));
        assert_eq!(parse_action("chapter:2").unwrap(), ("chapter".into(), Some("".into()), Arg::Int(2)));
        assert_eq!(parse_action("subtitle:off").unwrap(), ("subtitle".into(), None, Arg::Int(0)));
        assert_eq!(parse_action("title").unwrap(), ("title".into(), Some("".into()), Arg::None));
        assert!(parse_action("audio:x").is_err());
    }
}
