"""PGS (Blu-ray subtitle) streams: palette, picture coding, display sets."""

import os
import struct
import subprocess
import tempfile
import unittest

from collections import namedtuple

from bdmvkit import BdmvError, hdmv, pgs
from bdmvkit.encode import encode_clip
from bdmvkit.m2ts import scan_m2ts
from tests.test_angles import source
from tests.test_disc import ENCODE_OK, subtitle_sup

Cue = namedtuple("Cue", "start end lines")


def frame(W, H, pixels):
    """RGBA frame with {(x, y): (grey, alpha)}."""
    px = bytearray(W * H * 4)
    for (x, y), (g, a) in pixels.items():
        px[4 * (y * W + x):4 * (y * W + x) + 4] = bytes([g, g, g, a])
    return bytes(px)


class TestPgs(unittest.TestCase):
    def test_bt709_colours(self):
        self.assertEqual(pgs.ycbcr((255, 255, 255)), (235, 128, 128))
        self.assertEqual(pgs.ycbcr((0, 0, 0)), (16, 128, 128))
        self.assertEqual(pgs.ycbcr((255, 0, 0)), (63, 102, 240))

    def test_palette_runs_from_outline_to_fill(self):
        pal = pgs.palette("#FFFF00", "#000080")
        self.assertEqual(len(pal), 65)
        self.assertEqual(pal[0][4], 0)                       # transparent
        y, cb, cr = pgs.ycbcr((255, 255, 0))
        self.assertEqual(pal[64], (64, y, cr, cb, 255))      # fill, opaque
        y, cb, cr = pgs.ycbcr((0, 0, 128))
        self.assertEqual(pal[8], (8, y, cr, cb, 255))        # outline, opaque
        self.assertEqual([e[4] for e in pal[1:9]], [32, 64, 96, 128, 159, 191, 223, 255])

    def test_indexed_crops_and_grades(self):
        W, H = 10, 4
        idx, w, h, x, y = pgs.indexed(frame(W, H, {(2, 1): (255, 255), (3, 1): (0, 255),
                                                  (4, 1): (128, 255), (5, 2): (0, 100),
                                                  (7, 3): (255, 10)}), W, H)
        self.assertEqual((w, h, x, y), (4, 2, 2, 1))         # alpha 10 is not visible
        self.assertEqual(list(idx), [64, 8, 40, 0, 0, 0, 0, 4])
        self.assertIsNone(pgs.indexed(bytes(W * H * 4), W, H))

    def test_run_length_round_trip(self):
        w, h = 300, 3
        idx = bytes([0] * 100 + [5] * 2 + [7] * 3 + [9] * 195 +      # short and long runs
                    [1] * 300 +
                    [0] * 64 + [2] + [0] * 235)
        data = pgs.rle(idx, w, h)
        self.assertEqual(data[:2], b"\x00\x40")               # 100 transparent: long form
        self.assertEqual(pgs.unrle(data, w, h), idx)

    def test_display_sets(self):
        W, H = 1920, 1080
        pic = pgs.indexed(frame(W, H, {(900, 1000): (255, 255), (901, 1000): (0, 255)}), W, H)
        pal = pgs.palette("#FFFFFF", "#000000")
        data = pgs.clear_set(0, (W, H), 0, None) + pgs.display_set(45000, (W, H), 1, pic, pal) + \
            pgs.clear_set(90000, (W, H), 2, (900, 1000, 2, 1))
        sets = pgs.decode(data)
        self.assertEqual([(t, len(p)) for t, p, _ in sets], [(0, 0), (45000, 1), (90000, 0)])
        self.assertEqual(sets[1][1][0], (900, 1000, 2, 1, bytes([64, 8])))
        # every segment: "PG", PTS, DTS 0, type, size
        self.assertEqual(data[:2], b"PG")
        pcs = data[13:13 + struct.unpack(">H", data[11:13])[0]]
        self.assertEqual(struct.unpack(">HHB", pcs[:5]), (W, H, 0x10))

    def test_big_objects_are_split(self):
        W, H = 1920, 200
        import random
        rnd = random.Random(1)
        px = {(x, y): (rnd.choice((0, 255)), 255) for y in range(H) for x in range(0, W, 2)}
        pic = pgs.indexed(frame(W, H, px), W, H)
        data = pgs.display_set(0, (1920, 1080), 1, pic, pgs.palette("#FFFFFF", "#000000"))
        sizes, pos, ods = [], 0, []
        while pos < len(data):
            kind, size = data[pos + 10], struct.unpack(">H", data[pos + 11:pos + 13])[0]
            if kind == pgs.ODS:
                ods.append(data[pos + 13 + 3])
            pos += 13 + size
        self.assertGreater(len(ods), 1)
        self.assertEqual(ods[0] & 0x80, 0x80)                 # first in sequence
        self.assertEqual(ods[-1] & 0x40, 0x40)                # last in sequence
        self.assertEqual(pgs.decode(data)[0][1][0][4], pic[0])

    def test_gap_before_the_next_cue(self):
        cues = [Cue(1.0, 3.0, ["a"]), Cue(3.0, 4.0, ["b"]), Cue(4.05, 4.1, ["c"]),
                Cue(4.1, 6.0, ["d"])]
        self.assertEqual(pgs.timeline(cues), [(1.0, 2.8), (3.0, 3.85), None, (4.1, 6.0)])

    def test_default_subtitles_command(self):
        # Set Stream with immediate operands: PG stream 2 valid and shown
        self.assertEqual(hdmv.set_subtitles(2),
                         bytes([0x51, 0xC0, 0, 0x01, 0, 0, 0xC0, 0x02, 0, 0, 0, 0]))
        self.assertEqual(hdmv.set_subtitles(0)[4:8], bytes(4))   # none shown

    def test_forced_stream_selected_not_shown(self):
        # PG stream 2 valid (0x8000), not shown (no 0x4000): its forced
        # subtitles alone appear
        self.assertEqual(hdmv.set_subtitles(2, shown=False)[4:8], bytes([0, 0, 0x80, 0x02]))

    def test_forced_flag(self):
        W, H = 1920, 1080
        pic = pgs.indexed(frame(W, H, {(900, 1000): (255, 255)}), W, H)
        pal = pgs.palette("#FFFFFF", "#000000")
        data = pgs.display_set(0, (W, H), 1, pic, pal, forced=True)
        # the composition object's flags byte: 0x40 forced (0x80 would be cropped)
        self.assertEqual(data[13 + 11 + 3], 0x40)
        self.assertEqual(pgs.forced_flags(data), [True])
        self.assertEqual(pgs.forced_flags(pgs.display_set(0, (W, H), 1, pic, pal)), [False])
        self.assertEqual(pgs.decode(data), pgs.decode(pgs.display_set(0, (W, H), 1, pic, pal)))


def segments(data):
    """[(pts, dts, kind, body)] of a .sup."""
    out, pos = [], 0
    while pos < len(data):
        pts, dts, kind, size = struct.unpack(">IIBH", data[pos + 2:pos + 13])
        out.append((pts, dts, kind, data[pos + 13:pos + 13 + size]))
        pos += 13 + size
    return out


class TestShift(unittest.TestCase):
    """The times of a subtitle track moved (pgs.shift)."""

    SIZE = (1920, 1080)

    def setUp(self):
        self.pics = [(bytes([k, k + 1] * 8), 4, 4, 100 * k, 200) for k in (1, 2)]
        self.pal = pgs.palette("#FFFFFF", "#000000")
        # shown from 1 s to 2 s and from 3 s to 4 s, as pgs.write_sup makes them
        self.sets = [pgs.clear_set(0, self.SIZE, 0, None), self.shown(90000, 1), self.gone(180000, 1),
                     self.shown(270000, 2), self.gone(360000, 2)]
        self.data = b"".join(self.sets)

    def shown(self, pts, k):
        return pgs.display_set(pts, self.SIZE, k, self.pics[k - 1], self.pal)

    def gone(self, pts, k):
        return pgs.clear_set(pts, self.SIZE, k, (100 * k, 200, 4, 4))

    def test_later(self):
        got = pgs.shift(self.data, 4500)
        # everything 4500 later, but the start of the track
        self.assertEqual(got, pgs.clear_set(0, self.SIZE, 0, None) + pgs.clear_set(4500, self.SIZE, 0, None) +
                         self.shown(94500, 1) + self.gone(184500, 1) + self.shown(274500, 2) + self.gone(364500, 2))
        self.assertEqual(pgs.shift(self.data, 0), self.data)

    def test_earlier(self):
        clear = pgs.clear_set(0, self.SIZE, 0, None)
        # the first is over before 0, the second comes later
        self.assertEqual(pgs.shift(self.data, -200000), clear + self.shown(70000, 2) + self.gone(160000, 2))
        # the first is still shown at 0: it starts there
        self.assertEqual(pgs.shift(self.data, -100000),
                         self.shown(0, 1) + self.gone(80000, 1) + self.shown(170000, 2) + self.gone(260000, 2))
        # one that starts at 0 to the tick
        self.assertEqual(pgs.shift(self.data, -270000), self.shown(0, 2) + self.gone(90000, 2))
        # all of it is over
        self.assertEqual(pgs.shift(self.data, -400000), clear)

    def test_what_a_shown_picture_is_made_from(self):
        # a set that only moves the picture (a normal one) needs the epoch's start
        def composition(pts, state, x):
            pcs = struct.pack(">HHBHBBBBHBBHH", 1920, 1080, 0x10, 7, state, 0, 0, 1, 0, 0, 0, x, 200)
            return b"PG" + struct.pack(">IIBH", pts, 0, pgs.PCS, len(pcs)) + pcs + \
                b"PG" + struct.pack(">IIBH", pts, 0, pgs.END, 0)
        data = self.data[:len(self.sets[0])] + self.shown(90000, 1) + composition(120000, 0, 300) + \
            composition(150000, 0, 500) + self.gone(180000, 1)
        got = pgs.shift(data, -130000)
        self.assertEqual(got, self.shown(0, 1) + composition(0, 0, 300) + composition(20000, 0, 500) + self.gone(50000, 1))
        # an acquisition point starts afresh
        data = data.replace(composition(120000, 0, 300), composition(120000, 0x40, 300))
        self.assertTrue(pgs.shift(data, -130000).startswith(composition(0, 0x40, 300)))

    def test_a_clips_own_times(self):
        # segments out of a clip: far from 0, each with a decoding time
        def timed(data, by, before):
            return b"".join(b"PG" + struct.pack(">IIBH", p + by, p + by - before, k, len(b)) + b
                            for p, _, k, b in segments(data))
        start = 4_000_000_000
        got = segments(pgs.shift(timed(self.data[len(self.sets[0]):], start, 900), -start))
        want = segments(self.data)
        self.assertEqual([(p, k, b) for p, _, k, b in got], [(p, k, b) for p, _, k, b in want])
        self.assertEqual([d for _, d, _, _ in got], [0] * 3 + [p - 900 for p, _, _, _ in want[3:]])

    def test_forced_flags_stay(self):
        data = pgs.display_set(90000, self.SIZE, 1, self.pics[0], self.pal, forced=True)
        self.assertEqual(pgs.forced_flags(pgs.shift(data, 45000)), [True])

    def refused(self, words, data, by=0):
        with self.assertRaisesRegex(BdmvError, words):
            pgs.shift(data, by)

    def test_refused(self):
        self.refused("empty", b"")
        self.refused("no segment starts at byte 0", b"IG" + self.data[2:])
        self.refused("cut off in the segment at byte", self.data[:-1])
        self.refused("cut off in the segment at byte 0", self.data[:9])
        self.refused("belongs to no composition", self.data[24:])
        self.refused("has 4 bytes", b"PG" + struct.pack(">IIBH", 0, 0, pgs.PCS, 4) + bytes(4))
        self.refused("holds times up to", self.data, 2**32 - 360000)
        self.assertEqual(segments(pgs.shift(self.data, 2**32 - 360001))[-1][0], 2**32 - 1)
        # every byte changed: moved or refused in words
        for k in range(len(self.data)):
            try:
                pgs.shift(self.data[:k] + bytes([self.data[k] ^ 0xFF]) + self.data[k + 1:], -100000)
            except BdmvError:
                pass


@unittest.skipUnless(ENCODE_OK, "needs ffmpeg with libx264")
class TestShifted(unittest.TestCase):
    """A track taken out of a clip that does not start at 0, moved to the
    clip's own start, is the track that went in."""

    def test_out_of_a_clip(self):
        with tempfile.TemporaryDirectory(prefix="bdmvkit-shift-") as tmp:
            sup, clip, out = (os.path.join(tmp, n) for n in ("a.sup", "c.m2ts", "b.sup"))
            subtitle_sup(sup, 0.5, 1.5)
            encode_clip(source(os.path.join(tmp, "a.mp4"), 2, "testsrc2", 440), clip, sups=[sup], fast=True)
            subprocess.run(["ffmpeg", "-v", "error", "-copyts", "-i", clip, "-map", "0:s:0", "-c", "copy", out],
                           check=True)
            with open(sup, "rb") as a, open(out, "rb") as b:
                before, after = a.read(), b.read()
            start = scan_m2ts(clip).first_pts
            self.assertGreater(start, 0)
            moved = pgs.shift(after, -start)
            before, moved, after = segments(before), segments(moved), segments(after)
            self.assertEqual([s[2:] for s in moved], [s[2:] for s in before])
            # ffmpeg puts the segments of a set one tick after the other in a
            # clip; the composition, the first of a set, stays at its time
            for n, (was, now) in enumerate(zip(before, moved)):
                in_set = n - max(k for k in range(n + 1) if before[k][2] == pgs.PCS)
                self.assertEqual(now[0], was[0] + in_set)
            self.assertEqual({s[0] - start - m[0] for s, m in zip(after, moved)}, {0})


if __name__ == "__main__":
    unittest.main()
