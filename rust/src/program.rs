//! What a disc holds and where each thing leads: the model nav.rs writes
//! (bdmvkit/program.py). Actions are strings, as there:
//!
//!   title:<id>  chapter:<id>:<n>  playlist:<id>  playall  menu:<id>
//!   menu:<id>:<button>  lastmenu  resume  audio:<n>  subtitle:<n>|off  stop

use crate::errors::{bdmv, Result};
use crate::formats::{rate_code, Fps, MAX_ANGLES, MAX_AUDIO_TRACKS};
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
    pub video: String,
    /// name -> encoded .m2ts, in the dict's order
    pub transitions: Vec<(String, String)>,
}

/// What a button with a transition does: (transition, action, override,
/// audio, subtitle).
pub type TransitionKey = (Option<String>, Option<String>, Option<String>, Option<i64>, Option<i64>);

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
            for (k, a) in t.audio.iter().enumerate() {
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
        if self.video != "1080" && self.video != "720" {
            return bdmv(format!("video {}: a disc is \"1080\" or \"720\"", repr_str(&self.video)));
        }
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
