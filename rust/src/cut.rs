//! A part of a clip as a clip of its own, with its clip information made
//! anew: for a title that is a piece of a disc's clip and is used again as it
//! is (program::ReadyPiece). Nothing is encoded, and no packet that stays
//! changes a byte of its picture or sound (bdmvkit/cut.py).

use std::fs::File;
use std::io::{Seek, SeekFrom, Write};

use crate::clip::{ep_table, file, read_clpi, sequence, with_len, ClipInfo};
use crate::errors::{bdmv, open, os_error, read_up_to, Result};
use crate::formats::{NULL_PID, PG_PID, VIDEO_PID};
use crate::m2ts::{missing_packets, null_packets, pts_at};
use crate::pgs;
use crate::py::u32_be;

/// source packets read at a time
const CHUNK: i64 = 8192;
/// how long after its end a part goes on being read (90 kHz: 1 s)
const AFTER: i64 = 90000;

/// A picture's 90 kHz ticks, by rate code.
fn frame(rate: i64) -> i64 {
    match rate {
        1 => 3753,
        2 => 3750,
        3 => 3600,
        6 => 1800,
        7 => 1501,
        _ => 3003,
    }
}

/// cut.Cut: what cut_clip made.
#[derive(Clone, Debug, PartialEq)]
pub struct Cut {
    /// the new clip's information
    pub clpi: Vec<u8>,
    /// its source packets, whole aligned units
    pub packets: i64,
    /// 45 kHz: the first picture that can be shown ...
    pub start: i64,
    /// ... and the end of the last (between them the part asked for)
    pub end: i64,
}

fn pid_of(pkt: &[u8]) -> i64 {
    (pkt[5] as i64 & 0x1F) << 8 | pkt[6] as i64
}

/// Where the payload of a 192-byte source packet starts (192: none).
fn payload_at(pkt: &[u8]) -> usize {
    if pkt[7] & 0x10 == 0 {
        192
    } else if pkt[7] & 0x20 != 0 {
        (9 + pkt[8] as usize).min(192)
    } else {
        8
    }
}

/// The time (PTS, 90 kHz) of the video PES packet that starts in this source
/// packet, or None.
fn picture_time(pkt: &[u8]) -> Option<i64> {
    let q = payload_at(pkt);
    if pkt[4] != 0x47 || pid_of(pkt) != VIDEO_PID || pkt[5] & 0x40 == 0 || q + 14 > 192 || pkt[q..q + 3] != [0, 0, 1]
        || pkt[q + 7] & 0x80 == 0 {
        return None;
    }
    Some(pts_at(pkt, q + 9))
}

fn seek(f: &mut File, to: i64, path: &str) -> Result<()> {
    f.seek(SeekFrom::Start(to as u64)).map(|_| ()).map_err(|e| os_error(&e, path))
}

/// The time of the key frame that starts at packet `spn` of the open clip
/// `f`, where its clip information says one does.
pub(crate) fn key_time(f: &mut File, spn: i64, path: &str) -> Result<i64> {
    seek(f, spn * 192, path)?;
    let mut pkt = Vec::new();
    read_up_to(f, &mut pkt, 192, path)?;
    match (pkt.len() == 192).then(|| picture_time(&pkt)).flatten() {
        Some(pts) => Ok(pts),
        None => bdmv(format!("{path}: no picture starts at packet {spn}, where its clip information says one does")),
    }
}

/// An error unless the clip has the packets its information counts.
pub(crate) fn check_size(path: &str, info: &ClipInfo) -> Result<()> {
    let size = std::fs::metadata(path).map_err(|e| os_error(&e, path))?.len() as i64;
    if size != info.packets * 192 {
        return bdmv(format!("{path} has {size} bytes, and its clip information counts {} packets of 192 bytes: it was \
                             cut off or changed", info.packets));
    }
    Ok(())
}

/// An error for a clip whose times do not run through from its start to its
/// end, or whose streams change on the way.
pub(crate) fn check_sequences(path: &str, info: &ClipInfo) -> Result<()> {
    let (a, s, p) = info.sequences;
    if info.sequences != (1, 1, 1) {
        return bdmv(format!("{path}: its times or its streams start anew within the clip ({a} arrival time, {s} system \
                             time and {p} program sequences); only a clip with one of each can be used as it is"));
    }
    Ok(())
}

/// The source packets of the last whole table section of one PID.
struct Sections {
    pid: i64,
    whole: Option<Vec<u8>>,
    /// its packets so far, and the section's bytes
    open: Option<(Vec<u8>, Vec<u8>)>,
}

impl Sections {
    fn feed(&mut self, pkt: &[u8]) {
        let mut q = payload_at(pkt);
        if pid_of(pkt) != self.pid || q >= 192 {
            return;
        }
        if pkt[5] & 0x40 != 0 {
            self.open = Some((Vec::new(), Vec::new()));
            q = (q + 1 + pkt[q] as usize).min(192);
        }
        let Some((packets, data)) = &mut self.open else { return };
        packets.extend_from_slice(pkt);
        data.extend_from_slice(&pkt[q..]);
        if data.len() >= 3 && data.len() >= 3 + ((data[1] as usize & 0x0F) << 8 | data[2] as usize) {
            self.whole = self.open.take().map(|(packets, _)| packets);
        }
    }
}

/// The packets of the last PAT and PMT of the clip that end before packet
/// `before`.
fn tables(f: &mut File, before: i64, pmt_pid: i64, path: &str) -> Result<Vec<u8>> {
    let mut window = CHUNK;
    let mut data = Vec::new();
    loop {
        let first = (before - window).max(0);
        seek(f, first * 192, path)?;
        read_up_to(f, &mut data, ((before - first) * 192) as usize, path)?;
        let mut found = [0, pmt_pid].map(|pid| Sections { pid, whole: None, open: None });
        for pkt in data.chunks_exact(192) {
            for s in &mut found {
                s.feed(pkt);
            }
        }
        if let [Some(pat), Some(pmt)] = &found.map(|s| s.whole) {
            return Ok([&pat[..], pmt].concat());
        }
        if first == 0 {
            return bdmv(format!("{path}: no program map table before packet {before}"));
        }
        window *= 4;
    }
}

/// How many payload bytes, from the one at `q` on, belong to what starts in
/// this packet: a PES packet or a table section; None when it does not say.
fn length(table: bool, pkt: &[u8], q: usize) -> Option<i64> {
    if table {
        let s = q + 1 + pkt[q] as usize;
        return (s + 3 <= 192).then(|| (s + 3 - q) as i64 + ((pkt[s + 1] as i64 & 0x0F) << 8 | pkt[s + 2] as i64));
    }
    if q + 6 > 192 || pkt[q..q + 3] != [0, 0, 1] {
        return None;
    }
    match (pkt[q + 4] as i64) << 8 | pkt[q + 5] as i64 {
        0 => None,
        n => Some(6 + n),
    }
}

/// What a caller of cut_clip is told: (packets read, of how many); an error
/// from it stops the cut.
pub type Progress<'a> = &'a mut dyn FnMut(i64, i64) -> Result<()>;

/// cut.cut_clip: the part of the clip `clip` (.m2ts, with its information
/// `clpi`) from `first` to `end` (45 kHz on the clip's own time line, which
/// the new clip keeps) as the clip `out`, a new file. cut.py says what is in
/// it (a subtitle begun before the key frame the part starts at is not).
/// Whatever stops it, no `out` is left.
pub fn cut_clip(clip: &str, clpi: &[u8], first: i64, end: i64, out: &str, progress: Progress) -> Result<Cut> {
    let info = read_clpi(clpi)?;
    check_size(clip, &info)?;
    check_sequences(clip, &info)?;
    if !(0x10..NULL_PID).contains(&info.pmt_pid) {
        return bdmv(format!("{clip}: its clip information has the program map table at PID {:#06x}, where none can be \
                             (0x0010 to 0x1ffe)", info.pmt_pid));
    }
    if !(info.start <= first && first < end && end <= info.end) {
        return bdmv(format!("{clip}: the part from {first} to {end} (45 kHz) is not within the clip, which goes from {} \
                             to {}", info.start, info.end));
    }
    let mut f = open(clip)?;
    let mut i = info.entries.partition_point(|e| e.0 <= 2 * first + 1).saturating_sub(1);
    // (an entry leaves out the low bits of its key frame's time)
    while i > 0 && key_time(&mut f, info.entries[i].1, clip)?.div_euclid(2) > first {
        i -= 1;
    }
    let (mut a, mut start) = (0, info.start);
    if i > 0 {
        a = info.entries[i].1;
        start = key_time(&mut f, a, clip)?.div_euclid(2);
    }
    let j = (i + 1..info.entries.len()).find(|&j| info.entries[j].0 >= 2 * end + AFTER);
    let b = j.map_or(info.packets, |j| info.entries[j].1);
    let entries = &info.entries[i..j.unwrap_or(info.entries.len())];
    let head = if a > 0 { tables(&mut f, a, info.pmt_pid, clip)? } else { vec![] };
    let mut g = std::fs::OpenOptions::new().read(true).write(true).create_new(true).open(out)
        .map_err(|e| os_error(&e, out))?;
    let mut copy = Copy { clip, out, info: &info, a, b, head: &head, spns: vec![], packets: 0, arrival: 0, latest: 0 };
    let made = copy.run(&mut f, &mut g, entries, progress).and_then(|()| {
        let fill = missing_packets(copy.packets);
        g.write_all(&null_packets(fill, copy.arrival, info.ts_rate)).map_err(|e| os_error(&e, out))?;
        Ok(fill)
    });
    drop(g);
    let packets = match made {
        Ok(fill) => copy.packets + fill,
        Err(e) => {
            let _ = std::fs::remove_file(out);
            return Err(e);
        }
    };
    let stop = if j.is_none() {
        info.end
    } else {
        let rate = info.streams.iter().find(|s| s.kind() == Some("video")).map_or(0, |s| s.attributes[1] as i64 & 15);
        info.end.min(end.max((copy.latest + frame(rate)).div_euclid(2)))
    };
    // (is_ATC_delta 0: a join with another clip, if the old one had any, is
    // not that of the part)
    let mut what = info.kind.clone();
    what.extend_from_slice(&u32_be(0)?);
    what.extend_from_slice(&u32_be(info.ts_rate)?);
    what.extend_from_slice(&u32_be(packets)?);
    what.extend_from_slice(&[0; 128]);
    what.extend_from_slice(&info.ts_type);
    let moved: Vec<(i64, i64, i64)> = entries.iter().zip(&copy.spns).map(|(e, spn)| (e.0, *spn, e.2)).collect();
    let made = file(&info.version, with_len(what)?, sequence(info.pcr_pid, start, stop)?, info.program.clone(),
                    ep_table(&moved)?)?;
    Ok(Cut { clpi: made, packets, start, end: stop })
}

/// The packets a..b of a clip on their way into the new one.
struct Copy<'a> {
    clip: &'a str,
    out: &'a str,
    info: &'a ClipInfo,
    a: i64,
    b: i64,
    /// the packets put in front
    head: &'a [u8],
    /// where the key frames are in the new clip
    spns: Vec<i64>,
    /// packets written, and the arrival time of the last
    packets: i64,
    arrival: i64,
    /// the latest picture's time
    latest: i64,
}

/// What a PID last began: its bytes still to come (None: not said), and
/// where its packets are.
type Begun = (Option<i64>, Vec<i64>);

impl Copy<'_> {
    fn run(&mut self, f: &mut File, g: &mut File, entries: &[(i64, i64, i64)], progress: Progress) -> Result<()> {
        let (clip, info, whole) = (self.clip, self.info, self.a == 0);
        let step = (188 * 27_000_000 + info.ts_rate - 1) / info.ts_rate;
        let mut begun = vec![false; NULL_PID as usize + 1];
        let mut open: Vec<Option<Begun>> = vec![None; NULL_PID as usize + 1];
        let mut keys = entries.iter().map(|e| e.1);
        let mut key = keys.next();
        seek(f, self.a * 192, clip)?;
        let mut spn = self.a;
        let (mut data, mut out) = (Vec::new(), Vec::new());
        while spn < self.b {
            read_up_to(f, &mut data, (CHUNK.min(self.b - spn) * 192) as usize, clip)?;
            if data.is_empty() || data.len() % 192 != 0 {
                return bdmv(format!("{clip} ends before its last packet"));
            }
            out.clear();
            if spn == self.a {
                let arrival = u32::from_be_bytes([data[0], data[1], data[2], data[3]]) as i64;
                let n = self.head.len() / 192;
                for (k, pkt) in self.head.chunks_exact(192).enumerate() {
                    // (each a packet's time after the one before, the last just before the part)
                    let at = arrival & 0xC000_0000 | (arrival - step * (n - k) as i64) & 0x3FFF_FFFF;
                    out.extend_from_slice(&(at as u32).to_be_bytes());
                    out.extend_from_slice(&pkt[4..]);
                }
            }
            for (k, pkt) in data.chunks_exact(192).enumerate() {
                let here = spn + k as i64;
                if pkt[4] != 0x47 {
                    return bdmv(format!("{clip}: lost sync at packet {here}"));
                }
                if pkt[7] & 0xC0 != 0 {
                    return bdmv(format!("{clip}: packet {here} is scrambled; a copy-protected clip is not cut"));
                }
                let pid = pid_of(pkt);
                let mut starts = pkt[5] & 0x40 != 0;
                let at = self.packets + (out.len() / 192) as i64;
                if Some(here) == key {
                    if picture_time(pkt).is_none() {
                        return bdmv(format!("{clip}: no picture starts at packet {here}, where its clip information \
                                             says one does"));
                    }
                    self.spns.push(at);
                    key = keys.next();
                }
                let q = payload_at(pkt);
                if q < 192 && pid != NULL_PID {
                    let known = begun[pid as usize] || whole;
                    if starts && !known && (PG_PID..PG_PID + 32).contains(&pid) {
                        let s = if q + 9 <= 192 { q + 9 + pkt[q + 8] as usize } else { 192 };
                        starts = s < 192 && pkt[s] == pgs::PCS;
                    }
                    if starts {
                        begun[pid as usize] = true;
                    } else if !known {
                        continue;
                    }
                    if pid == VIDEO_PID {
                        self.latest = self.latest.max(picture_time(pkt).unwrap_or(0));
                    } else if pid != info.pcr_pid {
                        let rest = &mut open[pid as usize];
                        if starts {
                            *rest = Some((length(pid == 0 || pid == info.pmt_pid, pkt, q), vec![]));
                        }
                        if let Some((left, places)) = rest {
                            places.push(at);
                            *left = left.map(|n| n - (192 - q) as i64);
                        }
                    }
                }
                self.arrival = u32::from_be_bytes([pkt[0], pkt[1], pkt[2], pkt[3]]) as i64 & 0x3FFF_FFFF;
                out.extend_from_slice(pkt);
            }
            g.write_all(&out).map_err(|e| os_error(&e, self.out))?;
            self.packets += (out.len() / 192) as i64;
            spn += (data.len() / 192) as i64;
            progress(spn - self.a, self.b - self.a)?;
        }
        if self.b < info.packets {
            let null = &null_packets(1, 0, info.ts_rate)[4..];
            for (left, places) in open.iter().flatten() {
                if left.is_some_and(|n| n <= 0) {
                    continue;
                }
                for place in places {
                    seek(g, place * 192 + 4, self.out)?;
                    g.write_all(null).map_err(|e| os_error(&e, self.out))?;
                }
            }
            g.seek(SeekFrom::End(0)).map_err(|e| os_error(&e, self.out))?;
        }
        Ok(())
    }
}
