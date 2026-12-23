//! HDMV navigation: the 12-byte navigation commands, MovieObject.bdmv and
//! index.bdmv (bdmvkit/hdmv.py). Operands are range-checked as Python's
//! struct.pack checks them.

use crate::errors::Result;
use crate::py::{byte, u16_be, u32_be};

pub type Cmd = [u8; 12];

fn cmd(b0: u8, b1: u8, dst: i64, src: i64, b3: u8, b2: u8) -> Result<Cmd> {
    let mut c = [0u8; 12];
    c[..4].copy_from_slice(&[b0, b1, b2, b3]);
    c[4..8].copy_from_slice(&u32_be(dst)?);
    c[8..].copy_from_slice(&u32_be(src)?);
    Ok(c)
}

pub fn play_pl(playlist: i64) -> Result<Cmd> {
    cmd(0x22, 0x80, playlist, 0, 0, 0)
}

pub fn set_subtitles(number: i64, shown: bool) -> Result<Cmd> {
    if number == 0 {
        return cmd(0x51, 0xC0, 0, 0, 0x01, 0);
    }
    cmd(0x51, 0xC0, (if shown { 0xC000 } else { 0x8000 }) | number, 0, 0x01, 0)
}

pub fn jump_title(title: i64) -> Result<Cmd> {
    cmd(0x21, 0x81, title, 0, 0, 0)
}

pub fn jump_title_reg(reg: i64) -> Result<Cmd> {
    cmd(0x21, 0x01, reg, 0, 0, 0)
}

pub fn jump_object(obj: i64) -> Result<Cmd> {
    cmd(0x21, 0x80, obj, 0, 0, 0)
}

pub fn play_pl_mark(playlist: i64, mark: i64) -> Result<Cmd> {
    cmd(0x42, 0xC2, playlist, mark, 0, 0)
}

pub fn goto(pc: i64) -> Result<Cmd> {
    cmd(0x20, 0x81, pc, 0, 0, 0)
}

pub fn move_(reg: i64, value: i64) -> Result<Cmd> {
    cmd(0x50, 0x40, reg, value, 0x01, 0)
}

/// Set Button Page: button `button`, or the one held in register `reg`.
pub fn set_button(button: Option<i64>, reg: Option<i64>) -> Result<Cmd> {
    match reg {
        Some(r) => cmd(0x51, 0x40, 0x8000_0000 | r, 0, 0x03, 0),
        None => cmd(0x51, 0xC0, 0x8000_0000 | button.unwrap_or(0), 0, 0x03, 0),
    }
}

pub fn add(reg: i64, value: i64) -> Result<Cmd> {
    cmd(0x50, 0x40, reg, value, 0x03, 0)
}

pub fn rnd(reg: i64, top: i64) -> Result<Cmd> {
    cmd(0x50, 0x40, reg, top, 0x08, 0)
}

pub fn if_at_least(reg: i64, value: i64) -> Result<Cmd> {
    cmd(0x48, 0x40, reg, value, 0, 0x04)
}

pub fn if_equal(reg: i64, value: i64) -> Result<Cmd> {
    cmd(0x48, 0x40, reg, value, 0, 0x02)
}

pub fn if_not_equal(reg: i64, value: i64) -> Result<Cmd> {
    cmd(0x48, 0x40, reg, value, 0, 0x03)
}

pub fn popup_off() -> Result<Cmd> {
    cmd(0x11, 0x00, 0, 0, 0x07, 0)
}

pub fn resume() -> Result<Cmd> {
    cmd(0x01, 0x04, 0, 0, 0, 0)
}

/// Set Stream: audio track `audio` (when truthy) and/or subtitle track
/// `subtitle` shown (0 = subtitles off).
pub fn set_streams(audio: Option<i64>, subtitle: Option<i64>) -> Result<Cmd> {
    let mut dst = 0i64;
    if let Some(a) = audio.filter(|a| *a != 0) {
        dst |= 0x8000_0000 | a << 16;
    }
    if let Some(s) = subtitle {
        dst |= if s != 0 { 0xC000 | s } else { 0 };
    }
    cmd(0x51, 0xC0, dst, 0, 0x01, 0)
}

/// hdmv.index_bdmv: title_objects, the movie object of every title;
/// interactive, the titles (1-based) that are menus; dynamic_range,
/// initial_dynamic_range_type; version, that of the disc's files.
#[allow(clippy::too_many_arguments)]
pub fn index_bdmv(title_objects: &[i64], first_play: i64, top_menu: i64, video_format: i64, frame_rate: i64,
                  interactive: &[i64], dynamic_range: i64, version: &[u8]) -> Result<Vec<u8>> {
    let mut app = u32_be(34)?.to_vec();
    app.extend_from_slice(&[byte(dynamic_range)?, byte(video_format << 4 | frame_rate)?]);
    app.extend_from_slice(&[0; 32]);
    let hdmv = |obj: i64, playback_type: i64| -> Result<Vec<u8>> {
        let mut v = u16_be(playback_type << 14)?.to_vec();
        v.extend_from_slice(&u16_be(obj)?);
        v.extend_from_slice(&u32_be(0)?);
        Ok(v)
    };
    let mut body = u32_be(1 << 30)?.to_vec();
    body.extend(hdmv(first_play, 1)?);
    body.extend_from_slice(&u32_be(1 << 30)?);
    body.extend(hdmv(top_menu, 1)?);
    body.extend_from_slice(&u16_be(title_objects.len() as i64)?);
    for (n, &obj) in title_objects.iter().enumerate() {
        body.extend_from_slice(&u32_be(1 << 30)?);
        body.extend(hdmv(obj, interactive.contains(&(n as i64 + 1)) as i64)?);
    }
    let index_start = 40 + app.len() as i64;
    let mut out = b"INDX".to_vec();
    out.extend_from_slice(version);
    out.extend_from_slice(&u32_be(index_start)?);
    out.extend_from_slice(&u32_be(0)?);
    out.extend_from_slice(&[0; 24]);
    out.extend(app);
    out.extend_from_slice(&u32_be(body.len() as i64)?);
    out.extend(body);
    Ok(out)
}

/// hdmv.movie_objects: objects, lists of 12-byte navigation commands.
pub fn movie_objects(objects: &[Vec<Cmd>], version: &[u8]) -> Result<Vec<u8>> {
    let mut data = Vec::new();
    for cmds in objects {
        // resume_intention_flag set: a menu called during playback can resume it
        data.extend_from_slice(&u16_be(1 << 15)?);
        data.extend_from_slice(&u16_be(cmds.len() as i64)?);
        for c in cmds {
            data.extend_from_slice(c);
        }
    }
    let mut body = u32_be(0)?.to_vec();
    body.extend_from_slice(&u16_be(objects.len() as i64)?);
    body.extend(data);
    let mut out = b"MOBJ".to_vec();
    out.extend_from_slice(version);
    out.extend_from_slice(&u32_be(0)?);
    out.extend_from_slice(&[0; 28]);
    out.extend_from_slice(&u32_be(body.len() as i64)?);
    out.extend(body);
    Ok(out)
}
