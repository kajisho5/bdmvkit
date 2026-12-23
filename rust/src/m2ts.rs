//! Reading a BDAV transport stream (.m2ts) back: where its key frames are
//! and the span of its pictures, for the clip information and chapter
//! marks; the streams its program map table names, and retyping them in
//! place (bdmvkit/m2ts.py).

use std::fs::OpenOptions;
use std::io::{Read, Seek, SeekFrom, Write};

use crate::errors::{bdmv, index_error, open, os_error, read_up_to, uncaught, Result};
use crate::formats::{NULL_PID, UNIT_PACKETS};

pub const VIDEO_PID: i64 = 0x1011;
pub const PMT_PID: i64 = 0x0100;

/// The packets scan_m2ts reads at a time (as the Python code does: the
/// length check is made on each piece).
const SCAN_CHUNK: usize = 192 * 8192;

/// A PTS is 33 bits of a 90 kHz clock.
pub const PTS_WRAP: i64 = 1 << 33;

#[derive(Clone, Debug, PartialEq)]
pub struct ClipScan {
    /// 192-byte source packets
    pub packets: i64,
    /// 90 kHz, first picture shown
    pub first_pts: i64,
    /// 90 kHz, end of the last picture
    pub end_pts: i64,
    pub pcr_pid: i64,
    /// (pts, spn, size in bytes) of the key frames, in order
    pub entries: Vec<(i64, i64, i64)>,
}

pub(crate) fn pts_at(b: &[u8], i: usize) -> i64 {
    ((b[i] as i64 >> 1) & 7) << 30
        | (b[i + 1] as i64) << 22
        | (b[i + 2] as i64 >> 1) << 15
        | (b[i + 3] as i64) << 7
        | b[i + 4] as i64 >> 1
}

/// The smallest, the second smallest and the largest of the picture times
/// (what scan_m2ts takes from them sorted).
#[derive(Default)]
struct Span {
    n: usize,
    lo: i64,
    lo2: i64,
    hi: i64,
}

impl Span {
    fn add(&mut self, x: i64) {
        if self.n == 0 {
            self.lo = x;
            self.hi = x;
        } else {
            if x < self.lo {
                self.lo2 = self.lo;
                self.lo = x;
            } else if self.n == 1 || x < self.lo2 {
                self.lo2 = x;
            }
            if x > self.hi {
                self.hi = x;
            }
        }
        self.n += 1;
    }
}

/// m2ts.scan_m2ts: where the key frames of a .m2ts are (for the entry-point
/// map) and the span of its pictures. Every picture is one PES packet
/// (ffmpeg); key frames carry the random-access flag.
pub fn scan_m2ts(path: &str, video_pid: i64) -> Result<ClipScan> {
    let mut f = open(path)?;
    // (pts, spn, size or -1 while it is not known)
    let mut entries: Vec<(i64, i64, i64)> = Vec::new();
    let mut span = Span::default();
    let mut pcr_pid: Option<i64> = None;
    let mut spn: i64 = 0;
    let mut buf = Vec::with_capacity(SCAN_CHUNK);
    loop {
        read_up_to(&mut f, &mut buf, SCAN_CHUNK, path)?;
        if buf.is_empty() {
            break;
        }
        if buf.len() % 192 != 0 {
            return bdmv(format!("{path} is not a BDAV stream (length is not 192 \u{d7} n)"));
        }
        for (k, pkt) in buf.chunks_exact(192).enumerate() {
            let b1 = pkt[5];
            if b1 & 0x40 == 0 {
                continue;
            }
            if pkt[4] != 0x47 {
                return bdmv(format!("{path}: lost sync at packet {}", spn + k as i64));
            }
            let pid = ((b1 & 0x1F) as i64) << 8 | pkt[6] as i64;
            if pid != video_pid {
                continue;
            }
            let afc = pkt[7] >> 4 & 3;
            let mut q = 8usize;
            let mut rai = false;
            if afc & 2 != 0 {
                let alen = pkt[q] as usize;
                if alen != 0 {
                    rai = pkt[q + 1] & 0x40 != 0;
                    if pkt[q + 1] & 0x10 != 0 {
                        pcr_pid = Some(pid);
                    }
                }
                q += 1 + alen;
            }
            // (a PES header must start in this packet with its PTS: 14 bytes)
            if afc & 1 == 0 || q + 14 > 192 || pkt[q..q + 3] != [0, 0, 1] || pkt[q + 7] & 0x80 == 0 {
                continue;
            }
            let pts = pts_at(pkt, q + 9);
            let n = spn + k as i64;
            if let Some(last) = entries.last_mut() {
                if last.2 < 0 {
                    last.2 = (n - last.1) * 192;
                }
            }
            span.add(pts);
            if rai {
                entries.push((pts, n, -1));
            }
        }
        spn += (buf.len() / 192) as i64;
    }
    if span.n == 0 || entries.is_empty() {
        return bdmv(format!("{path}: no pictures with key frames found"));
    }
    if let Some(last) = entries.last_mut() {
        if last.2 < 0 {
            last.2 = (spn - last.1) * 192;
        }
    }
    let step = if span.n > 1 { span.lo2 - span.lo } else { 3003 };
    if span.hi - span.lo >= PTS_WRAP / 2 || span.hi + step >= PTS_WRAP {
        // (the times went past 2^33 and started again from 0 within the clip)
        return bdmv(format!("{path}: its picture times wrap around the 90 kHz clock (2^33); \
                             the clip information cannot hold them"));
    }
    Ok(ClipScan {
        packets: spn,
        first_pts: span.lo,
        end_pts: span.hi + step,
        // (`pcr_pid or video_pid`: the PCR is looked for on the video PID only)
        pcr_pid: match pcr_pid {
            Some(p) if p != 0 => p,
            _ => video_pid,
        },
        entries,
    })
}

/// m2ts.null_packets: `n` source packets with nothing in them (PID 0x1FFF),
/// each arriving one packet's time (at `ts_rate` bytes/s, on the 27 MHz
/// clock; 30 bits) after the one before, the first after a packet that arrived at
/// `arrival`.
pub fn null_packets(n: i64, arrival: i64, ts_rate: i64) -> Vec<u8> {
    let step = (188 * 27_000_000 + ts_rate - 1) / ts_rate; // (rounded up: never faster than the rate)
    let mut out = Vec::with_capacity(192 * n as usize);
    for k in 1..=n {
        out.extend_from_slice(&(((arrival + k * step) & 0x3FFF_FFFF) as u32).to_be_bytes());
        out.extend_from_slice(&[0x47, (NULL_PID >> 8) as u8, (NULL_PID & 0xFF) as u8, 0x10]);
        out.resize(out.len() + 184, 0xFF);
    }
    out
}

/// m2ts.missing_packets: how many source packets a clip of `packets` lacks
/// for its last aligned unit to be whole.
pub fn missing_packets(packets: i64) -> i64 {
    (-packets).rem_euclid(UNIT_PACKETS)
}

/// m2ts.fill_last_unit: fill the last aligned unit of a clip with null
/// packets, in place, and return how many it took (written at the place the
/// file ended, not appended: two writers of one file leave the same bytes).
/// `ts_rate`: the clip's transport rate, bytes/s.
pub fn fill_last_unit(path: &str, ts_rate: i64) -> Result<i64> {
    let size = std::fs::metadata(path).map_err(|e| os_error(&e, path))?.len();
    let n = if size % 192 != 0 { 0 } else { missing_packets((size / 192) as i64) };
    if n > 0 {
        let mut f = OpenOptions::new().read(true).write(true).open(path).map_err(|e| os_error(&e, path))?;
        let mut stamp = [0u8; 4];
        f.seek(SeekFrom::Start(size - 192)).map_err(|e| os_error(&e, path))?;
        f.read_exact(&mut stamp).map_err(|e| os_error(&e, path))?;
        f.seek(SeekFrom::Start(size)).map_err(|e| os_error(&e, path))?;
        f.write_all(&null_packets(n, (u32::from_be_bytes(stamp) & 0x3FFF_FFFF) as i64, ts_rate))
            .map_err(|e| os_error(&e, path))?;
    }
    Ok(n)
}

/// A program map table section: its bytes and the file offset of each.
pub struct Section {
    pub data: Vec<u8>,
    pub pos: Vec<u64>,
}

/// m2ts._pmt_sections, fed one (file offset, 192-byte source packet) at a
/// time, in file order. A section longer than one packet's payload goes on
/// in the next packets of its PID.
struct Sections {
    pmt_pid: i64,
    buf: Option<(Vec<u8>, Vec<u64>)>,
}

impl Sections {
    fn new(pmt_pid: i64) -> Sections {
        Sections { pmt_pid, buf: None }
    }

    fn feed(&mut self, off: u64, pkt: &[u8]) -> Result<Option<Section>> {
        let p = 4;
        if ((pkt[p + 1] & 0x1F) as i64) << 8 | pkt[p + 2] as i64 != self.pmt_pid || pkt[p + 3] & 0x10 == 0 {
            return Ok(None);
        }
        let mut q = p + 4;
        if pkt[p + 3] & 0x20 != 0 {
            q += 1 + pkt[q] as usize;
        }
        if pkt[p + 1] & 0x40 != 0 {
            let Some(&ptr) = pkt.get(q) else { return index_error() };
            q += 1 + ptr as usize; // pointer field
            self.buf = Some((Vec::new(), Vec::new()));
        } else if self.buf.is_none() {
            return Ok(None);
        }
        let (buf, pos) = self.buf.as_mut().unwrap();
        if q < 192 {
            buf.extend_from_slice(&pkt[q..192]);
            pos.extend((off + q as u64)..(off + 192));
        }
        if buf.len() >= 3 {
            let n = 3 + (((buf[1] & 0x0F) as usize) << 8 | buf[2] as usize);
            if buf.len() >= n {
                let (mut buf, mut pos) = self.buf.take().unwrap();
                if buf[0] == 2 {
                    buf.truncate(n);
                    pos.truncate(n);
                    return Ok(Some(Section { data: buf, pos }));
                }
            }
        }
        Ok(None)
    }
}

/// m2ts._streams: (offset in the section of the stream type, PID) of a PMT
/// section's elementary streams.
pub fn streams(section: &[u8]) -> Result<Vec<(usize, i64)>> {
    if section.len() < 12 {
        return index_error();
    }
    let end = section.len() as i64 - 4;
    let mut e = 12 + (((section[10] & 0x0F) as usize) << 8 | section[11] as usize);
    let mut out = Vec::new();
    while e as i64 + 5 <= end {
        out.push((e, ((section[e + 1] & 0x1F) as i64) << 8 | section[e + 2] as i64));
        e += 5 + (((section[e + 3] & 0x0F) as usize) << 8 | section[e + 4] as usize);
    }
    Ok(out)
}

/// m2ts.stream_pids: [(PID, stream type)] of the elementary streams the
/// clip's first program map table names, in the order of a Python dict
/// made from them (a PID named twice keeps its first place, its last type).
pub fn stream_pids(path: &str, pmt_pid: i64) -> Result<Vec<(i64, u8)>> {
    let mut f = open(path)?;
    let mut sections = Sections::new(pmt_pid);
    let mut buf = Vec::with_capacity(192 * 4096);
    let mut off = 0u64;
    loop {
        // (the Python code reads a packet at a time; a short one at the end is left)
        read_up_to(&mut f, &mut buf, 192 * 4096, path)?;
        for pkt in buf.chunks_exact(192) {
            if let Some(section) = sections.feed(off, pkt)? {
                let mut out: Vec<(i64, u8)> = Vec::new();
                for (e, pid) in streams(&section.data)? {
                    let t = section.data[e];
                    match out.iter_mut().find(|(p, _)| *p == pid) {
                        Some(x) => x.1 = t,
                        None => out.push((pid, t)),
                    }
                }
                return Ok(out);
            }
            off += 192;
        }
        if buf.len() < 192 * 4096 {
            break;
        }
    }
    bdmv(format!("{path}: no program map table (PID {pmt_pid:#06x})"))
}

/// The MPEG-2 section CRC (polynomial 0x04C11DB7, no reflection): igs.crc32.
pub fn crc32(data: &[u8]) -> u32 {
    static TABLE: std::sync::OnceLock<[u32; 256]> = std::sync::OnceLock::new();
    let table = TABLE.get_or_init(|| {
        let mut t = [0u32; 256];
        for (i, v) in t.iter_mut().enumerate() {
            let mut crc = (i as u32) << 24;
            for _ in 0..8 {
                crc = if crc & 0x8000_0000 != 0 { (crc << 1) ^ 0x04C1_1DB7 } else { crc << 1 };
            }
            *v = crc;
        }
        t
    });
    let mut crc = 0xFFFF_FFFFu32;
    for &b in data {
        crc = (crc << 8) ^ table[((crc >> 24) as u8 ^ b) as usize];
    }
    crc
}

/// Where in `data` the regular expression of set_stream_types finds a
/// packet of the PMT's PID (b"\x47[hi|0x40 hi]lo", re.finditer: matches
/// that do not overlap, from the left), as the start of each match.
fn header_matches(data: &[u8], hi: u8, lo: u8, out: &mut Vec<usize>) {
    out.clear();
    let ok = |i: usize| data[i] == 0x47 && (data[i + 1] == hi || data[i + 1] == 0x40 | hi) && data[i + 2] == lo;
    if data.len() < 3 {
        return;
    }
    if hi != 0x07 && lo != 0x47 {
        // (two matches cannot overlap: only those at a packet's header
        // matter, and each of them is a match)
        let mut i = 4;
        while i + 3 <= data.len() {
            if ok(i) {
                out.push(i);
            }
            i += 192;
        }
        return;
    }
    let mut i = 0;
    while i + 3 <= data.len() {
        if ok(i) {
            out.push(i);
            i += 3;
        } else {
            i += 1;
        }
    }
}

/// m2ts.set_stream_types: give the elementary streams their stream types
/// `types` ([(PID, type)], the last of a PID counting) in every program map
/// table of the clip, in place, with the section CRC made again; the clip
/// is read `chunk` bytes at a time and only the bytes that change are
/// written.
pub fn set_stream_types(path: &str, types: &[(i64, i64)], pmt_pid: i64, chunk: i64) -> Result<()> {
    if !(0..=0xFFFF).contains(&pmt_pid) {
        return uncaught("ValueError", "bytes must be in range(0, 256)");
    }
    let (hi, lo) = ((pmt_pid >> 8) as u8, (pmt_pid & 0xFF) as u8);
    let type_of = |pid: i64| types.iter().rev().find(|(p, _)| *p == pid).map(|(_, t)| *t);
    let chunk = chunk - chunk.rem_euclid(192);
    let mut f = OpenOptions::new().read(true).write(true).open(path).map_err(|e| os_error(&e, path))?;
    if f.metadata().map_err(|e| os_error(&e, path))?.is_dir() {
        return Err(os_error(&std::io::Error::from_raw_os_error(21), path));
    }
    if chunk == 0 {
        return Ok(()); // (f.read(0) reads nothing)
    }
    if chunk < 0 {
        return uncaught("ValueError", "read length must be non-negative or -1");
    }
    let mut sections = Sections::new(pmt_pid);
    let mut data = Vec::new();
    let mut matches = Vec::new();
    let mut pos = 0u64;
    loop {
        read_up_to(&mut f, &mut data, chunk as usize, path)?;
        if data.is_empty() {
            break;
        }
        header_matches(&data, hi, lo, &mut matches);
        for &m in &matches {
            if m < 4 {
                continue;
            }
            let start = m - 4; // (the 4-byte packet header)
            if start % 192 != 0 || start + 192 > data.len() {
                continue;
            }
            let Some(section) = sections.feed(pos + start as u64, &data[start..start + 192])? else { continue };
            let mut new = section.data.clone();
            for (e, pid) in streams(&section.data)? {
                if let Some(t) = type_of(pid) {
                    if !(0..=255).contains(&t) {
                        return uncaught("ValueError", "byte must be in range(0, 256)");
                    }
                    new[e] = t as u8;
                }
            }
            if new == section.data {
                continue;
            }
            let k = new.len() - 4;
            let crc = crc32(&new[..k]);
            new[k..].copy_from_slice(&crc.to_be_bytes());
            let back = f.stream_position().map_err(|e| os_error(&e, path))?;
            for i in 0..new.len() {
                if new[i] != section.data[i] {
                    f.seek(SeekFrom::Start(section.pos[i])).map_err(|e| os_error(&e, path))?;
                    f.write_all(&new[i..i + 1]).map_err(|e| os_error(&e, path))?;
                }
            }
            f.seek(SeekFrom::Start(back)).map_err(|e| os_error(&e, path))?;
        }
        pos += data.len() as u64;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn crc_of_a_known_section() {
        // (the CRC of an MPEG-2 section is 0 over the section with its CRC)
        let mut s = vec![0x02, 0xB0, 0x0D, 0x00, 0x01, 0xC1, 0x00, 0x00, 0xE1, 0x00, 0xF0, 0x00];
        let crc = crc32(&s);
        s.extend_from_slice(&crc.to_be_bytes());
        assert_eq!(crc32(&s), 0);
        assert_eq!(crc32(b"123456789"), 0x0376_E6E7);
    }

    #[test]
    fn span_of_times() {
        let mut s = Span::default();
        for x in [9, 3, 3, 7] {
            s.add(x);
        }
        assert_eq!((s.lo, s.lo2, s.hi), (3, 3, 9));
        let mut s = Span::default();
        for x in [5, 9, 6] {
            s.add(x);
        }
        assert_eq!((s.lo, s.lo2, s.hi), (5, 6, 9));
    }

    #[test]
    fn overlapping_matches_as_finditer() {
        let mut out = Vec::new();
        // (as Python's re.finditer gives them for PID 0x0747)
        header_matches(b"\x47\x47\x47\x47\x47\x47", 0x07, 0x47, &mut out);
        assert_eq!(out, vec![0, 3]);
        header_matches(b"\x47\x07\x47\x07\x47", 0x07, 0x47, &mut out);
        assert_eq!(out, vec![0]);
    }

    #[test]
    fn pointer_field_past_the_packet() {
        let mut pkt = vec![0u8; 192];
        pkt[4..8].copy_from_slice(&[0x47, 0x41, 0x00, 0x30]);
        pkt[8] = 183; // adaptation field to the end
        let mut s = Sections::new(PMT_PID);
        assert!(matches!(s.feed(0, &pkt), Err(crate::errors::Error::Uncaught("IndexError", _))));
    }
}
