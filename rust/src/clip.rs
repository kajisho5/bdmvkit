//! Clip information (.clpi): a clip's streams, time span and entry-point
//! map (bdmvkit/clip.py).

use crate::errors::{uncaught, Result};
use crate::formats::{VideoStream, AUDIO_PID, CODING_IG, H264, IG_PID, PG_PID, PMT_PID, TS_RATE, VERSION, VIDEO_PID};
use crate::m2ts::ClipScan;
use crate::playlist::{audio_attr, pg_attr, Track};
use crate::py::{byte, u16_be, u32_be};

/// clip.ep_map: a coarse entry whenever the upper PTS or packet-number
/// bits change, a fine entry per key frame.
pub fn ep_map(entries: &[(i64, i64, i64)]) -> Result<Vec<u8>> {
    let mut coarse: Vec<(i64, i64, i64)> = Vec::new();
    let mut fine: Vec<i64> = Vec::new();
    let mut last = None;
    for (i, &(pts, spn, size)) in entries.iter().enumerate() {
        let key = (pts >> 19, spn & 0xFFFE_0000);
        if Some(key) != last {
            coarse.push((i as i64, pts >> 19 & 0x3FFF, spn));
            last = Some(key);
        }
        // I_end_position_offset: how many bytes the key picture takes, in steps
        let limits = [131072, 262144, 393216, 589824, 917504, 1310720];
        let end = limits.iter().position(|&lim| size < lim).map_or(7, |k| k as i64 + 1);
        fine.push(end << 28 | (pts >> 9 & 0x7FF) << 17 | spn & 0x1FFFF);
    }
    let mut table = Vec::new();
    for &(r, cpts, cspn) in &coarse {
        table.extend_from_slice(&u32_be(r << 14 | cpts)?);
        table.extend_from_slice(&u32_be(cspn)?);
    }
    let mut one = u32_be(4 + table.len() as i64)?.to_vec();
    one.extend(table);
    for &v in &fine {
        one.extend_from_slice(&u32_be(v)?);
    }
    let counts: i64 = 1 << 34 | (coarse.len() as i64) << 18 | fine.len() as i64;
    if counts >= 1 << 48 {
        return uncaught("OverflowError", "int too big to convert");
    }
    let head_len = 2 + 2 + 6 + 4;
    let mut head = vec![0u8, 1];
    head.extend_from_slice(&u16_be(VIDEO_PID)?);
    head.extend_from_slice(&counts.to_be_bytes()[2..]);
    head.extend_from_slice(&u32_be(head_len)?);
    head.extend(one);
    Ok(head)
}

fn pad(mut data: Vec<u8>, n: usize) -> Vec<u8> {
    let extra = (n - data.len() % n) % n;
    data.extend(std::iter::repeat(0).take(extra));
    data
}

fn with_len(part: Vec<u8>) -> Result<Vec<u8>> {
    let mut out = u32_be(part.len() as i64)?.to_vec();
    out.extend(part);
    Ok(out)
}

/// What clip.clpi's last arguments say of a clip: its video stream, its
/// transport rate (bytes/s) and the version of the disc's files.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Stream {
    pub video: VideoStream,
    pub ts_rate: i64,
    pub version: &'static [u8],
}

impl Default for Stream {
    fn default() -> Self {
        Stream { video: H264, ts_rate: TS_RATE, version: VERSION }
    }
}

/// clip.clpi: clip information of one .m2ts.
pub fn clpi(scan: &ClipScan, video_format: i64, frame_rate: i64, audio: &[Track], pg: &[String], ig: bool,
            stream: &Stream) -> Result<Vec<u8>> {
    // (Clip_stream_type, application_type and the TS type "HDMV" as in
    // version 0200: no public description says that 0300 has others)
    let mut ts_type = vec![0x80u8];
    ts_type.extend_from_slice(b"HDMV");
    ts_type.extend_from_slice(&[0; 25]);
    let mut info = u16_be(0)?.to_vec();
    info.extend_from_slice(&[1, 1]);
    info.extend_from_slice(&u32_be(0)?);
    info.extend_from_slice(&u32_be(stream.ts_rate)?);
    info.extend_from_slice(&u32_be(scan.packets)?);
    info.extend_from_slice(&[0; 128]);
    info.extend_from_slice(&u16_be(ts_type.len() as i64)?);
    info.extend(ts_type);
    let info = with_len(info)?;
    let (start, end) = (scan.first_pts.div_euclid(2), scan.end_pts.div_euclid(2));
    let mut seq = vec![0u8, 1];
    seq.extend_from_slice(&u32_be(0)?);
    seq.extend_from_slice(&[1, 0]);
    seq.extend_from_slice(&u16_be(scan.pcr_pid)?);
    seq.extend_from_slice(&u32_be(0)?);
    seq.extend_from_slice(&u32_be(start)?);
    seq.extend_from_slice(&u32_be(end)?);
    let seq = with_len(seq)?;
    let isrc = [b'0'; 12];
    let mut streams = u16_be(VIDEO_PID)?.to_vec();
    let mut coding = vec![stream.video.coding as u8, byte(video_format << 4 | frame_rate)?, 3 << 4,
                          stream.video.colours(), 0];
    coding.extend_from_slice(&isrc);
    coding.extend_from_slice(&[0; 4]);
    streams.push(byte(coding.len() as i64)?);
    streams.extend(coding);
    let mut entry = |pid: i64, attr: Vec<u8>| -> Result<()> {
        let mut coding = attr;
        coding.extend_from_slice(&isrc);
        coding.extend_from_slice(&[0; 4]);
        streams.extend_from_slice(&u16_be(pid)?);
        streams.push(crate::py::u8_of(coding.len() as i64)?);
        streams.extend(coding);
        Ok(())
    };
    for (k, tr) in audio.iter().enumerate() {
        entry(AUDIO_PID + k as i64, audio_attr(tr)?)?;
    }
    for (k, lang) in pg.iter().enumerate() {
        entry(PG_PID + k as i64, pg_attr(lang, crate::formats::CODING_PG)?)?;
    }
    if ig {
        entry(IG_PID, pg_attr("und", CODING_IG)?)?;
    }
    let mut prog = vec![0u8, 1];
    prog.extend_from_slice(&u32_be(0)?);
    prog.extend_from_slice(&u16_be(PMT_PID)?);
    prog.push(crate::py::u8_of(1 + audio.len() as i64 + pg.len() as i64 + ig as i64)?);
    prog.push(0);
    prog.extend(streams);
    let prog = with_len(prog)?;
    let mut cpi = u16_be(1)?.to_vec(); // 12 reserved bits, CPI_type 1 (EP map)
    cpi.extend(ep_map(&scan.entries)?);
    let cpi = with_len(cpi)?;
    let parts = [info, seq, prog, cpi, u32_be(0)?.to_vec()]; // (the last one: no clip marks)
    let mut pos = 40i64;
    let mut offsets = Vec::new();
    let mut body = Vec::new();
    for part in parts {
        offsets.push(pos);
        let part = pad(part, 4);
        pos += part.len() as i64;
        body.extend(part);
    }
    let mut out = b"HDMV".to_vec();
    out.extend_from_slice(stream.version);
    for &o in &offsets[1..] {
        out.extend_from_slice(&u32_be(o)?);
    }
    out.extend_from_slice(&u32_be(0)?);
    out.extend_from_slice(&[0; 12]);
    out.extend(body);
    Ok(out)
}
