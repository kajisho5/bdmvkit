"""Blu-ray subtitles: cues -> a PGS (Presentation Graphics) stream (.sup).

A text cue is a picture of white text with a black outline on a
transparent HD frame (RGBA, drawn by the caller); indexed() keeps 64
colours of it: 8 steps from the outline to the fill colour, each at 8
levels of opacity, so edges stay smooth, and palette() gives them in the
cue's own fill and outline colours. A picture cue keeps its own colours
(picture_palette). Palettes are BT.709 YCbCr, as Blu-ray HD pictures are.

A cue becomes a display set at its start (presentation composition, window,
palette and the run-length coded object) and an empty composition at its
end, which clears it. A forced cue's composition object carries the
forced flag (0x40 of its flags byte; 0x80 is "cropped"): a player shows it
even with subtitles off, as long as its stream is the one selected. The two
bits are as ffmpeg's PGS decoder reads them (ffmpeg-devel, "Implement Bluray
subtitle forcing", January 2012; its forced_subs_only option keeps only
these); a forced stream is checked with that option. The stream begins with an empty composition at time 0
so that ffmpeg, which starts every input at 0, keeps the cue times.
"""

import re
import struct

from .errors import BdmvError


PCS, WDS, PDS, ODS, END = 0x16, 0x17, 0x14, 0x15, 0x80
EPOCH_START, NORMAL = 0x80, 0x00
STEPS = 8                       # fill/outline mix steps and opacity levels
MAX_SEGMENT = 65535
MIN_GAP = 0.2                   # seconds between two cues the decoder needs (about 5 frames)

# per byte value: the step (0-7) of a lightness or an opacity
_STEP = bytes(min(STEPS - 1, v * STEPS // 256) for v in range(256))
_VISIBLE = bytes(1 if a >= 16 else 0 for a in range(256))


_HEX = re.compile(r"[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?")


def _rgb(value):
    """'#RRGGBB' -> (r, g, b); '#RRGGBBAA' is taken too, its opacity left
    out (the palette makes its own)."""
    s = value.lstrip("#")
    if not _HEX.fullmatch(s):
        raise BdmvError(f"{value!r} is not a colour (#RRGGBB)")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def ycbcr(rgb):
    """BT.709, studio range (what HD Blu-ray players expect)."""
    r, g, b = (c / 255 for c in rgb)
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    cb, cr = (b - y) / 1.8556, (r - y) / 1.5748
    return (round(16 + 219 * y), round(128 + 224 * cb), round(128 + 224 * cr))


def palette(fill, outline):
    """Entries (index, Y, Cr, Cb, alpha): 0 transparent, then 1 + 8 * mix +
    opacity, mix 0 = outline .. 7 = fill."""
    f, o = _rgb(fill), _rgb(outline)
    out = [(0, 16, 128, 128, 0)]
    for m in range(STEPS):
        t = m / (STEPS - 1)
        rgb = tuple(round(oc + (fc - oc) * t) for fc, oc in zip(f, o))
        y, cb, cr = ycbcr(rgb)
        for a in range(STEPS):
            alpha = round((a + 1) * 255 / STEPS)
            out.append((1 + STEPS * m + a, y, cr, cb, alpha))
    return out


def picture_palette(colours):
    """Entries for a picture's own colours [(r, g, b, a)]: index k for the
    k-th (0 transparent)."""
    if len(colours) > 255:
        raise BdmvError(f"a picture has {len(colours)} colours; a PGS palette holds 255")
    for k, c in enumerate(colours, 1):
        if len(c) < 4 or not all(0 <= v <= 255 for v in c[:4]):
            raise BdmvError(f"colour {k} of a picture: a colour is four values (red, green, blue, "
                            "opacity) from 0 to 255")
    return [(0, 16, 128, 128, 0)] + [(k, *_ycrcb(c[:3]), c[3])
                                     for k, c in enumerate(colours, 1)]


def _ycrcb(rgb):
    y, cb, cr = ycbcr(rgb)
    return y, cr, cb


def indexed(rgba, W, H):
    """RGBA (white text, black outline) -> (index bytes, w, h, x, y) cropped
    to what is visible, or None for an empty picture. Runs at C speed: the
    two steps are combined as big integers (no byte overflows into the next)."""
    if W < 1:
        raise BdmvError(f"a subtitle frame cannot be {W} pixels wide")
    alpha = rgba[3::4]
    vis = alpha.translate(_VISIBLE)
    first, last = vis.find(1), vis.rfind(1)
    if first < 0:
        return None
    y0, y1 = first // W, last // W
    x0, x1 = W, -1
    for yy in range(y0, y1 + 1):
        row = vis[yy * W:(yy + 1) * W]
        a, b = row.find(1), row.rfind(1)
        if a >= 0:
            x0, x1 = min(x0, a), max(x1, b)
    w, h = x1 - x0 + 1, y1 - y0 + 1
    rows_l, rows_a, rows_v = [], [], []
    red = rgba[0::4]
    for yy in range(y0, y1 + 1):
        s = slice(yy * W + x0, yy * W + x1 + 1)
        v = vis[s]
        rows_v.append(v)
        # invisible pixels get step 0 in both, and no +1 below
        rows_l.append(_mask(red[s].translate(_STEP), v))
        rows_a.append(_mask(alpha[s].translate(_STEP), v))
    n = w * h
    lum = int.from_bytes(b"".join(rows_l), "big")
    opa = int.from_bytes(b"".join(rows_a), "big")
    one = int.from_bytes(b"".join(rows_v), "big")
    idx = (lum * STEPS + opa + one).to_bytes(n, "big")
    return idx, w, h, x0, y0


def _mask(steps, visible):
    """Steps where visible, 0 elsewhere (multiplying by the 0/1 mask)."""
    n = len(steps)
    if not n:
        return steps
    s = int.from_bytes(steps, "big")
    v = int.from_bytes(visible, "big")
    # visible bytes are 0 or 1; spread each to 0x00 / 0xFF and AND
    return (s & (v * 0xFF)).to_bytes(n, "big")


_RUN = re.compile(rb"(.)\1*", re.S)


def rle(idx, w, h):
    """PGS run-length coding, line by line (colour 0 = transparent)."""
    out = bytearray()
    for y in range(h):
        row = idx[y * w:(y + 1) * w]
        for m in _RUN.finditer(row):
            c, n = m.group()[0], m.end() - m.start()
            while n:
                k = min(n, 16383)
                if c == 0:
                    out += bytes([0, k]) if k < 64 else bytes([0, 0x40 | k >> 8, k & 0xFF])
                elif k < 3:
                    out += bytes([c]) * k
                elif k < 64:
                    out += bytes([0, 0x80 | k, c])
                else:
                    out += bytes([0, 0xC0 | k >> 8, k & 0xFF, c])
                n -= k
        out += b"\0\0"
    return bytes(out)


def _segment(kind, pts, data):
    return b"PG" + struct.pack(">IIBH", pts & 0xFFFFFFFF, 0, kind, len(data)) + data


FORCED = 0x40                   # a composition object's flags: shown with subtitles off


def _pcs(size, number, state, objects, forced=False):
    W, H = size
    data = struct.pack(">HHBHBBBB", W, H, 0x10, number & 0xFFFF, state, 0, 0, len(objects))
    for x, y in objects:
        data += struct.pack(">HBBHH", 0, 0, FORCED if forced else 0, x, y)
    return data


def display_set(pts, size, number, pic, entries, forced=False):
    """Show `pic` (index bytes, w, h, x, y) from pts (90 kHz); `forced`:
    even with subtitles off."""
    idx, w, h, x, y = pic
    out = _segment(PCS, pts, _pcs(size, number, EPOCH_START, [(x, y)], forced))
    out += _segment(WDS, pts, struct.pack(">BBHHHH", 1, 0, x, y, w, h))
    out += _segment(PDS, pts, bytes([0, 0]) + b"".join(bytes(e) for e in entries))
    coded = rle(idx, w, h)
    data = (len(coded) + 4).to_bytes(3, "big") + struct.pack(">HH", w, h) + coded
    first = MAX_SEGMENT - 4
    chunks = [data[:first]] + [data[i:i + MAX_SEGMENT - 4]
                               for i in range(first, len(data), MAX_SEGMENT - 4)]
    for k, chunk in enumerate(chunks):
        flags = (0x80 if k == 0 else 0) | (0x40 if k == len(chunks) - 1 else 0)
        out += _segment(ODS, pts, struct.pack(">HBB", 0, 0, flags) + chunk)
    return out + _segment(END, pts, b"")


def clear_set(pts, size, number, window):
    out = _segment(PCS, pts, _pcs(size, number, NORMAL if window else EPOCH_START, []))
    if window:
        x, y, w, h = window
        out += _segment(WDS, pts, struct.pack(">BBHHHH", 1, 0, x, y, w, h))
    else:
        out += _segment(WDS, pts, b"\0")             # no windows
    return out + _segment(END, pts, b"")


def timeline(cues):
    """(start, end) per cue, each ending MIN_GAP before the next one starts so
    the player has time to decode it; cues left with no time are dropped."""
    out = []
    for i, c in enumerate(cues):
        end = c.end
        if i + 1 < len(cues):
            end = min(end, round(cues[i + 1].start - MIN_GAP, 6))
        out.append((c.start, end) if end > c.start else None)
    return out


def write_sup(path, pictures, size, forced=False):
    """pictures: [(start s, end s, pic or None, palette entries)]; `forced`:
    every picture is shown even with subtitles off (a stream of forced
    subtitles)."""
    W, H = size
    if not (1 <= W <= 0xFFFF and 1 <= H <= 0xFFFF):
        raise BdmvError(f"a subtitle frame of {W} x {H}: each side is 1 to 65535 pixels")
    for _, _, pic, _ in pictures:
        if pic is not None and not all(0 <= v <= 0xFFFF for v in pic[1:5]):
            _, w, h, x, y = pic
            raise BdmvError(f"a subtitle picture of {w} x {h} at {x}, {y}: a PGS stream places "
                            "pictures of 0 to 65535 pixels at 0 to 65535")
    data = clear_set(0, size, 0, None)
    n = 1
    for start, end, pic, entries in pictures:
        if pic is None:
            continue
        a, b = round(start * 90000), round(end * 90000)
        data += display_set(a, size, n, pic, entries, forced)
        data += clear_set(b, size, n + 1, (pic[3], pic[4], pic[1], pic[2]))
        n += 2
    with open(path, "wb") as f:
        f.write(data)
    return path


def shift(data, by):
    """The subtitle track `data` (a .sup as bytes, one copied out of a clip,
    say) with every time moved by `by` ticks of 90 kHz (less than 0: earlier),
    as a .sup again. Pictures, places, colours and forced flags stay byte for
    byte.

    What would be shown before 0 is left out, but for the picture still shown
    at 0: it starts there, with the sets before it that it is made from. As
    write_sup's do, the track begins at 0, with an empty composition when
    nothing else is there (ffmpeg takes the first time it finds for 0). A
    segment's second time (DTS) moves too; 0 there says there is none. A .sup
    holds the low 32 bits of a clip's times, so for a clip that starts later
    than that `by` is made of the low 32 bits as well."""
    data = bytes(data)
    sets, open_, pos = [], False, 0             # [(its time, its segments (pts, dts, kind, body))]
    while pos < len(data):
        if data[pos:pos + 2] != b"PG":
            raise BdmvError(f"this is not a PGS subtitle track (.sup): no segment starts at byte {pos}")
        head = data[pos + 2:pos + 13]
        size = int.from_bytes(head[9:], "big")
        body = data[pos + 13:pos + 13 + size]
        if len(head) < 11 or len(body) < size:
            raise BdmvError(f"the subtitle track is cut off in the segment at byte {pos}")
        pts, dts, kind, _ = struct.unpack(">IIBH", head)
        if kind == PCS:
            if size < 11:
                raise BdmvError(f"the subtitle track is damaged: the composition at byte {pos} has {size} "
                                "bytes")
            sets.append((pts + by, []))
            open_ = True
        elif not open_:
            raise BdmvError(f"the subtitle track is damaged: the segment at byte {pos} belongs to no "
                            "composition")
        sets[-1][1].append((pts, dts, kind, body))
        open_ = open_ and kind != END
        pos += 13 + size
    if not sets:
        raise BdmvError("the subtitle track is empty")
    size = struct.unpack(">HH", sets[0][1][0][3][:4])
    before = next((k for k in range(len(sets), 0, -1) if sets[k - 1][0] < 0), 0)
    if before and sets[before - 1][1][0][3][10]:
        # (objects are shown at 0: from the last set that starts afresh, an
        # epoch start or an acquisition point, on)
        before = next((k for k in range(before - 1, -1, -1) if sets[k][1][0][3][7] & 0xC0), before - 1)
    sets = sets[before:]
    out = b"" if sets and sets[0][0] <= 0 else clear_set(0, size, 0, None)
    parts = [out]
    for _, segments in sets:
        for pts, dts, kind, body in segments:
            pts, dts = max(0, pts + by), max(0, dts + by) if dts else 0
            if max(pts, dts) > 0xFFFFFFFF:
                raise BdmvError(f"a subtitle would be at {max(pts, dts)} (90 kHz); a .sup holds times up to "
                                f"{0xFFFFFFFF}")
            parts.append(b"PG" + struct.pack(">IIBH", pts, dts, kind, len(body)) + body)
    return b"".join(parts)


def forced_flags(data):
    """The forced flag of each composition object of a .sup, in order. For
    tests and checks."""
    out, pos = [], 0
    while pos < len(data):
        _, _, kind, size = struct.unpack(">IIBH", data[pos + 2:pos + 13])
        body = data[pos + 13:pos + 13 + size]
        pos += 13 + size
        if kind == PCS:
            out += [bool(body[14 + 8 * i] & FORCED) for i in range(body[10])]
    return out


def decode(data):
    """Read a .sup back: [(pts, [(x, y, w, h, index bytes)], palette)] per
    composition. For tests and checks."""
    out, pos, pal, objs, wins, comp, buf = [], 0, {}, [], {}, None, b""
    while pos < len(data):
        assert data[pos:pos + 2] == b"PG", "segment magic"
        pts, _, kind, size = struct.unpack(">IIBH", data[pos + 2:pos + 13])
        body = data[pos + 13:pos + 13 + size]
        pos += 13 + size
        if kind == PCS:
            n = body[10]
            comp = (pts, [struct.unpack(">HBBHH", body[11 + 8 * i:19 + 8 * i])[3:]
                          for i in range(n)])
            objs = []
        elif kind == PDS:
            pal = {body[i]: tuple(body[i + 1:i + 5]) for i in range(2, len(body), 5)}
        elif kind == ODS:
            flags = body[3]
            buf = (body[4:] if flags & 0x80 else buf + body[4:])
            if flags & 0x40:
                w, h = struct.unpack(">HH", buf[3:7])
                objs.append((w, h, unrle(buf[7:], w, h)))
        elif kind == END:
            pics = [(x, y, w, h, px) for (x, y), (w, h, px) in zip(comp[1], objs)]
            out.append((comp[0], pics, dict(pal)))
    return out


def unrle(data, w, h):
    out, i, row = bytearray(), 0, 0
    while i < len(data) and row < h:
        b = data[i]
        i += 1
        if b:
            out.append(b)
            continue
        f = data[i]
        i += 1
        if f == 0:
            row += 1
            continue
        n = f & 0x3F
        if f & 0x40:
            n = n << 8 | data[i]
            i += 1
        c = 0
        if f & 0x80:
            c = data[i]
            i += 1
        out += bytes([c]) * n
    assert len(out) == w * h, (len(out), w * h)
    return bytes(out)
