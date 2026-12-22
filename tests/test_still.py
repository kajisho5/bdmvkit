"""Still menus (`still=True`): a menu with a video or music plays once and
holds its last picture with its buttons working, instead of playing again.
Checked three ways: the navigation files a disc that does not ask for it
gets are 0.8.0's byte for byte; what a still menu's playlist and movie
object say; and libbluray playing one, holding it, and its buttons going
where they lead.

There is no Return key test: HDMV has no Return key a disc can bind (the
README says why, after the still menus), and libbluray's remote keys (bd_vk_key_e in its
public keys.h) have none to press."""

import contextlib
import hashlib
import os
import shutil
import struct
import tempfile
import unittest
from unittest import mock

from bdmvkit import BdmvError, Disc, MenuButton, disc as disc_module, nav
from bdmvkit.m2ts import ClipScan

from .test_disc import ENCODE_OK, source
from .test_menus import png
from .test_motion import tone

try:
    from . import bluray_sim
    LIBBLURAY = bluray_sim.load_library()
except Exception:  # pragma: no cover
    LIBBLURAY = None

# The navigation files (BDMV less its STREAM folder) bdmvkit 0.8.0 writes for
# sample_disc() with clips of 5024 packets; recorded with 0.8.0's code (git
# 3686b6f). Since 0.13 a clip of 5000 is filled to 5024, 157 whole aligned
# units, and the clip information counts them.
DIGEST_0_8_0 = "c40021311798183309a044c443feca5cd18c11413d3a38a776f973af34d64764"

# a clip as the navigation sees it, the same for every clip: 10 s, a key
# frame every second
SCAN = ClipScan(packets=5000, first_pts=54000, end_pts=54000 + 900000, pcr_pid=0x1011,
                entries=[(54000 + 90000 * k, 500 * k, 40000) for k in range(10)])


def sample_disc(folder, **still):
    """A disc with every kind of menu 0.8.0 knows (a picture; a picture with
    a loop count; a video with music and a loop point; a picture with music
    and a loop count), a playlist and play all. `still`: {menu id: True}
    asks the new field of those menus."""
    def name(n):
        path = os.path.join(folder, n)
        open(path, "wb").close()
        return path

    d = Disc(first_play="menu:main", title_key="menu:main")
    d.add_title(name("a.m2ts"), chapters=[0, 3, 6], end="menu:main",
                audio=[("ac3", 2, "en"), ("ac3", 6, "ja")], subtitles=["en"])
    d.add_title(name("b.m2ts"), end="lastmenu", prohibit=["next"])
    d.add_playlist("both", [1, (2, 1, None)], end="menu:main")
    b = [MenuButton("play", 160, 700, "x.png", action="title:1"),
         MenuButton("scene", 160, 800, "x.png", action="chapter:1:2"),
         MenuButton("all", 160, 900, "x.png", action="playall")]
    kinds = {"main": {}, "timed": {"loop": 2, "end": "title:1"},
             "moving": {"music": "m.wav", "loop_point": 0.5},
             "music": {"music": "m.wav", "loop": 3, "end": "playlist:both"}}
    for mid, kw in kinds.items():
        if still.get(mid):
            kw = dict(kw, still=True)
            kw.pop("loop_point", None)
        d.add_menu(mid, "bg.mp4" if mid == "moving" else "bg.png", list(b), **kw)
    return d


@contextlib.contextmanager
def no_media():
    """Disc.program and write_program without ffmpeg or real clips: every
    clip scans as SCAN, bg.mp4 is a 2 s video, m.wav 4 s of sound."""
    with mock.patch.object(nav, "scan_m2ts", lambda path: SCAN), \
            mock.patch.object(nav, "stream_pids", lambda path: {}), \
            mock.patch.object(disc_module, "_motion", lambda m: m.background.endswith(".mp4")), \
            mock.patch.object(disc_module, "_seconds",
                              lambda m: m.seconds or (2.0 if m.background.endswith(".mp4")
                                                      else 4.0 if m.music else 1.0)):
        yield


def navigation_files(d, out):
    """Write disc `d`'s navigation into `out`; {relative path: bytes} of
    every file but the clips."""
    os.makedirs(out, exist_ok=True)
    with no_media():
        prog = d.program(probe=True)
        for k, m in enumerate(prog.menus, len(d.titles) + 1):
            m.clip = os.path.join(out, f"menu{k}.m2ts")
            open(m.clip, "wb").close()
        nav.write_program(prog, os.path.join(out, "disc"), move=False)
    files = {}
    root = os.path.join(out, "disc")
    for base, dirs, names in os.walk(root):
        dirs.sort()
        for n in sorted(names):
            path = os.path.join(base, n)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if "/STREAM/" not in rel:
                with open(path, "rb") as f:
                    files[rel] = f.read()
    return files


def digest(files):
    h = hashlib.sha256()
    for rel in sorted(files):
        h.update(rel.encode() + b"\0" + files[rel])
    return h.hexdigest()


def play_item_still(mpls):
    """(still_mode, still_time) of the first play item of a .mpls."""
    list_pos = struct.unpack(">I", mpls[8:12])[0]
    item = list_pos + 4 + 6 + 2                      # length, reserved, counts; item length
    # name 5, codec 4, flags 2, STC id 1, in 4, out 4, UO mask 8, random access 1
    at = item + 5 + 4 + 2 + 1 + 4 + 4 + 8 + 1
    return mpls[at], struct.unpack(">H", mpls[at + 1:at + 3])[0]


class TestUnchanged(unittest.TestCase):
    """A disc that sets none of the new fields is written as 0.8.0 wrote it."""

    def test_navigation_files_are_0_8_0s(self):
        with tempfile.TemporaryDirectory(prefix="bdmvkit-still-") as d:
            files = navigation_files(sample_disc(d), d)
        self.assertIn("BDMV/MovieObject.bdmv", files)
        self.assertEqual(digest(files), DIGEST_0_8_0)

    def test_still_false_is_the_default(self):
        with tempfile.TemporaryDirectory(prefix="bdmvkit-still-") as d:
            a = navigation_files(sample_disc(d), os.path.join(d, "a"))
            dd = sample_disc(d)
            for m in dd.menus:
                m.still = False
            b = navigation_files(dd, os.path.join(d, "b"))
        self.assertEqual(a, b)


class TestStillFiles(unittest.TestCase):
    """What a still menu with a video (and music) writes: its play item holds
    the last picture (still mode 2, infinite) and its movie object plays it
    once instead of again from the loop point."""

    def files(self, **still):
        with tempfile.TemporaryDirectory(prefix="bdmvkit-still-") as d:
            return navigation_files(sample_disc(d, **still), os.path.join(d, "x"))

    def test_held(self):
        before, after = self.files(), self.files(moving=True)
        # Blu-ray titles: 2 titles, the playlist, play all, then the menus;
        # "moving" is the third menu: playlist 00007
        self.assertEqual(play_item_still(before["BDMV/PLAYLIST/00007.mpls"]), (0, 0))
        self.assertEqual(play_item_still(after["BDMV/PLAYLIST/00007.mpls"]), (2, 0))
        # its object: no "play again from mark 1, goto" loop
        with no_media():
            for still, files in ((False, before), (True, after)):
                prog = sample_disc(tempfile.gettempdir(), moving=still).program(probe=True)
                n = nav.Navigation(prog)
                objs = n.objects({m.id: (m.still, 1 if m.loop_point else 0)
                                  for m in prog.menus})
                obj = objs[6]
                self.assertEqual(nav.play_pl_mark(7, 1) in obj, not still)
                self.assertEqual(obj[-1], nav.play_pl(7) if still else nav.goto(len(obj) - 2))
        # the files of the other menus do not change
        for rel in before:
            if rel.endswith("00007.mpls") or rel.endswith("MovieObject.bdmv"):
                continue
            self.assertEqual(before[rel], after[rel], rel)

    def test_with_a_loop_count(self):
        # a still menu with music and a loop count holds its last picture
        # for the menu's length (4 s) each time, then goes on
        files = self.files(music=True)
        self.assertEqual(play_item_still(files["BDMV/PLAYLIST/00008.mpls"]), (1, 4))

    def test_refused(self):
        d = Disc()
        d.add_title("a.m2ts")
        with self.assertRaises(BdmvError) as cm:
            d.add_menu("m", "bg.mp4", [MenuButton("p", 0, 0, "x.png", action="title:1")],
                       still=True, loop_point=1.0)
        self.assertIn("loop point", cm.exception.message)


@unittest.skipUnless(ENCODE_OK and LIBBLURAY, "needs ffmpeg with libx264, and libbluray")
class TestStillPlayback(unittest.TestCase):
    """Menu "moving": a 2 s video with 1.5 s of music and two buttons,
    `still=True`. libbluray plays it once, holds it (it waits for a key,
    which a menu playing again never does), and its buttons start the
    titles; title 1 comes back to it, and it holds again."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = d = tempfile.mkdtemp(prefix="bdmvkit-still-")
        from bdmvkit.encode import encode_clip
        a = encode_clip(source(os.path.join(d, "a.mp4"), 2), os.path.join(d, "a.m2ts"),
                        fast=True)
        b = encode_clip(source(os.path.join(d, "b.mp4"), 2), os.path.join(d, "b.m2ts"),
                        fast=True)
        video = source(os.path.join(d, "bg.mp4"), 2, tone=False)
        lit = png(os.path.join(d, "lit.png"), 300, 60, "orange")
        disc = Disc(first_play="menu:moving")
        disc.add_title(a, end="menu:moving")
        disc.add_title(b, end="stop")
        disc.add_menu("moving", video, [MenuButton("one", 160, 800, lit, action="title:1"),
                                        MenuButton("two", 160, 900, lit, action="title:2")],
                      music=tone(os.path.join(d, "m.wav"), 1.5), still=True)
        cls.out = os.path.join(d, "disc")
        disc.write(cls.out, play_all=False, fast=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_its_play_item_holds(self):
        with open(os.path.join(self.out, "BDMV", "PLAYLIST", "00003.mpls"), "rb") as f:
            self.assertEqual(play_item_still(f.read()), (2, 0))

    def test_held_and_its_buttons_work(self):
        with bluray_sim.Disc(LIBBLURAY, self.out) as disc:
            ev = disc.play(keys=["enter", "down", "enter"])
        plays = [e for e in ev if e[0] in ("playlist", "key")]
        # the menu once, held until enter: title 1, back to the menu (once,
        # held again), down and enter: title 2
        self.assertEqual(plays, [("playlist", 3), ("key", "enter"), ("playlist", 1),
                                 ("playlist", 3), ("key", "down"), ("key", "enter"),
                                 ("playlist", 2)])
        # the buttons were drawn while it held
        self.assertTrue(any(k == "menu" and v for k, v in ev))


if __name__ == "__main__":
    unittest.main()
