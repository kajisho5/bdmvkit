//! Interactive Graphics (IG) streams: a menu's buttons (bdmvkit/igs.py).
//!
//! One interactive composition with a page of buttons, each with a picture
//! for its normal, selected and activated states (RGBA, sharing one palette
//! of up to 255 colours: `quantize`), the buttons the arrow keys move to
//! (`auto_nav` where a button does not say) and the navigation commands it
//! runs when activated.

use std::collections::HashMap;

use crate::errors::{bdmv, Result};
use crate::pgs::{self, Entry};
use crate::py::{self, repr_str};

pub const ICS: u8 = 0x18;
pub const NO_OBJECT: i64 = 0xFFFF;
/// A page's buttons: each is a button overlap group of its own here, and a
/// page counts its groups in number_of_BOGs, an 8-bit field (US 8,849,094
/// B2, FIG. 26).
pub const MAX_BUTTONS: usize = 255;
pub const DIRECTIONS: [&str; 4] = ["up", "down", "left", "right"];

#[derive(Clone, Debug)]
pub struct Button {
    pub id: String,
    pub x: i64,
    pub y: i64,
    pub w: i64,
    pub h: i64,
    pub selected: Vec<u8>,
    pub activated: Option<Vec<u8>>,
    pub normal: Option<Vec<u8>>,
    pub commands: Vec<Vec<u8>>,
    /// direction -> button id, in the dict's order
    pub nav: Vec<(String, String)>,
    pub auto: bool,
}

/// RGBA pictures -> (palette [(r, g, b, a)] for indices 1.., index
/// pictures) with at most 255 colours; fully transparent pixels are 0.
pub fn quantize(images: &[&[u8]]) -> (Vec<[u8; 4]>, Vec<Vec<u8>>) {
    let mut mask = 0u8;
    let mut q: Vec<Vec<u8>> = Vec::new();
    let mut order: Vec<([u8; 4], usize)> = Vec::new();
    for bits in [8u32, 7, 6, 5, 4, 3] {
        mask = ((0xFFu32 << (8 - bits)) & 0xFF) as u8;
        q = images.iter().map(|im| im.iter().map(|v| v & mask).collect()).collect();
        let mut at: HashMap<[u8; 4], usize> = HashMap::new();
        order.clear();
        for qi in &q {
            // (a picture whose length is not 4 x n has a short last colour,
            // which Python keys apart; such pictures are refused before this)
            for c in qi.chunks_exact(4) {
                if c[3] != 0 {
                    let key = [c[0], c[1], c[2], c[3]];
                    match at.get(&key) {
                        Some(&k) => order[k].1 += 1,
                        None => {
                            at.insert(key, order.len());
                            order.push((key, 1));
                        }
                    }
                }
            }
        }
        if order.len() <= 255 {
            break;
        }
    }
    // sorted(counts, key=counts.get, reverse=True): stable, most first
    let mut sorted: Vec<([u8; 4], usize)> = order.clone();
    sorted.sort_by(|a, b| b.1.cmp(&a.1));
    let kept: Vec<[u8; 4]> = sorted.iter().take(255).map(|e| e.0).collect();
    let mut index: Vec<([u8; 4], u8)> = kept.iter().enumerate().map(|(k, c)| (*c, k as u8 + 1)).collect();
    let mut lookup: HashMap<[u8; 4], u8> = index.iter().copied().collect();
    for (c, _) in &order {
        if lookup.contains_key(c) {
            continue;
        }
        let dist = |o: &[u8; 4]| -> i64 { (0..4).map(|i| (o[i] as i64 - c[i] as i64).pow(2)).sum() };
        let mut best = 0;
        for k in 1..index.len() {
            if dist(&index[k].0) < dist(&index[best].0) {
                best = k;
            }
        }
        let v = index[best].1;
        index.push((*c, v));
        lookup.insert(*c, v);
    }
    let half = (!mask) >> 1;
    let palette = kept.iter().map(|c| c.map(|v| if v != 0 { v | half } else { v })).collect();
    let out = q
        .iter()
        .map(|qi| {
            qi.chunks(4)
                .map(|c| {
                    if c.len() == 4 && c[3] != 0 { lookup.get(&[c[0], c[1], c[2], c[3]]).copied().unwrap_or(0) } else { 0 }
                })
                .collect()
        })
        .collect();
    (palette, out)
}

/// The arrow keys between buttons that do not say where they go: the
/// nearest button whose centre is that way, else the button itself.
pub fn auto_nav(buttons: &[Button]) -> Vec<[usize; 4]> {
    let centre: Vec<(f64, f64)> =
        buttons.iter().map(|b| (b.x as f64 + b.w as f64 / 2.0, b.y as f64 + b.h as f64 / 2.0)).collect();
    let mut out = Vec::new();
    for (bi, b) in buttons.iter().enumerate() {
        let (cx, cy) = centre[bi];
        let mut nav = [bi; 4];
        for (di, d) in DIRECTIONS.iter().enumerate() {
            if let Some((_, to)) = b.nav.iter().find(|(k, _)| k == d) {
                nav[di] = buttons.iter().position(|o| &o.id == to).unwrap();
                continue;
            }
            let (mut best, mut score) = (bi, None::<f64>);
            for (oi, _) in buttons.iter().enumerate() {
                if oi == bi {
                    continue;
                }
                let (ox, oy) = centre[oi];
                let along = match di { 0 => cy - oy, 1 => oy - cy, 2 => cx - ox, _ => ox - cx };
                let across = if di < 2 { (ox - cx).abs() } else { (oy - cy).abs() };
                if along <= 0.0 {
                    continue;
                }
                let s = along + 2.0 * across;
                if score.is_none_or(|v| s < v) {
                    best = oi;
                    score = Some(s);
                }
            }
            nav[di] = best;
        }
        out.push(nav);
    }
    out
}

fn segment(kind: u8, data: &[u8]) -> Result<Vec<u8>> {
    pgs::segment(b"PG", kind, 0, data)
}

/// ODS segment(s) of one object (split when longer than a segment).
fn objects(oid: i64, w: i64, h: i64, pixels: &[u8]) -> Result<Vec<u8>> {
    let data = pgs::object_data(pixels, w, h)?;
    let mut out = Vec::new();
    let chunks: Vec<&[u8]> = data.chunks(pgs::MAX_SEGMENT - 4).collect();
    for (k, chunk) in chunks.iter().enumerate() {
        let flags = if k == 0 { 0x80 } else { 0 } | if k == chunks.len() - 1 { 0x40 } else { 0 };
        let mut body = py::u16_be(oid)?.to_vec();
        body.extend_from_slice(&[0, flags]);
        body.extend_from_slice(chunk);
        out.extend(segment(pgs::ODS, &body)?);
    }
    Ok(out)
}

pub struct Options<'a> {
    pub frame_rate: i64,
    pub default: Option<&'a str>,
    pub popup: bool,
    pub button_offset: i64,
    pub follow_selection: bool,
    pub size: (i64, i64),
}

/// The buttons as an IG stream (.sup layout: "PG" segments).
pub fn ig_stream(buttons: &[Button], o: &Options) -> Result<Vec<u8>> {
    if buttons.is_empty() {
        return bdmv("a menu needs at least one button");
    }
    let ids: Vec<&str> = buttons.iter().map(|b| b.id.as_str()).collect();
    for (k, id) in ids.iter().enumerate() {
        if ids[..k].contains(id) {
            return bdmv("button ids must be unique");
        }
    }
    if buttons.len() > MAX_BUTTONS {
        return bdmv(format!("a menu has {} buttons; a menu page holds at most {MAX_BUTTONS}", buttons.len()));
    }
    let (width, height) = o.size;
    if !((1..=0xFFFF).contains(&width) && (1..=0xFFFF).contains(&height)) {
        return bdmv(format!("a menu frame of {width} x {height}: each side is 1 to 65535 pixels"));
    }
    if !(0..=15).contains(&o.frame_rate) {
        return bdmv(format!("frame rate code {}: a code is 0 to 15", o.frame_rate));
    }
    for b in buttons {
        if b.x < 0 || b.y < 0 || b.x + b.w > width || b.y + b.h > height {
            return bdmv(format!("button {} is not inside the {width} x {height} frame", repr_str(&b.id)));
        }
        for (name, pic) in [("selected", Some(&b.selected)), ("activated", b.activated.as_ref()),
                            ("normal", b.normal.as_ref())] {
            if let Some(pic) = pic {
                if pic.len() as i64 != b.w * b.h * 4 {
                    return bdmv(format!("button {}: its {name} picture is not {} x {} RGBA", repr_str(&b.id), b.w, b.h));
                }
            }
        }
        for (d, to) in &b.nav {
            if !DIRECTIONS.contains(&d.as_str()) || !ids.contains(&to.as_str()) {
                return bdmv(format!("button {}: nav {d} -> {}", repr_str(&b.id), repr_str(to)));
            }
        }
    }
    if let Some(d) = o.default {
        if !ids.contains(&d) {
            return bdmv(format!("no button {}", repr_str(d)));
        }
    }
    if o.button_offset < 0 {
        return bdmv(format!("a button offset of {}: the number keys start at 1", o.button_offset));
    }
    if o.button_offset + buttons.len() as i64 > 9999 {
        return bdmv("button numbers go up to 9999");
    }
    let nav = auto_nav(buttons);
    let normal = buttons.iter().any(|b| b.normal.is_some());
    let empties: Vec<Vec<u8>> = buttons.iter().map(|b| vec![0u8; (b.w * b.h * 4).max(0) as usize]).collect();
    let mut pictures: Vec<&[u8]> = Vec::new();
    for (k, b) in buttons.iter().enumerate() {
        pictures.push(b.normal.as_deref().unwrap_or(&empties[k]));
        pictures.push(&b.selected);
        pictures.push(b.activated.as_deref().unwrap_or(&b.selected));
    }
    let (colours, indexed) = quantize(&pictures);
    let mut palette: Vec<Entry> = vec![[0, 16, 128, 128, 0]];
    for (k, c) in colours.iter().enumerate() {
        let [y, cb, cr] = pgs::ycbcr([c[0] as f64, c[1] as f64, c[2] as f64]);
        palette.push([k as i64 + 1, y, cr, cb, c[3] as i64]);
    }
    let (mut objs, mut body_buttons) = (Vec::new(), Vec::new());
    for (k, b) in buttons.iter().enumerate() {
        let mut oids = [None::<i64>; 3];
        for slot in 0..3 {
            if slot == 0 && !normal {
                continue;
            }
            let oid = 3 * k as i64 + slot as i64;
            objs.extend(objects(oid, b.w, b.h, &indexed[3 * k + slot])?);
            oids[slot] = Some(oid);
        }
        let n_oid = oids[0].unwrap_or(NO_OBJECT);
        if b.commands.iter().any(|c| c.len() != 12) {
            return bdmv(format!("button {}: a navigation command is 12 bytes", repr_str(&b.id)));
        }
        let mut button = Vec::new();
        button.extend_from_slice(&py::u16_be(k as i64)?);
        button.extend_from_slice(&py::u16_be(o.button_offset + k as i64 + 1)?);
        button.push(if b.auto { 0x80 } else { 0 });
        button.extend_from_slice(&py::u16_be(b.x)?);
        button.extend_from_slice(&py::u16_be(b.y)?);
        for m in nav[k] {
            button.extend_from_slice(&(m as u16).to_be_bytes());
        }
        let (sel, act) = (oids[1].unwrap(), oids[2].unwrap());
        for v in [n_oid, n_oid] {
            button.extend_from_slice(&(v as u16).to_be_bytes());
        }
        button.extend_from_slice(&[0, 0xFF]);
        for v in [sel, sel] {
            button.extend_from_slice(&(v as u16).to_be_bytes());
        }
        button.extend_from_slice(&[0, 0xFF]);
        for v in [act, act] {
            button.extend_from_slice(&(v as u16).to_be_bytes());
        }
        button.extend_from_slice(&py::u16_be(b.commands.len() as i64)?);
        for c in &b.commands {
            button.extend_from_slice(c);
        }
        body_buttons.extend_from_slice(&(k as u16).to_be_bytes());
        body_buttons.push(1);
        body_buttons.extend(button);
    }
    let first = if o.follow_selection {
        0xFFFF
    } else {
        o.default.and_then(|d| ids.iter().position(|i| *i == d)).unwrap_or(0) as i64
    };
    let mut page = vec![0u8; 14]; // page 0, no user-operation mask, no in / out effects
    page.push(0);
    page.extend_from_slice(&py::u16_be(first)?);
    page.extend_from_slice(&(NO_OBJECT as u16).to_be_bytes());
    page.push(0);
    page.push(py::u8_of(buttons.len() as i64)?);
    page.extend(body_buttons);
    let mut body = vec![if o.popup { 0x40 } else { 0x00 }];
    body.extend_from_slice(&[0; 10]);
    body.extend_from_slice(&[0, 0, 0, 1]);
    body.extend(page);
    if body.len() >= 1 << 24 {
        return crate::errors::uncaught("OverflowError", "int too big to convert");
    }
    let mut ics = py::u16_be(width)?.to_vec();
    ics.extend_from_slice(&py::u16_be(height)?);
    ics.push(py::u8_of(o.frame_rate << 4)?);
    ics.extend_from_slice(&[0, 0, 0x80, 0xC0]);
    let n = body.len();
    ics.extend_from_slice(&[(n >> 16) as u8, (n >> 8) as u8, n as u8]);
    ics.extend(body);
    if ics.len() > pgs::MAX_SEGMENT {
        return bdmv("too many buttons or button commands for one composition");
    }
    let mut out = segment(ICS, &ics)?;
    out.extend(segment(pgs::PDS, &pgs::palette_bytes(&palette)?)?);
    out.extend(objs);
    out.extend(segment(pgs::END, &[])?);
    Ok(out)
}
