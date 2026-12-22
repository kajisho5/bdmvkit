"""A disc of 2160 lines (Program.video "2160", an Ultra HD Blu-ray): the
version of its files, its HEVC pictures' codes, dynamic range and colour
space, and its transport rate: as bytes, and as libbluray's public functions
read them back."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from bdmvkit import BdmvError, formats, m2ts, nav
from bdmvkit.program import Audio, Button, Menu, Program, Title

from .test_rust_parity import AUDIO, clip, more, pmt_packets, pmt_section

try:
    from . import bluray_sim
    LIBBLURAY = bluray_sim.load_library()
except Exception:  # pragma: no cover
    LIBBLURAY = None

HEVC = [(0x24, 0x1011, b"")] + AUDIO
# (title, its picture's codes, its dynamic range and colour space codes)
TITLES = [(dict(fps=(24000, 1001)), (8, 1), (0, 1)),
          (dict(fps=(24, 1), dynamic_range="hdr10"), (8, 2), (1, 2)),
          (dict(fps=(25, 1), color_space="bt2020"), (8, 3), (0, 2)),
          (dict(fps=(50, 1), dynamic_range="hdr10", color_space="bt2020"), (8, 6), (1, 2)),
          (dict(fps=(60000, 1001), color_space="bt709", ts_rate=13_536_000), (8, 7), (0, 1)),
          (dict(fps=(30000, 1001)), (8, 7), (0, 1))]
MENUS = [("sdr", (0, 1)), ("hdr10", (1, 2))]
RATE = 7_931_250                                  # 63.45 Mbit/s


class Layout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="bdmvkit-uhd-")
        cls.clip = os.path.join(cls.tmp, "h.m2ts")
        # (13 packets past an aligned unit: 19 null packets fill the last)
        Path(cls.clip).write_bytes(clip(gops=3, pmt=pmt_packets(pmt_section(HEVC))) + more(n=3))
        cls.out = os.path.join(cls.tmp, "disc")
        cls.write(cls.out)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def program(cls, **kw):
        titles = [Title(str(k), cls.clip, audio=[Audio(formats.CODING_AC3, 2, "eng")], **t)
                  for k, (t, *_) in enumerate(TITLES, 1)]
        menus = [Menu(name, cls.clip, [Button("p", "title:1", transition=name)], fps=(24000, 1001),
                      dynamic_range=name) for name, _ in MENUS]
        return Program(**{**dict(titles=titles, menus=menus, first_play="menu:hdr10", video="2160",
                                 transitions={name: cls.clip for name, _ in MENUS}), **kw})

    @classmethod
    def write(cls, out, **kw):
        nav.write_program(cls.program(**kw), out, move=False)

    def read(self, *path):
        return Path(self.out, "BDMV", *path).read_bytes()

    def pictures(self):
        """(clip number, codes, colours, transport rate) of every clip."""
        for k, (t, codes, colours) in enumerate(TITLES, 1):
            yield k, codes, colours, t.get("ts_rate", RATE)
        # (the menus, then their transitions by name, each of its menu's range)
        for k, (_, colours) in enumerate(MENUS + sorted(MENUS), len(TITLES) + 1):
            yield k, (8, 1), colours, RATE

    def test_the_version_of_every_file(self):
        files = [p for p in Path(self.out, "BDMV").rglob("*") if p.suffix in (".bdmv", ".mpls", ".clpi")]
        self.assertEqual({p.read_bytes()[4:8] for p in files}, {b"0300"})
        self.assertEqual({p.read_bytes()[:4] for p in files}, {b"INDX", b"MOBJ", b"MPLS", b"HDMV"})

    def test_the_clip_information(self):
        for k, (vf, fr), (dynamic, space), rate in self.pictures():
            with self.subTest(clip=k):
                data = self.read("CLIPINF", f"{k:05d}.clpi")
                # the stream's attributes: coding, format and rate, aspect
                # 16:9, colours, and the byte of cr_flag and hdr_plus_flag: 0
                self.assertIn(bytes([0x10, 0x11, 21, 0x24, vf << 4 | fr, 0x30, dynamic << 4 | space, 0]), data)
                self.assertIn(rate.to_bytes(4, "big"), data[40:60])

    def test_the_playlists(self):
        for k, (vf, fr), (dynamic, space), _ in list(self.pictures())[:len(TITLES)]:
            with self.subTest(playlist=k):
                data = self.read("PLAYLIST", f"{k:05d}.mpls")
                self.assertIn(bytes([0x10, 0x11]) + bytes(6)
                              + bytes([5, 0x24, vf << 4 | fr, dynamic << 4 | space, 0, 0]), data)
                self.assertEqual(data[56:58], bytes(2))      # sdr_conversion_notification_flag's

    def test_the_index_says_what_plays_first(self):
        index = self.read("index.bdmv")
        self.assertEqual(index[44:46], bytes([1, 0x81]))     # menu:hdr10; title 1's picture
        for first, dynamic in (("title:1", 0), ("title:2", 1), ("menu:sdr", 0), ("playall", 0), ("lastmenu", 0)):
            with self.subTest(first), tempfile.TemporaryDirectory(dir=self.tmp) as out:
                self.write(out, first_play=first)
                self.assertEqual(Path(out, "BDMV", "index.bdmv").read_bytes()[44], dynamic)

    def test_the_filled_packets_arrive_at_the_rate(self):
        # a packet of 188 bytes takes 640 ticks of 27 MHz at 63.45 Mbit/s and
        # 375 at 108.288, whole numbers both, and 846 at a Blu-ray disc's 48
        for k, step in ((1, 640), (5, 375)):
            data = self.read("STREAM", f"{k:05d}.m2ts")
            at = [int.from_bytes(data[i:i + 4], "big") & 0x3FFFFFFF for i in range(0, len(data), 192)]
            null = [i for i in range(len(at)) if data[i * 192 + 5:i * 192 + 7] == b"\x1f\xff"]
            self.assertEqual(len(at) % 32, 0)
            self.assertGreater(len(null), 3)
            self.assertEqual({at[i] - at[i - 1] for i in null}, {step})
        self.assertEqual(RATE, formats.TS_RATE_2160)
        self.assertEqual(188 * 27_000_000 % RATE, 0)
        arrivals = [int.from_bytes(m2ts.null_packets(1, 0)[:4], "big")]
        self.assertEqual(arrivals, [846])

    def test_menus_are_placed_on_1920_by_1080(self):
        self.assertEqual(formats.graphics_size("2160"), (1920, 1080))
        self.assertEqual(formats.graphics_size("720"), (1280, 720))
        self.assertEqual(formats.FRAMES["2160"], (3840, 2160))

    def test_a_clip_that_is_not_hevc_is_refused(self):
        h264 = os.path.join(self.tmp, "a.m2ts")
        Path(h264).write_bytes(clip(gops=2))
        out = os.path.join(self.tmp, "none")
        with self.assertRaises(BdmvError) as e:
            nav.write_program(Program([Title("1", h264)], video="2160"), out, move=False)
        self.assertIn("a disc of 2160 lines needs HEVC (stream type 0x24)", str(e.exception))
        self.assertFalse(os.path.exists(out))                # (nothing was begun)

    @unittest.skipUnless(LIBBLURAY, "needs libbluray")
    def test_read_back(self):
        for k, codes, colours, rate in self.pictures():
            with self.subTest(clip=k):
                got = bluray_sim.clip_information(LIBBLURAY, os.path.join(self.out, "BDMV", "CLIPINF",
                                                                          f"{k:05d}.clpi"))
                self.assertEqual(got, {"ts_rate": rate, "video": (0x24, *codes, *colours, 0, 0)})
        with bluray_sim.Disc(LIBBLURAY, self.out) as disc:
            info = disc.info()
            self.assertEqual(info["video"], (8, 1, 1))
            self.assertEqual(info["titles"], len(TITLES) + 2 * len(MENUS))
            for k, codes, colours, _ in list(self.pictures())[:len(TITLES)]:
                with self.subTest(playlist=k):
                    got = disc.playlist(k)
                    self.assertEqual(got["video"], [(0x24, *codes)])
                    if LIBBLURAY.v15:                        # (older ones do not say it)
                        self.assertEqual(got["colours"], (*colours, 0, 0))
                        self.assertEqual(got["sdr_conversion_notification_flag"], 0)


if __name__ == "__main__":
    unittest.main()
