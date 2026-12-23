"""A part of a clip made a clip of its own (cut.cut_clip): which packets it
has, its clip information made anew, and, where ffmpeg is installed, that the
part's pictures and sound are the source's."""

import dataclasses
import os
import struct
import subprocess
import unittest

from bdmvkit import BdmvError
from bdmvkit.clip import clpi, read_clpi
from bdmvkit.cut import cut_clip
from bdmvkit.encode import encode_clip
from bdmvkit.formats import VideoStream
from bdmvkit.m2ts import fill_last_unit, null_packets, scan_m2ts
from tests.test_angles import source
from tests.test_disc import ENCODE_OK, subtitle_sup
from tests.test_rust_parity import STREAMS, crc32, packet, pes_pts, picture, pmt_packets, pmt_section
from tests.test_tail import Files

AC3, LPCM = 0x81, 0x80
FRAME = 3003                                    # 29.97
SOUND = [(AC3, 2, "eng"), (LPCM, 2, "jpn")]


def pat_packets(pmt_pid=0x0100):
    body = bytes([0, 0xB0, 13, 0, 1, 0xC1, 0, 0, 0, 1, 0xE0 | pmt_pid >> 8, pmt_pid & 0xFF])
    return pmt_packets(body + crc32(body).to_bytes(4, "big"), pid=0)


def pes(pid, pts, size, first=b"", stream=0xBD):
    """A PES packet that says how long it is, over the packets it needs."""
    data = b"\0\0\1" + bytes([stream]) + (8 + size).to_bytes(2, "big") + b"\x80\x80\x05" + pes_pts(pts) + \
        (first + bytes([pts & 0xFF]) * size)[:size]
    return [packet(pid, data[k:k + 184], pusi=not k) for k in range(0, len(data), 184)]


def clip(gops=8, per_gop=15, start=900_000, tables=2):
    """A clip with everything a cut meets: B pictures shown before the key
    frame they follow, sound that arrives half a second late in PES packets
    over three source packets, subtitles whose segments are PES packets of
    their own, tables before every `tables`-th GOP. Every packet has its own
    arrival time."""
    out = []
    order = [2, 0, 1] + [k + (2 if k % 3 == 0 else -1) for k in range(3, per_gop)]
    for g in range(gops):
        if g % tables == 0:
            out += [pat_packets(), pmt_packets(pmt_section(STREAMS))]
        for k in range(per_gop):
            t = start + FRAME * (g * per_gop + order[k])
            out += [picture(t, key=k == 0, pcr=k == 0), packet(0x1011, bytes([g * 16 + k]) * 184)]
            sound = pes(0x1100, max(start, t - 45000), 400)
            out += [sound[0], packet(0x1011, b"\x55" * 184), sound[1], *pes(0x1101, max(start, t - 45000), 100),
                    sound[2]]
            if k == 1:
                out += pes(0x1200, t, 11, b"\x16") + pes(0x1200, t, 30, b"\x15")
            if k == 2 and g % 2:
                out += pes(0x1200, t, 3, b"\x80\0\0")
    data = bytearray(b"".join(out))
    for n in range(len(data) // 192):
        data[192 * n:192 * n + 4] = (0x40000000 | (0x3FFF0000 + 900 * n) & 0x3FFFFFFF).to_bytes(4, "big")
    return bytes(data)


def information(path, audio=SOUND, pg=("eng",), video=None, codes=(4, 4)):
    return clpi(scan_m2ts(path), *codes, audio, pg, **({"video": video} if video else {}))


def packets(data):
    return [data[k:k + 192] for k in range(0, len(data), 192)]


def pid(p):
    return (p[5] & 0x1F) << 8 | p[6]


class TestCut(Files):
    def setUp(self):
        super().setUp()
        self.clip = self.make("c.m2ts", clip())
        fill_last_unit(self.clip)
        self.data = self.read("c.m2ts")
        self.clpi = information(self.clip)
        self.keys = scan_m2ts(self.clip).entries

    def cut(self, first, end, name="cut.m2ts", clpi=None, **kw):
        return cut_clip(self.clip, clpi or self.clpi, first, end, self.path(name), **kw)

    def test_the_information_read_back(self):
        info, scan = read_clpi(self.clpi), scan_m2ts(self.clip)
        self.assertEqual((info.version, info.ts_rate, info.packets, info.sequences, info.pcr_pid, info.pmt_pid),
                         (b"0200", 6_000_000, scan.packets, (1, 1, 1), 0x1011, 0x0100))
        self.assertEqual((info.start, info.end), (scan.first_pts // 2, scan.end_pts // 2))
        self.assertEqual([(p >> 9, s) for p, s, _ in info.entries], [(p >> 9, s) for p, s, _ in scan.entries])
        self.assertEqual([(s.pid, s.kind, s.lang, s.attributes.hex()) for s in info.streams],
                         [(0x1011, "video", b"", "1b44000000"), (0x1100, "audio", b"eng", "8131656e67"),
                          (0x1101, "audio", b"jpn", "80316a706e"), (0x1200, "pg", b"eng", "90656e6700")])

    def test_a_long_map_of_key_frames(self):
        # over the places where the times' and the packets' upper bits change
        entries = [(900 + 45045 * k, 7 + 30011 * k, 100_000 * (k % 15)) for k in range(400)]
        scan = dataclasses.replace(scan_m2ts(self.clip), entries=entries, packets=400 * 30011)
        self.assertEqual([(p, s) for p, s, _ in read_clpi(clpi(scan, 4, 4, [])).entries],
                         [(p >> 9 << 9, s) for p, s, _ in entries])

    def test_all_of_a_clip_is_the_clip(self):
        info = read_clpi(self.clpi)
        got = self.cut(info.start, info.end)
        self.assertEqual(self.read("cut.m2ts"), self.data)
        self.assertEqual(got.clpi, self.clpi)
        self.assertEqual((got.packets, got.start, got.end), (info.packets, info.start, info.end))
        # a clip that does not end on a whole unit gets one
        short = self.make("short.m2ts", self.data[:-192 * 3])
        got = cut_clip(short, information(short), info.start, info.end, self.path("whole.m2ts"))
        self.assertEqual((os.path.getsize(self.path("whole.m2ts")) % 6144, got.packets), (0, info.packets))
        self.assertEqual(read_clpi(got.clpi).packets, info.packets)

    def test_the_packets_of_a_part(self):
        # from a picture in the middle of the fourth GOP to one in the fifth:
        # from the key frame before it to the first a second after its end
        first, end = self.keys[3][0] // 2 + 5000, self.keys[4][0] // 2 + 9000
        a = self.keys[3][1]
        b = next(s for p, s, _ in self.keys if p >= 2 * end + 90000)
        self.assertEqual(b, self.keys[7][1])
        got = self.cut(first, end)
        new, old = packets(self.read("cut.m2ts")), packets(self.data)
        self.assertEqual((len(new), len(new) % 32), (got.packets, 0))
        # the tables stand in front, each a packet's time before the next
        self.assertEqual([pid(p) for p in new[:3]], [0, 0x0100, 0x1011])
        self.assertEqual([p[4:] for p in new[:2]], [p[4:] for p in old[self.keys[2][1] - 2:self.keys[2][1]]])
        stamps = [struct.unpack(">I", p[:4])[0] for p in new[:3]]
        self.assertEqual([s & 0x3FFFFFFF for s in stamps], [(stamps[2] - 846 * k) & 0x3FFFFFFF for k in (2, 1, 0)])
        self.assertEqual({s >> 30 for s in stamps}, {1})
        # then the packets of the part, but what goes on with something begun before it
        kept, begun = [], set()
        for p in old[a:b]:
            if p[5] & 0x40 and (pid(p) != 0x1200 or p[8 + (1 + p[8] if p[7] & 0x20 else 0) + 14] == 0x16):
                begun.add(pid(p))
            if pid(p) in begun:
                kept.append(p)
        self.assertLess(len(kept), b - a + 1)
        body = new[2:2 + len(kept)]
        self.assertEqual([x for x in zip(body, kept) if x[0] != x[1] and pid(x[0]) != 0x1FFF], [])
        # ... and what the end breaks off is null packets that arrive when it did
        nulls = [(x, y) for x, y in zip(body, kept) if x != y]
        for x, y in nulls:
            self.assertEqual(x, y[:4] + null_packets(1, 0)[4:])
        self.assertEqual([p[4:8] for p in new[2 + len(kept):]], [b"\x47\x1f\xff\x10"] * (len(new) - 2 - len(kept)))

    def test_nothing_is_broken_off(self):
        # an end in the middle of the sound: every PES packet left is whole
        k = self.keys[7][1]
        late = packets(self.data)
        # (the key frame moved before the last packet of the sound before it)
        late[k - 3:k + 1] = [late[k], *late[k - 3:k]]
        at = self.make("late.m2ts", b"".join(late))
        end = self.keys[4][0] // 2 + 9000
        cut_clip(at, information(at), self.keys[3][0] // 2, end, self.path("cut.m2ts"))
        new = packets(self.read("cut.m2ts"))
        for want in (0x1100, 0x1101, 0x1200):
            sizes, need = 0, None
            for p in new:
                if pid(p) == want:
                    q = 8 + (1 + p[8] if p[7] & 0x20 else 0)
                    if p[5] & 0x40:
                        self.assertEqual(sizes, need or 0, hex(want))
                        sizes, need = 0, 6 + int.from_bytes(p[q + 4:q + 6], "big")
                    self.assertIsNotNone(need, hex(want))
                    sizes += 192 - q
            self.assertEqual(sizes, need, hex(want))
        self.assertGreater([pid(p) for p in new].count(0x1FFF), 0)

    def test_the_new_information(self):
        first, end = self.keys[3][0] // 2 + 5000, self.keys[4][0] // 2 + 9000
        got = self.cut(first, end)
        old, info, scan = read_clpi(self.clpi), read_clpi(got.clpi), scan_m2ts(self.path("cut.m2ts"))
        self.assertEqual(info.packets, scan.packets)
        self.assertEqual([(p, s) for p, s, _ in info.entries], [(p >> 9 << 9, s) for p, s, _ in scan.entries])
        self.assertEqual([e[2] for e in info.entries], [e[2] for e in old.entries[3:7]])
        self.assertEqual((info.start, info.end), (got.start, got.end))
        # it starts at the key frame: the two pictures shown before that lean
        # on what was cut away
        self.assertEqual(info.start, self.keys[3][0] // 2)
        self.assertEqual(scan.first_pts, self.keys[3][0] - 2 * FRAME)
        self.assertEqual(info.end, scan.end_pts // 2)
        self.assertLessEqual(end, info.end)
        self.assertEqual((info.version, info.kind, info.ts_type, info.program, info.streams, info.sequences),
                         (old.version, old.kind, old.ts_type, old.program, old.streams, (1, 1, 1)))
        # the same as the information bdmvkit makes of the new clip itself, but the start
        made = clpi(dataclasses.replace(scan, first_pts=self.keys[3][0]), 4, 4, SOUND, ("eng",))
        self.assertEqual(read_clpi(made), dataclasses.replace(info, entries=read_clpi(made).entries))

    def test_from_the_start_and_to_the_end(self):
        info = read_clpi(self.clpi)
        got = self.cut(info.start, info.start + 1000, "a.m2ts")
        a = self.read("a.m2ts")
        self.assertEqual(a[:192 * 100], self.data[:192 * 100])
        self.assertEqual(got.start, info.start)
        got = self.cut(info.end - 1000, info.end, "b.m2ts")
        old, new = ([p for p in packets(d) if pid(p) != 0x1FFF] for d in (self.data, self.read("b.m2ts")))
        self.assertEqual(new[-100:], old[-100:])
        self.assertEqual((got.start, got.end), (self.keys[7][0] // 2, info.end))

    def test_the_low_bits_of_a_key_frame(self):
        # the map leaves out the low 9 bits of a time: a part that starts just
        # before a key frame starts at the one before that
        k = next(k for k in range(2, 6) if self.keys[k][0] & 0x1FF > 4)
        first = self.keys[k][0] // 2
        self.assertEqual(self.cut(first, first + 100, "a.m2ts").start, first)
        self.assertEqual(self.cut(first - 1, first + 100, "b.m2ts").start, self.keys[k - 1][0] // 2)

    def test_progress_and_stopping(self):
        seen = []
        first, end = self.keys[3][0] // 2, self.keys[4][0] // 2
        self.cut(first, end, progress=lambda done, of: seen.append((done, of)))
        self.assertEqual(seen[-1][0], seen[-1][1])

        def stop(done, of):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.cut(first, end, "stopped.m2ts", progress=stop)
        self.assertFalse(os.path.exists(self.path("stopped.m2ts")))

    def test_never_over_a_file(self):
        with self.assertRaises(FileExistsError):
            self.cut(self.keys[3][0] // 2, self.keys[4][0] // 2, "c.m2ts")
        self.assertEqual(self.read("c.m2ts"), self.data)

    def refused(self, words, first=None, end=None, clip=None, clpi=None):
        first = self.keys[3][0] // 2 if first is None else first
        end = self.keys[4][0] // 2 if end is None else end
        with self.assertRaisesRegex(BdmvError, words):
            cut_clip(clip or self.clip, clpi or self.clpi, first, end, self.path("no.m2ts"))
        self.assertFalse(os.path.exists(self.path("no.m2ts")))

    def test_refused(self):
        info = read_clpi(self.clpi)
        self.refused("not within the clip", first=info.start - 1)
        self.refused("not within the clip", end=info.end + 1)
        self.refused("not within the clip", first=info.start + 9, end=info.start + 9)
        self.refused("cut off or changed", clip=self.make("s.m2ts", self.data[:-6144]))
        self.refused("cut off or changed", clip=self.make("o.m2ts", self.data + b"x"))
        k = self.keys[4][1] + 5
        for at, byte, words in ((4, 0, "lost sync at packet"), (7, 0x90, "scrambled")):
            bad = bytearray(self.data)
            bad[192 * k + at] = byte
            self.refused(words, clip=self.make("bad.m2ts", bytes(bad)))
        # a map that names packets where no picture starts
        scan = scan_m2ts(self.clip)
        moved = dataclasses.replace(scan, entries=[(p, s + 1, n) for p, s, n in scan.entries])
        self.refused("no picture starts at packet", clpi=clpi(moved, 4, 4, SOUND, ("eng",)))
        # no tables to put in front
        data = b"".join(p for p in packets(self.data) if pid(p) != 0)
        at = self.make("notables.m2ts", data)
        self.refused("no program map table before", clip=at, clpi=information(at))
        # two time sequences
        seq = struct.unpack_from(">I", self.clpi, 8)[0]
        two = bytearray(self.clpi)
        n = struct.unpack_from(">I", two, seq)[0]
        two[seq + 10] = 2
        two[seq + 4 + n:seq + 4 + n] = two[seq + 12:seq + 26] + b"\0\0"
        two[seq:seq + 4] = (n + 14).to_bytes(4, "big")
        for k in (12, 16, 20):
            two[k:k + 4] = (struct.unpack_from(">I", two, k)[0] + 16).to_bytes(4, "big")
        self.refused("2 system time", clpi=bytes(two))

    def test_a_map_table_where_none_can_be(self):
        # (0 is the association table's: with it the part would get that table twice and no map)
        at = int.from_bytes(self.clpi[12:16], "big") + 10
        self.assertEqual(self.clpi[at:at + 2], b"\x01\0")
        for where in (0, 0x0F, 0x1FFF):
            clpi = self.clpi[:at] + where.to_bytes(2, "big") + self.clpi[at + 2:]
            for first, end in ((self.keys[3][0] // 2, self.keys[4][0] // 2), (self.keys[0][0] // 2, self.keys[1][0] // 2)):
                with self.subTest(pid=where, first=first), self.assertRaises(BdmvError) as e:
                    self.cut(first, end, clpi=clpi)
                self.assertIn(f"has the program map table at PID {where:#06x}, where none can be", e.exception.message)
                self.assertFalse(os.path.exists(self.path("cut.m2ts")))

    def test_damaged_information(self):
        # cut at each length, and each byte changed: read or refused in words
        for k in range(len(self.clpi)):
            for data in (self.clpi[:k], self.clpi[:k] + bytes([self.clpi[k] ^ 0xFF]) + self.clpi[k + 1:]):
                try:
                    read_clpi(data)
                except BdmvError:
                    pass
        for k in range(0, len(self.clpi) - 6):
            with self.assertRaises(BdmvError):
                read_clpi(self.clpi[:k])


def decoded(path, stream, copy=False):
    """{time: MD5} of a stream's pictures (or of its packets, copied)."""
    out = subprocess.run(["ffmpeg", "-v", "error", "-copyts", "-i", path, "-map", f"0:{stream}"] +
                         (["-c", "copy"] if copy else ["-fps_mode", "passthrough"]) + ["-f", "framemd5", "-"],
                         capture_output=True, text=True, check=True).stdout
    lines = [line for line in out.splitlines() if not line.startswith("#tb")]
    num, den = map(int, next(line for line in out.splitlines() if line.startswith("#tb 0")).split(": ")[1].split("/"))
    return {round(int(x[2]) * num / den * 90000): x[5].strip()
            for x in (line.split(",") for line in lines if not line.startswith("#"))}


def mpeg2(path, seconds=5):
    """An MPEG-2 1080i clip as recorders make it (open GOPs), AC-3 and 5.1
    LPCM, on whole aligned units; returns its clip information."""
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=1920x1080:rate=30000/1001:d={seconds}",
         "-f", "lavfi", "-i", f"sine=f=440:d={seconds}:r=48000", "-map", "0", "-map", "1", "-map", "1",
         "-c:v", "mpeg2video", "-pix_fmt", "yuv420p", "-b:v", "12M", "-maxrate", "20M", "-bufsize", "9M",
         "-g", "15", "-bf", "2", "-flags", "+ilme+ildct", "-top", "1", "-c:a:0", "ac3", "-b:a:0", "192k",
         "-ac:a:0", "2", "-c:a:1", "pcm_bluray", "-ac:a:1", "6", "-streamid", "0:4113", "-streamid", "1:4352",
         "-streamid", "2:4353", "-f", "mpegts", "-mpegts_m2ts_mode", "1", "-mpegts_pmt_start_pid", "256", path],
        check=True, capture_output=True)
    fill_last_unit(path)
    return information(path, [(AC3, 2, "jpn"), (LPCM, 6, "eng")], (), VideoStream(0x02))


@unittest.skipUnless(ENCODE_OK, "needs ffmpeg with libx264")
class TestCutPlays(Files):
    def same(self, path, info, first, end, streams):
        cut_clip(path, info, first, end, self.path("cut.m2ts"))
        for stream, copy in streams:
            old, new = (decoded(p, stream, copy) for p in (path, self.path("cut.m2ts")))
            # (a sound frame that starts before the part's end is in it whole)
            want = {t: v for t, v in old.items() if 2 * first <= t < 2 * end}
            got = {t: v for t, v in new.items() if 2 * first <= t < 2 * end}
            self.assertGreater(len(want), 20, stream)
            self.assertEqual(got, want, stream)

    def test_mpeg2_with_open_gops(self):
        path = self.path("m.m2ts")
        info = mpeg2(path)
        start = read_clpi(info).start
        self.same(path, info, start + 45000 * 6 // 5, start + 45000 * 5 // 2,
                  [("v:0", False), ("a:0", True), ("a:1", True)])

    def test_h264_with_subtitles(self):
        path = encode_clip(source(self.path("s.mp4"), 6, "testsrc2", 440), self.path("h.m2ts"),
                           sups=[subtitle_sup(self.path("s.sup"), 2.5, 3.2)], fast=True)
        info = information(path, [(AC3, 2, "eng")], ("jpn",), codes=(6, 1))
        start = read_clpi(info).start
        self.same(path, info, start + 45000 * 2, start + 45000 * 4, [("v:0", False), ("a:0", True)])
        old, new = (decoded(p, "s:0", True) for p in (path, self.path("cut.m2ts")))
        self.assertEqual(new, {t: v for t, v in old.items() if t >= 2 * (start + 45000)})
        self.assertGreaterEqual(len(new), 2)
        # a subtitle on the screen where the part starts is in it when it
        # begins after the key frame before that, and not when it began earlier
        key = max(k for k, _, _ in read_clpi(info).entries if k <= 2 * start + 90000 * 5 // 2) - 2 * start
        self.assertLess(key, 90000 * 5 // 2)
        for at, there in ((2.9, True), (3.15, False)):
            os.remove(self.path("cut.m2ts"))
            cut = cut_clip(path, info, start + int(45000 * at), start + 45000 * 4, self.path("cut.m2ts"))
            new = decoded(self.path("cut.m2ts"), "s:0", True)
            self.assertEqual(new, {t: v for t, v in old.items() if t >= 2 * cut.start}, at)
            self.assertEqual(min(new) < 2 * start + 90000 * 3, there, at)


if __name__ == "__main__":
    unittest.main()
