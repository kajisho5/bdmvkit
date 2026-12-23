"""Titles of 1080 lines progressive at 59.94 and 50 frames a second, with a
transport rate of their own (Title.video "1080p", Title.ts_rate), for players
of AVCHD Progressive: as bytes, and read back and played by libbluray."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from bdmvkit import BdmvError, nav
from bdmvkit.formats import CODING_AC3, PMT_PID
from bdmvkit.program import Audio, Button, Menu, Program, Title

from .test_disc import ENCODE_OK
from .test_rust_parity import clip, more

try:
    from . import bluray_sim
    LIBBLURAY = bluray_sim.load_library()
except Exception:  # pragma: no cover
    LIBBLURAY = None

RATE = 28_000_000 // 8                            # AVCHD Progressive's


class Layout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="bdmvkit-1080p-")
        cls.clip = os.path.join(cls.tmp, "a.m2ts")
        Path(cls.clip).write_bytes(clip(gops=3) + more(n=3))
        cls.out = os.path.join(cls.tmp, "disc")
        nav.write_program(Program([
            Title("1", cls.clip, fps=(60000, 1001), video="1080p", ts_rate=RATE, tail=cls.clip),
            Title("2", cls.clip, fps=(50, 1), video="1080p", ts_rate=RATE),
            Title("3", cls.clip, video="1080p"), Title("4", cls.clip, fps=(30000, 1001))]), cls.out, move=False)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # (clip, codes, transport rate); clip 5 is title 1's tail
    CLIPS = [(1, 0x67, RATE), (2, 0x66, RATE), (3, 0x61, 6_000_000), (4, 0x44, 6_000_000), (5, 0x67, RATE)]

    def read(self, *path):
        return Path(self.out, "BDMV", *path).read_bytes()

    def test_each_title_says_its_own_picture_and_rate(self):
        for k, codes, rate in self.CLIPS:
            with self.subTest(clip=k):
                data = self.read("CLIPINF", f"{k:05d}.clpi")
                self.assertEqual(data[:8], b"HDMV0200")
                self.assertIn(bytes([0x10, 0x11, 21, 0x1B, codes, 0x30, 0, 0]), data)
                self.assertIn(rate.to_bytes(4, "big"), data[40:60])
                if k < 5:
                    self.assertIn(bytes([0x10, 0x11]) + bytes(6) + bytes([5, 0x1B, codes, 0, 0, 0]),
                                  self.read("PLAYLIST", f"{k:05d}.mpls"))
        self.assertEqual(self.read("index.bdmv")[44:46], bytes([0, 0x67]))
        # (the tail in title 1's playlist too)
        self.assertEqual(self.read("PLAYLIST", "00001.mpls").count(bytes([5, 0x1B, 0x67])), 2)

    def test_the_filled_packets_are_never_faster_than_the_rate(self):
        data = self.read("STREAM", "00001.m2ts")
        at = [int.from_bytes(data[i:i + 4], "big") & 0x3FFFFFFF for i in range(0, len(data), 192)]
        null = [i for i in range(len(at)) if data[i * 192 + 5:i * 192 + 7] == b"\x1f\xff"]
        self.assertEqual({at[i] - at[i - 1] for i in null}, {1451})     # 188 x 27 MHz / 3.5 MB/s = 1450.3

    def test_refused(self):
        for words, title, video in (
                ("24/1 fps has no Blu-ray 1080p format", dict(fps=(24, 1), video="1080p"), "1080"),
                ("60000/1001 fps has no Blu-ray 1080 format", dict(fps=(60000, 1001)), "1080"),
                ("a transport rate of 6000001 bytes/s is outside 1 to 6000000", dict(ts_rate=6_000_001), "1080"),
                ("video '1080i': a title of a", dict(video="1080i"), "1080")):
            with self.subTest(words), self.assertRaises(BdmvError) as e:
                nav.write_program(Program([Title("1", self.clip, **title)], video=video),
                                  os.path.join(self.tmp, "none"), move=False)
            self.assertIn(words, str(e.exception))


    def test_a_menu_that_takes_its_rate_from_such_a_title(self):
        # "1080" has no 59.94: the error names the menu and what to set, and comes before a clip is moved
        title = Title("1", self.clip, fps=(60000, 1001), video="1080p")
        menu = Menu("m", self.clip, [Button("a", "title:1")])
        link = Menu("m", self.clip, [Button("a", "title:1", transition="t")], fps=(25, 1))
        none, out = "60000/1001 fps has no Blu-ray 1080 format", os.path.join(self.tmp, "menus")
        for words, kw in (
                (f"menu 'm': {none} (the first title's rate, as neither the menu nor the Program gives one: set Menu.fps "
                 "or Program.fps)", dict(menus=[menu])),
                (f"transition 't': {none} (the first title's rate, as the Program gives none: set Program.fps)",
                 dict(menus=[link], transitions={"t": self.clip})),
                (f"menu 'm': {none}", dict(menus=[menu], fps=(60000, 1001)))):
            with self.subTest(words), self.assertRaises(BdmvError) as e:
                nav.write_program(Program([title], **kw), out)
            self.assertEqual(e.exception.message, words)
            self.assertFalse(os.path.exists(out))
            self.assertTrue(os.path.exists(self.clip))
        for kw in (dict(menus=[menu], fps=(30000, 1001)), dict(menus=[link], transitions={"t": self.clip},
                                                                 fps=(24000, 1001))):
            nav.write_program(Program([title], **kw), out, move=False)
            shutil.rmtree(out)


@unittest.skipUnless(ENCODE_OK and LIBBLURAY, "needs ffmpeg with libx264, and libbluray")
class Plays(unittest.TestCase):
    def test_59_94_progressive_in_order(self):
        with tempfile.TemporaryDirectory(prefix="bdmvkit-1080p-") as tmp:
            src, out = os.path.join(tmp, "a.m2ts"), os.path.join(tmp, "disc")
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                 "testsrc2=size=1920x1080:rate=60000/1001:duration=2", "-f", "lavfi", "-i",
                 "sine=d=2:r=48000", "-c:v", "libx264", "-preset", "ultrafast", "-profile:v", "high",
                 "-level", "4.2", "-pix_fmt", "yuv420p", "-g", "60", "-bf", "0", "-maxrate", "24M",
                 "-bufsize", "24M", "-x264-params", "nal-hrd=vbr:aud=1", "-c:a", "ac3", "-ac", "2", "-streamid", "0:4113",
                 "-streamid", "1:4352", "-f", "mpegts", "-mpegts_m2ts_mode", "1",
                 "-mpegts_pmt_start_pid", str(PMT_PID), src], check=True)
            audio = [Audio(CODING_AC3, 2, "eng")]
            nav.write_program(Program([
                Title("1", src, fps=(60000, 1001), video="1080p", ts_rate=RATE, audio=audio, end="title:2"),
                Title("2", src, fps=(60000, 1001), video="1080p", ts_rate=RATE, audio=audio, end="stop")]),
                out, move=False)
            for k in (1, 2):
                got = bluray_sim.clip_information(LIBBLURAY, os.path.join(out, "BDMV", "CLIPINF", f"{k:05d}.clpi"))
                self.assertEqual((got["ts_rate"], got["video"][:3]), (RATE, (0x1B, 6, 7)))
            with bluray_sim.Disc(LIBBLURAY, out) as disc:
                self.assertEqual(disc.info()["video"], (6, 7, 0))
                got = disc.playlist(1)
                self.assertEqual(got["video"], [(0x1B, 6, 7)])
                self.assertAlmostEqual(got["duration"], 2, delta=0.1)
                events = disc.play()
            self.assertEqual([v for n, v in events if n == "title" and v != 0xFFFF][:2], [1, 2])
            self.assertNotIn("error", [n for n, _ in events])


if __name__ == "__main__":
    unittest.main()
