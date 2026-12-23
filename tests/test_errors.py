"""Bad input stops with a BdmvError that says what is wrong (0.11.1), not
with a raw Python error, and the right answer where there is one: a clip
used twice can be moved, an empty title id can be a chapter's. Clips are
made byte by byte (tests/test_rust_parity.py); only MenuPicture needs
ffmpeg (0.11.2)."""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from bdmvkit import BdmvError, Disc, MenuButton, hdmv, igs, nav, pgs, program
from bdmvkit.disc import from_description
from tests.test_rust_parity import ENCODE_OK, ROOT, clip


def title(tid="1", clip_="a.m2ts", **kw):
    return program.Title(tid, clip_, **kw)


def menu(mid="m", clip_="m.m2ts", buttons=("p",), **kw):
    return program.Menu(mid, clip_, [program.Button(b, "title:1") for b in buttons], **kw)


class WriteProgram(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        for name, data in (("a.m2ts", clip(gops=40, every=7)), ("b.m2ts", clip()), ("m.m2ts", clip(gops=1)),
                           ("wrap.m2ts", clip(gops=2, start=(1 << 33) - 9000)),
                           ("atwrap.m2ts", clip(gops=1, start=(1 << 33) - 4 * 3003)),
                           ("nearwrap.m2ts", clip(gops=1, start=(1 << 33) - 4 * 3003 - 1))):
            with open(self.path(name), "wb") as f:
                f.write(data)

    def tearDown(self):
        self.tmp.cleanup()

    def path(self, name):
        return os.path.join(self.d, name)

    def write(self, titles, move=False, **kw):
        for t in titles:
            t.clip = self.path(t.clip)
        for m in kw.get("menus", []):
            m.clip = self.path(m.clip)
        return nav.write_program(program.Program(titles, **kw), self.path("out"), move=move)

    def refused(self, words, titles, **kw):
        with self.assertRaises(BdmvError) as e:
            self.write(titles, **kw)
        self.assertIn(words, e.exception.message)
        return e.exception.message

    def test_still_time(self):
        self.refused("a still time of 70000 s is outside 0 to 65535",
                     [title()], menus=[menu(still_time=70000)])
        self.refused("a still time of -1 s", [title()], menus=[menu(still_time=-1)])
        self.write([title()], menus=[menu(still_time=65535)])

    def test_loop_count(self):
        self.refused("a loop count of -1 is outside 0 to 4294967295", [title()], menus=[menu(loop=-1)])
        self.refused("a loop count of 4294967296", [title()], menus=[menu(loop=1 << 32)])

    def test_playlist_items(self):
        t = lambda: [title(chapters=[0, 1, 2]), title("2", "b.m2ts")]          # noqa: E731
        for first, last, words in ((5, None, "title '2' has 1 chapter(s), so an item cannot start at chapter 5"),
                                   (1, 3, "title '2' has 1 chapter(s), so an item cannot end at chapter 3"),
                                   (0, None, "chapters 0 to the end of title '2' are not a range"),
                                   (1, 0, "chapters 1 to 0 of title '2' are not a range")):
            self.refused(words, t(), playlists=[program.Playlist("p", [program.PlaylistItem("2", first, last)])])

    def test_times_that_are_not_numbers(self):
        self.refused("title '1': a chapter at inf is not a time in seconds", [title(chapters=[0, float("inf")])])
        self.refused("a chapter at nan", [title(chapters=[0, float("nan")])])
        self.refused("menu 'm': a loop point at inf is not a time in seconds", [title()],
                     menus=[menu(loop_point=float("inf"), still=False)])

    def test_languages(self):
        self.refused("language 'j\u00e9n' is not a code of three letters",
                     [title(subtitles=[program.Subtitle("j\u00e9n")])])
        self.refused("language 'en' is not a code of three letters",
                     [title(audio=[program.Audio(0x81, lang="en")])])

    def test_menu_default(self):
        self.refused("menu 'm': its default 'zz' is not one of its buttons", [title()],
                     menus=[menu(default="zz")])

    def test_video(self):
        for video in ("4320", "1080p"):
            self.refused(f"video '{video}': a disc is \"1080\", \"720\" or \"2160\"", [title()], video=video)

    def test_empty_title_id(self):
        self.write([title(""), title("2", "b.m2ts", end="chapter::1")])
        with open(self.path("out/BDMV/MovieObject.bdmv"), "rb") as f:
            self.assertIn(hdmv.jump_title(1), f.read())

    def test_move_a_clip_used_twice(self):
        self.write([title(), title("2"), title("3", "b.m2ts")], move=True,
                   menus=[menu(clip_="b.m2ts")])
        for n in range(1, 5):
            self.assertTrue(os.path.exists(self.path(f"out/BDMV/STREAM/{n:05d}.m2ts")))
        self.assertFalse(os.path.exists(self.path("a.m2ts")))
        self.assertFalse(os.path.exists(self.path("b.m2ts")))

    def in_the_disc(self, *names):
        """The clips a.m2ts, b.m2ts ... as clips 1, 2 ... of the folder the
        disc is written into: their paths, and each file's bytes."""
        folder = self.path("out/BDMV/STREAM")
        os.makedirs(folder)
        paths = [os.path.join(folder, f"{k:05d}.m2ts") for k in range(1, len(names) + 1)]
        for name, path in zip(names, paths):
            shutil.copyfile(self.path(name), path)
        return paths, [Path(path).read_bytes() for path in paths]

    def test_a_clip_is_not_written_over_before_it_is_read(self):
        (one, two), data = self.in_the_disc("a.m2ts", "b.m2ts")
        os.symlink(self.path("out"), self.path("link"))
        by_link = self.path("link/BDMV/STREAM/00001.m2ts")
        words = "in the folder this disc is written into, where the disc's own clip 00001.m2ts would be written over it"
        link = program.Menu("m", self.path("m.m2ts"), [program.Button("b", "title:1", transition="t")])
        for titles, kw in (([title(clip_=two), title("2", one)], {}), ([title(clip_="m.m2ts"), title("2", one)], {}),
                           ([title(clip_="m.m2ts"), title("2", by_link)], {}),
                           ([title(clip_=two)], {"menus": [menu(clip_=one)]}),
                           ([title(clip_=two, angles=[one])], {}), ([title(clip_=two, tail=one)], {}),
                           ([title(clip_=two)], {"menus": [link], "transitions": {"t": one}})):
            for move in (False, True):
                with self.subTest(clips=[t.clip for t in titles], move=move, **kw):
                    self.refused(words, titles, move=move, **kw)
                    self.assertEqual([Path(path).read_bytes() for path in (one, two)], data)
        # nothing was written, not even a folder
        self.assertEqual((os.listdir(self.path("out")), os.listdir(self.path("out/BDMV"))), (["BDMV"], ["STREAM"]))

    def test_clips_of_the_folder_that_can_be_written(self):
        # each where it stays, and one read before it is written over
        (one, two), data = self.in_the_disc("a.m2ts", "b.m2ts")
        self.write([title(clip_=one), title("2", two)], move=True)
        whole = [Path(path).read_bytes() for path in (one, two)]
        self.assertEqual([w[:len(d)] for w, d in zip(whole, data)], data)
        self.write([title(clip_=two), title("2", "m.m2ts")])
        self.assertEqual(Path(one).read_bytes(), whole[1])
        data = Path(self.path("m.m2ts")).read_bytes()
        self.assertEqual(Path(two).read_bytes()[:len(data)], data)

    def test_a_disc_made_over_its_own_clips(self):
        # Disc.write makes the clips with a pop-up menu before the others are read
        (one, two), data = self.in_the_disc("a.m2ts", "b.m2ts")
        for popup, clips in ((1, [self.path("m.m2ts"), one]), (2, [two, self.path("m.m2ts")]), (1, [one])):
            disc = Disc()
            for path in clips:
                disc.add_title(path)
            disc.add_popup(popup, [MenuButton("b", 0, 0, self.path("none.png"), action="title:1")])
            with self.subTest(popup=popup, clips=clips), self.assertRaises(BdmvError) as e:
                disc.write(self.path("out"))
            self.assertIn("would be written over it before it is read", e.exception.message)
            self.assertEqual([Path(path).read_bytes() for path in (one, two)], data)

    def test_times_that_wrap(self):
        for name in ("wrap.m2ts", "atwrap.m2ts"):
            self.refused("its picture times wrap around the 90 kHz clock", [title(clip_=name)])
        self.write([title(clip_="nearwrap.m2ts")])


def tiny(bid, k):
    return igs.Button(bid, (k % 30) * 60, (k // 30) * 100, 4, 2, bytes([1, 2, 3, 255]) * 8)


class Buttons(unittest.TestCase):
    def refused(self, words, buttons, frame_rate=1, **kw):
        with self.assertRaises(BdmvError) as e:
            igs.ig_stream(buttons, frame_rate, **kw)
        self.assertIn(words, e.exception.message)

    def test_255_buttons_a_page(self):
        igs.ig_stream([tiny(f"b{k}", k) for k in range(255)], 1)
        self.refused("a menu has 256 buttons; a menu page holds at most 255",
                     [tiny(f"b{k}", k) for k in range(256)])

    def test_numbers(self):
        b = [tiny("a", 0)]
        self.refused("a button offset of -5", b, button_offset=-5)
        self.refused("a menu frame of 70000 x 1080", b, size=(70000, 1080))
        self.refused("frame rate code 16: a code is 0 to 15", b, frame_rate=16)


class Subtitles(unittest.TestCase):
    def test_colours(self):
        for bad in ("#FFF", "red", "#GG0000", "+f+f+f", "-1-1-1", "#\u0661\u0662\u0663\u0664\u0665\u0666"):
            with self.assertRaises(BdmvError) as e:
                pgs.palette(bad, "#000000")
            self.assertEqual(e.exception.message, f"{bad!r} is not a colour (#RRGGBB)")
        self.assertEqual(pgs.palette("#FFFF0080", "000000"), pgs.palette("#FFFF00", "#000000"))

    def test_picture_colours(self):
        for colours in ([(300, 0, 0, 255)], [(0, 0, 0)], [(0, 0)], [(0, -1, 0, 255)]):
            with self.assertRaises(BdmvError) as e:
                pgs.picture_palette(colours)
            self.assertIn("colour 1 of a picture: a colour is four values", e.exception.message)
        with self.assertRaises(BdmvError) as e:
            pgs.picture_palette([(0, 0, 0, 255)] * 256)
        self.assertIn("a picture has 256 colours; a PGS palette holds 255", e.exception.message)

    def test_frames_and_places(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "x.sup")
            pic = (bytes(4), 2, 2, 0, 0)
            with self.assertRaises(BdmvError) as e:
                pgs.write_sup(out, [(1, 2, pic, pgs.picture_palette([]))], (70000, 2))
            self.assertIn("a subtitle frame of 70000 x 2", e.exception.message)
            with self.assertRaises(BdmvError) as e:
                pgs.write_sup(out, [(1, 2, pic[:3] + (70000, 0), pgs.picture_palette([]))], (320, 180))
            self.assertIn("a subtitle picture of 2 x 2 at 70000, 0", e.exception.message)
        with self.assertRaises(BdmvError):
            pgs.indexed(bytes(16), 0, 4)


if __name__ == "__main__":
    unittest.main()


class DiscDescription(unittest.TestCase):
    """A disc description (build's JSON) of the wrong types is refused with
    a BdmvError naming the value, before anything is read (0.11.3)."""

    def refused(self, spec, message):
        with self.assertRaises(BdmvError) as e:
            from_description(spec, "/nowhere")
        self.assertEqual(str(e.exception), message)

    def test_wrong_types(self):
        btn = {"id": "a", "x": 0, "y": 0, "selected": "a.png"}
        for spec, message in (
                ([], "the disc description must be an object, not a list"),
                ({"titles": "a.m2ts"}, "the disc description: titles must be a list, not a string"),
                ({"titles": [{"clip": "a.m2ts", "chapters": [0, "60"]}]},
                 "the disc description: titles[0].chapters[1] must be a number, not a string"),
                ({"titles": [{"clip": "a.m2ts", "audio": ["ac3"]}]},
                 "the disc description: titles[0].audio[0] must be [codec, channels, language] or "
                 "[codec, channels, language, rate], not a string"),
                ({"titles": [{"clip": "a.m2ts", "audio": [["ac3", 2]]}]},
                 "the disc description: titles[0].audio[0] must be [codec, channels, language] or "
                 "[codec, channels, language, rate], not a list of 2 values"),
                ({"titles": [{"clip": "a.m2ts", "default_audio": 1.0}]},
                 "the disc description: titles[0].default_audio must be a whole number, not a number"),
                ({"titles": [{"clip": "a.m2ts", "popup": [btn]}]},
                 "the disc description: titles[0].popup must be an object, not a list of 1 value"),
                ({"playlists": [{"id": "p", "items": [True]}]},
                 "the disc description: playlists[0].items[0] must be a title number or "
                 "[title, first chapter, last chapter], not true or false"),
                ({"menus": [{"id": "m", "background": "", "buttons": [btn]}]},
                 "the disc description: menus[0].background must be a file name, not an empty string"),
                ({"menus": [{"id": "m", "background": "m.png", "buttons": [{**btn, "nav": {"up": 1}}]}]},
                 "the disc description: menus[0].buttons[0].nav must be an object of button ids, "
                 "not an object")):
            with self.subTest(spec=spec):
                self.refused(spec, message)

    def test_what_only_a_program_can_have(self):
        # (it was built as if the key were not there)
        btn = {"id": "a", "x": 0, "y": 0, "selected": "a.png"}
        menu = {"id": "m", "background": "m.png", "buttons": [btn]}
        t = {"clip": "a.m2ts"}
        for key, value in (("video", "1080p"), ("video", 720), ("ts_rate", 3_500_000), ("dynamic_range", "hdr10"),
                           ("color_space", "bt2020"), ("ready", [{}]), ("tail", "b.m2ts"), ("tail_audio", [["ac3", 2, "en"]]),
                           ("hold", True)):
            self.refused({"titles": [t, {**t, key: value}]},
                         f"the disc description: titles[1].{key} cannot be set in it; write such a disc with "
                         f"bdmvkit.nav.write_program (program.Title.{key})")
        for spec, where, what in (
                ({"video": "720"}, "video", "Program.video"), ({"transitions": {"t": "t.m2ts"}}, "transitions",
                                                               "Program.transitions"),
                ({"menus": [{**menu, "dynamic_range": "hdr10"}]}, "menus[0].dynamic_range", "Menu.dynamic_range"),
                ({"menus": [{**menu, "buttons": [{**btn, "transition": "t"}]}]}, "menus[0].buttons[0].transition",
                 "Button.transition"),
                ({"titles": [{**t, "popup": {"buttons": [{**btn, "transition": "t"}]}}]},
                 "titles[0].popup.buttons[0].transition", "Button.transition")):
            self.refused({"titles": [t], **spec}, f"the disc description: {where} cannot be set in it; write such a disc "
                         f"with bdmvkit.nav.write_program (program.{what})")
        # what asks for nothing else than what is built is no error
        from_description({"titles": [{**t, "video": "1080", "ts_rate": None, "dynamic_range": "sdr", "hold": False,
                                      "tail": None}], "video": 1080, "transitions": {}}, "/b")

    def test_forced_subtitle(self):
        disc, play_all = from_description({"titles": [{"clip": "a.m2ts", "subtitles": ["en", "ja"],
                                                        "forced_subtitle": 2}], "play_all": 0}, "/b")
        self.assertEqual(disc.titles[0].forced_subtitle, 2)
        self.assertEqual([s.forced for s in disc.program().titles[0].subtitles], [False, True])
        self.assertFalse(play_all)

    def test_the_command(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "disc.json"), "w") as f:
                f.write('{"titles": [{"clip": "a.m2ts", "prohibit": "menu"}]}')
            p = subprocess.run([sys.executable, "-m", "bdmvkit", "build", "disc.json", "out"], cwd=d,
                               capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
        self.assertEqual((p.returncode, p.stderr), (1, "bdmvkit: the disc description: titles[0].prohibit "
                                                       "must be a list, not a string\n"))


@unittest.skipUnless(ENCODE_OK and shutil.which("ffprobe"), "needs ffmpeg with libx264")
class MenuPicture(unittest.TestCase):
    """A still menu's picture that ffmpeg cannot decode is refused; looped,
    it kept ffmpeg (and the build) running for ever (0.11.1); 0.11.2 refuses it."""

    def encode(self, data):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "bg.png"), "wb") as f:
                f.write(data)
            script = textwrap.dedent(f"""
                import sys
                sys.path.insert(0, {str(ROOT)!r})
                from bdmvkit import BdmvError, igs
                from bdmvkit.encode import encode_menu
                with open("m.sup", "wb") as f:
                    f.write(igs.ig_stream([igs.Button("a", 0, 0, 2, 2, bytes(16))], 1))
                try:
                    encode_menu("bg.png", "m.sup", "m.m2ts", fast=True)
                except BdmvError as e:
                    print(e)
                """)
            # its own process group, so that a hang ends with ffmpeg killed and the test failed
            p = subprocess.Popen([sys.executable, "-c", script], cwd=d, stdout=subprocess.PIPE, text=True,
                                 start_new_session=True)
            try:
                return p.communicate(timeout=60)[0]
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.communicate()
                self.fail("encode_menu did not end")

    def test_not_a_picture(self):
        self.assertIn("cannot read the picture bg.png: ", self.encode(b"not a picture"))

    def test_a_png_cut_short(self):
        self.assertIn("cannot read the picture bg.png: ", self.encode(b"\x89PNG\r\n\x1a\nxxxx"))

