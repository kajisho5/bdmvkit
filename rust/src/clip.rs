//! Clip information (.clpi): a clip's streams, time span and entry-point
//! map, written, and read back for a clip that is used again
//! (bdmvkit/clip.py).

use crate::errors::{bdmv, uncaught, Result};
use crate::formats::{VideoStream, AUDIO_PID, CODING_IG, H264, IG_PID, PG_PID, PMT_PID, TS_RATE, VERSION, VIDEO_CODINGS,
                     VIDEO_PID};
use crate::m2ts::ClipScan;
use crate::playlist::{audio_attr, pg_attr, StreamEntry, Track};
use crate::py::{byte, u16_be, u32_be};

/// clip.ep_map: a coarse entry whenever the upper PTS or packet-number
/// bits change, a fine entry per key frame.
pub fn ep_map(entries: &[(i64, i64, i64)]) -> Result<Vec<u8>> {
    // I_end_position_offset: how many bytes the key picture takes, in steps
    let limits = [131072, 262144, 393216, 589824, 917504, 1310720];
    let coded: Vec<(i64, i64, i64)> = entries.iter()
        .map(|&(pts, spn, size)| (pts, spn, limits.iter().position(|&lim| size < lim).map_or(7, |k| k as i64 + 1)))
        .collect();
    ep_table(&coded)
}

/// clip._ep_map: ep_map from (pts, spn, the 4 bits before them in a fine
/// entry).
pub(crate) fn ep_table(entries: &[(i64, i64, i64)]) -> Result<Vec<u8>> {
    let mut coarse: Vec<(i64, i64, i64)> = Vec::new();
    let mut fine: Vec<i64> = Vec::new();
    let mut last = None;
    for (i, &(pts, spn, code)) in entries.iter().enumerate() {
        let key = (pts >> 19, spn & 0xFFFE_0000);
        if Some(key) != last {
            coarse.push((i as i64, pts >> 19 & 0x3FFF, spn));
            last = Some(key);
        }
        fine.push(code << 28 | (pts >> 9 & 0x7FF) << 17 | spn & 0x1FFFF);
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

pub(crate) fn with_len(part: Vec<u8>) -> Result<Vec<u8>> {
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
    let seq = sequence(scan.pcr_pid, start, end)?;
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
    file(stream.version, info, seq, prog, ep_map(&scan.entries)?)
}

/// SequenceInfo() of one unbroken arrival and system time sequence.
pub(crate) fn sequence(pcr_pid: i64, start: i64, end: i64) -> Result<Vec<u8>> {
    let mut seq = vec![0u8, 1];
    seq.extend_from_slice(&u32_be(0)?);
    seq.extend_from_slice(&[1, 0]);
    seq.extend_from_slice(&u16_be(pcr_pid)?);
    seq.extend_from_slice(&u32_be(0)?);
    seq.extend_from_slice(&u32_be(start)?);
    seq.extend_from_slice(&u32_be(end)?);
    with_len(seq)
}

pub(crate) fn file(version: &[u8], info: Vec<u8>, seq: Vec<u8>, prog: Vec<u8>, ep: Vec<u8>) -> Result<Vec<u8>> {
    let mut cpi = u16_be(1)?.to_vec(); // 12 reserved bits, CPI_type 1 (EP map)
    cpi.extend(ep);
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
    out.extend_from_slice(version);
    for &o in &offsets[1..] {
        out.extend_from_slice(&u32_be(o)?);
    }
    out.extend_from_slice(&u32_be(0)?);
    out.extend_from_slice(&[0; 12]);
    out.extend(body);
    Ok(out)
}

/// clip.ClipInfo: what read_clpi reads from a clip's information.
#[derive(Clone, Debug, PartialEq)]
pub struct ClipInfo {
    /// b"0200"; b"0300" on a disc of 2160 lines
    pub version: Vec<u8>,
    /// bytes/s
    pub ts_rate: i64,
    /// 192-byte source packets
    pub packets: i64,
    /// how many arrival time, system time and program sequences it has
    pub sequences: (i64, i64, i64),
    pub pcr_pid: i64,
    pub pmt_pid: i64,
    /// 45 kHz: where its pictures start (presentation_start_time) ...
    pub start: i64,
    /// ... and end
    pub end: i64,
    /// every stream, as a playlist would list it
    pub streams: Vec<StreamEntry>,
    /// (pts, spn, code) of the key frames: the time in 90 kHz without its low
    /// 9 bits, the packet, and 4 bits (I_end_position_offset and a flag)
    pub entries: Vec<(i64, i64, i64)>,
    /// the first 4 bytes of ClipInfo(): clip_stream_type, application_type
    pub kind: Vec<u8>,
    /// TS_type_info_block(), with its length
    pub ts_type: Vec<u8>,
    /// ProgramInfo(), with its length
    pub program: Vec<u8>,
}

/// The bytes of a part of the file, read one field after another.
struct Part<'a> {
    data: &'a [u8],
    name: &'static str,
    at: usize,
}

impl<'a> Part<'a> {
    fn take(&mut self, n: i64) -> Result<&'a [u8]> {
        if self.at as i64 + n > self.data.len() as i64 {
            return bdmv(format!("the clip information is damaged: its {} ends too early", self.name));
        }
        self.at += n as usize;
        Ok(&self.data[self.at - n as usize..self.at])
    }

    fn int(&mut self, n: i64) -> Result<i64> {
        Ok(self.take(n)?.iter().fold(0, |v, b| v << 8 | *b as i64))
    }

    /// The part at byte `at` of a file: 4 bytes that say its length, then as many.
    fn of(data: &'a [u8], at: i64, name: &'static str) -> Result<Part<'a>> {
        let mut p = Part { data, name, at: at.min(data.len() as i64) as usize };
        let n = p.int(4)?;
        Ok(Part { data: p.take(n)?, name, at: 0 })
    }
}

/// clip.read_clpi: a clip's information read back; an error for a file that
/// is no clip information or is damaged, and for one without a map of its
/// video's key frames.
pub fn read_clpi(data: &[u8]) -> Result<ClipInfo> {
    if data.len() < 40 || &data[..4] != b"HDMV" || !data[4..8].iter().all(|c| c.is_ascii_digit()) {
        return bdmv("this is not the clip information (.clpi) of a Blu-ray clip");
    }
    let start = |k: usize| u32::from_be_bytes([data[k], data[k + 1], data[k + 2], data[k + 3]]) as i64;
    let mut info = Part::of(data, 40, "clip description")?;
    let kind = info.take(4)?.to_vec();
    info.take(4)?; // (is_ATC_delta: joins with other clips)
    let (ts_rate, packets) = (info.int(4)?, info.int(4)?);
    info.take(128)?;
    let n = info.int(2)?;
    let mut ts_type = u16_be(n)?.to_vec();
    ts_type.extend_from_slice(info.take(n)?);
    let mut seq = Part::of(data, start(8), "table of time sequences")?;
    seq.take(1)?;
    let (arrival, mut system, mut first) = (seq.int(1)?, 0, None);
    for _ in 0..arrival {
        seq.take(4)?;
        let n = seq.int(1)?;
        seq.take(1)?;
        system += n;
        for _ in 0..n {
            let pcr_pid = seq.int(2)?;
            seq.take(4)?;
            let span = (pcr_pid, seq.int(4)?, seq.int(4)?);
            first = first.or(Some(span));
        }
    }
    let Some((pcr_pid, first_time, end)) = first else {
        return bdmv("the clip information names no time sequence");
    };
    let mut prog = Part::of(data, start(12), "table of streams")?;
    prog.take(1)?;
    let (programs, mut pmt_pid, mut streams) = (prog.int(1)?, 0, Vec::new());
    for k in 0..programs {
        prog.take(4)?;
        let (pid, n) = (prog.int(2)?, prog.int(1)?);
        prog.take(1)?;
        for _ in 0..n {
            let stream = prog.int(2)?;
            let n = prog.int(1)?;
            let mut c = prog.take(n)?.to_vec();
            c.extend_from_slice(&[0; 5]);
            if k == 0 {
                // (a video's third byte here, its aspect ratio, is in no playlist)
                let attributes = if VIDEO_CODINGS.contains(&(c[0] as i64)) {
                    vec![c[0], c[1], c[3], c[4], 0]
                } else {
                    c[..5].to_vec()
                };
                streams.push(StreamEntry { pid: stream, attributes });
            }
        }
        if pmt_pid == 0 {
            pmt_pid = pid;
        }
    }
    let cpi = Part::of(data, start(16), "map of key frames")?;
    let entries = if cpi.data.len() > 2 { read_ep(&cpi.data[2..], packets)? } else { vec![] };
    if entries.is_empty() {
        return bdmv("the clip information has no map of its video's key frames");
    }
    if ts_rate == 0 {
        return bdmv("the clip information gives a transport rate of 0");
    }
    Ok(ClipInfo {
        version: data[4..8].to_vec(), ts_rate, packets, sequences: (arrival, system, programs), pcr_pid, pmt_pid,
        start: first_time, end, streams, entries, kind, ts_type, program: with_len(prog.data.to_vec())?,
    })
}

/// The key frames of EP_map() `data`, of the stream VIDEO_PID, or none.
fn read_ep(data: &[u8], packets: i64) -> Result<Vec<(i64, i64, i64)>> {
    let mut ep = Part { data, name: "map of key frames", at: 0 };
    ep.take(1)?;
    let mut found = None;
    for _ in 0..ep.int(1)? {
        let (pid, counts, start) = (ep.int(2)?, ep.int(6)?, ep.int(4)?);
        if pid == VIDEO_PID && counts >> 34 & 0xF == 1 {
            found = Some((start, counts >> 18 & 0xFFFF, counts & 0x3FFFF));
        }
    }
    let Some((at, n_coarse, n_fine)) = found else { return Ok(vec![]) };
    ep.at = at.min(data.len() as i64) as usize;
    let fine_at = at + ep.int(4)?;
    let mut coarse = Vec::new();
    for _ in 0..n_coarse {
        coarse.push((ep.int(4)?, ep.int(4)?));
    }
    ep.at = fine_at.min(data.len() as i64) as usize;
    let mut fine = Vec::new();
    for _ in 0..n_fine {
        fine.push(ep.int(4)?);
    }
    const ORDER: &str = "the clip information is damaged: its map of key frames is out of order";
    let starts = match coarse.first() {
        Some(c) => !fine.is_empty() && c.0 >> 14 == 0,
        None => fine.is_empty(),
    };
    if !starts || coarse.windows(2).any(|w| w[0].0 >> 14 >= w[1].0 >> 14) {
        return bdmv(ORDER);
    }
    let mut out: Vec<(i64, i64, i64)> = Vec::new();
    let mut k = 0;
    for (i, v) in fine.into_iter().enumerate() {
        if k + 1 < coarse.len() && i as i64 == coarse[k + 1].0 >> 14 {
            k += 1;
        }
        // (bit 19 of a time is in both; the fine entry's counts)
        let pts = (coarse[k].0 & 0x3FFE) << 19 | (v >> 17 & 0x7FF) << 9;
        let spn = coarse[k].1 & 0xFFFE_0000 | v & 0x1FFFF;
        if spn >= packets || out.last().is_some_and(|l| pts <= l.0 || spn <= l.1) {
            return bdmv(ORDER);
        }
        out.push((pts, spn, v >> 28));
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn read_back() {
        // over the places where the times' and the packets' upper bits change
        let entries: Vec<(i64, i64, i64)> = (0..400).map(|k| (900 + 45045 * k, 7 + 30011 * k, 100_000 * (k % 15))).collect();
        let scan = ClipScan { packets: 400 * 30011, first_pts: 900, end_pts: 900 + 45045 * 400, entries: entries.clone(),
                              pcr_pid: 0x1011 };
        let audio = [Track { coding: 0x81, channels: 6, lang: "eng".into(), rate: None }];
        let data = clpi(&scan, 4, 4, &audio, &["jpn".into()], false, &Stream::default()).unwrap();
        let info = read_clpi(&data).unwrap();
        assert_eq!(info.entries.iter().map(|e| (e.0, e.1)).collect::<Vec<_>>(),
                   entries.iter().map(|e| (e.0 >> 9 << 9, e.1)).collect::<Vec<_>>());
        assert_eq!((info.start, info.packets, info.pmt_pid), (450, 400 * 30011, PMT_PID));
        assert_eq!(info.streams.iter().map(|s| (s.pid, s.kind(), s.lang())).collect::<Vec<_>>(),
                   [(0x1011, Some("video"), &b""[..]), (0x1100, Some("audio"), b"eng"), (0x1200, Some("pg"), b"jpn")]);
        for k in 0..data.len().min(2000) {
            assert!(read_clpi(&data[..k]).is_err(), "{k}");
            let mut bad = data.clone();
            bad[k] ^= 0xFF;
            let _ = read_clpi(&bad); // (read or refused, and never a panic)
        }
    }
}
