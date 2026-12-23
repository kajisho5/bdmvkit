"""A part of a clip as a clip of its own, with its clip information made
anew: for a title that is a piece of a disc's clip and is used again as it is
(program.ReadyPiece). Nothing is encoded, and no packet that stays changes a
byte of its picture or sound."""

import bisect
import dataclasses
import os

from .clip import _ep_map, _file, _sequence, read_clpi
from .errors import BdmvError
from .formats import NULL_PID, PG_PID, VIDEO_PID
from .hdmv import _u16, _u32
from .m2ts import _pts, missing_packets, null_packets

CHUNK = 8192                    # source packets read at a time
AFTER = 90000                   # how long after its end a part goes on being read (90 kHz: 1 s)
FRAME = {1: 3753, 2: 3750, 3: 3600, 4: 3003, 6: 1800, 7: 1501}   # a picture's 90 kHz ticks, by rate code
PG_START = 0x16                 # the segment a picture subtitle begins with (pgs.PCS)


@dataclasses.dataclass
class Cut:
    """What cut_clip made."""
    clpi: bytes                 # the new clip's information
    packets: int                # its source packets, whole aligned units
    start: int                  # 45 kHz: the first picture that can be shown ...
    end: int                    # ... and the end of the last (between them the part asked for)


def payload_at(pkt):
    """Where the payload of a 192-byte source packet starts (192: none)."""
    if not pkt[7] & 0x10:
        return 192
    return min(192, 9 + pkt[8]) if pkt[7] & 0x20 else 8


def picture_time(pkt):
    """The time (PTS, 90 kHz) of the video PES packet that starts in this
    source packet, or None."""
    q = payload_at(pkt)
    if pkt[4] != 0x47 or (pkt[5] & 0x1F) << 8 | pkt[6] != VIDEO_PID or not pkt[5] & 0x40 or \
            q + 14 > 192 or pkt[q:q + 3] != b"\0\0\1" or not pkt[q + 7] & 0x80:
        return None
    return _pts(pkt, q + 9)


def key_time(f, spn, path):
    """The time of the key frame that starts at packet `spn` of the open clip
    `f`, where its clip information says one does."""
    f.seek(spn * 192)
    pkt = f.read(192)
    pts = picture_time(pkt) if len(pkt) == 192 else None
    if pts is None:
        raise BdmvError(f"{path}: no picture starts at packet {spn}, where its clip information says "
                        "one does")
    return pts


def check_size(path, info):
    """BdmvError unless the clip has the packets its information counts."""
    size = os.path.getsize(path)
    if size != info.packets * 192:
        raise BdmvError(f"{path} has {size} bytes, and its clip information counts {info.packets} "
                        "packets of 192 bytes: it was cut off or changed")


def check_sequences(path, info):
    """BdmvError for a clip whose times do not run through from its start to
    its end, or whose streams change on the way."""
    if info.sequences != (1, 1, 1):
        a, s, p = info.sequences
        raise BdmvError(f"{path}: its times or its streams start anew within the clip ({a} arrival time, "
                        f"{s} system time and {p} program sequences); only a clip with one of each can be "
                        "used as it is")


class _Sections:
    """The source packets of the last whole table section of each PID."""

    def __init__(self, pids):
        self.whole = {}
        self.open = {pid: None for pid in pids}

    def feed(self, pid, pkt):
        if pid not in self.open:
            return
        q = payload_at(pkt)
        if q >= 192:
            return
        if pkt[5] & 0x40:
            self.open[pid] = ([], bytearray())
            q = min(192, q + 1 + pkt[q])
        if self.open[pid] is None:
            return
        packets, data = self.open[pid]
        packets.append(pkt)
        data += pkt[q:]
        if len(data) >= 3 and len(data) >= 3 + ((data[1] & 0x0F) << 8 | data[2]):
            self.whole[pid] = packets
            self.open[pid] = None


def _tables(f, before, pmt_pid, path):
    """The packets of the last PAT and PMT of the clip that end before packet
    `before`."""
    window = CHUNK
    while True:
        first = max(0, before - window)
        f.seek(first * 192)
        data = f.read((before - first) * 192)
        tables = _Sections((0, pmt_pid))
        for off in range(0, len(data) - 191, 192):
            pkt = data[off:off + 192]
            tables.feed((pkt[5] & 0x1F) << 8 | pkt[6], pkt)
        if len(tables.whole) == 2:
            return tables.whole[0] + tables.whole[pmt_pid]
        if not first:
            raise BdmvError(f"{path}: no program map table before packet {before}")
        window *= 4


def _length(pid, pkt, q, tables):
    """How many payload bytes, from the one at `q` on, belong to what starts
    in this packet: a PES packet or a table section; None when it does not
    say."""
    if pid in tables:
        s = q + 1 + pkt[q]
        return s + 3 - q + ((pkt[s + 1] & 0x0F) << 8 | pkt[s + 2]) if s + 3 <= 192 else None
    if q + 6 > 192 or pkt[q:q + 3] != b"\0\0\1":
        return None
    return 6 + (pkt[q + 4] << 8 | pkt[q + 5]) if pkt[q + 4] or pkt[q + 5] else None


def cut_clip(clip, clpi, first, end, out, progress=None):
    """Write the part of the clip `clip` (.m2ts) from `first` to `end` as the
    clip `out`, a new file, and return its Cut. `clpi`: the clip's
    information, as bytes; `first`, `end`: 45 kHz on the clip's own time line
    (a play item's IN and OUT), which the new clip keeps, so that they stay
    what they are. `progress`, called with (packets read, of how many) after
    each piece, may raise to stop; whatever stops it, no `out` is left.

    The part starts at the key frame at or before `first` and goes on to the
    first key frame at least a second after `end`, so that the sound and the
    subtitles that arrive later than the pictures are in it. Then:

    * the last program association and map tables before it are put in front;
    * packets that go on with something begun before the part are left out,
      and a picture subtitle's until one begins with its composition (so a
      subtitle that began before that key frame is not in the part, though it
      would still be on the screen: as when a player jumps to that key frame.
      To have it, let the part start before the subtitle does);
    * what the end breaks off (a sound frame's PES packet, a subtitle's
      segment) becomes null packets;
    * null packets fill the last aligned unit.

    Pictures shown before the first key frame lean on the pictures cut away
    and cannot be decoded; they lie before `first`, and the new clip
    information starts at the key frame. It has the streams of the old one as
    they are, one time sequence and the key frames of the part."""
    info = read_clpi(clpi)
    check_size(clip, info)
    check_sequences(clip, info)
    if not 0x10 <= info.pmt_pid < NULL_PID:
        raise BdmvError(f"{clip}: its clip information has the program map table at PID {info.pmt_pid:#06x}, where "
                        "none can be (0x0010 to 0x1ffe)")
    if not info.start <= first < end <= info.end:
        raise BdmvError(f"{clip}: the part from {first} to {end} (45 kHz) is not within the clip, which "
                        f"goes from {info.start} to {info.end}")
    with open(clip, "rb") as f:
        times = [e[0] for e in info.entries]
        i = bisect.bisect_right(times, 2 * first + 1) - 1
        # (an entry leaves out the low bits of its key frame's time)
        while i > 0 and key_time(f, info.entries[i][1], clip) // 2 > first:
            i -= 1
        i = max(i, 0)
        a = info.entries[i][1] if i else 0
        start = key_time(f, a, clip) // 2 if i else info.start
        j = next((j for j in range(i + 1, len(times)) if times[j] >= 2 * end + AFTER), None)
        b = info.packets if j is None else info.entries[j][1]
        entries = info.entries[i:j]
        head = _tables(f, a, info.pmt_pid, clip) if a else []
        try:
            with open(out, "xb") as g:
                spns, last, latest = _copy(f, g, clip, info, a, b, head, [e[1] for e in entries], progress)
                fill = missing_packets(last[0])
                g.write(null_packets(fill, last[1], info.ts_rate))
        except FileExistsError:
            raise
        except BaseException:
            os.remove(out)
            raise
    if j is None:
        stop = info.end
    else:
        rate = next((s.attributes[1] & 15 for s in info.streams if s.kind == "video"), 0)
        stop = min(info.end, max(end, (latest + FRAME.get(rate, 3003)) // 2))
    packets = last[0] + fill
    # (is_ATC_delta 0: a join with another clip, if the old one had any, is not
    # that of the part)
    what = info.kind + _u32(0) + _u32(info.ts_rate) + _u32(packets) + bytes(128) + info.ts_type
    made = _file(info.version, _u32(len(what)) + what, _sequence(info.pcr_pid, start, stop), info.program,
                 _ep_map([(e[0], spn, e[2]) for e, spn in zip(entries, spns)]))
    return Cut(made, packets, start, stop)


def _copy(f, g, clip, info, a, b, head, keys, progress):
    """Packets a..b of `f` after those of `head`, into `g`: ([the packet
    numbers in `g` of the packets `keys`], (packets written, the arrival time
    of the last), the latest picture's time)."""
    step = -(-188 * 27_000_000 // info.ts_rate)
    tables = (0, info.pmt_pid)
    begun, whole = set(), a == 0
    open_ = {}                  # PID -> [its bytes still to come (None: not said), where its packets are]
    n, latest, spns, keys = 0, 0, [], iter(keys)
    key = next(keys, None)
    f.seek(a * 192)
    spn, arrival = a, 0
    while spn < b:
        data = f.read(min(CHUNK, b - spn) * 192)
        if not data or len(data) % 192:
            raise BdmvError(f"{clip} ends before its last packet")
        out = bytearray()
        if spn == a:
            arrival = int.from_bytes(data[:4], "big")
            for k, pkt in enumerate(head):
                # (each a packet's time after the one before, the last just before the part)
                at = arrival & 0xC0000000 | (arrival - step * (len(head) - k)) & 0x3FFFFFFF
                out += at.to_bytes(4, "big") + pkt[4:]
        for off in range(0, len(data), 192):
            pkt = data[off:off + 192]
            here = spn + off // 192
            if pkt[4] != 0x47:
                raise BdmvError(f"{clip}: lost sync at packet {here}")
            if pkt[7] & 0xC0:
                raise BdmvError(f"{clip}: packet {here} is scrambled; a copy-protected clip is not cut")
            pid = (pkt[5] & 0x1F) << 8 | pkt[6]
            starts = pkt[5] & 0x40
            if here == key:
                pts = picture_time(pkt)
                if pts is None:
                    raise BdmvError(f"{clip}: no picture starts at packet {here}, where its clip "
                                    "information says one does")
                spns.append(n + len(out) // 192)
                key = next(keys, None)
            q = payload_at(pkt)
            if q < 192 and pid != NULL_PID:
                if starts and pid not in begun and not whole and PG_PID <= pid < PG_PID + 32:
                    s = q + 9 + pkt[q + 8] if q + 9 <= 192 else 192
                    starts = s < 192 and pkt[s] == PG_START
                if starts:
                    begun.add(pid)
                elif pid not in begun and not whole:
                    continue
                if pid == VIDEO_PID:
                    pts = picture_time(pkt)
                    if pts is not None:
                        latest = max(latest, pts)
                elif pid != info.pcr_pid:
                    if starts:
                        open_[pid] = [_length(pid, pkt, q, tables), []]
                    if pid in open_:
                        rest = open_[pid]
                        rest[1].append(n + len(out) // 192)
                        if rest[0] is not None:
                            rest[0] -= 192 - q
            arrival = int.from_bytes(pkt[:4], "big")
            out += pkt
        g.write(out)
        n += len(out) // 192
        spn += len(data) // 192
        if progress:
            progress(spn - a, b - a)
    if b < info.packets:
        for left, places in open_.values():
            for place in places if left is None or left > 0 else ():
                g.seek(place * 192 + 4)
                g.write(null_packets(1, 0, info.ts_rate)[4:])
        g.seek(0, os.SEEK_END)
    return spns, (n, arrival & 0x3FFFFFFF), latest
