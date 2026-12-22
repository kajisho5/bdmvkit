"""A menu on a disc of 2160 lines, run by libbluray: HEVC clips of 3840 x
2160, the buttons drawn where they were placed on 1920 x 1080, the remote's
keys from the menu to a title and back."""

import os
import shutil
import subprocess
import tempfile
import unittest

from bdmvkit import igs, nav
from bdmvkit.formats import (CODING_AC3, CODING_HEVC, CODING_IG, IG_PID, PMT_PID, VIDEO_PID, graphics_size,
                             video_codes)
from bdmvkit.m2ts import stream_pids
from bdmvkit.program import Audio, Button, Menu, Program, Title

try:
    from . import bluray_sim
    LIBBLURAY = bluray_sim.load_library()
except Exception:  # pragma: no cover
    LIBBLURAY = None


def x265():
    if not shutil.which("ffmpeg"):
        return False
    return "libx265" in subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True,
                                       text=True).stdout


FPS = (24000, 1001)
HEVC = ["-c:v", "libx265", "-preset", "ultrafast", "-crf", "24", "-pix_fmt", "yuv420p10le", "-profile:v",
        "main10", "-forced-idr", "1", "-x265-params",
        "uhd-bd=1:level-idc=5.1:high-tier=1:keyint=24:min-keyint=1:open-gop=0:vbv-maxrate=60000:"
        "vbv-bufsize=60000:hrd=1:aud=1:repeat-headers=1:colorprim=bt709:transfer=bt709:"
        "colormatrix=bt709:range=limited:log-level=error"]
M2TS = ["-f", "mpegts", "-mpegts_m2ts_mode", "1", "-mpegts_pmt_start_pid", str(PMT_PID)]


def encode(source, seconds, second, codec, pid, out):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"{source}:rate=24000/1001:duration={seconds}", *second,
                    "-map", "0:v", "-map", "1:0", *HEVC, *codec, "-t", str(seconds),
                    "-streamid", f"0:{VIDEO_PID}", "-streamid", f"1:{pid}", *M2TS, out], check=True)


@unittest.skipUnless(x265() and LIBBLURAY, "needs ffmpeg with libx265, and libbluray")
class MenuPlays(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bdmvkit-uhd-menu-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def path(self, name):
        return os.path.join(self.tmp, name)

    def test_from_the_menu_to_a_title_and_back(self):
        encode("testsrc2=size=3840x2160", 2, ["-f", "lavfi", "-i", "sine=d=2:r=48000"], ["-c:a", "ac3", "-ac", "2"], 0x1100,
               self.path("t.m2ts"))
        places = {"one": (200, 600), "two": (1500, 960)}        # (on 1920 x 1080)
        buttons = [Button(name, f"title:{k}") for k, name in enumerate(places, 1)]
        audio = [Audio(CODING_AC3, 2, "eng")]
        program = Program(
            [Title(str(k), self.path("t.m2ts"), audio=audio, end="menu:m", dynamic_range=r)
             for k, r in ((1, "sdr"), (2, "hdr10"))],
            menus=[Menu("m", self.path("m.m2ts"), buttons, fps=FPS)], first_play="menu:m", video="2160")
        navigation = nav.Navigation(program)
        with open(self.path("m.sup"), "wb") as f:
            f.write(igs.ig_stream(
                [igs.Button(b.id, *places[b.id], 400, 80, bytes([255, 200, 0, 255]) * 32000,
                            commands=navigation.button(b)) for b in buttons],
                video_codes(FPS, "2160")[1], size=graphics_size("2160")))
        encode("color=c=navy:size=3840x2160", 1, ["-f", "sup", "-i", self.path("m.sup")], ["-c:s", "copy"], IG_PID,
               self.path("m.m2ts"))
        igs.patch_ig_stream_type(self.path("m.m2ts"))
        out = self.path("disc")
        nav.write_program(program, out, move=False)
        self.assertEqual(stream_pids(os.path.join(out, "BDMV", "STREAM", "00003.m2ts")),
                         {VIDEO_PID: CODING_HEVC, IG_PID: CODING_IG})
        with bluray_sim.Disc(LIBBLURAY, out) as disc:
            self.assertEqual(disc.info()["video"], (8, 1, 0))
            events = disc.play(keys=["right", "enter", "topmenu"])
        drawn = {d[1:5] for n, v in events if n == "menu" for d in v}
        self.assertEqual(drawn, {(*p, 400, 80) for p in places.values()})
        # menu (title 3), right and enter: title 2, Top Menu: the menu again
        steps = [e for e in events if e[0] in ("title", "key", "error") and e[1] != 0xFFFF]
        self.assertEqual(steps, [("title", 3), ("key", "right"), ("key", "enter"), ("title", 2),
                                 ("key", "topmenu"), ("title", 0), ("title", 3)])
        self.assertEqual([v for n, v in events if n == "playlist"], [3, 2, 3])


if __name__ == "__main__":
    unittest.main()
