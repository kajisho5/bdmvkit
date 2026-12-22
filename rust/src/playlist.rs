//! Playlists (.mpls): play items with their streams, chapter marks, and
//! the angle block of a multi-angle item (bdmvkit/playlist.py, which says
//! where its layout comes from).

use crate::errors::{uncaught, Result};
use crate::formats::{rate_code, VideoStream, AUDIO_PID, CODING_IG, CODING_PG, IG_PID, PG_PID, VIDEO_PID};
use crate::py::{byte, u16_be, u32_be};

/// A sound track as the playlists and clip information declare it:
/// (coding, channels, ISO 639-2 language[, rate]).
#[derive(Clone, Debug, PartialEq)]
pub struct Track {
    pub coding: i64,
    pub channels: i64,
    pub lang: String,
    pub rate: Option<i64>,
}

/// str.encode("ascii"), or the UnicodeEncodeError Python raises (naming
/// the run of characters it cannot encode).
pub fn ascii(s: &str) -> Result<Vec<u8>> {
    let chars: Vec<char> = s.chars().collect();
    if let Some(k) = chars.iter().position(|c| !c.is_ascii()) {
        let j = k + chars[k..].iter().take_while(|c| !c.is_ascii()).count();
        let msg = if j == k + 1 {
            let shown = match chars[k] as u32 {
                u if u < 0x100 => format!("\\x{u:02x}"),
                u if u < 0x10000 => format!("\\u{u:04x}"),
                u => format!("\\U{u:08x}"),
            };
            format!("'ascii' codec can't encode character '{shown}' in position {k}: ordinal not in range(128)")
        } else {
            format!("'ascii' codec can't encode characters in position {k}-{}: ordinal not in range(128)", j - 1)
        };
        return uncaught("UnicodeEncodeError", msg);
    }
    Ok(s.as_bytes().to_vec())
}

pub fn video_attr(video_format: i64, frame_rate: i64, video: &VideoStream) -> Result<Vec<u8>> {
    Ok(vec![video.coding as u8, byte(video_format << 4 | frame_rate)?, video.colours(), 0, 0])
}

pub fn audio_attr(t: &Track) -> Result<Vec<u8>> {
    let fmt = if t.channels > 2 { 6 } else { 3 };
    let mut out = vec![byte(t.coding)?, byte(fmt << 4 | rate_code(t.coding, t.rate.unwrap_or(48000))?)?];
    out.extend(ascii(&t.lang)?);
    Ok(out)
}

pub fn pg_attr(lang: &str, coding: i64) -> Result<Vec<u8>> {
    let mut out = vec![byte(coding)?];
    out.extend(ascii(lang)?);
    out.push(0);
    Ok(out)
}

/// A play item's still mode: none (0), the last picture held (2), or held
/// for s seconds (1, s).
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Still {
    Mode(i64),
    Timed(i64, i64),
}

/// A play item: (clip name, in, out, video_format, frame_rate, audio, pg,
/// ig, still, uo, angles, video), times in 45 kHz.
#[derive(Clone, Debug, PartialEq)]
pub struct Item {
    pub clip: String,
    pub in_time: i64,
    pub out_time: i64,
    pub video_format: i64,
    pub frame_rate: i64,
    pub audio: Vec<Track>,
    pub pg: Vec<String>,
    pub ig: bool,
    pub still: Still,
    pub uo: u64,
    /// clip names of angles 2, 3 ... (empty: one angle)
    pub angles: Vec<String>,
    /// the clip's coding and colours
    pub video: VideoStream,
}

/// playlist.MULTI_ANGLE: is_multi_angle in the 16 bits whose low 4 are
/// connection_condition (observed with libbluray).
pub const MULTI_ANGLE: i64 = 0x0010;

/// playlist.angle_block: number_of_angles, 8 bits written 0 (not seamless),
/// then each angle's clip name, "M2TS" and ref_to_STC_id 0.
pub fn angle_block(angles: &[String]) -> Result<Vec<u8>> {
    let mut out = vec![byte(1 + angles.len() as i64)?, 0];
    for name in angles {
        out.extend(ascii(name)?);
        out.extend_from_slice(b"M2TS");
        out.push(0);
    }
    Ok(out)
}

fn stream_entry(out: &mut Vec<u8>, pid: i64, attr: Vec<u8>) -> Result<()> {
    let mut entry = vec![1u8];
    entry.extend_from_slice(&u16_be(pid)?);
    entry.extend_from_slice(&[0; 6]);
    out.push(byte(entry.len() as i64)?);
    out.extend(entry);
    out.push(5);
    out.extend(attr);
    Ok(())
}

/// playlist.mpls: the items played one after the other, chapter marks
/// (item index, time), the whole playlist's UO mask, and the version of the
/// disc's files.
pub fn mpls(items: &[Item], marks: &[(i64, i64)], uo: u64, version: &[u8]) -> Result<Vec<u8>> {
    // (the last 16 bits: 0x0800 is sdr_conversion_notification_flag by
    // bluray.h's name; no public description says when it is set: 0)
    let mut app = u32_be(14)?.to_vec();
    app.extend_from_slice(&[0, 1]);
    app.extend_from_slice(&u16_be(0)?);
    app.extend_from_slice(&uo.to_be_bytes());
    app.extend_from_slice(&u16_be(0)?);
    let mut body = Vec::new();
    for it in items {
        let mut stn = u16_be(0)?.to_vec();
        stn.extend_from_slice(&[1, byte(it.audio.len() as i64)?, byte(it.pg.len() as i64)?, it.ig as u8, 0, 0, 0, 0]);
        stn.extend_from_slice(&[0; 4]);
        stream_entry(&mut stn, VIDEO_PID, video_attr(it.video_format, it.frame_rate, &it.video)?)?;
        for (k, tr) in it.audio.iter().enumerate() {
            stream_entry(&mut stn, AUDIO_PID + k as i64, audio_attr(tr)?)?;
        }
        for (k, lang) in it.pg.iter().enumerate() {
            stream_entry(&mut stn, PG_PID + k as i64, pg_attr(lang, CODING_PG)?)?;
        }
        if it.ig {
            stream_entry(&mut stn, IG_PID, pg_attr("und", CODING_IG)?)?;
        }
        let (still_mode, still_time) = match it.still {
            Still::Mode(m) => (m, 0),
            Still::Timed(m, t) => (m, t),
        };
        // connection_condition 1: the clips are not seamless; STC id 0
        let mut item = ascii(&it.clip)?;
        item.extend_from_slice(b"M2TS");
        item.extend_from_slice(&u16_be(1 | if it.angles.is_empty() { 0 } else { MULTI_ANGLE })?);
        item.push(0);
        item.extend_from_slice(&u32_be(it.in_time)?);
        item.extend_from_slice(&u32_be(it.out_time)?);
        item.extend_from_slice(&it.uo.to_be_bytes());
        item.push(0);
        item.push(crate::py::u8_of(still_mode)?);
        item.extend_from_slice(&u16_be(still_time)?);
        if !it.angles.is_empty() {
            item.extend(angle_block(&it.angles)?);
        }
        item.extend_from_slice(&u16_be(stn.len() as i64)?);
        item.extend(stn);
        body.extend_from_slice(&u16_be(item.len() as i64)?);
        body.extend(item);
    }
    let mut playlist = u16_be(0)?.to_vec();
    playlist.extend_from_slice(&u16_be(items.len() as i64)?);
    playlist.extend_from_slice(&u16_be(0)?);
    playlist.extend(body);
    let mut pl = u32_be(playlist.len() as i64)?.to_vec();
    pl.extend(playlist);
    let mut mark = u16_be(marks.len() as i64)?.to_vec();
    for &(r, t) in marks {
        mark.extend_from_slice(&[0, 1]);
        mark.extend_from_slice(&u16_be(r)?);
        mark.extend_from_slice(&u32_be(t)?);
        mark.extend_from_slice(&u16_be(0xFFFF)?);
        mark.extend_from_slice(&u32_be(0)?);
    }
    let mut mk = u32_be(mark.len() as i64)?.to_vec();
    mk.extend(mark);
    let list_pos = 40 + app.len() as i64;
    let mark_pos = list_pos + pl.len() as i64;
    let mut out = b"MPLS".to_vec();
    out.extend_from_slice(version);
    out.extend_from_slice(&u32_be(list_pos)?);
    out.extend_from_slice(&u32_be(mark_pos)?);
    out.extend_from_slice(&u32_be(0)?);
    out.extend_from_slice(&[0; 20]);
    out.extend(app);
    out.extend(pl);
    out.extend(mk);
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::formats::{H264, VERSION};

    fn item(angles: &[&str]) -> Item {
        Item {
            clip: "00001".into(), in_time: 45000, out_time: 180000, video_format: 6, frame_rate: 1,
            audio: vec![Track { coding: 0x81, channels: 2, lang: "eng".into(), rate: None }], pg: vec![], ig: false,
            still: Still::Mode(0), uo: 0, angles: angles.iter().map(|s| s.to_string()).collect(),
            video: H264,
        }
    }

    #[test]
    fn an_angle_block_after_the_still_time() {
        let one = mpls(&[item(&[])], &[], 0, VERSION).unwrap();
        let three = mpls(&[item(&["00002", "00003"])], &[], 0, VERSION).unwrap();
        assert_eq!(three.len(), one.len() + 2 + 2 * 10);
        // the item starts after the playlist's 10 bytes (length, reserved,
        // counts) and its own 2-byte length
        let p = u32::from_be_bytes(three[8..12].try_into().unwrap()) as usize + 10 + 2;
        assert_eq!(&three[p..p + 9], b"00001M2TS");
        assert_eq!(&three[p + 9..p + 11], &[0x00, 0x11]); // is_multi_angle, connection_condition 1
        assert_eq!(&three[p + 32..p + 34], &[3, 0]); // number_of_angles, not seamless
        assert_eq!(&three[p + 34..p + 54], b"00002M2TS\x0000003M2TS\x00");
        assert_eq!(&one[p + 9..p + 11], &[0x00, 0x01]);
    }
}
