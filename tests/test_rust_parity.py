"""The Rust implementation (rust/) against the Python one, byte for byte.

The test builds the Rust command with cargo, then runs it and the Python
driver (tests/parity_cli.py, which calls bdmvkit's own functions) on the
same command lines, each in its own empty folder, and compares everything
they give back: the exit status, standard output and standard error as
bytes, and every file written or changed (a clip retyped in place).
`contract` and `--version` are compared with `python -m bdmvkit` itself.

What is ported, and so compared: reading a BDAV transport stream back
(bdmvkit.m2ts: scan_m2ts, the key frames and the span of the pictures;
stream_pids, the program map table; set_stream_types, its streams retyped
in place, a piece at a time, with the section CRC made again).

The inputs: clips made byte by byte (key frames, pictures out of order,
PES packets without a time, adaptation fields, program map tables over
several packets and pieces, with pointer fields, other tables and
transport error bits) and broken ones (a length that is not 192 x n, lost
sync, no key frames, no program map table, a pointer field or a section
that runs past its packet), and, where ffmpeg with libx264 is installed,
clips encoded by bdmvkit itself (1080p and 1080i, AC-3, LPCM and DTS, 32
sound tracks, subtitles, a menu's and a pop-up menu's buttons).

Where Python stops with a traceback (an exception the driver does not
catch), the Rust command prints a stand-in; there only the traceback's last
line is compared. Help text and argparse's own errors differ between Python
versions: there only the exit status is compared. The synthetic cases need
cargo alone; the ffmpeg cases are skipped without ffmpeg (CI on Ubuntu
installs it and fails on any skip).
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CARGO = shutil.which("cargo")
PY = [sys.executable, str(ROOT / "tests" / "parity_cli.py")]
PYTHON_CLI = [sys.executable, "-m", "bdmvkit"]

BIN = None


def setUpModule():
    global BIN
    if not CARGO:
        return
    out = subprocess.run([CARGO, "build", "--release", "--manifest-path", str(ROOT / "rust" / "Cargo.toml"),
                          "--message-format=json-render-diagnostics"], capture_output=True, text=True)
    if out.returncode:
        raise RuntimeError("cargo build failed:\n" + out.stderr)
    for line in out.stdout.splitlines():
        msg = json.loads(line)
        if (msg.get("reason") == "compiler-artifact" and msg.get("executable")
                and msg["target"]["name"] == "bdmvkit"):
            BIN = msg["executable"]
    if not BIN:
        raise RuntimeError("cargo built no bdmvkit executable")


class Case:
    def __init__(self, argv, files=None, status_only=False, python=None):
        self.argv = argv
        self.files = dict(files or {})      # name -> bytes, or a path to copy
        self.status_only = status_only
        self.python = python                # the Python command, when not the driver


def snapshot(d):
    return {str(p.relative_to(d)): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}


def run(cmd, case, d):
    d.mkdir()
    for name, data in case.files.items():
        p = d / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, Path):
            shutil.copyfile(data, p)
        else:
            p.write_bytes(data)
    env = {k: v for k, v in os.environ.items() if k not in ("COLUMNS", "LINES")}
    env.update(PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    t = time.perf_counter()
    r = subprocess.run(cmd + case.argv, cwd=d, env=env, capture_output=True, stdin=subprocess.DEVNULL)
    return r, snapshot(d), time.perf_counter() - t


class Parity(unittest.TestCase):
    times = {"python": 0.0, "rust": 0.0}
    count = 0

    def compare(self, name, case):
        with tempfile.TemporaryDirectory(prefix="bdmvkit-parity-") as tmp:
            py, py_files, py_t = run(case.python or PY, case, Path(tmp) / "py")
            rs, rs_files, rs_t = run([BIN], case, Path(tmp) / "rs")
        Parity.times["python"] += py_t
        Parity.times["rust"] += rs_t
        Parity.count += 1
        self.assertEqual(rs.returncode, py.returncode, f"{name}: exit status\n{py.stderr!r}\n{rs.stderr!r}")
        if case.status_only:
            return
        self.assertEqual(rs.stdout, py.stdout, f"{name}: standard output")
        if py.stderr.startswith(b"Traceback (most recent call last):"):
            self.assertTrue(rs.stderr.startswith(b"Traceback (most recent call last):"), f"{name}: {rs.stderr!r}")
            self.assertEqual(rs.stderr.splitlines()[-1], py.stderr.splitlines()[-1], f"{name}: the exception")
        else:
            self.assertEqual(rs.stderr, py.stderr, f"{name}: standard error")
        self.assertEqual(sorted(rs_files), sorted(py_files), f"{name}: the files")
        for f in py_files:
            self.assertTrue(rs_files[f] == py_files[f], f"{name}: {f} differs")

    def run_cases(self, cases):
        n = 0
        for name, case in cases:
            with self.subTest(name):
                self.compare(name, case)
            n += 1
        return n

    @classmethod
    def tearDownClass(cls):
        print(f"\n(parity runs so far: {cls.count}; python {cls.times['python']:.1f} s, "
              f"rust {cls.times['rust']:.1f} s)", file=sys.stderr)


# -- clips made byte by byte (no tool needed) ---------------------------------------------

def crc32(data):
    from bdmvkit.igs import crc32 as crc
    return crc(data)


def packet(pid, payload=b"", pusi=False, adaptation=None, cc=0, sync=0x47, tei=False, arrival=0):
    """One 192-byte source packet: a 4-byte arrival time stamp, the TS
    header, an adaptation field (its bytes after the length) and the
    payload, stuffed to 188 bytes in the adaptation field."""
    room = 184 - len(payload)
    if adaptation is None and room > 0:
        adaptation = b""
    afc = (2 if adaptation is not None else 0) | (1 if payload else 0)
    head = bytes([sync, (0x80 if tei else 0) | (0x40 if pusi else 0) | pid >> 8, pid & 0xFF,
                  afc << 4 | cc & 15])
    body = b""
    if adaptation is not None:
        alen = 183 - len(payload)
        field = adaptation + b"\xff" * (alen - len(adaptation)) if alen > 0 else b""
        body = bytes([alen]) + field[:alen]
    tp = arrival.to_bytes(4, "big")
    out = tp + head + body + payload
    assert len(out) == 192, len(out)
    return out


def pes_pts(pts, marker=0x21):
    return bytes([marker | (pts >> 29 & 0x0E), pts >> 22 & 0xFF, (pts >> 14 & 0xFE) | 1,
                  pts >> 7 & 0xFF, (pts << 1 & 0xFE) | 1])


def picture(pts, key=False, pcr=True, with_pts=True, pid=0x1011, filler=120):
    """The first packet of a picture's PES packet; a key frame carries the
    random-access flag (and a PCR)."""
    flags = (0x40 if key else 0) | (0x10 if pcr else 0)
    adaptation = bytes([flags]) + (bytes(6) if pcr else b"")
    header = b"\0\0\1\xe0\0\0\x80" + (b"\x80\x05" + pes_pts(pts) if with_pts else b"\x00\x00")
    payload = header + b"\0\0\0\1\x09\x10" + bytes(filler)
    return packet(pid, payload[:183 - len(adaptation)], pusi=True, adaptation=adaptation)


def more(pid=0x1011, n=1):
    """Packets that go on with a PES packet (no unit start)."""
    return b"".join(packet(pid, bytes([0x55]) * 184, cc=k) for k in range(n))


def pmt_section(streams, table_id=2, pcr_pid=0x1011, program_info=b"", crc=True):
    """A PMT section of [(stream type, PID, ES info)]."""
    body = b"".join(bytes([t, 0xE0 | pid >> 8, pid & 0xFF, 0xF0 | len(info) >> 8, len(info) & 0xFF]) + info
                    for t, pid, info in streams)
    rest = bytes([0, 1, 0xC1, 0, 0, 0xE0 | pcr_pid >> 8, pcr_pid & 0xFF,
                  0xF0 | len(program_info) >> 8, len(program_info) & 0xFF]) + program_info + body
    length = len(rest) + 4
    head = bytes([table_id, 0xB0 | length >> 8, length & 0xFF])
    sec = head + rest
    return sec + (crc32(sec).to_bytes(4, "big") if crc else b"\xde\xad\xbe\xef")


def pmt_packets(section, pid=0x0100, pointer=0, before=b"", tei=False, adaptation=None):
    """A section over as many packets as it needs, the first with a pointer
    field (`pointer` bytes of `before`, the end of an earlier section)."""
    data = bytes([pointer]) + (before or bytes(pointer)) + section
    out, first = [], True
    while data or first:
        room = 184 - (2 + len(adaptation) if adaptation is not None and first else 0)
        piece, data = data[:room], data[room:]
        if len(piece) < room:
            piece += b"\xff" * (room - len(piece))
        out.append(packet(pid, piece, pusi=first, tei=tei, cc=len(out),
                          adaptation=adaptation if first else None))
        first = False
    return b"".join(out)


AUDIO = [(0x81, 0x1100, b""), (0x80, 0x1101, b"\x05\x04HDMV")]
STREAMS = [(0x1B, 0x1011, b"")] + AUDIO + [(0x90, 0x1200, b"")]


def clip(gops=3, per_gop=4, order=(0, 3, 1, 2), start=900, pmt=None, every=None):
    """A small clip: a PMT, then GOPs of pictures (key frame first, shown in
    `order` within the GOP), some spread over several packets, with a PMT
    again before every `every`-th GOP."""
    pmt = pmt_packets(pmt_section(STREAMS)) if pmt is None else pmt
    out = [pmt]
    for g in range(gops):
        if every and g and g % every == 0:
            out.append(pmt)
        for k in range(per_gop):
            pts = start + 3003 * (g * per_gop + order[k % len(order)])
            out.append(picture(pts, key=k == 0, pcr=k == 0))
            out.append(more(n=1 + (k + g) % 3))
            out.append(packet(0x1100, b"\0\0\1\xbd" + bytes(180), pusi=True))
    return b"".join(out)


def synthetic_fixtures(fx):
    base = clip()
    files = {
        "c.m2ts": base,
        "long.m2ts": clip(gops=40, every=7),
        "one.m2ts": clip(gops=1, per_gop=1),
        "empty.m2ts": b"",
        "odd.m2ts": base + b"x" * 100,
        "keysonly.m2ts": clip(gops=4, per_gop=1),
        "noptsfirst.m2ts": picture(500, key=False, with_pts=False) + base,
        "nokey.m2ts": b"".join(picture(900 + 3003 * k) for k in range(5)),
        "nopictures.m2ts": pmt_packets(pmt_section(STREAMS)) + more(n=5),
        "samepts.m2ts": picture(900, key=True) + picture(900) + picture(3903),
        "otherpid.m2ts": clip(gops=2).replace(b"\x47\x50\x11", b"\x47\x50\x12").replace(b"\x47\x10\x11", b"\x47\x10\x12"),
        "nopcr.m2ts": b"".join(picture(900 + 3003 * k, key=k % 2 == 0, pcr=False) for k in range(4)),
        "notpes.m2ts": packet(0x1011, b"\0\0\2" + bytes(170), pusi=True,
                              adaptation=b"\x40") + clip(gops=1),
        "fulladapt.m2ts": packet(0x1011, b"", pusi=True, adaptation=b"\x40" + bytes(182)) + clip(gops=1),
        "lateheader.m2ts": packet(0x1011, b"\0\0\1\xe0\0\0\x80\x80\x05" + pes_pts(77), pusi=True,
                                  adaptation=b"\x40" + bytes(160)) + clip(gops=1),
        "cutheader.m2ts": packet(0x1011, (b"\0\0\1\xe0\0\0\x80\x80\x05" + pes_pts(77))[:13], pusi=True,
                                 adaptation=b"\x40") + clip(gops=1),
        "bigpts.m2ts": clip(gops=2, start=(1 << 33) - 9000),
    }
    b = bytearray(base)
    b[192 * 6 + 4] = 0x46                                    # a picture's packet out of sync
    files["lostsync.m2ts"] = bytes(b)
    b = bytearray(base)
    b[192 * 7 + 4] = 0x46                                    # ... a packet that goes on with one
    files["lostsync_cont.m2ts"] = bytes(b)
    b = bytearray(clip(gops=530))
    b[192 * 8192 + 192 * 3 + 4] = 0x00                       # out of sync in the second piece read
    b[192 * 8192 + 192 * 3 + 5] |= 0x40
    files["lostsync_late.m2ts"] = bytes(b)
    files["lostsync_odd.m2ts"] = bytes(b) + b"y" * 191
    # program map tables
    many = [(0x1B, 0x1011, b"")] + [(0x81, 0x1100 + k, b"\x0a\x04eng\x00") for k in range(40)] + \
        [(0x90, 0x1200 + k, b"\x0a\x04jpn\x00") for k in range(8)]
    files["pmtlong.m2ts"] = clip(pmt=pmt_packets(pmt_section(many)), every=2)
    files["pmtpointer.m2ts"] = clip(pmt=pmt_packets(pmt_section(STREAMS), pointer=7, before=b"\xff" * 7))
    files["pmtadapt.m2ts"] = clip(pmt=pmt_packets(pmt_section(STREAMS), adaptation=b"\x00"))
    other = pmt_packets(pmt_section(STREAMS, table_id=3))
    files["pmtother.m2ts"] = clip(pmt=other + pmt_packets(pmt_section(STREAMS[:2])))
    files["pmttei.m2ts"] = clip(pmt=pmt_packets(pmt_section(STREAMS), tei=True), every=2)
    files["pmtbadcrc.m2ts"] = clip(pmt=pmt_packets(pmt_section(STREAMS, crc=False)))
    files["pmtdup.m2ts"] = clip(pmt=pmt_packets(pmt_section(STREAMS + [(0x82, 0x1100, b"")])))
    files["pmtinfo.m2ts"] = clip(pmt=pmt_packets(pmt_section(STREAMS, program_info=b"\x88\x04\x0f\xff\xfc\xfc")))
    files["nopmt.m2ts"] = b"".join(picture(900 + 3003 * k, key=True) for k in range(3))
    # (adaptation field to the end of the packet, and a payload flag)
    pointer_past = bytes(4) + b"\x47\x41\x00\x30" + bytes([183]) + bytes(183)
    files["pmtpointerpast.m2ts"] = pointer_past + base
    short = bytes([2, 0xB0, 0x05, 0, 1, 0xC1, 0, 0])
    files["pmtshort.m2ts"] = pmt_packets(short) + base
    files["pmtcut.m2ts"] = pmt_packets(pmt_section(many))[:192] + base       # its section never ends
    # a section begun again before its end: the first one is dropped
    long_pmt = pmt_packets(pmt_section(many))
    files["pmtrestart.m2ts"] = long_pmt[:192] + pmt_packets(pmt_section(STREAMS)) + base
    # a continuation before any start, and one with no payload
    files["pmtorphan.m2ts"] = long_pmt[192:384] + packet(0x0100, b"", adaptation=b"\x00" * 183) + base
    files["pmtunaligned.m2ts"] = b"\x47\x01\x00" + base[:-3]
    for name, data in files.items():
        (fx / name).write_bytes(data)
    return sorted(files)


def synthetic_cases(fx, names):
    p = lambda name: str(fx / name)                          # noqa: E731
    for name in names:
        yield f"scan {name}", Case(["scan", p(name)])
        yield f"pids {name}", Case(["pids", p(name)])
    yield "scan --video-pid 4114", Case(["scan", p("otherpid.m2ts"), "--video-pid", "4114"])
    yield "scan --video-pid=0x", Case(["scan", p("c.m2ts"), "--video-pid=4352"])
    yield "scan --video-pid 0", Case(["scan", p("c.m2ts"), "--video-pid", "0"])
    for what in ("scan", "pids"):
        yield f"{what}, missing", Case([what, p("nothing.m2ts")])
        yield f"{what}, a folder", Case([what, str(fx)])
        yield f"{what}, an empty path", Case([what, ""])
    # retyped in place: the clip is copied into each run's folder
    for name in names:
        yield f"retype {name}", Case(["retype", "x.m2ts", "4352", "130", "4608", "145"], {"x.m2ts": fx / name})
    for name in ("c.m2ts", "long.m2ts", "pmtlong.m2ts", "pmtpointer.m2ts", "pmttei.m2ts", "pmtrestart.m2ts"):
        src = {"x.m2ts": fx / name}
        for chunk in ("192", "384", "1000", "4", "0", "-1", "-500", "1920", str(192 * 3 + 5)):
            yield f"retype {name} --chunk {chunk}", Case(["retype", "x.m2ts", "4352", "134", f"--chunk={chunk}"], src)
        yield f"retype {name}, the types it has", Case(["retype", "x.m2ts", "4352", "129", "4353", "128"], src)
        yield f"retype {name}, a PID it lacks", Case(["retype", "x.m2ts", "8000", "2"], src)
        yield f"retype {name}, a PID twice", Case(["retype", "x.m2ts", "4352", "130", "4352", "133"], src)
        yield f"retype {name}, every stream", Case(["retype", "x.m2ts", "4113", "36", "4352", "131", "4353", "132",
                                                    "4608", "145", "4129", "145"], src)
        yield f"retype {name}, a type of 256", Case(["retype", "x.m2ts", "4353", "256"], src)
        yield f"retype {name}, a type below 0", Case(["retype", "x.m2ts", "4353", "-1"], src)
        yield f"retype {name}, one number", Case(["retype", "x.m2ts", "4352"], src)
    yield "retype, missing", Case(["retype", "nothing.m2ts", "4352", "130"])
    yield "retype, a folder", Case(["retype", "d", "4352", "130"], {"d/x": b""})
    # the command line
    for argv in (["contract"], ["contract", "--json"], ["--version"]):
        yield f"bdmvkit {' '.join(argv)}", Case(argv, python=PYTHON_CLI)
    yield "driver contract", Case(["contract", "--json"])
    for argv in ([], ["bogus"], ["contract", "x"], ["-h"], ["--help"], ["contract", "-h"]):
        yield f"bdmvkit {argv}", Case(argv, python=PYTHON_CLI, status_only=True)
    for argv in (["scan"], ["scan", "a", "b"], ["scan", "--bogus", "a"], ["scan", "a", "--video-pid"],
                 ["scan", "a", "--video-pid", "x"], ["pids"], ["pids", "a", "b"], ["retype"], ["retype", "a"],
                 ["retype", "a", "1", "x"], ["retype", "a", "1", "--chunk"], ["scan", "-h"], ["pids", "--help"],
                 ["retype", "-h"], ["retype", "a", "1", "-2"], ["scan", "--", "-a"]):
        yield f"argv {' '.join(argv)}", Case(argv, status_only=True)


@unittest.skipUnless(CARGO, "needs cargo (the Rust toolchain)")
class TestSynthetic(Parity):
    def test_cases(self):
        with tempfile.TemporaryDirectory(prefix="bdmvkit-parity-fx-") as tmp:
            fx = Path(tmp)
            names = synthetic_fixtures(fx)
            n = self.run_cases(synthetic_cases(fx, names))
        self.assertGreater(n, 200)


# -- clips encoded by bdmvkit (ffmpeg with libx264) -----------------------------------------

def x264():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        return False
    out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return "libx264" in out


ENCODE_OK = x264()


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", *args], check=True)


def source(path, seconds, rate="24000/1001", tone=True, size="640x360"):
    args = ["-f", "lavfi", "-i", f"testsrc2=size={size}:rate={rate}:duration={seconds}"]
    if tone:
        args += ["-f", "lavfi", "-i", f"sine=d={seconds}:r=48000", "-shortest"]
    ffmpeg(*args, str(path))
    return str(path)


def ffmpeg_fixtures(fx):
    from bdmvkit import igs, pgs
    from bdmvkit.encode import AudioTrack, add_ig_stream, encode_clip, encode_menu

    def enc(name, seconds=3, rate="24000/1001", fps=(24000, 1001), tone=True, **kw):
        src = source(fx / f"{name}.mp4", seconds, rate, tone)
        encode_clip(src, str(fx / f"{name}.m2ts"), fps=fps, fast=True, **kw)
        os.remove(src)

    enc("p24", 4, chapters=[0, 1, 2.5])
    enc("i25", 3, "25", (25, 1), chapters=[0, 1.2])
    enc("i30", 3, "30000/1001", (30000, 1001))
    enc("lpcm", 2, audio="lpcm")
    enc("silent", 2, tone=False)
    enc("rate", 3, bitrate=4_000_000)
    enc("tracks32", 1, audio=[AudioTrack() for _ in range(32)])
    dts = str(fx / "sound.dts")
    ffmpeg("-f", "lavfi", "-i", "sine=d=2:r=48000", "-ac", "6", "-c:a", "dca", "-strict", "-2", dts)
    enc("dts", 2, tone=False, audio=[AudioTrack(dts, "copy", 6), AudioTrack(None, "ac3", 2)])
    W, H = 1920, 1080
    rgba = bytearray(W * H * 4)
    for y in range(900, 960):
        rgba[4 * (y * W + 800):4 * (y * W + 1120)] = bytes([255, 255, 255, 255]) * 320
    sup = str(fx / "sub.sup")
    pgs.write_sup(sup, [(0.5, 1.5, pgs.indexed(bytes(rgba), W, H), pgs.palette("#FFFFFF", "#000000"))], (W, H))
    enc("subs", 2, sups=[sup, sup])
    # a menu clip and a pop-up menu, with their IG streams
    box = bytes([200, 40, 40, 255]) * (100 * 40)
    buttons = [igs.Button("a", 100, 100, 100, 40, box), igs.Button("b", 100, 300, 100, 40, box)]
    menu_sup = str(fx / "menu.sup")
    with open(menu_sup, "wb") as f:
        f.write(igs.ig_stream(buttons, 1))
    bg = str(fx / "bg.png")
    ffmpeg("-f", "lavfi", "-i", "color=c=navy:s=320x180", "-frames:v", "1", bg)
    encode_menu(bg, menu_sup, str(fx / "menu.m2ts"), seconds=1.0, fast=True)
    with open(menu_sup, "wb") as f:
        f.write(igs.ig_stream(buttons, 1, popup=True))
    add_ig_stream(str(fx / "p24.m2ts"), menu_sup, str(fx / "popup.m2ts"))
    for name in ("sound.dts", "sub.sup", "menu.sup", "bg.png"):
        os.remove(fx / name)
    return sorted(p.name for p in fx.glob("*.m2ts"))


def ffmpeg_cases(fx, names):
    p = lambda name: str(fx / name)                          # noqa: E731
    for name in names:
        yield f"scan {name}", Case(["scan", p(name)])
        yield f"pids {name}", Case(["pids", p(name)])
        yield f"scan {name}, the sound's PID", Case(["scan", p(name), "--video-pid", "4352"])
    for name in ("dts.m2ts", "tracks32.m2ts", "menu.m2ts", "popup.m2ts", "subs.m2ts"):
        src = {"x.m2ts": fx / name}
        yield f"retype {name}", Case(["retype", "x.m2ts", "4352", "134", "4608", "145", "5120", "144"], src)
        yield f"retype {name} --chunk 1344", Case(["retype", "x.m2ts", "4352", "133", "--chunk", "1344"], src)
        yield f"retype {name}, unchanged", Case(["retype", "x.m2ts", "4096", "1"], src)
    src = {"x.m2ts": fx / "tracks32.m2ts"}
    yield "retype tracks32.m2ts, the last track", Case(["retype", "x.m2ts", str(0x1100 + 31), "130", "--chunk=4000"], src)


@unittest.skipUnless(CARGO and ENCODE_OK, "needs cargo and ffmpeg with libx264")
class TestFfmpeg(Parity):
    def test_cases(self):
        with tempfile.TemporaryDirectory(prefix="bdmvkit-parity-ff-") as tmp:
            fx = Path(tmp)
            names = ffmpeg_fixtures(fx)
            n = self.run_cases(ffmpeg_cases(fx, names))
        self.assertGreater(n, 40)


if __name__ == "__main__":
    unittest.main()
