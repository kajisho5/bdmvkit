"""Clip information (.clpi): a clip's streams, time span and entry-point map,
written, and read back for a clip that is used again (read_clpi: the layout
clpi writes, read the other way round; what it does not know it refuses)."""

import dataclasses

from .errors import BdmvError
from .formats import (AUDIO_PID, CODING_IG, H264, IG_PID, PG_PID, PMT_PID, TS_RATE, VERSION,
                      VIDEO_CODINGS, VIDEO_PID)
from .hdmv import _pad, _u8, _u16, _u32
from .playlist import StreamEntry, _audio_attr, _pg_attr


def ep_map(entries):
    """EP_map() of the video stream: a coarse entry whenever the upper PTS or
    packet-number bits change, a fine entry per key frame."""
    # I_end_position_offset: how many bytes the key picture takes, in steps
    return _ep_map([(pts, spn, next((k for k, lim in enumerate(
        (131072, 262144, 393216, 589824, 917504, 1310720), 1) if size < lim), 7))
        for pts, spn, size in entries])


def _ep_map(entries):
    """ep_map from (pts, spn, the 4 bits before them in a fine entry)."""
    coarse, fine = [], []
    last = None
    for i, (pts, spn, code) in enumerate(entries):
        key = (pts >> 19, spn & 0xFFFE0000)
        if key != last:
            coarse.append((i, pts >> 19 & 0x3FFF, spn))
            last = key
        fine.append(code << 28 | (pts >> 9 & 0x7FF) << 17 | spn & 0x1FFFF)
    table = b"".join(_u32(ref << 14 | cpts) + _u32(cspn) for ref, cpts, cspn in coarse)
    one = _u32(4 + len(table)) + table + b"".join(_u32(v) for v in fine)
    # stream_PID, 10 reserved bits + EP_stream_type 1 (video), the coarse and
    # fine counts (16 + 18 bits), then where the stream's map starts
    counts = 1 << 34 | len(coarse) << 18 | len(fine)
    head_len = 2 + 2 + 6 + 4        # (the address counts from the start of EP_map)
    head = _u8(0) + _u8(1) + _u16(VIDEO_PID) + counts.to_bytes(6, "big") + _u32(head_len)
    return head + one


def clpi(scan, video_format, frame_rate, audio, pg=(), ig=False, video=H264, ts_rate=TS_RATE,
         version=VERSION):
    """Clip information of one .m2ts: its streams, time span and EP map.
    audio: [(coding, channels, lang3[, rate])]; pg: [lang3]; ig: menu buttons;
    video: its formats.VideoStream; ts_rate: its transport rate, bytes/s."""
    # (Clip_stream_type, application_type and the TS type "HDMV" are written
    # as in version 0200 whatever the version: no public description says
    # that 0300 has others)
    ts_type = bytes([0x80]) + b"HDMV" + bytes(9) + bytes(16)
    info = _u16(0) + _u8(1) + _u8(1) + _u32(0) + _u32(ts_rate) + _u32(scan.packets) + \
        bytes(128) + _u16(len(ts_type)) + ts_type
    info = _u32(len(info)) + info
    start, end = scan.first_pts // 2, scan.end_pts // 2
    seq = _sequence(scan.pcr_pid, start, end)
    isrc = b"0" * 12
    streams = _u16(VIDEO_PID)
    coding = bytes([video.coding, video_format << 4 | frame_rate, 3 << 4, video.colours, 0]) + \
        isrc + bytes(4)
    streams += _u8(len(coding)) + coding
    for k, tr in enumerate(audio):
        coding = _audio_attr(tr) + isrc + bytes(4)
        streams += _u16(AUDIO_PID + k) + _u8(len(coding)) + coding
    for k, lang in enumerate(pg):
        coding = _pg_attr(lang) + isrc + bytes(4)
        streams += _u16(PG_PID + k) + _u8(len(coding)) + coding
    if ig:
        coding = _pg_attr("und", CODING_IG) + isrc + bytes(4)
        streams += _u16(IG_PID) + _u8(len(coding)) + coding
    prog = _u8(0) + _u8(1) + _u32(0) + _u16(PMT_PID) + \
        _u8(1 + len(audio) + len(pg) + int(ig)) + _u8(0) + streams
    prog = _u32(len(prog)) + prog
    return _file(version, info, seq, prog, ep_map(scan.entries))


def _sequence(pcr_pid, start, end):
    """SequenceInfo() of one unbroken arrival and system time sequence."""
    seq = _u8(0) + _u8(1) + _u32(0) + _u8(1) + _u8(0) + _u16(pcr_pid) + _u32(0) + _u32(start) + _u32(end)
    return _u32(len(seq)) + seq


def _file(version, info, seq, prog, ep):
    cpi = _u16(1) + ep                            # 12 reserved bits, CPI_type 1 (EP map)
    cpi = _u32(len(cpi)) + cpi
    parts = [info, seq, prog, cpi, _u32(0)]       # (the last one: no clip marks)
    pos, offsets, body = 40, [], b""
    for part in parts:
        offsets.append(pos)
        part = _pad(part, 4)
        body += part
        pos += len(part)
    return b"HDMV" + version + b"".join(_u32(o) for o in offsets[1:]) + _u32(0) + \
        bytes(12) + body


@dataclasses.dataclass
class ClipInfo:
    """What read_clpi reads from a clip's information."""
    version: bytes        # b"0200"; b"0300" on a disc of 2160 lines
    ts_rate: int          # bytes/s
    packets: int          # 192-byte source packets
    sequences: tuple      # how many arrival time, system time and program sequences it has
    pcr_pid: int
    pmt_pid: int
    start: int            # 45 kHz: where its pictures start ...
    end: int              # ... and end (presentation_start_time and _end_time)
    streams: list         # StreamEntry of every stream, as a playlist would list them
    entries: list         # [(pts, spn, code)] of the key frames: the time in 90 kHz without its low
                          # 9 bits, the packet, and 4 bits (I_end_position_offset and a flag)
    kind: bytes           # the first 4 bytes of ClipInfo(): clip_stream_type, application_type
    ts_type: bytes        # TS_type_info_block(), with its length
    program: bytes        # ProgramInfo(), with its length


class _Part:
    """The bytes of a part of the file, read one field after another."""

    def __init__(self, data, name):
        self.data, self.name, self.at = data, name, 0

    def take(self, n):
        if self.at + n > len(self.data):
            raise BdmvError(f"the clip information is damaged: its {self.name} ends too early")
        self.at += n
        return self.data[self.at - n:self.at]

    def int(self, n):
        return int.from_bytes(self.take(n), "big")


def _part(data, at, name):
    """The part at byte `at`: 4 bytes that say its length, then as many."""
    p = _Part(data, name)
    p.at = min(at, len(data))
    return _Part(p.take(p.int(4)), name)


def read_clpi(data):
    """A clip's information (.clpi, as bytes) read back: a ClipInfo. BdmvError
    for a file that is no clip information or is damaged, and for one without
    a map of its video's key frames."""
    data = bytes(data)
    if data[:4] != b"HDMV" or not data[4:8].isdigit() or len(data) < 40:
        raise BdmvError("this is not the clip information (.clpi) of a Blu-ray clip")
    starts = [int.from_bytes(data[k:k + 4], "big") for k in (8, 12, 16)]
    info = _part(data, 40, "clip description")
    head = info.take(4)
    info.take(4)                                 # (is_ATC_delta: joins with other clips)
    ts_rate, packets = info.int(4), info.int(4)
    info.take(128)
    n = info.int(2)
    ts_type = _u16(n) + info.take(n)
    seq = _part(data, starts[0], "table of time sequences")
    seq.take(1)
    arrival, system, first = seq.int(1), 0, None
    for _ in range(arrival):
        seq.take(4)
        n = seq.int(1)
        seq.take(1)
        system += n
        for _ in range(n):
            pcr_pid = seq.int(2)
            seq.take(4)
            span = (pcr_pid, seq.int(4), seq.int(4))
            first = first or span
    if first is None:
        raise BdmvError("the clip information names no time sequence")
    prog = _part(data, starts[1], "table of streams")
    prog.take(1)
    programs, pmt_pid, streams = prog.int(1), 0, []
    for k in range(programs):
        prog.take(4)
        pid, n = prog.int(2), prog.int(1)
        prog.take(1)
        for _ in range(n):
            stream, coding = prog.int(2), prog.take(prog.int(1)) + bytes(5)
            if k == 0:
                # (a video's third byte here, its aspect ratio, is in no playlist)
                streams.append(StreamEntry(stream, coding[:2] + coding[3:5] + b"\0"
                                           if coding[0] in VIDEO_CODINGS else coding[:5]))
        pmt_pid = pmt_pid or pid
    cpi = _part(data, starts[2], "map of key frames")
    entries = _read_ep(cpi.data[2:], packets) if len(cpi.data) > 2 else []
    if not entries:
        raise BdmvError("the clip information has no map of its video's key frames")
    if not ts_rate:
        raise BdmvError("the clip information gives a transport rate of 0")
    return ClipInfo(data[4:8], ts_rate, packets, (arrival, system, programs), first[0], pmt_pid, first[1],
                    first[2], streams, entries, head, ts_type, _u32(len(prog.data)) + prog.data)


def _read_ep(data, packets):
    """The key frames of EP_map() `data`, of the stream VIDEO_PID, or []."""
    ep = _Part(data, "map of key frames")
    ep.take(1)
    at = None
    for _ in range(ep.int(1)):
        pid, counts, start = ep.int(2), ep.int(6), ep.int(4)
        if pid == VIDEO_PID and counts >> 34 & 0xF == 1:
            at, n_coarse, n_fine = start, counts >> 18 & 0xFFFF, counts & 0x3FFFF
    if at is None:
        return []
    ep.at = min(at, len(data))
    fine_at = at + ep.int(4)
    coarse = [(ep.int(4), ep.int(4)) for _ in range(n_coarse)]
    ep.at = min(fine_at, len(data))
    fine = [ep.int(4) for _ in range(n_fine)]
    if [c[0] >> 14 for c in coarse[:1]] != [0] * bool(fine) or \
            any(a[0] >> 14 >= b[0] >> 14 for a, b in zip(coarse, coarse[1:])):
        raise BdmvError("the clip information is damaged: its map of key frames is out of order")
    out, k = [], 0
    for i, v in enumerate(fine):
        if k + 1 < len(coarse) and i == coarse[k + 1][0] >> 14:
            k += 1
        # (bit 19 of a time is in both; the fine entry's counts)
        pts = (coarse[k][0] & 0x3FFE) << 19 | (v >> 17 & 0x7FF) << 9
        spn = coarse[k][1] & 0xFFFE0000 | v & 0x1FFFF
        if spn >= packets or (out and (pts <= out[-1][0] or spn <= out[-1][1])):
            raise BdmvError("the clip information is damaged: its map of key frames is out of order")
        out.append((pts, spn, v >> 28))
    return out
