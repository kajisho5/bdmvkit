"""Titles made of clips that are on a disc already and are used again as they
are (Title.ready): the clip and its clip information stay byte for byte, and
the playlist says which of it is played.

The clips are made byte by byte (tests/test_cut_clip.clip); where ffmpeg and
libbluray are installed, a disc of such titles is played back too."""

import hashlib
import os
import struct
import subprocess
import unittest

from bdmvkit import BdmvError
from bdmvkit.clip import read_clpi
from bdmvkit.cut import cut_clip
from bdmvkit.encode import encode_clip, encode_menu
from bdmvkit.formats import VideoStream
from bdmvkit.igs import Button as DrawnButton, ig_stream
from bdmvkit.m2ts import fill_last_unit, scan_m2ts
from bdmvkit.nav import Navigation, check_ready, write_program
from bdmvkit.playlist import StreamEntry
from bdmvkit.program import (Audio, Button, Menu, Playlist, PlaylistItem, Program, ReadyPiece, Subtitle, Title)
from tests.test_angles import play_items, source
from tests.test_cut_clip import SOUND, clip, information, mpeg2
from tests.test_disc import ENCODE_OK, LIBBLURAY, bluray_sim, subtitle_sup
from tests.test_rust_parity import clip as plain_clip, pmt_packets, pmt_section
from tests.test_tail import Files, marks, video

AC3, LPCM = 0x81, 0x80


def stream_table(data, n=0):
    """The stream table of play item n: [(PID, the 5 bytes of attributes)]."""
    p = struct.unpack_from(">I", data, 8)[0] + 10
    for _ in range(n):
        p += 2 + struct.unpack_from(">H", data, p)[0]
    q = p + 2 + 32
    counts = data[q + 4:q + 8]
    q += 16
    out = []
    for _ in range(sum(counts)):
        size = data[q]
        out.append((int.from_bytes(data[q + 2:q + 4], "big"), data[q + 2 + size:q + 7 + size]))
        q += 1 + size + 1 + data[q + 1 + size]
    return out


class Ready(Files):
    def setUp(self):
        super().setUp()
        self.clip = self.make("c.m2ts", clip())
        fill_last_unit(self.clip)
        self.clpi = information(self.clip)
        self.info = read_clpi(self.clpi)
        self.keys = scan_m2ts(self.clip).entries

    def piece(self, first=None, end=None, streams=None, **kw):
        v, a, b, pg = self.info.streams
        return ReadyPiece(kw.pop("clip", self.clip), kw.pop("clpi", self.clpi),
                          [v, a, b, pg] if streams is None else streams,
                          self.info.start if first is None else first, self.info.end if end is None else end, **kw)

    def title(self, *pieces, id="1", audio=2, subtitles=1, **kw):
        return Title(id, None, chapters=kw.pop("chapters", [0]), audio=[Audio(AC3)] * audio,
                     subtitles=[Subtitle()] * subtitles, ready=list(pieces), **kw)

    def write(self, *titles, **kw):
        return write_program(Program(list(titles), **kw), self.path("out"), move=False)

    def disc(self, kind, name):
        return self.read("out", "BDMV", kind, name)


class TestReady(Ready):
    def test_nothing_of_the_clip_changes(self):
        self.write(self.title(self.piece()))
        for folder in (("BDMV",), ("BDMV", "BACKUP")):
            self.assertEqual(self.read("out", *folder, "CLIPINF", "00001.clpi"), self.clpi)
        self.assertEqual(self.disc("STREAM", "00001.m2ts"), self.read("c.m2ts"))
        item, = self.items(1)
        self.assertEqual((item["clip"], item["in"], item["out"], item["flags"], item["streams"], item["rest"]),
                         ("00001", self.info.start, self.info.end, 1, (1, 2, 1, 0), 0))
        self.assertEqual(stream_table(self.disc("PLAYLIST", "00001.mpls")),
                         [(s.pid, s.attributes) for s in self.info.streams])

    def test_the_same_playlist_as_an_encoded_title(self):
        # the clip as an ordinary title gives the same disc, byte for byte
        self.write(Title("1", self.clip, fps=(30000, 1001), chapters=[0, 1.6],
                         audio=[Audio(c, n, lang) for c, n, lang in SOUND], subtitles=[Subtitle("eng")]))
        old = {n: self.disc(k, n) for k, n in (("PLAYLIST", "00001.mpls"), ("CLIPINF", "00001.clpi"),
                                               ("STREAM", "00001.m2ts"), ("", "index.bdmv"),
                                               ("", "MovieObject.bdmv"))}
        ready = self.title(self.piece(), chapters=[0, 1.6])
        write_program(Program([ready]), self.path("new"), move=False)
        for k, n in (("PLAYLIST", "00001.mpls"), ("CLIPINF", "00001.clpi"), ("STREAM", "00001.m2ts"),
                     ("", "index.bdmv"), ("", "MovieObject.bdmv")):
            self.assertEqual(self.read("new", "BDMV", k, n), old[n], n)

    def test_a_part_and_the_streams_chosen(self):
        v, a, b, pg = self.info.streams
        first, end = self.keys[2][0] // 2 + 700, self.keys[5][0] // 2 + 11
        self.write(self.title(self.piece(first, end, [v, b.with_lang("fra"), a]), subtitles=0))
        item, = self.items(1)
        self.assertEqual((item["in"], item["out"], item["streams"]), (first, end, (1, 2, 0, 0)))
        self.assertEqual(stream_table(self.disc("PLAYLIST", "00001.mpls")),
                         [(0x1011, bytes.fromhex("1b44000000")), (0x1101, b"\x80\x31fra"), (0x1100, b"\x81\x31eng")])
        # the clip and its information say nothing of the choice
        self.assertEqual(self.disc("CLIPINF", "00001.clpi"), self.clpi)
        self.assertEqual(self.disc("STREAM", "00001.m2ts"), self.read("c.m2ts"))

    def test_several_pieces(self):
        k = [p // 2 for p, _, _ in self.keys]
        other = self.path("other.m2ts")
        cut = cut_clip(self.clip, self.clpi, k[2] + 1000, k[3] + 1000, other)
        pieces = [self.piece(k[0], k[2]), self.piece(k[2] + 1000, k[3] + 1000, clip=other, clpi=cut.clpi),
                  self.piece(k[4], k[6], connection=5), self.piece(k[1], k[2])]
        tail = self.make("tail.m2ts", plain_clip(gops=1))
        self.write(self.title(*pieces, chapters=[0, 0.5, 1.2, 2.0]), Title("2", tail))
        name = [i["clip"] for i in self.items(1)]
        # title 1's first clip, title 2's, then the clips after it; one clip played thrice is there once
        self.assertEqual(name, ["00001", "00003", "00001", "00001"])
        self.assertEqual([(i["in"], i["out"], i["flags"]) for i in self.items(1)],
                         [(p.first, p.end, p.connection) for p in pieces])
        self.assertEqual(sorted(os.listdir(self.path("out", "BDMV", "STREAM"))),
                         ["00001.m2ts", "00002.m2ts", "00003.m2ts"])
        self.assertEqual(self.disc("STREAM", "00003.m2ts"), self.read("other.m2ts"))
        self.assertEqual(self.disc("CLIPINF", "00003.clpi"), cut.clpi)
        # chapters: seconds over all the pieces, on key frames or where a piece starts
        self.assertEqual(marks(self.disc("PLAYLIST", "00001.mpls")),
                         [(0, k[0]), (0, k[1]), (1, k[2] + 1000), (2, k[5])])

    def test_the_clips_of_the_folder_it_is_written_into(self):
        # the second clip of a disc first: the first would be gone before it is read
        os.makedirs(self.path("out", "BDMV", "STREAM"))
        end = self.keys[3][0] // 2
        cut = cut_clip(self.clip, self.clpi, self.info.start, end, self.path("cut.m2ts"))
        one, two = (self.make(f"out/BDMV/STREAM/0000{k}.m2ts", self.read(name))
                    for k, name in ((1, "c.m2ts"), (2, "cut.m2ts")))
        data = self.disc("STREAM", "00001.m2ts"), self.disc("STREAM", "00002.m2ts")
        a, b = self.piece(clip=one), self.piece(self.info.start, end, clip=two, clpi=cut.clpi)
        other = self.make("other.m2ts", plain_clip(gops=1))
        for titles in ((self.title(b), self.title(a, id="2")), (self.title(b, a),), (Title("1", other), self.title(a, id="2"))):
            for move in (False, True):
                with self.subTest(titles=len(titles), move=move), self.assertRaises(BdmvError) as e:
                    write_program(Program(list(titles)), self.path("out"), move=move)
                self.assertIn(f"{one} is in the folder this disc is written into", e.exception.message)
                self.assertEqual((self.disc("STREAM", "00001.m2ts"), self.disc("STREAM", "00002.m2ts")), data)
        # (where each stays what it is, or is read first, it is written)
        self.write(self.title(a), self.title(b, id="2"))
        self.assertEqual((self.disc("STREAM", "00001.m2ts"), self.disc("STREAM", "00002.m2ts")), data)
        self.write(self.title(b), self.title(b, id="2"))
        self.assertEqual((self.disc("STREAM", "00001.m2ts"), self.disc("STREAM", "00002.m2ts")), (data[1], data[1]))

    def test_a_clip_shared_by_two_titles(self):
        k = [p // 2 for p, _, _ in self.keys]
        self.write(self.title(self.piece(k[0], k[3])), self.title(self.piece(k[3], k[5]), id="2"))
        self.assertEqual([i["clip"] for n in (1, 2) for i in self.items(n)], ["00001", "00001"])
        self.assertEqual(os.listdir(self.path("out", "BDMV", "STREAM")), ["00001.m2ts"])

    def test_playlists_of_chapters(self):
        k = [p // 2 for p, _, _ in self.keys]
        t = self.title(self.piece(k[0], k[3]), self.piece(k[3], k[6], connection=6), chapters=[0, 0.5, 1.5, 2.5])
        plain = Title("2", self.make("p.m2ts", plain_clip(gops=1)))
        got = self.write(t, plain, playlists=[Playlist("a", [PlaylistItem("1", 2, 3), PlaylistItem("2")]),
                                              Playlist("b", [PlaylistItem("1", 3, 3)]),
                                              Playlist("c", [PlaylistItem("1", 1, 2), PlaylistItem("1", 3)])])
        self.assertEqual(got["chapters"], [4, 1])
        numbers = [int(name[:5]) for name in got["playlists"][2:]]
        at = [(n, [(i["clip"], i["in"], i["out"], i["flags"]) for i in self.items(n)],
               marks(self.disc("PLAYLIST", f"{n:05d}.mpls"))) for n in numbers]
        # chapters 2 and 3: the end of the first piece and the start of the
        # second, which joins it as it does in the title
        self.assertEqual(at[0][1][:2], [("00001", k[1], k[3], 1), ("00001", k[3], k[5], 6)])
        self.assertEqual(at[0][1][2][0], "00002")
        self.assertEqual(at[0][2][:2], [(0, k[1]), (1, k[3])])
        # chapter 3 alone starts in the second piece: it joins nothing
        self.assertEqual(at[1][1], [("00001", k[3], k[5], 1)])
        # chapters 1 and 2 end where the second piece starts: no empty item
        self.assertEqual([i[1:] for i in at[2][1]], [(k[0], k[3], 1), (k[3], k[6], 1)])

    def test_chapters_land_on_key_frames(self):
        # (the clip starts to show two pictures before its first key frame, and
        # has a key frame each 0.5 s)
        k, start = [p for p, _, _ in self.keys], self.info.start
        self.assertEqual(k[0] // 2 - start, 3003)
        for want, mark in ((0.0, None), (0.03, None), (0.04, k[0]), (0.31, k[0]), (0.33, k[1]), (0.81, k[1]),
                           (0.83, k[2]), (3.4, k[7]), (99.0, k[7])):
            self.write(self.title(self.piece(), chapters=[0, want]))
            got = marks(self.disc("PLAYLIST", "00001.mpls"))
            self.assertEqual(got, [(0, start)] + ([(0, mark // 2)] if mark else []), want)

    def test_a_chapter_past_the_end(self):
        # on the last key frame played, where an ordinary title has it
        k, start = [p // 2 for p, _, _ in self.keys], self.info.start
        self.write(Title("1", self.clip, fps=(30000, 1001), chapters=[0, 600], audio=[Audio(AC3), Audio(LPCM)]))
        self.assertEqual(marks(self.disc("PLAYLIST", "00001.mpls"))[-1], (0, k[-1]))
        for pieces, last in (([self.piece()], (0, k[-1])), ([self.piece(end=k[4] + 9)], (0, k[4])),
                             ([self.piece(end=k[4])], (0, k[3])),
                             ([self.piece(end=k[2]), self.piece(k[2], k[5])], (1, k[4])),
                             ([self.piece(end=k[2]), self.piece(k[2] + 5, k[3] - 5)], (1, k[2] + 5))):
            self.write(self.title(*pieces, chapters=[0, 600, 700]))
            self.assertEqual(marks(self.disc("PLAYLIST", "00001.mpls")), [(0, start), last])

    def test_the_tail_after_it(self):
        tail = self.make("tail.m2ts", plain_clip(gops=1))
        self.write(self.title(self.piece(streams=self.info.streams[:3]), subtitles=0, tail=tail,
                              fps=(24000, 1001), tail_audio=[Audio(AC3), Audio(LPCM)]))
        a, b = self.items(1)
        self.assertEqual((a["clip"], b["clip"], b["streams"]), ("00001", "00002", (1, 2, 0, 0)))
        table = stream_table(self.disc("PLAYLIST", "00001.mpls"), 1)
        self.assertEqual(table[0], (0x1011, bytes.fromhex("1b61000000")))      # its own rate, not the clip's

    def test_the_tail_is_like_the_last_clip(self):
        # 1080i 29.97 after one of 1080i 29.97, when the title says neither
        tail = self.make("tail.m2ts", plain_clip(gops=1))
        v, a, b, pg = self.info.streams
        fast = self.piece(streams=[StreamEntry(v.pid, b"\x1b\x67\0\0\0"), a, b, pg])
        for pieces, kw, codes in (
                ([self.piece()], {}, 0x44), ([self.piece()], {"fps": (30000, 1001)}, 0x44),
                ([self.piece()], {"fps": (25, 1)}, 0x43), ([self.piece()], {"video": "1080p"}, 0x67),
                ([self.piece()], {"video": "720"}, 0x57), ([self.piece(), fast], {}, 0x67), ([fast, self.piece()], {}, 0x44),
                ([fast], {"fps": (60000, 1001)}, 0x67), ([fast], {"fps": (24000, 1001)}, 0x61)):
            with self.subTest(pieces=len(pieces), **kw):
                self.write(self.title(*pieces, tail=tail, tail_audio=[Audio(AC3), Audio(LPCM)], **kw))
                video, = [s for s in read_clpi(self.disc("CLIPINF", "00002.clpi")).streams if s.kind == "video"]
                self.assertEqual(video.attributes[:2], bytes([0x1B, codes]))
                table = stream_table(self.disc("PLAYLIST", "00001.mpls"), len(pieces))
                self.assertEqual(table[0], (0x1011, bytes([0x1B, codes, 0, 0, 0])))

    def test_the_tail_of_2160_lines(self):
        data = plain_clip(gops=1, pmt=pmt_packets(pmt_section([(0x24, 0x1011, b"")])))
        tail, long = self.make("tail.m2ts", data), self.make("long.m2ts", data)
        fill_last_unit(long)
        for (had, space), kw, want in (((1, 2), {}, 0x12), ((0, 1), {}, 0x01), ((0, 2), {}, 0x02), ((4, 2), {}, 0x12),
                                       ((1, 2), {"dynamic_range": "sdr"}, 0x01), ((0, 1), {"dynamic_range": "hdr10"}, 0x12),
                                       ((1, 2), {"color_space": "bt2020"}, 0x02)):
            info = information(long, audio=(), pg=(), video=VideoStream(0x24, had, space), codes=(8, 7)).replace(b"HDMV0200", b"HDMV0300")
            have = read_clpi(info)
            piece = ReadyPiece(long, info, have.streams, have.start, have.end)
            with self.subTest(had=had, space=space, **kw):
                self.write(self.title(piece, audio=0, subtitles=0, tail=tail, **kw), video="2160")
                self.assertEqual(read_clpi(self.disc("CLIPINF", "00002.clpi")).streams[0].attributes[:3],
                                 bytes([0x24, 0x87, want]))

    def test_a_clip_of_another_disc_stays_there(self):
        # what is not told to move the clips moves those encoded for the disc alone
        data = self.read("c.m2ts")
        plain, both = self.make("plain.m2ts", data), self.make("both.m2ts", data)
        tail = self.make("tail.m2ts", plain_clip(gops=1))
        titles = [self.title(self.piece(), self.piece(clip=both), tail=tail, tail_audio=[Audio(AC3), Audio(LPCM)]),
                  Title("2", plain), Title("3", both)]
        write_program(Program(titles), self.path("out"))
        there = [os.path.exists(self.path(n)) for n in ("c.m2ts", "both.m2ts", "plain.m2ts", "tail.m2ts")]
        self.assertEqual((there, self.read("c.m2ts") == data), ([True, True, False, False], True))
        self.assertEqual(self.disc("STREAM", "00001.m2ts"), data)

    def test_moved_in(self):
        data = self.read("c.m2ts")
        write_program(Program([self.title(self.piece(self.info.start, self.keys[2][0] // 2),
                                          self.piece(self.keys[4][0] // 2))]), self.path("out"), move=True)
        self.assertFalse(os.path.exists(self.clip))
        self.assertEqual(self.disc("STREAM", "00001.m2ts"), data)

    def refused(self, words, *titles, **kw):
        with self.assertRaisesRegex(BdmvError, words):
            write_program(Program(list(titles), **kw), self.path("no"), move=False)
        self.assertFalse(os.path.exists(self.path("no")))      # before anything is written

    def test_refused_by_what_the_title_says(self):
        v, a, b, pg = self.info.streams
        one = self.piece
        self.refused("a clip of its own", Title("1", self.clip, audio=[Audio(AC3)] * 2, subtitles=[Subtitle()],
                                                 ready=[one()]))
        self.refused("angles", self.title(one(), angles=[self.clip]))
        self.refused("pictures held", self.title(one(), hold=True))
        self.refused("a pop-up menu", self.title(one(), popup=True))
        self.refused("ready clip 1: a connection of 5; the first", self.title(one(connection=5)))
        self.refused("ready clip 2: a connection of 2; it is 1, 5 or 6", self.title(one(), one(connection=2)))
        self.refused("not a span of time", self.title(one(9, 9)))
        self.refused("not a span of time", self.title(one(-1, 9)))
        self.refused("not a span of time", self.title(one(1, 2**32)))
        self.refused("is of type 0x91", self.title(one(streams=[v, a, b, pg, StreamEntry(0x1400, b"\x91eng\0")])))
        self.refused("bytes of attributes", self.title(one(streams=[v, a, b, StreamEntry(0x1200, b"\x90eng")])))
        self.refused("is not in the PIDs", self.title(one(streams=[v, a, b, StreamEntry(0x1240, b"\x90eng\0")])))
        self.refused("listed twice", self.title(one(streams=[v, a, a, pg])))
        self.refused("its video .* is not listed", self.title(one(streams=[a, b, pg])))
        self.refused(r"ready clip 2 lists 1 sound track\(s\) and the title has 2",
                     self.title(one(), one(streams=[v, a, pg])))
        self.refused("lists 1 subtitle", self.title(one(), subtitles=0))

    def test_refused_by_what_the_files_say(self):
        v, a, b, pg = self.info.streams
        one = self.piece
        data = self.read("c.m2ts")
        self.refused("title '1', ready clip 2: .*not within the clip", self.title(one(), one(end=self.info.end + 1)))
        self.refused("has no stream 0x1201", self.title(one(streams=[v, a, b, StreamEntry(0x1201, b"\x90eng\0")])))
        self.refused("is of type 0x81, not 0x83", self.title(one(streams=[v, StreamEntry(0x1100, b"\x83\x31eng"),
                                                                          b, pg])))
        self.refused("was cut off or changed", self.title(one(clip=self.make("s.m2ts", data[:-192]))))
        odd = self.make("odd.m2ts", data[:-192])
        self.refused("cut_clip over all of it", self.title(one(clip=odd, clpi=self.odd(odd))))
        self.refused("not the clip information", self.title(one(clpi=b"MPLS0200" + bytes(90))))
        self.refused("version 0200; a clip of a disc of 2160 lines", self.title(one()), video="2160", fps=(24, 1))
        k = 192 * self.keys[-1][1]
        self.refused("no picture starts at packet",
                     self.title(one(clip=self.make("g.m2ts", data[:k + 4] + b"\0" + data[k + 5:]))))
        with self.assertRaises(FileNotFoundError):
            self.write(self.title(one(clip=self.path("nothing.m2ts"))))

    def odd(self, path):
        """Clip information that counts the packets the file has, not whole units."""
        n = os.path.getsize(path) // 192
        at = 40 + 4 + 4 + 4 + 4
        return self.clpi[:at] + n.to_bytes(4, "big") + self.clpi[at + 4:]

    def test_asked_beforehand(self):
        self.assertEqual(check_ready(self.piece()), self.info)
        with self.assertRaisesRegex(BdmvError, "2160 lines"):
            check_ready(self.piece(), "2160")


@unittest.skipUnless(ENCODE_OK and LIBBLURAY, "needs ffmpeg with libx264, and libbluray")
class TestPlayed(Files):
    """A disc of an MPEG-2 1080i clip, a part of it, and an H.264 23.976p clip
    with subtitles, behind a menu."""

    def setUp(self):
        super().setUp()
        self.tv = self.path("tv.m2ts")
        self.tv_info = mpeg2(self.tv, 4)
        self.film = encode_clip(source(self.path("s.mp4"), 3, "testsrc2", 440), self.path("film.m2ts"),
                                sups=[subtitle_sup(self.path("s.sup"), 0.5, 2.5)], fast=True)
        fill_last_unit(self.film)
        self.film_info = information(self.film, [(AC3, 2, "eng")], ("jpn",), codes=(6, 1))

    def test_played(self):
        tv, film = read_clpi(self.tv_info), read_clpi(self.film_info)
        start, half = tv.start, tv.start + 45000 * 2
        part = cut_clip(self.tv, self.tv_info, half, tv.end, self.path("part.m2ts"))
        v, ac3, lpcm = tv.streams
        titles = [Title("1", None, chapters=[0, 1.0], audio=[Audio(LPCM)], end="title:2",
                        ready=[ReadyPiece(self.tv, self.tv_info, [v, lpcm], start, half),
                               ReadyPiece(self.path("part.m2ts"), part.clpi, [v, lpcm], half, tv.end)]),
                  Title("2", None, chapters=[0], audio=[Audio(AC3)], subtitles=[Subtitle(default=True)],
                        ready=[ReadyPiece(self.film, self.film_info, film.streams, film.start, film.end)])]
        sums = {n: hashlib.sha256(self.read(n)).digest() for n in ("tv.m2ts", "part.m2ts", "film.m2ts")}
        write_program(Program(titles), self.path("out"), move=False)
        for name, n in (("tv.m2ts", 1), ("film.m2ts", 2), ("part.m2ts", 3)):
            self.assertEqual(hashlib.sha256(self.read("out", "BDMV", "STREAM", f"{n:05d}.m2ts")).digest(),
                             sums[name], name)
        for n, video_of in ((1, (0x02, 4, 4)), (2, (0x1B, 6, 1)), (3, (0x02, 4, 4))):
            got = bluray_sim.clip_information(LIBBLURAY, self.path("out", "BDMV", "CLIPINF", f"{n:05d}.clpi"))
            self.assertEqual(got["video"][:3], video_of)
        with bluray_sim.Disc(LIBBLURAY, self.path("out")) as d:
            one, two = d.playlist(1), d.playlist(2)
            self.assertAlmostEqual(one["duration"], (tv.end - start) / 45000, places=3)
            self.assertEqual((one["video"], one["audio"], one["pg"], len(one["chapters"])),
                             ([(0x02, 4, 4)], [(LPCM, 6, "eng")], [], 2))
            self.assertEqual((two["video"], two["audio"], two["pg"]),
                             ([(0x1B, 6, 1)], [(AC3, 3, "eng")], [(0x90, "jpn")]))
            self.assertEqual(d.info()["video"][:2], (4, 4))
            size = sum(os.path.getsize(p) for p in (self.tv, self.path("part.m2ts")))
            data = d.read_angle(1, 0, units=size // 6144 + 40)[0]
        # both pieces are read: the second whole, to its last picture
        self.assertTrue(video(data).endswith(video(self.read("part.m2ts"))[-192 * 2000:]))
        with bluray_sim.Disc(LIBBLURAY, self.path("out")) as d:
            events = d.play()
        self.assertEqual([v for n, v in events if n == "playlist"], [1, 2])
        self.assertEqual([e for e in events if e[0] == "error"], [])
        self.assertIn(("subtitles_shown", 1), events)
        # the sound of the disc's title 1 is what the clip had
        at = self.path("t1.m2ts")
        with open(at, "wb") as f:
            f.write(data)
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", at, "-map", "0:v", "-map", "0:a:1", "-f", "null", "-"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_behind_a_menu(self):
        # a menu made at the rate of the clips, whose button starts a chapter
        # of a ready title in its second clip; the title goes back to the menu
        tv = read_clpi(self.tv_info)
        half = tv.start + 45000 * 2
        part = cut_clip(self.tv, self.tv_info, half, tv.end, self.path("part.m2ts"))
        title = Title("1", None, chapters=[0, 2.0], audio=[Audio(AC3), Audio(LPCM)], end="menu:m",
                      ready=[ReadyPiece(self.tv, self.tv_info, tv.streams, tv.start, half),
                             ReadyPiece(self.path("part.m2ts"), part.clpi, tv.streams, half, tv.end)])
        picture, sup = self.path("bg.png"), self.path("m.sup")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=navy:s=1920x1080", "-frames:v",
                        "1", picture], check=True)
        menu = Menu("m", self.path("m.m2ts"), [Button("b", "chapter:1:2")])
        prog = Program([title], menus=[menu], first_play="menu:m")
        lit = bytes([255, 128, 0, 255]) * (200 * 60)
        with open(sup, "wb") as f:
            f.write(ig_stream([DrawnButton("b", 100, 100, 200, 60, lit,
                                           commands=Navigation(prog).button(menu.buttons[0]))], 4))
        encode_menu(picture, sup, menu.clip, fps=(30000, 1001), fast=True)
        write_program(prog, self.path("out"), move=False)
        menu = stream_table(self.read("out", "BDMV", "PLAYLIST", "00002.mpls"))
        self.assertEqual(menu[0], (0x1011, bytes.fromhex("1b44000000")))
        self.assertEqual(marks(self.read("out", "BDMV", "PLAYLIST", "00001.mpls")), [(0, tv.start), (1, half)])
        with bluray_sim.Disc(LIBBLURAY, self.path("out")) as d:
            events = d.play(keys=["enter", "enter"])
        after = events[events.index(("key", "enter")):]
        self.assertIn(("at_chapter", 2), after)
        self.assertEqual([v for n, v in after if n == "playlist"][:3], [1, 2, 1])      # and back, and again
        self.assertEqual([e for e in events if e[0] == "error"], [])


if __name__ == "__main__":
    unittest.main()
