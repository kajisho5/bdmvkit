"""How a clip ends, and what plays after a title (0.13).

A clip on the disc is a whole number of aligned units (32 source packets,
6144 bytes): what is missing is filled with null packets, and the clip
information counts them. A title's `tail` (black and silence) is a play
item of its own after it, where a menu or a stop follows: not a chapter,
not between two titles.

The clips here are made byte by byte (tests/test_rust_parity.clip); where
ffmpeg and libbluray are installed, a disc with a tail is read and played
back too."""

import os
import struct
import subprocess
import tempfile
import unittest

from bdmvkit import BdmvError
from bdmvkit.encode import encode_clip
from bdmvkit.m2ts import fill_last_unit, scan_m2ts
from bdmvkit.nav import tailed, write_program
from bdmvkit.program import Audio, Playlist, PlaylistItem, Program, Title
from tests.test_angles import play_items, source
from tests.test_disc import ENCODE_OK, LIBBLURAY, bluray_sim
from tests.test_rust_parity import clip, more

AC3, LPCM = 0x81, 0x80


def marks(data):
    """[(play item, time)] of a playlist's chapter marks."""
    pos = struct.unpack_from(">I", data, 12)[0]
    count = struct.unpack_from(">H", data, pos + 4)[0]
    return [struct.unpack_from(">HI", data, pos + 6 + 14 * k + 2) for k in range(count)]


class Files(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="bdmvkit-tail-")
        self.addCleanup(self.tmp.cleanup)

    def path(self, *names):
        return os.path.join(self.tmp.name, *names)

    def make(self, name, data):
        with open(self.path(name), "wb") as f:
            f.write(data)
        return self.path(name)

    def read(self, *names):
        with open(self.path(*names), "rb") as f:
            return f.read()

    def items(self, n):
        return play_items(self.read("out", "BDMV", "PLAYLIST", f"{n:05d}.mpls"))


class TestAlignedUnits(Files):
    def test_every_length(self):
        for n in range(33):
            data = clip(gops=1) + more(n=n)
            src = self.make(f"c{n}.m2ts", data)
            write_program(Program([Title("1", src)]), self.path("out"), move=False)
            got = self.read("out", "BDMV", "STREAM", "00001.m2ts")
            self.assertEqual(len(got) % 6144, 0, n)
            self.assertLess(len(got) - len(data), 6144)
            self.assertEqual(got[:len(data)], data)              # what was there is untouched
            stamp = struct.unpack_from(">I", data, len(data) - 192)[0] & 0x3FFFFFFF
            for k, off in enumerate(range(len(data), len(got), 192), 1):
                self.assertEqual(got[off + 4:off + 8], b"\x47\x1f\xff\x10")   # a null packet
                self.assertEqual(got[off + 8:off + 192], b"\xff" * 184)
                # each a packet's time at 48 Mbit/s after the one before (27 MHz)
                self.assertEqual(struct.unpack_from(">I", got, off)[0], stamp + 846 * k)
            clpi = self.read("out", "BDMV", "CLIPINF", "00001.clpi")
            self.assertEqual(struct.unpack_from(">I", clpi, 40 + 4 + 2 + 1 + 1 + 4 + 4)[0], len(got) // 192)
            self.assertEqual(self.read(f"c{n}.m2ts"), data)      # and the source clip too

    def test_twice_the_same(self):
        path = self.make("c.m2ts", clip(gops=1))
        self.assertGreater(fill_last_unit(path), 0)
        once = self.read("c.m2ts")
        self.assertEqual(fill_last_unit(path), 0)
        self.assertEqual(self.read("c.m2ts"), once)

    def test_arrival_time_wraps(self):
        # the stamps are 30 bits of the 27 MHz clock
        data = bytearray(clip(gops=1))
        while len(data) // 192 % 32 != 30:
            data += more()
        struct.pack_into(">I", data, len(data) - 192, 0xC0000000 | 0x3FFFFFFF - 846)
        self.make("c.m2ts", bytes(data))
        self.assertEqual(fill_last_unit(self.path("c.m2ts")), 2)
        got = self.read("c.m2ts")
        self.assertEqual([struct.unpack_from(">I", got, len(data) + 192 * k)[0] for k in (0, 1)],
                         [0x3FFFFFFF, 845])


class TestTail(Files):
    def write(self, titles, playlists=(), **kw):
        self.program = Program(titles, list(playlists), **kw)
        return write_program(self.program, self.path("out"), move=False)

    def setUp(self):
        super().setUp()
        self.long, self.short = self.make("a.m2ts", clip(gops=8)), self.make("b.m2ts", clip(gops=5))
        self.black = self.make("black.m2ts", clip(gops=2))

    def test_where_it_plays(self):
        t = [Title("1", self.long, chapters=[0, 0.4], end="menu:m", tail=self.black),
             Title("2", self.short, end="title:1", tail=self.black),
             Title("3", self.short, tail=self.black, prohibit=["next"])]
        item = PlaylistItem
        t[0].end = None
        self.write(t, [Playlist("two", [item("2"), item("1")]), Playlist("cut", [item("1", 1, 1)]),
                       Playlist("on", [item("3")], end="title:1"),
                       Playlist("whole", [item("1", 2, 2)], end="stop"),
                       Playlist("any", [item("1"), item("2")], order="random")])
        names = {n: [i["clip"] for i in self.items(n)] for n in range(1, 11)}
        self.assertEqual(names, {
            1: ["00001", "00004"],                  # a stop follows: the tail, one clip for all
            2: ["00002"],                           # goes on to a title: no gap between them
            3: ["00003", "00004"],
            4: ["00002", "00001", "00004"],         # a playlist: after its last title only
            5: ["00001"],                           # a scene, not the title's end
            6: ["00003"],
            7: ["00001", "00004"],                  # from chapter 2 to the end
            8: ["00001", "00002"], 9: ["00001"], 10: ["00002"]})   # picked at random, one by one
        self.assertEqual(tailed(self.program), ["1", "3"])

    def test_the_tail_is_not_a_chapter(self):
        out = self.write([Title("1", self.long, chapters=[0, 0.4], tail=self.black, prohibit=["next"])])
        self.assertEqual(out["chapters"], [2])
        data = self.read("out", "BDMV", "PLAYLIST", "00001.mpls")
        self.assertEqual([i for i, _ in marks(data)], [0, 0])
        title, tail = play_items(data)
        scan = scan_m2ts(self.black)
        self.assertEqual((tail["in"], tail["out"]), (scan.first_pts // 2, scan.end_pts // 2))
        self.assertEqual(title["out"], scan_m2ts(self.long).end_pts // 2)        # the title to its end
        self.assertEqual((tail["flags"], tail["still_mode"]), (1, 0))            # not seamless; not held

    def test_sound_tracks_go_on(self):
        # the track a viewer chose must be in the tail too
        audio = [Audio(AC3, lang="eng"), Audio(LPCM, lang="jpn")]
        self.write([Title("1", self.long, audio=audio, subtitles=[], tail=self.black),
                    Title("2", self.short, audio=audio, tail=self.black),
                    Title("3", self.short, audio=audio[:1], tail=self.black)])
        self.assertEqual([i["streams"] for i in self.items(1)], [(1, 2, 0, 0), (1, 2, 0, 0)])
        # titles with the same tracks share its clip; the third has its own
        self.assertEqual([self.items(n)[1]["clip"] for n in (1, 2, 3)], ["00004", "00004", "00005"])
        with self.assertRaisesRegex(BdmvError, "its tail has 1 sound tracks and the title 2"):
            self.write([Title("1", self.long, audio=audio, tail=self.black, tail_audio=audio[:1])])

    def test_a_slideshow_has_none(self):
        self.write([Title("1", self.long, chapters=[0, 0.4], hold=True, tail=self.black)])
        self.assertEqual([i["clip"] for i in self.items(1)], ["00001", "00001"])
        self.assertEqual(tailed(self.program), [])

    def test_play_all(self):
        self.write([Title("1", self.long, end="title:2", tail=self.black),
                    Title("2", self.short, tail=self.black)], first_play="playall")
        self.assertEqual([i["clip"] for i in self.items(3)], ["00001", "00002", "00003"])
        self.assertEqual(tailed(self.program), ["2"])


def video(data):
    """The packets of the picture's stream."""
    return b"".join(data[k:k + 192] for k in range(0, len(data), 192) if data[k + 5] & 0x1F == 0x10 and
                    data[k + 6] == 0x11)


def pictures(path):
    """How many pictures a clip's video has."""
    out = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0", "-show_entries",
                          "stream=nb_read_packets", "-of", "csv=p=0", path], capture_output=True, text=True).stdout
    return int(out.split()[0])


@unittest.skipUnless(ENCODE_OK, "needs ffmpeg with libx264")
class TestPlayed(Files):
    """A disc of a title and its tail, encoded, read by ffmpeg and libbluray."""

    def setUp(self):
        super().setUp()
        self.clips = [encode_clip(source(self.path(f"{n}.mp4"), seconds, pattern, tone), self.path(f"{n}.m2ts"),
                                  chapters=chapters, fast=True)
                      for n, seconds, pattern, tone, chapters in
                      (("title", 3, "testsrc2", 440, [0, 2]), ("tail", 1, "smptebars", 880, [0]))]
        write_program(Program([Title("1", self.clips[0], chapters=[0, 2], audio=[Audio(AC3, lang="eng")],
                                     tail=self.clips[1])]), self.path("out"), move=False)

    def stream(self, n):
        return self.path("out", "BDMV", "STREAM", f"{n:05d}.m2ts")

    def test_filled_clips_decode(self):
        for n, src in enumerate(self.clips, 1):
            self.assertEqual(os.path.getsize(self.stream(n)) % 6144, 0)
            r = subprocess.run(["ffmpeg", "-v", "error", "-i", self.stream(n), "-f", "null", "-"],
                               capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stderr), (0, ""))
            self.assertEqual(pictures(self.stream(n)), pictures(src))

    @unittest.skipUnless(LIBBLURAY, "needs libbluray")
    def test_libbluray_reads_the_title_and_the_tail_to_the_end(self):
        with bluray_sim.Disc(LIBBLURAY, self.path("out")) as d:
            info = d.playlist(1)
            self.assertEqual(len(info["chapters"]), 2)
            self.assertAlmostEqual(info["duration"], 4.0, delta=0.1)
            size = sum(os.path.getsize(self.stream(n)) for n in (1, 2))
            data = d.read_angle(1, 0, units=size // 6144 + 40)[0]
        with open(self.stream(1), "rb") as a, open(self.stream(2), "rb") as b:
            whole = a.read() + b.read()
        # every picture of both, and the reading ends where the tail's file does
        # (libbluray enters an item at its first key frame's packet, and gives
        # sound that starts at or after the OUT time as null packets)
        self.assertEqual(video(data), video(whole))
        self.assertEqual(data[-192:], whole[-192:])


if __name__ == "__main__":
    unittest.main()
