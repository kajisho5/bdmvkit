"""Multi-angle titles (0.12): a title's clip is angle 1, and its `angles`
are more clips of the same scene, switched with the remote's Angle key.

The play item carries the angle block (playlist.angle_block) and each
angle is a clip of its own, with its own clip information. The tests read
the files with a parser of their own and check them against the public
description of the format (the PlayItem() table of JP 4228767 B2, where it
holds), then read the disc back with libbluray (each title's angle count,
the clip each angle plays, an angle changed half way landing at the same
time in the other angle) and with ffprobe and ffmpeg's Blu-ray reader."""

import json
import os
import shutil
import struct
import subprocess
import tempfile
import unittest

from bdmvkit import BdmvError, Disc, MenuButton, program
from bdmvkit.disc import from_description
from bdmvkit.encode import encode_clip
from bdmvkit.m2ts import scan_m2ts
from bdmvkit.playlist import mpls
from tests.test_disc import ENCODE_OK, LIBBLURAY, bluray_sim, subtitle_sup

PATTERNS = ("testsrc2", "smptebars", "rgbtestsrc")


def source(path, seconds, pattern, tone, size="640x360"):
    subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"{pattern}=size={size}:rate=24000/1001:duration={seconds}", "-f", "lavfi", "-i",
                    f"sine=f={tone}:d={seconds}:r=48000", "-shortest", path], check=True)
    return path


def play_items(data):
    """The play items of a playlist, read as the PlayItem() syntax lays
    them out: the clip's name and codec, the 16 bits of flags (is_multi_angle
    and connection_condition among them), IN and OUT times, still mode and
    time, then, for a multi-angle item, number_of_angles, the byte after
    it and each other angle's 10 bytes, and the stream table's counts."""
    list_pos = struct.unpack_from(">I", data, 8)[0]
    count = struct.unpack_from(">H", data, list_pos + 6)[0]
    p, items = list_pos + 10, []
    for _ in range(count):
        length = struct.unpack_from(">H", data, p)[0]
        it = data[p + 2:p + 2 + length]
        flags = struct.unpack_from(">H", it, 9)[0]
        item = {"clip": it[0:5].decode(), "codec": it[5:9], "flags": flags,
                "in": struct.unpack_from(">I", it, 12)[0], "out": struct.unpack_from(">I", it, 16)[0],
                "still_mode": it[29], "still_time": struct.unpack_from(">H", it, 30)[0], "angles": None}
        q = 32
        if flags & 0x0010:
            n, after = it[q], it[q + 1]
            entries = [(it[r:r + 5].decode(), it[r + 5:r + 9], it[r + 9])
                       for r in range(q + 2, q + 2 + 10 * (n - 1), 10)]
            item["angles"] = (n, after, entries)
            q += 2 + 10 * (n - 1)
        stn_len = struct.unpack_from(">H", it, q)[0]
        stn = it[q + 2:q + 2 + stn_len]
        item["streams"] = tuple(stn[2:6])          # video, audio, PG, IG entries
        self_len = q + 2 + stn_len
        item["rest"] = length - self_len             # bytes left over after the stream table
        items.append(item)
        p += 2 + length
    return items


def clpi_parts(data):
    """(SequenceInfo, ProgramInfo, CPI) of a clip information file, by the
    start addresses in its header."""
    seq, prog, cpi, mark = struct.unpack_from(">IIII", data, 8)
    return data[seq:prog], data[prog:cpi], data[cpi:mark]


def key_frames(path):
    """The key frames ffprobe finds in a clip's video stream."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "packet=flags", "-of", "csv=p=0", path],
                         capture_output=True, text=True, check=True).stdout
    return sum(1 for line in out.split() if line.startswith("K"))


def first_unique_packet(data, path):
    """The number of the first 192-byte packet of `path` that `data` (read
    by libbluray, 192-byte source packets) starts with, counting only
    packets found once in the file (a program table repeats)."""
    with open(path, "rb") as f:
        whole = f.read()
    for o in range(0, len(data) - 191, 192):
        ts = data[o + 4:o + 192]
        i = whole.find(ts)
        if i >= 0 and whole.rfind(ts) == i:
            return (i - 4) // 192
    return None


def packets_of(data, path):
    """How many of the 192-byte packets of `data` are in `path`."""
    with open(path, "rb") as f:
        whole = f.read()
    return sum(1 for o in range(0, len(data) - 191, 192) if data[o + 4:o + 192] in whole)


@unittest.skipUnless(ENCODE_OK, "needs ffmpeg with libx264")
class TestAngles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="bdmvkit-angles-")
        cls.clips = [encode_clip(source(os.path.join(cls.tmp, f"s{k}.mp4"), 4, pat, 440 * (k + 1)),
                                 os.path.join(cls.tmp, f"c{k}.m2ts"), chapters=[0, 2], fast=True)
                     for k, pat in enumerate(PATTERNS)]
        c0, c1, c2 = cls.clips
        disc = Disc()
        disc.add_title(c0, chapters=[0, 2], audio=[("ac3", 2, "en")], angles=[c1, c2])
        disc.add_title(c1, chapters=[0, 2], audio=[("ac3", 2, "en")], angles=[c0])
        disc.add_title(c2, chapters=[0, 2])
        disc.add_playlist("both", [1, (2, 2, 2)])
        cls.out = os.path.join(cls.tmp, "disc")
        cls.result = disc.write(cls.out)
        cls.bdmv = os.path.join(cls.out, "BDMV")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def read(self, rel):
        with open(os.path.join(self.bdmv, rel), "rb") as f:
            return f.read()

    def stream(self, name):
        return os.path.join(self.bdmv, "STREAM", f"{name}.m2ts")

    def test_clips_of_the_angles(self):
        # titles 00001-00003, then the angles in title and angle order
        self.assertEqual(sorted(os.listdir(os.path.join(self.bdmv, "STREAM"))),
                         [f"0000{k}.m2ts" for k in range(1, 7)])
        for name, src in (("00004", 1), ("00005", 2), ("00006", 0)):
            with open(self.stream(name), "rb") as a, open(self.clips[src], "rb") as b:
                self.assertEqual(a.read(), b.read(), name)
            self.assertTrue(os.path.isfile(os.path.join(self.bdmv, "BACKUP", "CLIPINF", f"{name}.clpi")))

    def test_play_item_angle_block(self):
        item, = play_items(self.read("PLAYLIST/00001.mpls"))
        self.assertEqual(item["clip"], "00001")
        self.assertEqual(item["flags"] & 0x0F, 1)            # connection_condition, as before
        self.assertTrue(item["flags"] & 0x0010)              # is_multi_angle
        n, after, entries = item["angles"]
        self.assertEqual(n, 3)                                # number_of_angles: the item's own clip too
        self.assertEqual(after, 0)                            # is_seamless_angle_change 0x0: not seamless
        self.assertEqual(entries, [("00004", b"M2TS", 0), ("00005", b"M2TS", 0)])
        self.assertEqual(item["streams"], (1, 1, 0, 0))     # the stream table read right after it
        self.assertEqual(item["rest"], 0)
        item, = play_items(self.read("PLAYLIST/00002.mpls"))
        self.assertEqual(item["angles"], (2, 0, [("00006", b"M2TS", 0)]))
        item, = play_items(self.read("PLAYLIST/00003.mpls"))
        self.assertIsNone(item["angles"])                    # a title without angles
        self.assertEqual(item["flags"], 1)

    def test_playlist_items_keep_their_angles(self):
        a, b = play_items(self.read("PLAYLIST/00004.mpls"))  # the playlist "both"
        self.assertEqual(a["angles"][0], 3)
        self.assertEqual(b["angles"], (2, 0, [("00006", b"M2TS", 0)]))
        self.assertGreater(b["in"], a["in"])                 # its second chapter alone

    def test_one_angle_unchanged(self):
        item = ("00001", 45000, 45000 * 4, 6, 1, [(0x81, 2, "eng")], [], False, 0, 0)
        self.assertEqual(mpls([item + ([],)], []), mpls([item], []))
        many = mpls([item + (["00002", "00003"],)], [])
        self.assertEqual(len(many) - len(mpls([item], [])), 2 + 2 * 10)

    def test_clip_information_of_each_angle(self):
        seq1, prog1, _ = clpi_parts(self.read("CLIPINF/00001.clpi"))
        for name in ("00004", "00005"):
            seq, prog, cpi = clpi_parts(self.read(f"CLIPINF/{name}.clpi"))
            self.assertEqual(prog, prog1, name)              # the same streams as angle 1
            # presentation start and end times (after the length, 14 bytes of
            # ATC and STC sequence fields)
            self.assertEqual(seq[18:26], seq1[18:26], name)
            # its own entry-point map (after the CPI's length and type, the
            # map's first stream: 2 bytes, its PID, then the 6 bytes of its
            # type and counts): as many fine entries as the angle's key frames
            counts = int.from_bytes(cpi[10:16], "big")
            self.assertEqual(counts & 0x3FFFF, key_frames(self.stream(name)), name)

    def test_ffprobe_reads_every_angle(self):
        for name in ("00001", "00004", "00005"):
            out = json.loads(subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "stream=id,codec_name,width,height:format=duration",
                 "-of", "json", self.stream(name)], capture_output=True, text=True, check=True).stdout)
            streams = {s["id"]: s for s in out["streams"]}
            self.assertEqual(streams["0x1011"]["codec_name"], "h264", name)
            self.assertEqual((streams["0x1011"]["width"], streams["0x1011"]["height"]), (1920, 1080))
            self.assertEqual(streams["0x1100"]["codec_name"], "ac3", name)
            self.assertAlmostEqual(float(out["format"]["duration"]), 4, delta=0.2)

    @unittest.skipUnless(LIBBLURAY, "needs libbluray")
    def test_libbluray_angle_counts(self):
        with bluray_sim.Disc(LIBBLURAY, self.out) as d:
            self.assertEqual([d.angles(n) for n in (1, 2, 3, 4)], [3, 2, 1, 3])
            first = d.playlist(1)
        self.assertEqual(first["audio"], [(0x81, 3, "eng")])
        self.assertEqual(len(first["chapters"]), 2)

    @unittest.skipUnless(LIBBLURAY, "needs libbluray")
    def test_libbluray_plays_each_angle(self):
        for angle, name in ((0, "00001"), (1, "00004"), (2, "00005")):
            with bluray_sim.Disc(LIBBLURAY, self.out) as d:
                data, current, events, _ = d.read_angle(1, angle, units=8)
            self.assertEqual(current, angle)
            self.assertIn(angle + 1, events)                 # BD_EVENT_ANGLE: 1...N
            others = [n for n in ("00001", "00004", "00005") if n != name]
            here = packets_of(data, self.stream(name))
            # (libbluray may put in or change a few packets of its own)
            self.assertGreater(here, 0.9 * (len(data) // 192), name)
            for other in others:
                self.assertLess(packets_of(data, self.stream(other)), here // 4, (name, other))

    @unittest.skipUnless(LIBBLURAY, "needs libbluray")
    def test_libbluray_changes_angle_half_way(self):
        # half way through angle 1, angle 3 is chosen and reading goes back
        # to the time reached: it goes on in angle 3's clip from its key
        # frame at that time (its entry-point map)
        with bluray_sim.Disc(LIBBLURAY, self.out) as d:
            data, current, _, before = d.read_angle(1, 2, units=6, switch_after=300)
        self.assertEqual(current, 2)
        self.assertGreater(before, 90000)                    # past the first second
        scan = scan_m2ts(self.stream("00005"))
        want = max(e for e in scan.entries if e[0] - scan.first_pts <= before)
        nxt = [e[1] for e in scan.entries if e[1] > want[1]]
        got = first_unique_packet(data, self.stream("00005"))
        self.assertIsNotNone(got)
        self.assertGreaterEqual(got, want[1])
        self.assertLess(got, nxt[0] if nxt else scan.packets)

    @unittest.skipUnless(LIBBLURAY, "needs libbluray")
    def test_first_play_runs_the_titles(self):
        with bluray_sim.Disc(LIBBLURAY, self.out) as d:
            events = d.play()
        self.assertNotIn("error", [e[0] for e in events])
        self.assertEqual([v for k, v in events if k == "title" and v != 0xFFFF], [1, 2, 3])
        self.assertEqual([v for k, v in events if k == "playlist"], [1, 2, 3])


@unittest.skipUnless(ENCODE_OK, "needs ffmpeg with libx264")
class TestAngleRefusals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="bdmvkit-angles-")
        cls.a = encode_clip(source(os.path.join(cls.tmp, "a.mp4"), 2, "testsrc2", 440),
                            os.path.join(cls.tmp, "a.m2ts"), fast=True)
        cls.b = encode_clip(source(os.path.join(cls.tmp, "b.mp4"), 2, "smptebars", 880),
                            os.path.join(cls.tmp, "b.m2ts"), fast=True)
        cls.short = encode_clip(source(os.path.join(cls.tmp, "short.mp4"), 1, "smptebars", 880),
                                os.path.join(cls.tmp, "short.m2ts"), fast=True)
        cls.subs = encode_clip(cls.a.replace(".m2ts", ".mp4"), os.path.join(cls.tmp, "subs.m2ts"), fast=True,
                               sups=[subtitle_sup(os.path.join(cls.tmp, "s.sup"), 0.5, 1.5)])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def refused(self, words, disc):
        with self.assertRaises(BdmvError) as e:
            disc.write(os.path.join(self.tmp, "out"))
        self.assertIn(words, e.exception.message)
        return e.exception.message

    def test_an_angle_of_another_length(self):
        disc = Disc()
        disc.add_title(self.a, angles=[self.b, self.short])
        msg = self.refused("the angles of a title must start and end together", disc)
        self.assertIn("angle 3", msg)
        self.assertIn(self.short, msg)

    def test_an_angle_without_the_title_s_tracks(self):
        disc = Disc()
        disc.add_title(self.subs, subtitles=["en"], angles=[self.b])
        self.refused(f"title 1: subtitle track 1 is not in {self.b}", disc)

    def test_a_pop_up_menu(self):
        disc = Disc()
        disc.add_title(self.a, angles=[self.b])
        disc.add_popup(1, [MenuButton("x", 0, 0, "x.png", action="title:1")])
        self.refused("a title with angles cannot have a pop-up menu", disc)


class TestAngleChecks(unittest.TestCase):
    """What is refused before any file is read."""

    def test_more_angles_than_the_field_holds(self):
        p = program.Program([program.Title("1", "a.m2ts", angles=["b.m2ts"] * 255)])
        with self.assertRaises(BdmvError) as e:
            p.check()
        self.assertIn("title '1' has 256 angles; a play item has at most 255", e.exception.message)
        program.Program([program.Title("1", "a.m2ts", angles=["b.m2ts"] * 254)]).check()

    def test_disc_description_types(self):
        for value, words in (("b.m2ts", "titles[0].angles must be a list, not a string"),
                             ([1], "titles[0].angles[0] must be a file name, not a number"),
                             ([""], "titles[0].angles[0] must be a file name, not an empty string")):
            with self.assertRaises(BdmvError) as e:
                from_description({"titles": [{"clip": "a.m2ts", "angles": value}]}, "/base")
            self.assertEqual(e.exception.message, f"the disc description: {words}")

    def test_disc_description_angles(self):
        disc, _ = from_description({"titles": [{"clip": "a.m2ts", "angles": ["b.m2ts", "c/d.m2ts"]}]}, "/base")
        self.assertEqual(disc.titles[0].angles, ["/base/b.m2ts", "/base/c/d.m2ts"])
        self.assertEqual(disc.program().titles[0].angles, ["/base/b.m2ts", "/base/c/d.m2ts"])


def ffmpeg_bluray():
    """Whether ffmpeg reads Blu-ray folders (its bluray: protocol, built
    with libbluray)."""
    if not ENCODE_OK:
        return False
    out = subprocess.run(["ffmpeg", "-hide_banner", "-protocols"], capture_output=True, text=True).stdout
    return "bluray" in out.split()


@unittest.skipUnless(ffmpeg_bluray(), "needs ffmpeg with libx264 and its bluray: protocol")
class TestFfmpegAngles(unittest.TestCase):
    """ffmpeg's Blu-ray reader plays the angle it is asked for (-angle,
    0-based). It lists only titles of 180 s or more, so the clips are
    181 s of one colour each (quick to encode)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="bdmvkit-angles-")
        cls.clips = []
        for k, colour in enumerate(("red", "blue")):
            src = os.path.join(cls.tmp, f"{colour}.mp4")
            subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-f", "lavfi", "-i",
                            f"color=c={colour}:size=320x180:rate=24000/1001:duration=181", src], check=True)
            cls.clips.append(encode_clip(src, os.path.join(cls.tmp, f"{colour}.m2ts"), fast=True))
        disc = Disc()
        disc.add_title(cls.clips[0], angles=[cls.clips[1]])
        cls.out = os.path.join(cls.tmp, "disc")
        disc.write(cls.out)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def first_frame(self, *args):
        return subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", *args, "-map", "0:v:0",
                               "-frames:v", "1", "-f", "framemd5", "-"],
                              capture_output=True, text=True, check=True).stdout.splitlines()[-1].split(",")[-1]

    def test_each_angle(self):
        for angle, clip in enumerate(self.clips):
            got = self.first_frame("-playlist", "1", "-angle", str(angle), "-i", f"bluray:{self.out}")
            self.assertEqual(got, self.first_frame("-i", clip), f"angle {angle + 1}")
        self.assertNotEqual(self.first_frame("-i", self.clips[0]), self.first_frame("-i", self.clips[1]))


if __name__ == "__main__":
    unittest.main()
