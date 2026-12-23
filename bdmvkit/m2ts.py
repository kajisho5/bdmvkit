"""Reading a BDAV transport stream (.m2ts) back: where its key frames are
and the span of its pictures, for the clip information and chapter marks."""

import dataclasses
import os
import re

from .errors import BdmvError
from .formats import NULL_PID, PMT_PID, TS_RATE, UNIT_PACKETS, VIDEO_PID

PTS_WRAP = 1 << 33              # a PTS is 33 bits of a 90 kHz clock


@dataclasses.dataclass
class ClipScan:
    packets: int          # 192-byte source packets
    first_pts: int        # 90 kHz, first picture shown
    end_pts: int          # 90 kHz, end of the last picture
    pcr_pid: int
    entries: list         # [(pts, spn, size in bytes)] of the key frames, in order


def _pts(b, i):
    return (((b[i] >> 1) & 7) << 30 | b[i + 1] << 22 | (b[i + 2] >> 1) << 15 |
            b[i + 3] << 7 | b[i + 4] >> 1)


def scan_m2ts(path, video_pid=VIDEO_PID):
    """Where the key frames of a .m2ts are (for the entry-point map) and the
    span of its pictures. Every picture is one PES packet (ffmpeg); key
    frames carry the random-access flag."""
    entries = []
    pts_all = []
    pcr_pid = None
    spn = 0
    with open(path, "rb") as f:
        while True:
            buf = f.read(192 * 8192)
            if not buf:
                break
            if len(buf) % 192:
                raise BdmvError(f"{path} is not a BDAV stream (length is not 192 × n)")
            for off in range(0, len(buf), 192):
                p = off + 4
                b1 = buf[p + 1]
                if not b1 & 0x40:
                    continue
                if buf[p] != 0x47:
                    raise BdmvError(f"{path}: lost sync at packet {spn + off // 192}")
                pid = (b1 & 0x1F) << 8 | buf[p + 2]
                if pid != video_pid:
                    continue
                afc = buf[p + 3] >> 4 & 3
                q = p + 4
                rai = False
                if afc & 2:
                    alen = buf[q]
                    if alen:
                        rai = bool(buf[q + 1] & 0x40)
                        if buf[q + 1] & 0x10:
                            pcr_pid = pid
                    q += 1 + alen
                # (a PES header must start in this packet with its PTS: 14 bytes)
                if not afc & 1 or q + 14 > p + 188 or buf[q:q + 3] != b"\0\0\1" \
                        or not buf[q + 7] & 0x80:
                    continue
                pts = _pts(buf, q + 9)
                n = spn + off // 192
                if entries and entries[-1][2] is None:
                    entries[-1][2] = (n - entries[-1][1]) * 192
                pts_all.append(pts)
                if rai:
                    entries.append([pts, n, None])
            spn += len(buf) // 192
    if not pts_all or not entries:
        raise BdmvError(f"{path}: no pictures with key frames found")
    if entries[-1][2] is None:
        entries[-1][2] = (spn - entries[-1][1]) * 192
    ordered = sorted(pts_all)
    step = ordered[1] - ordered[0] if len(ordered) > 1 else 3003
    if ordered[-1] - ordered[0] >= PTS_WRAP // 2 or ordered[-1] + step >= PTS_WRAP:
        # (the times went past 2^33 and started again from 0 within the clip)
        raise BdmvError(f"{path}: its picture times wrap around the 90 kHz clock (2^33); "
                        "the clip information cannot hold them")
    return ClipScan(spn, ordered[0], ordered[-1] + step, pcr_pid or video_pid,
                    [tuple(e) for e in entries])


def null_packets(n, arrival, ts_rate=TS_RATE):
    """`n` source packets with nothing in them (PID 0x1FFF), each arriving
    one packet's time (at `ts_rate` bytes/s, on the 27 MHz clock; 30 bits)
    after the one before, the first after a packet that arrived at `arrival`."""
    step = -(-188 * 27_000_000 // ts_rate)       # (rounded up: never faster than the rate)
    return b"".join(((arrival + k * step) & 0x3FFFFFFF).to_bytes(4, "big") +
                    bytes([0x47, NULL_PID >> 8, NULL_PID & 0xFF, 0x10]) + b"\xff" * 184
                    for k in range(1, n + 1))


def missing_packets(packets):
    """How many source packets a clip of `packets` lacks for its last aligned
    unit to be whole."""
    return -packets % UNIT_PACKETS


def fill_last_unit(path, ts_rate=TS_RATE):
    """Fill the last aligned unit of the clip `path` with null packets, in
    place, and return how many it took. A clip on a disc is a whole number
    of aligned units (32 source packets, 6144 bytes: three sectors), and a
    player reads it by the unit; ffmpeg stops at the last packet, wherever
    that is. `ts_rate`: the clip's transport rate, bytes/s. (Written at the
    place the file ended, not appended: two writers of one file, a hard link
    in two builds, leave the same bytes.)"""
    size = os.path.getsize(path)
    n = 0 if size % 192 else missing_packets(size // 192)
    if n:
        with open(path, "r+b") as f:
            f.seek(size - 192)
            arrival = int.from_bytes(f.read(4), "big") & 0x3FFFFFFF
            f.seek(size)
            f.write(null_packets(n, arrival, ts_rate))
    return n


def _pmt_sections(packets, pmt_pid=PMT_PID):
    """The program map table sections carried by `packets`, an iterable of
    (file offset, 192-byte source packet) in file order, as (section bytes,
    the file offset of each byte). A section longer than one packet's
    payload goes on in the next packets of its PID (ISO/IEC 13818-1: the
    pointer field starts it; ffmpeg writes a PMT over several packets when
    its streams do not fit in one, about 14 sound tracks)."""
    buf = pos = None
    for off, pkt in packets:
        p = 4
        if (pkt[p + 1] & 0x1F) << 8 | pkt[p + 2] != pmt_pid or not pkt[p + 3] & 0x10:
            continue
        q = p + 4
        if pkt[p + 3] & 0x20:
            q += 1 + pkt[q]
        if pkt[p + 1] & 0x40:
            q += 1 + pkt[q]                                # pointer field
            buf, pos = bytearray(), []
        elif buf is None:
            continue
        buf += pkt[q:192]
        pos += range(off + q, off + 192)
        if len(buf) >= 3 and len(buf) >= 3 + ((buf[1] & 0x0F) << 8 | buf[2]):
            n = 3 + ((buf[1] & 0x0F) << 8 | buf[2])
            if buf[0] == 2:
                yield bytes(buf[:n]), pos[:n]
            buf = pos = None


def _streams(section):
    """[(offset in the section of the stream type, PID)] of a PMT section's
    elementary streams."""
    end = len(section) - 4
    e = 12 + ((section[10] & 0x0F) << 8 | section[11])
    out = []
    while e + 5 <= end:
        out.append((e, (section[e + 1] & 0x1F) << 8 | section[e + 2]))
        e += 5 + ((section[e + 3] & 0x0F) << 8 | section[e + 4])
    return out


def stream_pids(path, pmt_pid=PMT_PID):
    """{PID: stream type} of the elementary streams the clip's first program
    map table names."""
    def packets(f):
        off = 0
        while len(pkt := f.read(192)) == 192:
            yield off, pkt
            off += 192

    with open(path, "rb") as f:
        for section, _ in _pmt_sections(packets(f), pmt_pid):
            return {pid: section[e] for e, pid in _streams(section)}
    raise BdmvError(f"{path}: no program map table (PID {pmt_pid:#06x})")


def set_stream_types(path, types, pmt_pid=PMT_PID, chunk=1 << 22):
    """Give the elementary streams their stream types `types` ({PID: type})
    in every program map table of the clip, in place, with the section CRC
    made again. The clip is read a piece at a time and only the bytes of its
    PMT sections that change are written, so a long clip costs no more
    memory than a short one; a section may run over several packets."""
    from .igs import crc32
    # (a packet of the PMT's PID, starting a section or going on with one)
    lo = bytes([pmt_pid & 0xFF])
    head = re.compile(b"\\x47[" + re.escape(bytes([pmt_pid >> 8])) +
                      re.escape(bytes([0x40 | pmt_pid >> 8])) + b"]" + re.escape(lo))
    chunk -= chunk % 192
    with open(path, "r+b") as f:

        def packets():
            pos = 0
            while (data := f.read(chunk)):
                for m in head.finditer(data):
                    start = m.start() - 4                   # (the 4-byte packet header)
                    if start >= 0 and start % 192 == 0 and start + 192 <= len(data):
                        yield pos + start, data[start:start + 192]
                pos += len(data)

        for section, where in _pmt_sections(packets(), pmt_pid):
            new = bytearray(section)
            for e, pid in _streams(section):
                if pid in types:
                    new[e] = types[pid]
            if new == section:
                continue
            new[-4:] = crc32(bytes(new[:-4])).to_bytes(4, "big")
            back = f.tell()
            for i in range(len(new)):
                if new[i] != section[i]:
                    f.seek(where[i])
                    f.write(new[i:i + 1])
            f.seek(back)
