//! Blu-ray subtitles: cues -> a PGS (Presentation Graphics) stream (.sup),
//! and the stream read back (bdmvkit/pgs.py).
//!
//! A text cue is a W x H RGBA frame of white text with a black outline;
//! `indexed` keeps 64 colours of it (8 steps from the outline to the fill,
//! each at 8 levels of opacity) and `palette` gives them in the cue's own
//! fill and outline colours. A picture cue keeps its own colours
//! (`picture_palette`). Every refusal and error of the Python code is kept:
//! where Python's struct.pack, bytes() or int.to_bytes would raise, so does
//! this.

use crate::errors::{bdmv, index_error, uncaught, Result};
use crate::py::{self, Num};

pub const PCS: u8 = 0x16;
pub const WDS: u8 = 0x17;
pub const PDS: u8 = 0x14;
pub const ODS: u8 = 0x15;
pub const END: u8 = 0x80;
pub const EPOCH_START: i64 = 0x80;
pub const NORMAL: i64 = 0x00;
pub const STEPS: i64 = 8;
pub const MAX_SEGMENT: usize = 65535;
pub const MIN_GAP: f64 = 0.2;
pub const FORCED: u8 = 0x40;

/// A palette entry (index, Y, Cr, Cb, alpha), as Python's tuple of ints.
pub type Entry = [i64; 5];

/// A picture: (index bytes, w, h, x, y).
#[derive(Clone, Debug)]
pub struct Pic {
    pub idx: Vec<u8>,
    pub w: i64,
    pub h: i64,
    pub x: i64,
    pub y: i64,
}

fn step(v: u8) -> u8 {
    ((v as i64 * STEPS / 256).min(STEPS - 1)) as u8
}

/// '#RRGGBB' -> (r, g, b); '#RRGGBBAA' is taken too, its opacity left out.
fn rgb_of(value: &str) -> Result<[i64; 3]> {
    let s = value.trim_start_matches('#');
    if !((s.len() == 6 || s.len() == 8) && s.bytes().all(|c| c.is_ascii_hexdigit())) {
        return bdmv(format!("{} is not a colour (#RRGGBB)", py::repr_str(value)));
    }
    let part = |a: usize| i64::from_str_radix(&s[a..a + 2], 16).unwrap();
    Ok([part(0), part(2), part(4)])
}

/// BT.709, studio range: (Y, Cb, Cr).
pub fn ycbcr(rgb: [f64; 3]) -> [i64; 3] {
    let (r, g, b) = (rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0);
    let y = 0.2126 * r + 0.7152 * g + 0.0722 * b;
    let (cb, cr) = ((b - y) / 1.8556, (r - y) / 1.5748);
    [py::round(16.0 + 219.0 * y), py::round(128.0 + 224.0 * cb), py::round(128.0 + 224.0 * cr)]
}

/// Entries (index, Y, Cr, Cb, alpha): 0 transparent, then 1 + 8 * mix +
/// opacity, mix 0 = outline .. 7 = fill.
pub fn palette(fill: &str, outline: &str) -> Result<Vec<Entry>> {
    let (f, o) = (rgb_of(fill)?, rgb_of(outline)?);
    let mut out = vec![[0, 16, 128, 128, 0]];
    for m in 0..STEPS {
        let t = m as f64 / (STEPS - 1) as f64;
        let mut rgb = [0f64; 3];
        for c in 0..3 {
            rgb[c] = py::round(o[c] as f64 + (f[c] - o[c]) as f64 * t) as f64;
        }
        let [y, cb, cr] = ycbcr(rgb);
        for a in 0..STEPS {
            let alpha = py::round(((a + 1) * 255) as f64 / STEPS as f64);
            out.push([1 + STEPS * m + a, y, cr, cb, alpha]);
        }
    }
    Ok(out)
}

/// Entries for a picture's own colours [(r, g, b, a)]: index k for the
/// k-th (0 transparent). A colour is a tuple of ints from JSON.
pub fn picture_palette(colours: &[Vec<i64>]) -> Result<Vec<Entry>> {
    if colours.len() > 255 {
        return bdmv(format!("a picture has {} colours; a PGS palette holds 255", colours.len()));
    }
    for (k, c) in colours.iter().enumerate() {
        if c.len() < 4 || !c[..4].iter().all(|v| (0..=255).contains(v)) {
            return bdmv(format!("colour {} of a picture: a colour is four values (red, green, blue, opacity) \
                                 from 0 to 255", k + 1));
        }
    }
    let mut out = vec![[0, 16, 128, 128, 0]];
    for (k, c) in colours.iter().enumerate() {
        let [y, cb, cr] = ycbcr([c[0] as f64, c[1] as f64, c[2] as f64]);
        out.push([k as i64 + 1, y, cr, cb, c[3]]);
    }
    Ok(out)
}

/// bytes[start:stop] of Python, as a slice.
fn sl(data: &[u8], start: i64, stop: i64) -> &[u8] {
    let (a, b) = py::slice(data.len(), start, stop);
    &data[a..b]
}

/// Right-aligned byte arrays as one big integer each, combined byte by
/// byte with `f` (no byte overflows into the next in what pgs.py does).
fn combine(parts: &[&[u8]], f: impl Fn(&[u8]) -> u8) -> Vec<u8> {
    let n = parts.iter().map(|p| p.len()).max().unwrap_or(0);
    if parts.iter().all(|p| p.len() == n) {
        let mut column = vec![0u8; parts.len()];
        return (0..n)
            .map(|j| {
                for (k, p) in parts.iter().enumerate() {
                    column[k] = p[j];
                }
                f(&column)
            })
            .collect();
    }
    let mut out = vec![0u8; n];
    let mut column = vec![0u8; parts.len()];
    for j in 0..n {
        for (k, p) in parts.iter().enumerate() {
            column[k] = if j + p.len() >= n { p[j + p.len() - n] } else { 0 };
        }
        out[j] = f(&column);
    }
    out
}

/// int.to_bytes(n, "big") of a big integer held as right-aligned bytes.
fn to_bytes(v: Vec<u8>, n: i64) -> Result<Vec<u8>> {
    if n < 0 {
        return uncaught("ValueError", "length argument must be non-negative");
    }
    let n = n as usize;
    let first = v.iter().position(|b| *b != 0).unwrap_or(v.len());
    if v.len() - first > n {
        return uncaught("OverflowError", "int too big to convert");
    }
    let mut out = vec![0u8; n - (v.len() - first)];
    out.extend_from_slice(&v[first..]);
    Ok(out)
}

/// Steps where visible, 0 elsewhere (pgs._mask).
fn mask(steps: Vec<u8>, visible: &[u8]) -> Result<Vec<u8>> {
    if steps.is_empty() {
        return Ok(steps);
    }
    let n = steps.len() as i64;
    let v = combine(&[&steps, visible], |c| c[0] & if c[1] != 0 { 0xFF } else { 0 });
    to_bytes(v, n)
}

/// RGBA (white text, black outline) -> the picture cropped to what is
/// visible, or None for an empty one. H is not used, as in Python.
pub fn indexed(rgba: &[u8], w_frame: i64) -> Result<Option<Pic>> {
    if w_frame < 1 {
        return bdmv(format!("a subtitle frame cannot be {w_frame} pixels wide"));
    }
    if rgba.len() % 4 == 0 && w_frame > 0 {
        return Ok(indexed_frame(rgba, w_frame as usize));
    }
    let alpha: Vec<u8> = rgba.iter().skip(3).step_by(4).copied().collect();
    let red: Vec<u8> = rgba.iter().step_by(4).copied().collect();
    let vis: Vec<u8> = alpha.iter().map(|a| (*a >= 16) as u8).collect();
    let (Some(first), Some(last)) = (vis.iter().position(|v| *v == 1), vis.iter().rposition(|v| *v == 1)) else {
        return Ok(None);
    };
    let big_w = w_frame;
    let y0 = py::floordiv(first as i64, big_w)?;
    let y1 = py::floordiv(last as i64, big_w)?;
    let (mut x0, mut x1) = (big_w, -1i64);
    for yy in y0..=y1 {
        let row = sl(&vis, yy * big_w, (yy + 1) * big_w);
        if let (Some(a), Some(b)) = (row.iter().position(|v| *v == 1), row.iter().rposition(|v| *v == 1)) {
            x0 = x0.min(a as i64);
            x1 = x1.max(b as i64);
        }
    }
    let (w, h) = (x1 - x0 + 1, y1 - y0 + 1);
    let (mut rows_l, mut rows_a, mut rows_v) = (Vec::new(), Vec::new(), Vec::new());
    for yy in y0..=y1 {
        let (a, b) = (yy * big_w + x0, yy * big_w + x1 + 1);
        let v = sl(&vis, a, b);
        rows_v.extend_from_slice(v);
        rows_l.extend(mask(sl(&red, a, b).iter().map(|c| step(*c)).collect(), v)?);
        rows_a.extend(mask(sl(&alpha, a, b).iter().map(|c| step(*c)).collect(), v)?);
    }
    let n = w * h;
    let sum = combine(&[&rows_l, &rows_a, &rows_v], |c| c[0] * STEPS as u8 + c[1] + c[2]);
    Ok(Some(Pic { idx: to_bytes(sum, n)?, w, h, x: x0, y: y0 }))
}

/// `indexed` for a frame of whole pixels and a positive width (what a
/// renderer gives): every row slice has the same length in red, alpha and
/// the visible mask, so the big-integer sums are plain bytes.
fn indexed_frame(rgba: &[u8], big_w: usize) -> Option<Pic> {
    let px = rgba.len() / 4;
    let visible = |i: usize| rgba[4 * i + 3] >= 16;
    let first = (0..px).find(|&i| visible(i))?;
    let last = (0..px).rev().find(|&i| visible(i))?;
    let (y0, y1) = (first / big_w, last / big_w);
    let (mut x0, mut x1) = (big_w as i64, -1i64);
    for yy in y0..=y1 {
        let (a, b) = (yy * big_w, ((yy + 1) * big_w).min(px));
        if let Some(k) = (a..b).find(|&i| visible(i)) {
            x0 = x0.min((k - a) as i64);
            x1 = x1.max(((a..b).rev().find(|&i| visible(i)).unwrap() - a) as i64);
        }
    }
    let (w, h) = (x1 - x0 + 1, (y1 - y0 + 1) as i64);
    let mut idx = Vec::with_capacity((w * h) as usize);
    for yy in y0..=y1 {
        let a = (yy * big_w + x0 as usize).min(px);
        let b = (yy * big_w + x1 as usize + 1).min(px);
        for p in rgba[4 * a..4 * b].chunks_exact(4) {
            idx.push(if p[3] >= 16 { step(p[0]) * STEPS as u8 + step(p[3]) + 1 } else { 0 });
        }
    }
    // rows cut short by the end of the frame: the sum is a shorter number,
    // so to_bytes(n) pads it in front
    let n = (w * h) as usize;
    let first_nonzero = idx.iter().position(|b| *b != 0).unwrap_or(idx.len());
    let mut out = vec![0u8; n - (idx.len() - first_nonzero)];
    out.extend_from_slice(&idx[first_nonzero..]);
    Some(Pic { idx: out, w, h, x: x0, y: y0 as i64 })
}

fn run_bytes(out: &mut Vec<u8>, c: u8, mut n: usize) {
    while n > 0 {
        let k = n.min(16383);
        if c == 0 {
            if k < 64 {
                out.extend_from_slice(&[0, k as u8]);
            } else {
                out.extend_from_slice(&[0, 0x40 | (k >> 8) as u8, (k & 0xFF) as u8]);
            }
        } else if k < 3 {
            out.extend(std::iter::repeat_n(c, k));
        } else if k < 64 {
            out.extend_from_slice(&[0, 0x80 | k as u8, c]);
        } else {
            out.extend_from_slice(&[0, 0xC0 | (k >> 8) as u8, (k & 0xFF) as u8, c]);
        }
        n -= k;
    }
}

/// PGS run-length coding, line by line (colour 0 = transparent).
pub fn rle(idx: &[u8], w: i64, h: i64) -> Vec<u8> {
    let mut out = Vec::with_capacity(idx.len() / 4 + 16);
    for y in 0..h.max(0) {
        let row = sl(idx, y * w, (y + 1) * w);
        let mut i = 0;
        while i < row.len() {
            let c = row[i];
            let mut j = i + 1;
            while j < row.len() && row[j] == c {
                j += 1;
            }
            run_bytes(&mut out, c, j - i);
            i = j;
        }
        out.extend_from_slice(&[0, 0]);
    }
    out
}

/// struct.pack(">IIBH", pts & 0xFFFFFFFF, 0, kind, len(data)) + data
pub fn segment(magic: &[u8; 2], kind: u8, pts: i64, data: &[u8]) -> Result<Vec<u8>> {
    let mut out = Vec::with_capacity(13 + data.len());
    out.extend_from_slice(magic);
    out.extend_from_slice(&((pts as u64 & 0xFFFF_FFFF) as u32).to_be_bytes());
    out.extend_from_slice(&[0, 0, 0, 0, kind]);
    out.extend_from_slice(&py::u16_be(data.len() as i64)?);
    out.extend_from_slice(data);
    Ok(out)
}

fn pcs(size: (i64, i64), number: i64, state: i64, objects: &[(i64, i64)], forced: bool) -> Result<Vec<u8>> {
    let mut d = Vec::new();
    d.extend_from_slice(&py::u16_be(size.0)?);
    d.extend_from_slice(&py::u16_be(size.1)?);
    d.push(0x10);
    d.extend_from_slice(&((number & 0xFFFF) as u16).to_be_bytes());
    d.extend_from_slice(&[state as u8, 0, 0, py::u8_of(objects.len() as i64)?]);
    for &(x, y) in objects {
        d.extend_from_slice(&[0, 0, 0, if forced { FORCED } else { 0 }]);
        d.extend_from_slice(&py::u16_be(x)?);
        d.extend_from_slice(&py::u16_be(y)?);
    }
    Ok(d)
}

fn window(x: i64, y: i64, w: i64, h: i64) -> Result<Vec<u8>> {
    let mut d = vec![1, 0];
    for v in [x, y, w, h] {
        d.extend_from_slice(&py::u16_be(v)?);
    }
    Ok(d)
}

/// The PDS body: two zero bytes, then bytes(e) of each entry.
pub fn palette_bytes(entries: &[Entry]) -> Result<Vec<u8>> {
    let mut d = vec![0, 0];
    for e in entries {
        for v in e {
            d.push(py::byte(*v)?);
        }
    }
    Ok(d)
}

/// The object data: its length + 4 in three bytes, w, h, the coded pixels.
pub fn object_data(idx: &[u8], w: i64, h: i64) -> Result<Vec<u8>> {
    let coded = rle(idx, w, h);
    let n = coded.len() + 4;
    if n >= 1 << 24 {
        return uncaught("OverflowError", "int too big to convert");
    }
    let mut data = vec![(n >> 16) as u8, (n >> 8) as u8, n as u8];
    data.extend_from_slice(&py::u16_be(w)?);
    data.extend_from_slice(&py::u16_be(h)?);
    data.extend_from_slice(&coded);
    Ok(data)
}

/// Show `pic` from pts (90 kHz); `forced`: even with subtitles off.
pub fn display_set(pts: i64, size: (i64, i64), number: i64, pic: &Pic, entries: &[Entry], forced: bool)
                   -> Result<Vec<u8>> {
    let mut out = segment(b"PG", PCS, pts, &pcs(size, number, EPOCH_START, &[(pic.x, pic.y)], forced)?)?;
    out.extend(segment(b"PG", WDS, pts, &window(pic.x, pic.y, pic.w, pic.h)?)?);
    out.extend(segment(b"PG", PDS, pts, &palette_bytes(entries)?)?);
    let data = object_data(&pic.idx, pic.w, pic.h)?;
    let chunks: Vec<&[u8]> = if data.is_empty() { vec![&data[..]] } else { data.chunks(MAX_SEGMENT - 4).collect() };
    for (k, chunk) in chunks.iter().enumerate() {
        let flags = if k == 0 { 0x80 } else { 0 } | if k == chunks.len() - 1 { 0x40 } else { 0 };
        let mut body = vec![0, 0, 0, flags];
        body.extend_from_slice(chunk);
        out.extend(segment(b"PG", ODS, pts, &body)?);
    }
    out.extend(segment(b"PG", END, pts, &[])?);
    Ok(out)
}

pub fn clear_set(pts: i64, size: (i64, i64), number: i64, win: Option<(i64, i64, i64, i64)>) -> Result<Vec<u8>> {
    let state = if win.is_some() { NORMAL } else { EPOCH_START };
    let mut out = segment(b"PG", PCS, pts, &pcs(size, number, state, &[], false)?)?;
    match win {
        Some((x, y, w, h)) => out.extend(segment(b"PG", WDS, pts, &window(x, y, w, h)?)?),
        None => out.extend(segment(b"PG", WDS, pts, &[0])?),
    }
    out.extend(segment(b"PG", END, pts, &[])?);
    Ok(out)
}

/// (start, end) per cue, each ending MIN_GAP before the next one starts;
/// cues left with no time are None.
pub fn timeline(cues: &[(Num, Num)]) -> Vec<Option<(Num, Num)>> {
    let mut out = Vec::new();
    for (i, &(start, end)) in cues.iter().enumerate() {
        let mut end = end;
        if i + 1 < cues.len() {
            let r = py::round6(cues[i + 1].0.f() - MIN_GAP);
            if r < end.f() {
                end = Num::Float(r); // min() keeps the first of two equals
            }
        }
        out.push(if end.f() > start.f() { Some((start, end)) } else { None });
    }
    out
}

/// round(t * 90000) of an int or a float.
fn ticks(t: Num) -> i64 {
    match t {
        Num::Int(i) => i * 90000,
        Num::Float(x) => py::round(x * 90000.0),
    }
}

/// The stream of `pictures` [(start s, end s, pic or None, entries)].
pub fn sup(pictures: &[(Num, Num, Option<Pic>, Vec<Entry>)], size: (i64, i64), forced: bool) -> Result<Vec<u8>> {
    let (w_frame, h_frame) = size;
    if !((1..=0xFFFF).contains(&w_frame) && (1..=0xFFFF).contains(&h_frame)) {
        return bdmv(format!("a subtitle frame of {w_frame} x {h_frame}: each side is 1 to 65535 pixels"));
    }
    for (_, _, pic, _) in pictures {
        if let Some(p) = pic {
            if ![p.w, p.h, p.x, p.y].iter().all(|v| (0..=0xFFFF).contains(v)) {
                return bdmv(format!("a subtitle picture of {} x {} at {}, {}: a PGS stream places pictures of 0 to \
                                     65535 pixels at 0 to 65535", p.w, p.h, p.x, p.y));
            }
        }
    }
    let mut data = clear_set(0, size, 0, None)?;
    let mut n = 1;
    for (start, end, pic, entries) in pictures {
        let Some(pic) = pic else { continue };
        let (a, b) = (ticks(*start), ticks(*end));
        data.extend(display_set(a, size, n, pic, entries, forced)?);
        data.extend(clear_set(b, size, n + 1, Some((pic.x, pic.y, pic.w, pic.h)))?);
        n += 2;
    }
    Ok(data)
}

fn get(data: &[u8], i: usize) -> Result<u8> {
    match data.get(i) {
        Some(b) => Ok(*b),
        None => index_error(),
    }
}

fn unpack_error<T>(n: usize) -> Result<T> {
    uncaught("struct.error", format!("unpack requires a buffer of {n} bytes"))
}

/// bytes[a:b] for a <= b (no negative bounds), clamped.
fn part(data: &[u8], a: usize, b: usize) -> &[u8] {
    &data[a.min(data.len())..b.min(data.len())]
}

/// (pts, kind, body) of the segment at `pos`, as struct.unpack(">IIBH")
/// of data[pos + 2:pos + 13] reads it.
fn header(data: &[u8], pos: usize) -> Result<(u32, u8, usize)> {
    let h = part(data, pos + 2, pos + 13);
    if h.len() != 11 {
        return unpack_error(11);
    }
    Ok((u32::from_be_bytes([h[0], h[1], h[2], h[3]]), h[8], u16::from_be_bytes([h[9], h[10]]) as usize))
}

/// pgs.shift: the subtitle track `data` (a .sup, one copied out of a clip,
/// say) with every time moved by `by` ticks of 90 kHz, as a .sup again.
/// Pictures, places, colours and forced flags stay byte for byte.
///
/// What would be shown before 0 is left out, but for the picture still shown
/// at 0: it starts there, with the sets before it that it is made from. The
/// track begins at 0, with an empty composition when nothing else is there. A
/// segment's second time (DTS) moves too; 0 there says there is none. A .sup
/// holds the low 32 bits of a clip's times, so for a clip that starts later
/// than that `by` is made of the low 32 bits as well.
pub fn shift(data: &[u8], by: i64) -> Result<Vec<u8>> {
    /// (pts, dts, kind, body)
    type Segment<'a> = (i64, i64, u8, &'a [u8]);
    // each display set: its time, its segments
    let mut sets: Vec<(i64, Vec<Segment>)> = Vec::new();
    let (mut open, mut pos) = (false, 0);
    while pos < data.len() {
        if part(data, pos, pos + 2) != b"PG" {
            return bdmv(format!("this is not a PGS subtitle track (.sup): no segment starts at byte {pos}"));
        }
        let cut_off = || bdmv(format!("the subtitle track is cut off in the segment at byte {pos}"));
        let h = part(data, pos + 2, pos + 13);
        if h.len() < 11 {
            return cut_off();
        }
        let (pts, dts) = (u32::from_be_bytes([h[0], h[1], h[2], h[3]]), u32::from_be_bytes([h[4], h[5], h[6], h[7]]));
        let (kind, size) = (h[8], u16::from_be_bytes([h[9], h[10]]) as usize);
        let body = part(data, pos + 13, pos + 13 + size);
        if body.len() < size {
            return cut_off();
        }
        if kind == PCS {
            if size < 11 {
                return bdmv(format!("the subtitle track is damaged: the composition at byte {pos} has {size} bytes"));
            }
            sets.push((pts as i64 + by, vec![]));
            open = true;
        } else if !open {
            return bdmv(format!("the subtitle track is damaged: the segment at byte {pos} belongs to no composition"));
        }
        if let Some((_, segments)) = sets.last_mut() {
            segments.push((pts as i64, dts as i64, kind, body));
        }
        open = open && kind != END;
        pos += 13 + size;
    }
    let Some((_, segments)) = sets.first() else { return bdmv("the subtitle track is empty") };
    let first = segments[0].3;
    let size = (u16::from_be_bytes([first[0], first[1]]) as i64, u16::from_be_bytes([first[2], first[3]]) as i64);
    let composition = |k: usize| sets[k].1[0].3;
    let mut before = sets.iter().rposition(|s| s.0 < 0).map_or(0, |k| k + 1);
    if before > 0 && composition(before - 1)[10] != 0 {
        // (objects are shown at 0: from the last set that starts afresh, an
        // epoch start or an acquisition point, on)
        before = (0..before).rev().find(|&k| composition(k)[7] & 0xC0 != 0).unwrap_or(before - 1);
    }
    let sets = &sets[before..];
    let mut out = if sets.first().is_some_and(|s| s.0 <= 0) { vec![] } else { clear_set(0, size, 0, None)? };
    for (pts, dts, kind, body) in sets.iter().flat_map(|s| &s.1) {
        let pts = (pts + by).max(0);
        let dts = if *dts != 0 { (dts + by).max(0) } else { 0 };
        if pts.max(dts) > u32::MAX as i64 {
            return bdmv(format!("a subtitle would be at {} (90 kHz); a .sup holds times up to {}", pts.max(dts), u32::MAX));
        }
        out.extend_from_slice(b"PG");
        out.extend_from_slice(&(pts as u32).to_be_bytes());
        out.extend_from_slice(&(dts as u32).to_be_bytes());
        out.push(*kind);
        out.extend_from_slice(&(body.len() as u16).to_be_bytes());
        out.extend_from_slice(body);
    }
    Ok(out)
}

/// The forced flag of each composition object of a .sup, in order.
pub fn forced_flags(data: &[u8]) -> Result<Vec<bool>> {
    let (mut out, mut pos) = (Vec::new(), 0);
    while pos < data.len() {
        let (_, kind, size) = header(data, pos)?;
        let body = part(data, pos + 13, pos + 13 + size);
        pos += 13 + size;
        if kind == PCS {
            for i in 0..get(body, 10)? as usize {
                out.push(get(body, 14 + 8 * i)? & FORCED != 0);
            }
        }
    }
    Ok(out)
}

/// One composition read back: pts, its objects (x, y, w, h, index bytes)
/// and its palette (index -> up to four values, in dict order).
pub type Composition = (u32, Vec<(u16, u16, u16, u16, Vec<u8>)>, Vec<(u8, Vec<u8>)>);

/// Read a .sup back, one composition per END segment.
pub fn decode(data: &[u8]) -> Result<Vec<Composition>> {
    let mut out = Vec::new();
    let mut pos = 0;
    let mut pal: Vec<(u8, Vec<u8>)> = Vec::new();
    let mut objs: Vec<(u16, u16, Vec<u8>)> = Vec::new();
    let mut comp: Option<(u32, Vec<(u16, u16)>)> = None;
    let mut buf: Vec<u8> = Vec::new();
    while pos < data.len() {
        if part(data, pos, pos + 2) != b"PG" {
            return uncaught("AssertionError", "segment magic");
        }
        let (pts, kind, size) = header(data, pos)?;
        let body = part(data, pos + 13, pos + 13 + size);
        pos += 13 + size;
        match kind {
            PCS => {
                let n = get(body, 10)? as usize;
                let mut places = Vec::new();
                for i in 0..n {
                    let o = part(body, 11 + 8 * i, 19 + 8 * i);
                    if o.len() != 8 {
                        return unpack_error(8);
                    }
                    places.push((u16::from_be_bytes([o[4], o[5]]), u16::from_be_bytes([o[6], o[7]])));
                }
                comp = Some((pts, places));
                objs.clear();
            }
            PDS => {
                pal.clear();
                let mut i = 2;
                while i < body.len() {
                    let (k, v) = (body[i], part(body, i + 1, i + 5).to_vec());
                    match pal.iter_mut().find(|e| e.0 == k) {
                        Some(e) => e.1 = v,
                        None => pal.push((k, v)),
                    }
                    i += 5;
                }
            }
            ODS => {
                let flags = get(body, 3)?;
                let rest = part(body, 4, body.len());
                if flags & 0x80 != 0 {
                    buf = rest.to_vec();
                } else {
                    buf.extend_from_slice(rest);
                }
                if flags & 0x40 != 0 {
                    let s = part(&buf, 3, 7);
                    if s.len() != 4 {
                        return unpack_error(4);
                    }
                    let (w, h) = (u16::from_be_bytes([s[0], s[1]]), u16::from_be_bytes([s[2], s[3]]));
                    let px = unrle(part(&buf, 7, buf.len()), w as usize, h as usize)?;
                    objs.push((w, h, px));
                }
            }
            END => {
                let Some((cpts, places)) = &comp else {
                    return uncaught("TypeError", "'NoneType' object is not subscriptable");
                };
                let pics = places.iter().zip(objs.iter()).map(|(&(x, y), (w, h, px))| (x, y, *w, *h, px.clone())).collect();
                out.push((*cpts, pics, pal.clone()));
            }
            _ => {}
        }
    }
    Ok(out)
}

pub fn unrle(data: &[u8], w: usize, h: usize) -> Result<Vec<u8>> {
    let (mut out, mut i, mut row) = (Vec::new(), 0, 0);
    while i < data.len() && row < h {
        let b = data[i];
        i += 1;
        if b != 0 {
            out.push(b);
            continue;
        }
        let f = get(data, i)?;
        i += 1;
        if f == 0 {
            row += 1;
            continue;
        }
        let mut n = (f & 0x3F) as usize;
        if f & 0x40 != 0 {
            n = n << 8 | get(data, i)? as usize;
            i += 1;
        }
        let mut c = 0;
        if f & 0x80 != 0 {
            c = get(data, i)?;
            i += 1;
        }
        out.extend(std::iter::repeat_n(c, n));
    }
    if out.len() != w * h {
        return uncaught("AssertionError", format!("({}, {})", out.len(), w * h));
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn runs_read_back() {
        let idx: Vec<u8> = (0..300u32).map(|i| if i < 100 { 0 } else if i < 102 { 5 } else { 9 }).collect();
        let coded = rle(&idx, 150, 2);
        assert_eq!(unrle(&coded, 150, 2).unwrap(), idx);
    }

    #[test]
    fn a_text_cue() {
        let (w, h) = (8i64, 4i64);
        let mut rgba = vec![0u8; (w * h * 4) as usize];
        for (x, y, l) in [(2, 1, 255u8), (3, 1, 0)] {
            let at = ((y * w + x) * 4) as usize;
            rgba[at..at + 4].copy_from_slice(&[l, l, l, 255]);
        }
        let pic = indexed(&rgba, w).unwrap().unwrap();
        assert_eq!((pic.w, pic.h, pic.x, pic.y), (2, 1, 2, 1));
        assert_eq!(pic.idx, vec![64, 8]);
        assert_eq!(palette("#FFFFFF", "#000000").unwrap().len(), 65);
    }
}
