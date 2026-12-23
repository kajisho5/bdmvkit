"""The Rust implementation (rust/) against the Python one, byte for byte.

The test builds the Rust command with cargo, then runs it and the Python
driver (tests/parity_cli.py, which calls bdmvkit's own functions) on the
same command lines, each in its own empty folder, and compares everything
they give back: the exit status, standard output and standard error as
bytes, and every file written or changed (a clip retyped in place, a
disc's BDMV folder).
`contract` and `--version` are compared with `python -m bdmvkit` itself.

What is ported, and so compared: reading a BDAV transport stream back
(bdmvkit.m2ts: scan_m2ts, the key frames and the span of the pictures;
stream_pids, the program map table; set_stream_types, its streams retyped
in place, a piece at a time, with the section CRC made again) and the
navigation of a disc (bdmvkit.nav.write_program, with bdmvkit.program,
clip, playlist, hdmv, uops and formats: clip information, playlists,
index.bdmv and MovieObject.bdmv, from a program given as JSON), PGS
subtitles (bdmvkit.pgs: a track from cues, a track read back, and a track
moved in time), the IG streams of menus (bdmvkit.igs.ig_stream), and clips
that are used as they are (clip.read_clpi, cut.cut_clip, Title.ready).

The inputs: clips made byte by byte (key frames, pictures out of order,
PES packets without a time, adaptation fields, program map tables over
several packets and pieces, with pointer fields, other tables and
transport error bits) and broken ones (a length that is not 192 x n, lost
sync, no key frames, no program map table, a pointer field or a section
that runs past its packet), and, where ffmpeg with libx264 is installed,
clips encoded by bdmvkit itself (1080p and 1080i, AC-3, LPCM and DTS, 32
sound tracks, subtitles, a menu's and a pop-up menu's buttons); programs
over those clips (titles, chapters, playlists, menus, pop-up menus,
transitions) and the refusals of their checks; subtitle cues and menus'
buttons (RGBA frames drawn here, and by ffmpeg), tracks broken at every
kind of segment, and a track ffmpeg read back out of a clip.

Where Python stops with a traceback (an exception the driver does not
catch), the Rust command prints a stand-in; there only the traceback's last
line is compared (Python 3.11's words for a struct range error taken for
the newer ones, OLDER_WORDS). Help text and argparse's own errors differ between Python
versions: there only the exit status is compared. The synthetic cases need
cargo alone; the ffmpeg cases are skipped without ffmpeg (CI on Ubuntu
installs it and fails on any skip).
"""

import json
import os
import re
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


# Python 3.11 words some struct range errors differently from 3.12 and later,
# whose words the Rust stand-in prints: "argument out of range" for a
# negative number in any unsigned format, "ubyte format" for 'B'.
OLDER_WORDS = {b"struct.error: argument out of range":
               re.compile(rb"struct\.error: '[BHI]' format requires 0 <= number <= \d+"),
               b"struct.error: ubyte format requires 0 <= number <= 255":
               re.compile(rb"struct\.error: 'B' format requires 0 <= number <= 255")}


def same_exception(rust, python):
    """The last line of a traceback, Rust's stand-in against Python's."""
    older = OLDER_WORDS.get(python)
    return rust == python or (older is not None and older.fullmatch(rust) is not None)


class Case:
    def __init__(self, argv, files=None, status_only=False, python=None, path=None, unread=()):
        self.argv = argv
        self.files = dict(files or {})      # name -> bytes, or a path to copy
        self.status_only = status_only
        self.python = python                # the Python command, when not the driver
        self.path = path                    # PATH for the run (the ffmpeg wrappers), its folder named <cwd> in
                                            # standard output and error
        self.unread = set(unread)           # files compared by name only (x264 at an average bit rate
                                            # is not the same twice: its arguments are, in tools.log)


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
    if case.path is not None:
        env["PATH"] = case.path
    t = time.perf_counter()
    r = subprocess.run(cmd + case.argv, cwd=d, env=env, capture_output=True, stdin=subprocess.DEVNULL)
    if case.path is not None:
        here = str(d).encode()
        r.stdout, r.stderr = r.stdout.replace(here, b"<cwd>"), r.stderr.replace(here, b"<cwd>")
        # (ffmpeg's messages name the address of what logs them: "[mpegts @ 0x55e54e2b4c00]")
        r.stderr = re.sub(rb"@ 0x[0-9a-f]+\]", b"@ 0x?]", r.stderr)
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
            last = (rs.stderr.splitlines()[-1], py.stderr.splitlines()[-1])
            self.assertTrue(same_exception(*last), f"{name}: the exception: {last[0]!r} != {last[1]!r}")
        else:
            self.assertEqual(rs.stderr, py.stderr, f"{name}: standard error")
        self.assertEqual(sorted(rs_files), sorted(py_files), f"{name}: the files")
        for f in set(py_files) - case.unread:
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
        # the last picture ending just before the 33-bit clock wraps, and on it
        "nearwrap.m2ts": clip(gops=1, start=(1 << 33) - 4 * 3003 - 1),
        "atwrap.m2ts": clip(gops=1, start=(1 << 33) - 4 * 3003),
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
    dts = [(0x1B, 0x1011, b""), (0x82, 0x1100, b""), (0x85, 0x1101, b""), (0x81, 0x1102, b"")]
    files["dts.m2ts"] = clip(gops=8, pmt=pmt_packets(pmt_section(dts)), every=3)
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
                 ["retype", "-h"], ["retype", "a", "1", "-2"], ["scan", "--", "-a"], ["program"], ["program", "a"],
                 ["program", "a", "b", "c"], ["program", "a", "b", "--move=1"], ["program", "-h"],
                 ["program", "--move", "a", "b", "--bogus"]):
        yield f"argv {' '.join(argv)}", Case(argv, status_only=True)


AC3, LPCM, DTS, DTSHD, DTSHD_MA = 0x81, 0x80, 0x82, 0x85, 0x86


def prog(clips, titles, length=None, **spec):
    """A `program` case: the Program as spec.json, its clips copied into the
    run's folder, written into out/. length: x.m2ts is a small clip with so
    many packets at its end."""
    files = {name: path for name, path in clips.items()}
    if length is not None:
        files["x.m2ts"] = clip(gops=1) + more(n=length)
    files["spec.json"] = json.dumps({"titles": titles, **spec}).encode()
    return Case(["program", "spec.json", "out"], files)


def T(tid, clip="a.m2ts", **kw):
    return {"id": tid, "clip": clip, **kw}


def B(bid, action=None, **kw):
    return {"id": bid, "action": action, **kw}


def program_cases(fx, clips=None, chapters=(0, 1.0, 2.5, 4.0)):
    """write_program over a disc of every kind of thing, and its refusals.
    clips: {name in the run's folder: source path} for a.m2ts (a long
    clip), b.m2ts, m.m2ts (a menu's), n.m2ts, t.m2ts (a transition) and
    d.m2ts (DTS tracks 0x82 and 0x85, then AC-3)."""
    clips = clips or {"a.m2ts": fx / "long.m2ts", "b.m2ts": fx / "c.m2ts", "m.m2ts": fx / "one.m2ts",
                      "n.m2ts": fx / "keysonly.m2ts", "t.m2ts": fx / "c.m2ts", "d.m2ts": fx / "dts.m2ts"}
    ac3 = {"coding": AC3, "lang": "eng"}
    a = T("1", chapters=list(chapters), audio=[ac3, {"coding": LPCM, "lang": "jpn", "channels": 6}],
          subtitles=[{"lang": "eng"}, {"lang": "jpn", "default": True}], end="menu:main")
    b = T("2", "b.m2ts", audio=[ac3], end="title:1", prohibit=["next", "fast_forward", "menu"])
    menu = {"id": "main", "clip": "m.m2ts", "buttons": [B("play", "title:1"), B("two", "title:2"),
                                                          B("c3", "chapter:1:3"), B("pl", "playlist:p"),
                                                          B("all", "playall"), B("ja", "title:1", audio=2, subtitle=0),
                                                          B("sub", "subtitle:2"), B("off", "subtitle:off"),
                                                          B("aud", "audio:2"), B("other", "menu:extra:back"),
                                                          B("stop", "stop"), B("last", "lastmenu")]}
    extra = {"id": "extra", "clip": "n.m2ts", "buttons": [B("back", "menu:main"), B("res", "resume"),
                                                          B("x", "title:2", override="menu:extra")],
             "default": "res", "loop": 3, "end": "menu:main", "still_time": 4, "prohibit": ["title"]}
    pl = {"id": "p", "items": [{"title": "2"}, {"title": "1", "first": 2, "last": 3}], "end": "lastmenu"}
    full = dict(titles=[a, b], menus=[menu, extra], playlists=[pl])
    yield "program, one title", prog(clips, [T("1")])
    yield "program, one title, moved", Case(["program", "spec.json", "out", "--move"], prog(clips, [T("1")]).files)
    yield "program, two titles", prog(clips, [{**a, "end": None}, {**b, "end": None}])
    yield "program, a disc of everything", prog(clips, **full)
    yield "program, a disc of everything, moved", Case(["program", "spec.json", "out", "--move"],
                                                       prog(clips, **full).files)
    for order in ("random", "shuffle"):
        yield f"program, a {order} playlist", prog(clips, [a, b], menus=[menu, extra],
                                                   playlists=[{**pl, "order": order}, {"id": "q", "items": [
                                                       {"title": "1"}, {"title": "2"}, {"title": "1", "first": 3}],
                                                       "order": order}])
    yield "program, first play and Top Menu", prog(clips, [a, b], menus=[menu, extra], playlists=[pl],
                                                   first_play="title:2", title_key="menu:extra:x")
    yield "program, first play a chapter", prog(clips, [{**a, "end": "title:2"}, b], first_play="chapter:1:2",
                                                 title_key="playall")
    yield "program, a default sound track", prog(clips, [{**a, "audio": [ac3, {"coding": LPCM, "default": True}],
                                                          "end": None}, b])
    yield "program, a forced track", prog(clips, [{**a, "subtitles": [{"lang": "eng"}, {"lang": "jpn", "forced": True}],
                                                   "end": None}])
    yield "program, a forced track and a default", prog(clips, [{**a, "subtitles": [
        {"lang": "eng", "default": True}, {"lang": "jpn", "forced": True}], "end": None}])
    yield "program, stream links and forced", prog(clips, [{**a, "subtitles": [{"lang": "eng", "forced": True}]}, b],
                                                   menus=[menu, extra], playlists=[pl])
    yield "program, a menu with motion", prog(clips, [a, b], menus=[{**menu, "still": False, "loop_point": 0.2},
                                                                     extra], playlists=[pl])
    yield "program, a menu with music, looped", prog(clips, [a, b], menus=[
        {**menu, "music": True, "still": False, "loop": 2, "loop_point": 1, "end": "title:2"}, extra],
        playlists=[pl])
    yield "program, a still menu with a loop", prog(clips, [a, b], menus=[{**menu, "loop": 0, "end": "stop",
                                                                            "still_time": 0}, extra], playlists=[pl])
    yield "program, a menu at a frame rate", prog(clips, [a, b], menus=[{**menu, "fps": [25, 1]}, extra],
                                                  playlists=[pl])
    tr = {"id": "tm", "clip": "m.m2ts", "buttons": [B("p", "title:1", transition="wipe"),
                                                    B("q", "title:2", transition="wipe", override="title:1"),
                                                    B("r", "title:1", transition="wipe"),
                                                    B("s", "menu:tm:p", transition="fade", audio=1, subtitle=2)]}
    yield "program, link transitions", prog(clips, [a, b], menus=[menu, extra, tr], playlists=[pl],
                                            transitions={"wipe": "t.m2ts", "fade": "b.m2ts"})
    yield "program, a transition named as a title", prog(clips, [a, b], menus=[menu, extra, tr],
                                                             playlists=[pl], transitions={
                                                                 "wipe": "t.m2ts", "fade": "b.m2ts", "1": "t.m2ts"})
    pop = [B("scenes", "menu:main"), B("ja", "audio:2"), B("c2", "chapter:1:2", override="title:2")]
    yield "program, a pop-up menu", prog(clips, [{**a, "popup": True, "popup_buttons": pop}, b], menus=[menu, extra],
                                         playlists=[pl])
    yield "program, a pop-up menu without menus", prog(clips, [{**a, "popup": True, "popup_buttons": [B("t", "title:2")],
                                                                "end": "lastmenu"}, b])
    yield "program, a slideshow", prog(clips, [{**a, "hold": True, "end": None}, b],
                                       playlists=[{"id": "s", "items": [{"title": "1", "first": 2}, {"title": "2"},
                                                                        {"title": "1", "first": 1, "last": 2}]}])
    yield "program, a slideshow in play all", prog(clips, [{**a, "hold": True, "end": "playall"}, {**b, "hold": True}])
    yield "program, 720p", prog(clips, [{**a, "end": None}, {**b, "fps": [25, 1]}], video="720", menus=[menu, extra], playlists=[pl],
                                fps=[30000, 1001])
    yield "program, 720p at 23.976", prog(clips, [T("1")], video="720")
    yield "program, 1080i", prog(clips, [T("1", fps=[25, 1]), T("2", "b.m2ts", fps=[30000, 1001])])
    yield "program, fps as floats", prog(clips, [T("1", fps=[24000.0, 1001])])
    yield "program, DTS-HD declared", prog(clips, [T("1", "d.m2ts", audio=[{"coding": DTSHD_MA, "channels": 8},
                                                                           {"coding": DTSHD, "rate": 96000},
                                                                           {"coding": AC3}])])
    yield "program, DTS-HD declared, moved", Case(["program", "spec.json", "out", "--move"], prog(
        clips, [T("1", "d.m2ts", audio=[{"coding": DTSHD_MA}, {"coding": DTS}])]).files)
    yield "program, DTS as declared", prog(clips, [T("1", "d.m2ts", audio=[{"coding": DTS}, {"coding": DTSHD}])])
    # multi-angle titles: the angles' clips after all the others, and the
    # angle block in every playlist that plays them
    more = {**clips, "a2.m2ts": clips["a.m2ts"], "a3.m2ts": clips["a.m2ts"], "d2.m2ts": clips["d.m2ts"]}
    yield "program, a title with angles", prog(more, [{**a, "angles": ["a2.m2ts", "a3.m2ts"], "end": None}])
    yield "program, angles with menus and playlists", prog(more, [{**a, "angles": ["a2.m2ts"]},
                                                                   {**b, "angles": ["b.m2ts"]}],
                                                           menus=[menu, extra, tr], playlists=[pl, {**pl, "id": "q",
                                                                                                     "order": "shuffle"}],
                                                           transitions={"wipe": "t.m2ts", "fade": "b.m2ts"})
    yield "program, angles, moved", Case(["program", "spec.json", "out", "--move"], prog(
        more, [{**a, "angles": ["a2.m2ts", "a.m2ts", "a3.m2ts"]}, {**b, "angles": ["b.m2ts"], "end": "playall"}],
        menus=[menu, extra], playlists=[pl]).files)
    yield "program, a slideshow with angles", prog(more, [{**a, "hold": True, "angles": ["a2.m2ts"], "end": None}],
                                                   playlists=[{"id": "s", "items": [{"title": "1", "first": 2}]}])
    yield "program, angles of DTS retyped", prog(more, [T("1", "d.m2ts", audio=[{"coding": DTSHD_MA},
                                                                                {"coding": DTSHD}, {"coding": AC3}],
                                                          angles=["d2.m2ts"])])
    yield "program, angles of DTS retyped, moved", Case(["program", "spec.json", "out", "--move"], prog(
        more, [T("1", "d.m2ts", audio=[{"coding": DTSHD}], angles=["d2.m2ts", "d.m2ts"])]).files)
    yield "program, 255 angles", prog(more, [T("1", "b.m2ts", angles=["b.m2ts"] * 254, chapters=[0])])
    # tails: a clip after the title where a menu or a stop follows, its clip
    # after the angles', one for the titles that share it
    more = {**more, "z.m2ts": clips["b.m2ts"], "y.m2ts": clips["t.m2ts"]}
    end = {"tail": "z.m2ts"}
    yield "program, a tail", prog(more, [T("1", **end), T("2", "b.m2ts", end="stop", prohibit=["next"], **end)])
    yield "program, a tail, moved", Case(["program", "spec.json", "out", "--move"], prog(more, [
        T("1", **end), T("2", "b.m2ts", end="title:1", tail="y.m2ts")]).files)
    yield "program, tails in a disc of everything", prog(more, [
        {**a, **end, "angles": ["a2.m2ts"]}, {**b, **end, "end": "lastmenu"}], menus=[menu, extra, tr],
        playlists=[pl, {"id": "q", "items": [{"title": "1"}, {"title": "2"}], "end": "menu:main"},
                   {"id": "cut", "items": [{"title": "1", "last": 2}]},
                   {"id": "whole", "items": [{"title": "1", "first": 2, "last": 4}], "end": "stop"},
                   {"id": "on", "items": [{"title": "2"}], "end": "title:1"},
                   {"id": "any", "items": [{"title": "1"}, {"title": "2"}], "order": "shuffle"}],
        transitions={"wipe": "t.m2ts", "fade": "b.m2ts"})
    yield "program, a tail played by a playlist alone", prog(more, [
        {**a, "end": "title:2", **end}, {**b, "end": "title:1", **end}],
        playlists=[{"id": "p", "items": [{"title": "2"}, {"title": "1", "last": 4}]}])
    yield "program, a tail played by play all alone", prog(more, [
        {**a, "end": "title:2", **end}, T("2", "b.m2ts", **end), T("3", "b.m2ts", end="playall", **end)])
    yield "program, a tail's own sound tracks", prog(more, [
        T("1", audio=[{"coding": LPCM, "lang": "eng"}], tail="d.m2ts", tail_audio=[{"coding": DTSHD, "lang": "eng"}]),
        T("2", audio=[ac3], tail="d.m2ts", tail_audio=[{"coding": DTS, "lang": "jpn"}]), T("3", tail="d.m2ts")])
    yield "program, a tail's own sound tracks, moved", Case(["program", "spec.json", "out", "--move"], prog(more, [
        T("1", audio=[ac3], tail="d.m2ts", tail_audio=[{"coding": DTSHD}]),
        T("2", audio=[ac3], tail="d.m2ts", tail_audio=[{"coding": DTS}])]).files)
    yield "program, a tail with fewer sound tracks", prog(more, [T("1", audio=[ac3, ac3], tail_audio=[ac3], **end)])
    yield "program, a tail of another sound", prog(more, [T("1", audio=[ac3, ac3], **end)])
    yield "program, no tail", prog(more, [T("1", tail=""), T("2", tail=None, tail_audio=[ac3])])
    yield "program, a tail that is a title", prog(more, [T("1", tail="b.m2ts"), T("2", "b.m2ts", tail="b.m2ts")])
    yield "program, a slideshow with a tail", prog(more, [{**a, "hold": True, **end, "end": None}, {**b, **end}],
                                                   playlists=[{"id": "p", "items": [{"title": "2"}, {"title": "1"}]}])
    yield "program, a tail missing", prog(more, [T("1", tail="nothing.m2ts")])
    yield "program, tails at two frame rates", prog(more, [T("1", **end), T("2", fps=[30000, 1001], **end)])
    yield "program, a tail at no frame rate", prog(more, [T("1", fps=[31, 1], **end)])
    # a clip of every length: filled to whole aligned units (32 packets)
    for n in range(33):
        yield f"program, a clip of {n} packets more", prog({}, [T("1", "x.m2ts", chapters=[0])], length=n)
    yield "program, LPCM at 192 kHz", prog(clips, [T("1", audio=[ac3, {"coding": LPCM, "rate": 192000}])])
    yield "program, more tracks declared than the clip has", prog(clips, [T("1", "b.m2ts", audio=[
        ac3, {"coding": LPCM}] + [ac3] * 3)])
    yield "program, the same clip twice", prog(clips, [T("1"), T("2"), T("3", "b.m2ts", chapters=[0, 0.1, 0.2, 0.3])])
    yield "program, the same clip twice, moved", Case(["program", "spec.json", "out", "--move"],
                                                      prog(clips, [T("1"), T("2")]).files)
    yield "program, chapters in any order", prog(clips, [T("1", chapters=[3, 0.5, -1, 0.0, 1, 1.0001, 99, 2.5])])
    yield "program, chapters as ints", prog(clips, [T("1", chapters=[0, 1, 2, 3, 4, 5])])
    yield "program, no chapters", prog(clips, [T("1", chapters=[])])
    yield "program, a chapter of infinity", prog(clips, [T("1", chapters=[1e400])])
    yield "program, a loop point of infinity", prog(clips, [a, b], menus=[{**menu, "loop_point": 1e400}, extra],
                                                    playlists=[pl])
    yield "program, a still time too long", prog(clips, [a, b], menus=[menu, {**extra, "still_time": 70000}],
                                                 playlists=[pl])
    yield "program, a loop count below 0", prog(clips, [a, b], menus=[menu, {**extra, "loop": -1}], playlists=[pl])
    yield "program, 30 titles", prog(clips, [T(str(k), "b.m2ts", end=f"title:{k + 1}" if k < 30 else "playall")
                                             for k in range(1, 31)])
    yield "program, a playlist of every range", prog(clips, [{**a, "end": None}, b], playlists=[{"id": "r", "items": [
        {"title": "1", "first": 2, "last": 2}, {"title": "1", "first": 3, "last": 4}, {"title": "1", "first": 4},
        {"title": "1", "first": 1, "last": 1}, {"title": "2", "last": 1}, {"title": "2", "first": 1, "last": None}]}])
    for name, item in (("past the chapters", {"title": "2", "first": 5}),
                       ("ending past the chapters", {"title": "1", "first": 3, "last": 99}),
                       ("from chapter 0", {"title": "1", "first": 0}),
                       ("from chapter -1", {"title": "1", "first": -1, "last": -1}),
                       ("ending at chapter 0", {"title": "2", "last": 0}),
                       ("ending before it starts", {"title": "1", "first": 3, "last": 2})):
        yield f"program, a playlist item {name}", prog(clips, [{**a, "end": None}, b], playlists=[
            {"id": "r", "items": [{"title": "1"}, item]}])
    yield "program, a slideshow item past the chapters", prog(clips, [{**a, "hold": True, "end": None}], playlists=[
        {"id": "s", "items": [{"title": "1", "first": 2, "last": 9}]}])
    yield "program, an override in a pop-up and a menu", prog(clips, [{**a, "popup": True, "popup_buttons": [
        B("x", "title:2", override="stop")]}, b], menus=[menu, extra], playlists=[pl])
    yield "program, empty ids", prog(clips, [T(""), T("2", "b.m2ts", end="title:")])
    yield "program, an empty title's chapter", prog(clips, [T(""), T("2", "b.m2ts", end="chapter::1")])
    yield "program, an empty title's chapters", prog(clips, [T("", chapters=list(chapters), end="chapter::3"),
                                                             T("2", "b.m2ts", end="chapter::1")],
                                                     menus=[{"id": "", "clip": "m.m2ts", "buttons": [
                                                         B("a", "chapter::2"), B("b", "title:"), B("c", "menu:")]}],
                                                     playlists=[{"id": "", "items": [{"title": ""}]}],
                                                     first_play="playlist:")
    yield "program, a chapter of NaN", prog(clips, [T("1", chapters=[0, float("nan")])])
    yield "program, a chapter of minus infinity", prog(clips, [T("1", chapters=[0, -1e400])])
    yield "program, a loop point of NaN", prog(clips, [a, b], menus=[{**menu, "loop_point": float("nan")}, extra],
                                               playlists=[pl])
    yield "program, a still time of 65535", prog(clips, [a, b], menus=[menu, {**extra, "still_time": 65535}],
                                                 playlists=[pl])
    yield "program, a still time below 0", prog(clips, [a, b], menus=[menu, {**extra, "still_time": -1}],
                                                playlists=[pl])
    yield "program, a loop count of 2^32 - 1", prog(clips, [a, b], menus=[menu, {**extra, "loop": (1 << 32) - 1}],
                                                    playlists=[pl])
    yield "program, a loop count of 2^32", prog(clips, [a, b], menus=[menu, {**extra, "loop": 1 << 32}],
                                                playlists=[pl])
    yield "program, a language in capitals", prog(clips, [T("1", audio=[{"coding": AC3, "lang": "ENG"}],
                                                            subtitles=[{"lang": "Jpn"}])])
    yield "program, a language with a digit", prog(clips, [T("1", subtitles=[{"lang": "en1"}])])
    yield "program, an empty language", prog(clips, [T("1", audio=[{"coding": AC3, "lang": ""}])])
    yield "program, a menu default of nothing", prog(clips, [a, b], menus=[{**menu, "default": ""}, extra],
                                                     playlists=[pl])
    yield "program, a menu default not a button, opened on one", prog(
        clips, [a, b], menus=[menu, {**extra, "default": "zz"}], playlists=[pl])
    yield "program, a clip near the clock's wrap", prog({**clips, "w.m2ts": fx / "nearwrap.m2ts"}, [T("1", "w.m2ts")])
    yield "program, a clip on the clock's wrap", prog({**clips, "w.m2ts": fx / "atwrap.m2ts"}, [T("1", "w.m2ts")])
    yield "program, a clip whose times wrap", prog({**clips, "w.m2ts": fx / "bigpts.m2ts"}, [T("1", "w.m2ts")])
    for name, spec_ in (("a title and a menu", dict(titles=[T("1", "m.m2ts")], menus=[
                             {"id": "x", "clip": "m.m2ts", "buttons": [B("p", "title:1")]}])),
                        ("three titles", dict(titles=[T("1"), T("2", "b.m2ts"), T("3"), T("4")])),
                        ("a title and a transition", dict(titles=[T("1"), T("2", "t.m2ts")], menus=[tr],
                                                           transitions={"wipe": "t.m2ts", "fade": "a.m2ts"}))):
        yield f"program, the same clip in {name}, moved", Case(["program", "spec.json", "out", "--move"],
                                                               prog(clips, **spec_).files)
    yield "program, a clip in place used twice, moved", Case(["program", "spec.json", "o", "--move"], {
        "spec.json": json.dumps({"titles": [T("1", "o/BDMV/STREAM/00001.m2ts"),
                                            T("2", "o/BDMV/STREAM/00001.m2ts")]}).encode(),
        "o/BDMV/STREAM/00001.m2ts": clips["a.m2ts"]})
    at = [f"o/BDMV/STREAM/{k:05d}.m2ts" for k in range(1, 5)]
    disc_clips = {at[0]: clips["a.m2ts"], at[1]: clips["b.m2ts"]}
    for name, spec in (
            ("two titles", {"titles": [T("1", at[1]), T("2", at[0])]}),
            ("a title and an angle", {"titles": [T("1", at[1], angles=[f"./{at[0]}"])]}),
            ("a tail", {"titles": [T("1", at[1], tail=at[0])]}),
            ("a menu", {"titles": [T("1", at[1])], "menus": [{**menu, "clip": at[0], "buttons": [B("p", "title:1")]}]}),
            ("no clip there", {"titles": [T("1", at[1]), T("2", at[3]), T("3", at[2])]}),
            ("read before", {"titles": [T("1", at[1]), T("2", at[1])]}),
            ("another number", {"titles": [T("1", at[0]), T("2", at[0]), T("3", at[1])]})):
        for argv in ([], ["--move"]):
            yield f"program, over the disc's own clips: {name} {argv}", Case(
                ["program", "spec.json", "o", *argv], {"spec.json": json.dumps(spec).encode(), **disc_clips})
    yield "program, a language not of three letters", prog(clips, [T("1", audio=[{"coding": AC3, "lang": "en"}],
                                                                     subtitles=[{"lang": "jpnx"}])])
    yield "program, a language not ASCII", prog(clips, [T("1", subtitles=[{"lang": "j\u00e9n"}])])
    yield "program, a language of two non-ASCII", prog(clips, [T("1", audio=[{"coding": AC3, "lang": "\u65e5\u672c"}])])
    yield "program, a menu default not a button", prog(clips, [a, b], menus=[{**menu, "default": "nothing"}, extra],
                                                       playlists=[pl])
    # refusals
    for name, spec in (
            ("no titles", dict(titles=[])),
            ("two titles of one id", dict(titles=[T("1"), T("1")])),
            ("two menus of one id", dict(titles=[a, b], menus=[menu, {**extra, "id": "main"}], playlists=[pl])),
            ("two playlists of one id", dict(titles=[T("1")], playlists=[{"id": "p", "items": [{"title": "1"}]}] * 2)),
            ("an end to nowhere", dict(titles=[T("1", end="title:9")])),
            ("a chapter 0", dict(titles=[T("1", end="chapter:1:0")])),
            ("a chapter past the title's", dict(titles=[T("1", end="chapter:1:9")])),
            ("a chapter that is no number", dict(titles=[T("1", end="chapter:1:x")])),
            ("a sound track that is no number", dict(titles=[T("1", end="audio:x")])),
            ("an action of no kind", dict(titles=[T("1", end="bogus:1")])),
            ("a menu's button not there", dict(titles=[a, b], menus=[{**menu, "buttons": [B("p", "menu:main:zz")]}])),
            ("a playlist of nothing", dict(titles=[T("1")], playlists=[{"id": "e", "items": []}])),
            ("a playlist of another order", dict(titles=[T("1")], playlists=[{"id": "e", "items": [{"title": "1"}],
                                                                               "order": "backwards"}])),
            ("a playlist of a title not there", dict(titles=[T("1")], playlists=[{"id": "e", "items": [{"title": "9"}]}])),
            ("33 sound tracks", dict(titles=[T("1", audio=[ac3] * 33)])),
            ("AC-3 at 96 kHz", dict(titles=[T("1", audio=[ac3, {"coding": AC3, "rate": 96000}])])),
            ("LPCM at 44.1 kHz", dict(titles=[T("1", audio=[{"coding": LPCM, "rate": 44100}])])),
            ("an unknown key", dict(titles=[T("1", prohibit=["next", "eject"])])),
            ("an unknown key in a menu", dict(titles=[a, b], menus=[{**menu, "prohibit": ["play"]}, extra],
                                               playlists=[pl])),
            ("a transition not there", dict(titles=[a, b], menus=[menu, extra, {**tr, "buttons": [
                B("p", "title:1", transition="x")]}], playlists=[pl])),
            ("a pop-up's transition", dict(titles=[T("1", popup_buttons=[B("p", "title:1", transition="wipe")])],
                                           transitions={"wipe": "t.m2ts"})),
            ("a frame rate of none", dict(titles=[T("1", fps=[30, 1])])),
            ("a frame rate of none, as floats", dict(titles=[T("1", fps=[29.97, 1])])),
            ("50 fps on 1080", dict(titles=[T("1", fps=[50, 1])])),
            ("a video named 4320", dict(titles=[T("1", fps=[25, 1])], video="4320")),
            ("H.264 on a disc of 2160 lines", dict(titles=[T("1", fps=[25, 1])], video="2160")),
            ("a video named 1080p", dict(titles=[T("1")], video="1080p")),
            ("a menu's frame rate", dict(titles=[a, b], menus=[{**menu, "fps": [60, 1]}, extra], playlists=[pl])),
            ("a transition's frame rate", dict(titles=[a, b], menus=[menu, extra, tr], playlists=[pl],
                                               transitions={"wipe": "t.m2ts", "fade": "b.m2ts"}, fps=[50, 1])),
            ("DTS declared over AC-3", dict(titles=[T("1", audio=[{"coding": DTSHD}])])),
            ("256 angles", dict(titles=[T("1", angles=["a.m2ts"] * 255)])),
            ("angles and a pop-up menu", dict(titles=[T("1", angles=["a.m2ts"], popup=True,
                                                        popup_buttons=[B("p", "title:1")])])),
            ("an angle of another span", dict(titles=[T("1", angles=["a.m2ts", "b.m2ts"])])),
            ("an angle of AC-3 declared DTS", dict(titles=[T("1", "d.m2ts", audio=[{"coding": DTS}],
                                                             angles=["a.m2ts"])])),
            ("a missing angle clip", dict(titles=[T("1", angles=["none.m2ts"])])),
            ("an angle clip of no key frames", dict(titles=[T("1", "b.m2ts"), T("2", angles=["k.m2ts"])])),
            ("AC-3 declared over DTS", dict(titles=[T("1", "d.m2ts", audio=[ac3])])),
            ("a missing clip", dict(titles=[T("1", "nothing.m2ts")])),
            ("a clip that is a folder", dict(titles=[T("1", "out")])),
            ("a missing menu clip", dict(titles=[a, b], menus=[{**menu, "clip": "none.m2ts"}, extra], playlists=[pl])),
            ("a missing transition clip", dict(titles=[a, b], menus=[menu, extra, tr], playlists=[pl],
                                               transitions={"wipe": "none.m2ts", "fade": "b.m2ts"})),
            ("a menu clip of no key frames", dict(titles=[T("1")], menus=[{"id": "m", "clip": "k.m2ts",
                                                                          "buttons": [B("p", "title:1")]}])),
            ("a title clip with no PMT", dict(titles=[T("1", "e.m2ts")])),
    ):
        files = dict(clips)
        files["e.m2ts"] = fx / "nopmt.m2ts"
        files["k.m2ts"] = fx / "nokey.m2ts"
        c = prog(files, **spec)
        yield f"program refuses {name}", c
    yield from picture_cases(fx, clips, T("1"), menu, extra, tr)
    yield "program, no titles key", Case(["program", "spec.json", "out"], {"spec.json": b"{}"})
    yield "program, a title with no id", Case(["program", "spec.json", "out"],
                                              {"spec.json": b'{"titles": [{"clip": "a.m2ts"}]}'})
    yield "program, a spec that is no JSON", Case(["program", "spec.json", "out"], {"spec.json": b'{"titles": [}'})
    yield "program, a spec over lines that is no JSON", Case(["program", "spec.json", "out"],
                                                             {"spec.json": b'{"titles":\n\n  [1 2]\n}'})
    yield "program, a missing spec", Case(["program", "nothing.json", "out"])
    yield "program, into a file", Case(["program", "spec.json", "spec.json"], prog(clips, [T("1")]).files)
    yield "program, into a folder in a file", Case(["program", "spec.json", "spec.json/x"], prog(clips, [T("1")]).files)
    yield "program, into out/ with a slash", Case(["program", "spec.json", "out/"], prog(clips, [T("1")]).files)
    yield "program, into an existing BDMV", Case(["program", "spec.json", "o"], {
        **prog(clips, [T("1")]).files, "o/BDMV/STREAM/00001.m2ts": b"old", "o/BDMV/index.bdmv": b"old"})
    yield "program, a clip already in place", Case(["program", "spec.json", "o"], {
        "spec.json": json.dumps({"titles": [T("1", "o/BDMV/STREAM/00001.m2ts")]}).encode(),
        "o/BDMV/STREAM/00001.m2ts": clips["a.m2ts"]})
    yield "program, a clip already in place, by another path", Case(["program", "spec.json", "o", "--move"], {
        "spec.json": json.dumps({"titles": [T("1", "o/BDMV/../BDMV/STREAM/./00001.m2ts")]}).encode(),
        "o/BDMV/STREAM/00001.m2ts": clips["a.m2ts"]})


def picture_cases(fx, clips, a, menu, extra, tr):
    """Titles with a kind of picture and a transport rate of their own, and
    discs of 2160 lines (0.14)."""
    p60, camera = {"video": "1080p", "fps": [60000, 1001]}, {"ts_rate": 3_500_000}
    x = dict(length=13)                                    # (x.m2ts, whose last unit is filled at the rate)
    yield "program, 1080p59.94 titles at 28 Mbit/s", prog(clips, [
        T("1", "x.m2ts", **p60, **camera), T("2", "b.m2ts", video="1080p", fps=[25, 1]),
        T("3", "b.m2ts", video="1080p", tail="x.m2ts"), T("4", "b.m2ts", tail="x.m2ts", **camera),
        T("5", "b.m2ts", tail="x.m2ts", ts_rate=6_000_000), T("6", "b.m2ts", tail="x.m2ts"),
        T("7", "x.m2ts", angles=["x.m2ts"], **p60, **camera), T("8", "b.m2ts", video="720", fps=[50, 1])], **x)
    yield "program, a 1080 title on a 720 disc", prog(clips, [T("1"), T("2", video="1080", fps=[25, 1])], video="720")
    hevc = [(0x24, 0x1011, b"")] + AUDIO + [(0x90, 0x1200, b"")]
    uhd = dict(clips)
    for name, pmt in (("h.m2ts", hevc), ("i.m2ts", [(0x24, 0x1011, b""), (0x91, 0x1400, b"")]),
                      ("nothing.m2ts", AUDIO)):
        (fx / name).write_bytes(clip(gops=2, pmt=pmt_packets(pmt_section(pmt))) + more(n=3))
        uhd[name] = fx / name
    ac3 = {"coding": AC3, "lang": "eng"}
    menus = [{**menu, "clip": "i.m2ts", "buttons": [B("p", "title:1", transition="wipe")], "fps": [60000, 1001]},
             {**extra, "clip": "i.m2ts", "buttons": [B("res", "title:2", transition="fade")], "dynamic_range": "hdr10"}]
    disc = dict(video="2160", menus=menus, transitions={"wipe": "h.m2ts", "fade": "h.m2ts"}, first_play="menu:main")
    titles = [T(str(k), "h.m2ts", fps=fps, audio=[ac3], subtitles=[{"lang": "jpn"}], **kw) for k, (fps, kw) in enumerate((
        ([24000, 1001], {}), ([24, 1], {"dynamic_range": "hdr10"}), ([25, 1], {"color_space": "bt2020"}),
        ([50, 1], {"video": "2160", "dynamic_range": "hdr10", "angles": ["h.m2ts"], "tail": "h.m2ts"}),
        ([60000, 1001], {"ts_rate": 13_536_000, "tail": "h.m2ts"}), ([30000, 1001], {"dynamic_range": "hdr10",
                                                                                 "color_space": "bt2020"})), 1)]
    yield "program, 2160 lines", prog(uhd, titles, **disc)
    lists = [{"id": "p", "items": [{"title": "2"}, {"title": "1"}]},
             {"id": "s", "items": [{"title": "4"}, {"title": "1"}], "order": "shuffle"}]
    for first, key in (("menu:extra", None), ("title:2", None), ("chapter:2:1", None), ("playlist:p", None),
                       ("playlist:s", None), ("playall", None), ("stop", None), ("lastmenu", None),
                       ("lastmenu", "menu:extra"), ("lastmenu", "lastmenu"), (None, "menu:extra")):
        yield f"program, 2160 lines, first play {first}, Top Menu {key}", prog(
            uhd, titles, **{**disc, "first_play": first, "title_key": key, "playlists": lists})
    h, hdr = T("1", "h.m2ts"), {"dynamic_range": "hdr10"}
    for name, spec in (
            ("a title of a kind of none", dict(titles=[{**a, "video": "576"}])),
            ("a title of 2160 lines on a 1080 disc", dict(titles=[{**a, "video": "2160"}])),
            ("a title of 1080 lines on a 2160 disc", dict(titles=[{**h, "video": "1080p"}], video="2160")),
            ("1080p at 24", dict(titles=[{**a, "video": "1080p", "fps": [24, 1]}])),
            ("1080p of a tail at 24", dict(titles=[{**a, "video": "1080p", "fps": [24, 1], "tail": "b.m2ts"}])),
            ("2160p at 30", dict(titles=[{**h, "fps": [30, 1]}], video="2160")),
            ("no transport rate", dict(titles=[{**a, "ts_rate": 0}])),
            ("a transport rate over 48 Mbit/s", dict(titles=[{**a, "ts_rate": 6_000_001}])),
            ("a transport rate of 33 bits", dict(titles=[{**h, "ts_rate": 1 << 32}], video="2160")),
            ("a dynamic range of none", dict(titles=[{**h, "dynamic_range": "hlg"}], video="2160")),
            ("a colour space of none", dict(titles=[{**h, "color_space": "p3"}], video="2160")),
            ("a menu's dynamic range of none", dict(titles=[h], video="2160",
                                                    menus=[{**menus[1], "dynamic_range": "HDR10",
                                                              "buttons": [B("res", "title:1")]}])),
            ("HDR10 on 1080", dict(titles=[{**a, **hdr}])),
            ("BT.2020 on 720", dict(titles=[{**a, "color_space": "bt2020"}], video="720")),
            ("an HDR10 menu on 1080", dict(titles=[a], menus=[{**tr, "id": "t", "buttons": [B("p", "title:1")], **hdr}])),
            ("HDR10 in BT.709", dict(titles=[{**h, **hdr, "color_space": "bt709"}], video="2160")),
            ("a transition of two ranges", dict(titles=[h, T("2", "h.m2ts")], video="2160", transitions=disc["transitions"],
                                                menus=[menus[0], {**menus[1], "buttons": menus[0]["buttons"],
                                                                  "default": None}])),
            ("an H.264 menu on 2160", dict(titles=[h], video="2160", menus=[{**menus[0], "clip": "m.m2ts"}],
                                           transitions=disc["transitions"])),
            ("a 2160 title with no picture", dict(titles=[T("1", "nothing.m2ts")], video="2160")),
            ("a missing clip of 2160", dict(titles=[h, T("2", "none.m2ts")], video="2160"))):
        yield f"program refuses {name}", prog(uhd, **spec)


@unittest.skipUnless(CARGO, "needs cargo (the Rust toolchain)")
class TestProgram(Parity):
    def test_cases(self):
        with tempfile.TemporaryDirectory(prefix="bdmvkit-parity-fx-") as tmp:
            fx = Path(tmp)
            synthetic_fixtures(fx)
            n = self.run_cases(program_cases(fx))
        self.assertGreater(n, 90)


@unittest.skipUnless(CARGO, "needs cargo (the Rust toolchain)")
class TestSynthetic(Parity):
    def test_cases(self):
        with tempfile.TemporaryDirectory(prefix="bdmvkit-parity-fx-") as tmp:
            fx = Path(tmp)
            names = synthetic_fixtures(fx)
            n = self.run_cases(synthetic_cases(fx, names))
        self.assertGreater(n, 200)


# -- subtitles (PGS) and menus' buttons (IG) -------------------------------------------------

def text_frame(W, H, boxes):
    """A W x H RGBA frame as a subtitle renderer draws one: each box (x, y,
    w, h) a white fill with a black outline fading out over 3 pixels."""
    f = bytearray(W * H * 4)
    for x, y, w, h in boxes:
        for ring, (lum, alpha) in enumerate(((0, 60), (0, 140), (0, 255), (40, 255), (255, 255))):
            x0, y0, x1, y1 = x + ring, y + ring, x + w - ring, y + h - ring
            if x1 <= x0 or y1 <= y0:
                break
            px = bytes([lum, lum, lum, alpha])
            for yy in range(y0, y1):
                f[4 * (yy * W + x0):4 * (yy * W + x1)] = px * (x1 - x0)
    return bytes(f)


def gradient(w, h, alpha=255, seed=0):
    """Many colours (more than 255: igs.quantize keeps fewer bits)."""
    return bytes(v for yy in range(h) for xx in range(w)
                 for v in ((xx * 7 + seed) % 256, (yy * 13) % 256, (xx * yy + seed) % 256,
                           alpha if (xx + yy) % 9 else 0))


def solid(w, h, rgba):
    return bytes(rgba) * (w * h)


def graphics_fixtures(fx):
    import random
    from bdmvkit import pgs
    rnd = random.Random(5)
    files = {
        "hd.rgba": text_frame(1920, 1080, [(700, 900, 400, 60), (600, 980, 600, 60)]),
        "small.rgba": text_frame(320, 180, [(40, 120, 200, 30)]),
        "corner.rgba": text_frame(320, 180, [(0, 0, 10, 10), (300, 160, 20, 20)]),
        "empty.rgba": bytes(320 * 180 * 4),
        "faint.rgba": bytes([255, 255, 255, 15]) * (320 * 180),
        "odd.rgba": text_frame(320, 180, [(40, 120, 200, 30)])[:-6],
        "noise.idx": bytes(rnd.randrange(1, 256) for _ in range(300 * 300)),
        "runs.idx": bytes([0] * 20000 + [3] * 20000 + [0] * 50 + [7] * 2 + [9] * 70) * 2,
        "pic.idx": bytes((xx // 8 + yy // 8) % 4 for yy in range(40) for xx in range(64)),
        "grad.rgba": gradient(120, 60),
        "grad2.rgba": gradient(120, 60, 200, 99),
        "red.rgba": solid(120, 60, (200, 40, 40, 255)),
        "white.rgba": solid(120, 60, (255, 255, 255, 255)),
        "half.rgba": solid(120, 60, (255, 255, 255, 128)),
        "clear.rgba": bytes(120 * 60 * 4),
        "box.rgba": solid(100, 40, (40, 200, 40, 255)),
        "tiny.rgba": solid(4, 2, (1, 2, 3, 4)),
        "zero.rgba": b"",
    }
    for name, data in files.items():
        (fx / name).write_bytes(data)
    W, H = 320, 180
    pal = pgs.palette("#FFFF00", "#000080")
    small = pgs.indexed(files["small.rgba"], W, H)
    noise = (files["noise.idx"], 300, 300, 10, 10)
    sups = {
        "one.sup": pgs.write_sup(str(fx / "one.sup"), [(1.0, 2.0, small, pal)], (W, H)),
        "forced.sup": pgs.write_sup(str(fx / "forced.sup"), [(1.0, 2.0, small, pal), (3, 4, small, pal)], (W, H),
                                    forced=True),
        "noise.sup": pgs.write_sup(str(fx / "noise.sup"), [(0.5, 9.5, noise, pgs.picture_palette(
            [(k, 255 - k, k // 2, 255) for k in range(255)]))], (1920, 1080)),
    }
    data = (fx / "one.sup").read_bytes()
    broken = {
        "cut5.sup": data[:5], "cut13.sup": data[:13], "cutpcs.sup": data[:20], "half.sup": data[:len(data) // 2],
        "cutlast.sup": data[:-1], "magic.sup": b"PX" + data[2:], "endfirst.sup": pgs._segment(pgs.END, 0, b"") + data,
        "nostart.sup": pgs._segment(pgs.PCS, 0, bytes(10) + b"\x01" + bytes(8)) + pgs._segment(
            pgs.ODS, 0, bytes([0, 0, 0, 0x40]) + b"\x00\x00\x0b\x00\x02\x00\x01\x05\x05\x00\x00")
        + pgs._segment(pgs.END, 0, b""),
        "short.sup": pgs._segment(pgs.PCS, 0, bytes(10) + b"\x01" + bytes(8)) + pgs._segment(
            pgs.ODS, 0, bytes([0, 0, 0, 0xC0]) + b"\x00\x00\x0b\x00\x03\x00\x01\x05\x05\x00\x00")
        + pgs._segment(pgs.END, 0, b""),
        "runcut.sup": pgs._segment(pgs.PCS, 0, bytes(10) + b"\x01" + bytes(8)) + pgs._segment(
            pgs.ODS, 0, bytes([0, 0, 0, 0xC0]) + b"\x00\x00\x08\x00\x40\x00\x01\x00\x40")
        + pgs._segment(pgs.END, 0, b""),
        "pds.sup": pgs._segment(pgs.PDS, 0, b"\x00\x00" + bytes([1, 2, 3, 4, 5, 2, 9, 9, 9, 9, 1, 7, 7]))
        + pgs._segment(pgs.PCS, 7, bytes(10) + b"\x00") + pgs._segment(pgs.END, 7, b""),
        "pcsshort.sup": pgs._segment(pgs.PCS, 0, bytes(10) + b"\x02" + bytes(8)),
        "other.sup": pgs._segment(0x30, 0, b"xyz") + data,
        "empty.sup": b"",
    }
    from bdmvkit import igs
    broken["ig.sup"] = igs.ig_stream([igs.Button("a", 0, 0, 120, 60, files["red.rgba"])], 1)
    for name, b in broken.items():
        (fx / name).write_bytes(b)
    return sorted(sups) + sorted(broken)


def spec(**kw):
    return json.dumps(kw).encode()


def S(start, end, rgba="small.rgba", **kw):
    return {"start": start, "end": end, "rgba": rgba, **kw}


def P(start, end, picture="pic.idx", w=64, h=40, x=5, y=6, colours=((255, 0, 0, 255), (0, 255, 0, 128),
                                                                    (0, 0, 255, 64)), **kw):
    return {"start": start, "end": end, "picture": picture, "w": w, "h": h, "x": x, "y": y,
            "colours": [list(c) for c in colours], **kw}


def Btn(bid, x, y, w=120, h=60, selected="red.rgba", **kw):
    return {"id": bid, "x": x, "y": y, "w": w, "h": h, "selected": selected, **kw}


JUMP = "21810000" "00000001" "00000000"      # a 12-byte command, as hex


def graphics_cases(fx, sup_names):
    files = {name: fx / name for name in ("hd.rgba", "small.rgba", "corner.rgba", "empty.rgba", "faint.rgba",
                                          "odd.rgba", "noise.idx", "runs.idx", "pic.idx", "grad.rgba",
                                          "grad2.rgba", "red.rgba", "white.rgba", "half.rgba", "clear.rgba",
                                          "box.rgba", "tiny.rgba", "zero.rgba")}

    def sup(name, size=(320, 180), *cues, **kw):
        sz = {} if size is None else {"size": list(size)}
        return f"sup, {name}", Case(["sup", "spec.json", "out.sup"],
                                    {**files, "spec.json": spec(cues=list(cues), **sz, **kw)})

    yield sup("one text cue", None, S(1.0, 2.5, "hd.rgba"))
    yield sup("one text cue, coloured", None, S(1.0, 2.5, "hd.rgba", fill="#FFFF00", outline="#000080"))
    yield sup("cues close together", (320, 180), S(1.0, 3.0), S(3.1, 4.0, fill="#00FFFF"), S(3.95, 4.2),
              S(4.3, 6), S(6, 7))
    yield sup("cues at whole seconds", (320, 180), S(1, 2), S(2, 3), S(5, 6))
    yield sup("a cue left with no time", (320, 180), S(1.0, 1.1), S(1.2, 2.0), S(1.25, 2.0))
    yield sup("a gap rounded to six places", (320, 180), S(0.0, 5.0), S(1.2078125, 2.0), S(2.2, 3.0))
    yield sup("a cue that ends before it starts", (320, 180), S(3.0, 2.0), S(4.0, 5.0))
    yield sup("forced", (320, 180), S(1.0, 2.0), S(3.0, 4.0), forced=True)
    yield sup("an empty frame", (320, 180), S(1.0, 2.0, "empty.rgba"), S(3.0, 4.0))
    yield sup("a frame too faint to show", (320, 180), S(1.0, 2.0, "faint.rgba"))
    yield sup("text in the corners", (320, 180), S(1.0, 2.0, "corner.rgba"))
    yield sup("a frame of the wrong length", (320, 180), S(1.0, 2.0, "odd.rgba"))
    yield sup("a frame read as narrower", (300, 180), S(1.0, 2.0))
    yield sup("a frame read as wider", (400, 180), S(1.0, 2.0))
    yield sup("a frame read as zero wide", (0, 180), S(1.0, 2.0))
    yield sup("a frame read as negative wide", (-320, 180), S(1.0, 2.0))
    yield sup("no cues", (320, 180))
    yield sup("a picture cue", (320, 180), P(1.0, 2.0))
    yield sup("a picture cue without a picture", (320, 180), P(1.0, 2.0, None), S(3.0, 4.0))
    yield sup("a picture of noise, in pieces", None, P(0.5, 9.5, "noise.idx", 300, 300, 10, 10,
                                                      [(k, 255 - k, k // 2, 255) for k in range(255)]))
    yield sup("a picture of long runs", (65535, 10), P(0.5, 1.5, "runs.idx", 40122, 2, 0, 0))
    yield sup("a picture shorter than it says", (320, 180), P(1.0, 2.0, "pic.idx", 64, 60))
    yield sup("a picture longer than it says", (320, 180), P(1.0, 2.0, "pic.idx", 30, 10))
    yield sup("a picture of negative size", (320, 180), P(1.0, 2.0, "pic.idx", -64, 40))
    yield sup("a picture at x 70000", (320, 180), P(1.0, 2.0, x=70000))
    yield sup("a picture of 300 colours", (320, 180), P(1.0, 2.0, colours=[(k % 256, 0, 0, 255) for k in range(300)]))
    yield sup("a colour of 300", (320, 180), P(1.0, 2.0, colours=[(300, 0, 0, 255)]))
    yield sup("an opacity of 300", (320, 180), P(1.0, 2.0, colours=[(0, 0, 0, 300)]))
    yield sup("a colour of three values", (320, 180), P(1.0, 2.0, colours=[(0, 0, 0)]))
    yield sup("a colour of two values", (320, 180), P(1.0, 2.0, colours=[(0, 0)]))
    yield sup("a negative start", (320, 180), S(-1.0, 2.0))
    yield sup("a frame 70000 wide", (70000, 2), S(1.0, 2.0, "tiny.rgba"))
    for fill in ("#FFF", "#GG0000", "red", "##ff00ff", "+f+f+f", "-1-1-1", "0x1 2 3", " f_f00"):
        yield sup(f"the fill {fill}", (320, 180), S(1.0, 2.0, fill=fill))
    yield sup("the outline #12", (320, 180), S(1.0, 2.0, outline="#12"))
    for fill in ("#FFFF0080", "ffff00", "##00ff00", "#aBcDeF"):
        yield sup(f"the fill {fill}", (320, 180), S(1.0, 2.0, fill=fill))
    for fill in ("#ffff0", "#ffff000", "#ffff00808", "#\u0661\u0662\u0663\u0664\u0665\u0666", "", "#"):
        yield sup(f"the fill {fill!r}", (320, 180), S(1.0, 2.0, fill=fill))
    yield sup("a picture of 255 colours", (320, 180), P(1.0, 2.0, colours=[(k, 0, 0, 255) for k in range(255)]))
    yield sup("a colour of five values", (320, 180), P(1.0, 2.0, colours=[(1, 2, 3, 4, 900)]))
    yield sup("a colour below 0", (320, 180), P(1.0, 2.0, colours=[(0, 0, 0, 255), (0, -1, 0, 255)]))
    yield sup("a frame 65535 wide", (65535, 2), P(1.0, 2.0, x=65471, y=0, h=2, w=64, picture="pic.idx"))
    yield sup("a frame 0 high", (320, 0), P(1.0, 2.0))
    yield sup("a picture at y 65536", (320, 180), P(1.0, 2.0, y=65536))
    yield "sup, no cues key", Case(["sup", "spec.json", "out.sup"], {"spec.json": spec(size=[1, 1])})
    yield "sup, a cue without its end", Case(["sup", "spec.json", "out.sup"], {"spec.json": spec(cues=[{"start": 1}])})
    yield "sup, a picture cue without its w", Case(["sup", "spec.json", "out.sup"], {
        **files, "spec.json": spec(cues=[{"start": 1, "end": 2, "picture": "pic.idx"}])})
    yield "sup, a size of one value", Case(["sup", "spec.json", "out.sup"], {"spec.json": spec(size=[5], cues=[])})
    yield "sup, a missing frame", Case(["sup", "spec.json", "out.sup"], {"spec.json": spec(cues=[S(1, 2, "no.rgba")])})
    yield "sup, into a missing folder", Case(["sup", "spec.json", "no/out.sup"], {**files, "spec.json": spec(
        cues=[S(1, 2)])})
    yield "sup, a missing spec", Case(["sup", "spec.json", "out.sup"])
    yield "sup, a spec not in UTF-8", Case(["sup", "spec.json", "out.sup"], {"spec.json": b'{"cues": "\xe9"}'})
    yield "sup, a spec cut in a character", Case(["sup", "spec.json", "out.sup"], {"spec.json": b'{"cues": "\xe3\x81'})
    yield "sup, a spec with a BOM", Case(["sup", "spec.json", "out.sup"], {"spec.json": b'\xef\xbb\xbf{"cues": []}'})
    yield "sup, a spec that is not JSON", Case(["sup", "spec.json", "out.sup"], {"spec.json": b'{"cues": [1 2]}'})
    for argv in (["sup"], ["sup", "a"], ["sup", "a", "b", "c"], ["sup", "-x", "a", "b"], ["readsup"],
                 ["readsup", "a", "b"], ["ig", "a"], ["ig", "--move", "a", "b"]):
        yield f"command line {' '.join(argv)}", Case(argv, status_only=True)

    for name in sup_names:
        yield f"readsup {name}", Case(["readsup", "x.sup"], {"x.sup": fx / name})
    yield "readsup, a missing file", Case(["readsup", "x.sup"])
    yield "readsup, a folder", Case(["readsup", "d"], {"d/x": b""})

    def ig(name, buttons, **kw):
        kw.setdefault("frame_rate", 1)
        return f"ig, {name}", Case(["ig", "spec.json", "out.sup"], {**files, "spec.json": spec(buttons=buttons, **kw)})

    two = [Btn("a", 100, 100), Btn("b", 100, 300, selected="white.rgba", activated="red.rgba")]
    grid = [Btn(f"b{r}{c}", 100 + 200 * c, 100 + 100 * r, 100, 40, "box.rgba", commands=[JUMP] * (r + c))
            for r in range(3) for c in range(4)]
    yield ig("two buttons", two)
    yield ig("two buttons, a default", two, default="b")
    yield ig("two buttons, a pop-up", two, popup=True)
    yield ig("two buttons, the player's selection", two, default="b", follow_selection=True)
    yield ig("two buttons, numbered from 100", two, button_offset=100)
    yield ig("a grid, arrows found", grid)
    yield ig("a grid, some arrows given", [{**b, "nav": {"up": "b23", "left": "b00"}} if b["id"] == "b11" else b
                                           for b in grid])
    yield ig("a grid, 720p", grid, size=[1280, 720], frame_rate=6)
    yield ig("normal pictures", [Btn("a", 0, 0, normal="half.rgba", activated="white.rgba"), Btn("b", 200, 0)])
    yield ig("pictures of many colours", [Btn("a", 0, 0, selected="grad.rgba", normal="grad2.rgba"),
                                          Btn("b", 200, 0, selected="grad2.rgba", activated="grad.rgba")])
    yield ig("a clear picture", [Btn("a", 0, 0, selected="clear.rgba")])
    yield ig("an auto button", [Btn("a", 0, 0, auto=True, commands=[JUMP, JUMP])])
    yield ig("buttons in a line", [Btn(c, 130 * k, 500) for k, c in enumerate("abcde")])
    yield ig("buttons on top of each other", [Btn("a", 100, 100), Btn("b", 100, 100), Btn("c", 150, 120)])
    yield ig("a button of zero size", [Btn("a", 0, 0, 0, 0, "zero.rgba"), Btn("b", 10, 10, 0, 5, "zero.rgba")])
    yield ig("no buttons", [])
    yield ig("a repeated id", [Btn("a", 0, 0), Btn("a", 200, 0)])
    yield ig("a button outside the frame", [Btn("a", 1850, 0)])
    yield ig("a button at x -1", [Btn("a", -1, 0)])
    yield ig("a picture of the wrong size", [Btn("a", 0, 0, 100, 60)])
    yield ig("an activated picture of the wrong size", [Btn("a", 0, 0, activated="box.rgba")])
    yield ig("a normal picture of the wrong size", [Btn("a", 0, 0, normal="box.rgba")])
    yield ig("an arrow to nowhere", [Btn("a", 0, 0, nav={"up": "z"})])
    yield ig("an arrow that is not one", [Btn("a", 0, 0, nav={"north": "a"})])
    yield ig("an unknown default", two, default="z")
    yield ig("numbers past 9999", two, button_offset=9998)
    yield ig("a negative button offset", two, button_offset=-5)
    yield ig("a command of 11 bytes", [Btn("a", 0, 0, commands=[JUMP[:-2]])])
    yield ig("a command that is not hex", [Btn("a", 0, 0, commands=["zz"])])
    yield ig("too many commands", [Btn("a", 0, 0, commands=[JUMP] * 6000)])
    yield ig("300 buttons", [Btn(f"b{k}", (k % 30) * 60, (k // 30) * 100, 4, 2, "tiny.rgba") for k in range(300)],
             size=[1920, 1080])
    yield ig("a frame rate of 16", two, frame_rate=16)
    yield ig("a frame rate of 15", two, frame_rate=15)
    yield ig("a frame rate of -1", two, frame_rate=-1)
    yield ig("255 buttons", [Btn(f"b{k}", (k % 30) * 60, (k // 30) * 100, 4, 2, "tiny.rgba") for k in range(255)])
    yield ig("256 buttons", [Btn(f"b{k}", (k % 30) * 60, (k // 30) * 100, 4, 2, "tiny.rgba") for k in range(256)])
    yield ig("a frame 65535 wide", [Btn("a", 65000, 0, 4, 2, "tiny.rgba")], size=[65535, 1080])
    yield ig("a frame 0 high", two, size=[1920, 0])
    yield ig("numbered from 0", two, button_offset=0)
    yield ig("a frame 70000 wide", [Btn("a", 0, 0)], size=[70000, 1080])
    yield ig("a button at x 66000", [Btn("a", 66000, 0, 4, 2, "tiny.rgba")], size=[70000, 1080])
    yield ig("a missing picture", [Btn("a", 0, 0, selected="no.rgba")])
    yield "ig, no frame rate", Case(["ig", "spec.json", "out.sup"], {**files, "spec.json": spec(buttons=two)})
    yield "ig, a button without its x", Case(["ig", "spec.json", "out.sup"], {"spec.json": spec(
        buttons=[{"id": "a"}], frame_rate=1)})
    yield "ig, into a missing folder", Case(["ig", "spec.json", "no/out.sup"], {**files, "spec.json": spec(
        buttons=two, frame_rate=1)})


@unittest.skipUnless(CARGO, "needs cargo (the Rust toolchain)")
class TestGraphics(Parity):
    def test_cases(self):
        with tempfile.TemporaryDirectory(prefix="bdmvkit-parity-gfx-") as tmp:
            fx = Path(tmp)
            n = self.run_cases(graphics_cases(fx, graphics_fixtures(fx)))
        self.assertGreater(n, 100)


# -- bit rate plans (bdmvkit plan) --------------------------------------------------------

DAY = ("0:00:00 Opening\n0:15:00 - Keynote: the year in review\n1:10:30 – Panel\n2:05:00 — 昼休み\n"
       "3:00:00: Tutorial, part 1\n4:30:00 Tutorial, part 2\n5:45:15.5 Closing remarks\n")


def plan_case(text, *options, name="chapters.txt"):
    data = text if isinstance(text, bytes) else (json.dumps(text, ensure_ascii=False) if not isinstance(text, str)
                                                 else text).encode()
    return Case(["plan", name, *options], {name: data}, python=PYTHON_CLI)


def plan_cases():
    six = ("--duration", "6:00:00")
    yield "plan, a day of sessions", plan_case(DAY, *six)
    yield "plan, a day as chapters", plan_case(DAY, *six, "--mode", "chapters")
    yield "plan, a day on a BD-25", plan_case(DAY, *six, "--disc", "bd25")
    yield "plan, a day on a BD-25 as chapters", plan_case(DAY, *six, "--disc=bd25", "--mode=chapters")
    yield "plan, a day on a BD-25 at 4M", plan_case(DAY, *six, "--disc", "bd25", "--floor", "4M")
    yield "plan, a long day on a BD-25", plan_case(DAY, "--duration", "14:00:00", "--disc", "bd25")
    yield "plan, a day without its end", plan_case(DAY)
    for d in ("21600", "21600.5", " 6:00:00 ", "360:00", "1e5", "6:00", "abc", "", "nan", "inf", "-1",
              "6:00:00.25", "٦:٠٠:٠٠", "１:００:００"):
        yield f"plan, duration {d!r}", plan_case(DAY, "--duration", d)
    for f in ("8M", "8000k", "8 Mbit/s", "7.5mbps", "6000000", " 9 M b/s ", "abc", "", "0", "6MB", "1e6",
              "٨M", "99999999999999999999999999999999999999999999999999999999999999999999999999999999999999999"
              "99999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999"
              "99999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999"
              "9999999999999999999999999999999999999999999999999999999999999999999"):
        yield f"plan, floor {f[:12]!r}", plan_case(DAY, *six, "--floor", f)
    for a in ("640k", "0", "100M", "10M", "1.5M", "x"):
        yield f"plan, audio {a!r}", plan_case(DAY, *six, "--audio", a)
    for r in ("0", "0.1", "0.49", "0.5", "-0.1", "nan", "1e-3"):
        yield f"plan, reserve {r}", plan_case(DAY, *six, "--reserve", r)
    # the chapter lines
    yield "plan, CRLF and blank lines", plan_case(b"\r\n0:00 First\r\n\r\n  10:00   Second  \r\n", "--duration", "1200")
    yield "plan, CR line ends", plan_case(b"0:00 First\r10:00 Second\r", "--duration", "1200")
    yield "plan, a BOM", plan_case("\ufeff0:00 First\n10:00 Second\n", "--duration", "1200")
    yield "plan, out of order", plan_case("10:00 Second\n0:00 First\n5:00 Middle\n", "--duration", "1200")
    yield "plan, the same start twice", plan_case("0:00 First\n0:00 Again\n", "--duration", "1200")
    yield "plan, after the duration", plan_case("0:00 First\n30:00 Late\n", "--duration", "1200")
    yield "plan, a dash for a title", plan_case("0:00 -\n0:10 —  \n", "--duration", "60")
    yield "plan, separators", plan_case("0:00 - a\n0:10 : b\n0:20 -- c\n0:30 :: d\n0:40 -e\n", "--duration", "60")
    yield "plan, quotes in a title", plan_case("0:00 It's \"here\"\n", "--duration", "60", "--disc", "bd25",
                                               "--floor", "999M")
    yield "plan, ten hours and fractions", plan_case("0:00:00.25 a\n10:00:00.75 b\n", "--duration", "40000")
    yield "plan, wide digits", plan_case("０:００ 一\n１０:００ 二\n", "--duration", "1200")
    for bad in ("0:00", "0:0 x", "0:000 x", "1:2:3 x", "x 0:00", "0:00x y", "123:00 x", "0:00.x y", "0:00\x1cx"):
        yield f"plan, a bad line {bad!r}", plan_case(f"0:00 Fine\n{bad}\n", "--duration", "60")
    yield "plan, nothing", plan_case("")
    yield "plan, white space only", plan_case(" \n\t\n\x1c")
    yield "plan, not UTF-8", plan_case(b"0:00 caf\xe9\n")
    yield "plan, cut in a character", plan_case(b"0:00 \xe3\x81")
    yield "plan, a missing file", Case(["plan", "nothing.txt"], python=PYTHON_CLI)
    yield "plan, a folder", Case(["plan", "d"], {"d/x": b""}, python=PYTHON_CLI)
    # JSON chapter lists
    sessions = [{"title": "Opening", "start": 0}, {"title": "Keynote", "start": "0:15:00", "floor": "10M"},
                {"name": "Panel", "start": 4230.5, "end": "2:00:00"}, {"start": "2:05:00", "floor": 7_500_000},
                {"title": 5, "start": 10800, "end": 21600.25}]
    yield "plan, JSON sessions", plan_case(sessions, name="s.json")
    yield "plan, JSON sessions as chapters", plan_case(sessions, "--mode", "chapters", name="s.json")
    yield "plan, JSON sessions on a BD-25", plan_case(sessions, "--disc", "bd25", name="s.json")
    for key in ("sessions", "chapters", "segments"):
        yield f"plan, JSON {key}", plan_case({key: sessions[:2], "duration": "1:00:00"}, name="s.json")
    yield "plan, JSON, the duration given twice", plan_case({"sessions": sessions[:2], "duration": 3600},
                                                             "--duration", "2:00:00", name="s.json")
    yield "plan, JSON, a null duration", plan_case({"sessions": sessions[:2], "duration": None}, name="s.json")
    yield "plan, JSON, a list under another key", plan_case({"talks": sessions}, name="s.json")
    yield "plan, JSON, a list that is not one", plan_case({"sessions": {"a": 1}, "chapters": sessions[:1],
                                                            "duration": 60}, name="s.json")
    yield "plan, JSON, a number", plan_case(b" 5", name="s.json")
    yield "plan, JSON, an empty list", plan_case([], name="s.json")
    yield "plan, JSON, a session without a start", plan_case([{"title": "x"}], name="s.json")
    yield "plan, JSON, a session that is a list", plan_case([[0, 10]], name="s.json")
    for start in (None, True, "abc", [1], {"a": 1}, "1:00:00", " 12 ", "1_000", "1e3", "-5", "infinity"):
        yield f"plan, JSON start {start!r}", plan_case([{"title": "a", "start": 0}, {"title": "b", "start": start}],
                                                       "--duration", "99999", name="s.json")
    for floor in (True, False, 0, None, "x", 6e6, "12M", [1], 1.5e7, "٨M"):
        yield f"plan, JSON floor {floor!r}", plan_case([{"title": "a", "start": 0, "floor": floor},
                                                        {"title": "b", "start": 600}], "--duration", "1200",
                                                       name="s.json")
    for title in ("", None, 0, 1.5, [1, "a"], {"k": None}, "日本語の題", "tab\there", "\u00a0spaced"):
        yield f"plan, JSON title {title!r}", plan_case([{"title": title, "start": 0}], "--duration", "60",
                                                       name="s.json")
    yield "plan, JSON end before start", plan_case([{"start": 100, "end": 50}], name="s.json")
    yield "plan, JSON not valid", plan_case(b'[{"start" 0}]', name="s.json")
    yield "plan, JSON extra data", plan_case(b'[{"start": 0, "end": 5}] x', name="s.json")
    yield "plan, JSON after white space", plan_case(b'\n\t {"sessions": [{"start": 0, "end": 5}]}', name="s.json")
    # the share: floors above the others' share, all floors above it
    mixed = [{"title": "slides", "start": 0}, {"title": "video", "start": 3600, "floor": "30M"},
             {"title": "more slides", "start": 7200}]
    yield "plan, a floor above the share", plan_case(mixed, "--duration", "6:00:00", "--disc", "bd25", name="s.json")
    yield "plan, every floor above the share", plan_case(mixed, "--duration", "6:00:00", "--disc", "bd25",
                                                         "--floor", "30M", name="s.json")
    yield "plan, a short disc at the peak", plan_case(mixed, "--duration", "3:00:00", name="s.json")
    yield "plan, the peak with loud sound", plan_case(mixed, "--duration", "3:00:00", "--audio", "10M",
                                                      name="s.json")
    many = "".join(f"{k // 3}:{k % 3 * 20:02d} Talk {k}\n" for k in range(1000))
    yield "plan, 1000 titles", plan_case(many, "--duration", "20000")
    yield "plan, 1000 chapters", plan_case(many, "--duration", "20000", "--mode", "chapters")
    # the command line
    for argv in (["plan"], ["plan", "a", "b"], ["plan", "a", "--disc"], ["plan", "a", "--disc", "bd30"],
                 ["plan", "a", "--mode", "x"], ["plan", "a", "--reserve", "x"], ["plan", "a", "--d", "1"],
                 ["plan", "a", "--bogus"], ["plan", "-h"], ["plan", "a", "--floor", "-x"]):
        yield f"argv {' '.join(argv)}", Case(argv, {"a": DAY.encode()}, status_only=True, python=PYTHON_CLI)
    for argv in (["--dis", "bd25"], ["--flo=7M", "--di=bd25"], ["--m", "chapters"], ["--r", "0.05"],
                 ["--audio", "-5"], ["--du", "6:00:00", "--duration", "5:00:00"], ["--", "x"],
                 ["--floor", "-1.5"], ["--version"]):
        yield f"plan a {' '.join(argv)}", Case(["plan", "a", *argv, *six] if "--du" not in argv[0] else
                                              ["plan", "a", *argv], {"a": DAY.encode(), "x": DAY.encode()},
                                              python=PYTHON_CLI)


@unittest.skipUnless(CARGO, "needs cargo (the Rust toolchain)")
class TestPlan(Parity):
    def test_cases(self):
        self.assertGreater(self.run_cases(plan_cases()), 140)


# -- clips used as they are, parts of clips, subtitles moved ------------------------------

def ready_cases(fx):
    """clip.read_clpi, cut.cut_clip, titles of ready clips and pgs.shift, on
    the clip of tests/test_cut_clip.py."""
    from bdmvkit import pgs
    from bdmvkit.clip import read_clpi
    from bdmvkit.formats import VideoStream
    from bdmvkit.m2ts import fill_last_unit, scan_m2ts
    from tests.test_cut_clip import SOUND, clip as whole_clip, information
    path = fx / "r.m2ts"
    path.write_bytes(whole_clip())
    fill_last_unit(str(path))
    data, info = path.read_bytes(), information(str(path))
    k = [p // 2 for p, _, _ in scan_m2ts(str(path)).entries]
    spn = [s for _, s, _ in scan_m2ts(str(path)).entries]
    start, end = read_clpi(info).start, read_clpi(info).end
    (fx / "uhd.clpi").write_bytes(information(str(path), video=VideoStream(0x24, 1, 2), codes=(8, 7)))

    # the clip information read back, whole and damaged
    def read(d):
        return Case(["readclpi", "x.clpi"], {"x.clpi": d})
    yield "readclpi", read(info)
    yield "readclpi, 2160 lines", read((fx / "uhd.clpi").read_bytes())
    yield "readclpi, no file", Case(["readclpi", "x.clpi"])
    for n in (0, 3, 39, 41, 100, 190, len(info) // 2, len(info) - 7, len(info) - 5):
        yield f"readclpi, {n} bytes", read(info[:n])
    parts = [int.from_bytes(info[i:i + 4], "big") for i in (8, 12, 16)]
    for at in (0, 4, 8, 11, 12, 16, 19, 43, 48, 59, 189, *(p + i for p in parts for i in range(16))):
        for change in (0x01, 0xFF):
            yield f"readclpi, byte {at} ^ {change:#04x}", read(info[:at] + bytes([info[at] ^ change]) + info[at + 1:])
    ep = parts[2]
    for at in range(ep + 16, min(ep + 80, len(info)), 5):
        yield f"readclpi, byte {at} of the map", read(info[:at] + bytes([info[at] ^ 0x55]) + info[at + 1:])

    def cut(first, to, d=None, i=None, out="cut.m2ts", files=None):
        return Case(["cutclip", "r.m2ts", "r.clpi", str(first), str(to), out],
                    {"r.m2ts": path if d is None else d, "r.clpi": i or info, **(files or {})})
    yield "cutclip, all of it", cut(start, end)
    yield "cutclip, the start", cut(start, k[1])
    yield "cutclip, the end", cut(k[6] + 5, end)
    for first, to in ((k[3], k[4]), (k[3] - 1, k[4]), (k[3] + 5000, k[4] + 9000), (k[1], k[2] + 1), (k[5], k[5] + 1)):
        yield f"cutclip, {first} to {to}", cut(first, to)
    yield "cutclip, a clip that does not fill its last unit", cut(
        start, end, data[:-192 * 40], information(str(cut_file(fx, data[:-192 * 40]))))
    for first, to in ((start - 1, k[2]), (start, end + 1), (k[2], k[2]), (k[3], k[2]), (-5, k[2])):
        yield f"cutclip, not within: {first} to {to}", cut(first, to)
    yield "cutclip, a file cut off", cut(k[2], k[3], data[:-192])
    yield "cutclip, no clip", Case(["cutclip", "r.m2ts", "r.clpi", "1", "2", "o"], {"r.clpi": info})
    yield "cutclip, over a file", cut(k[2], k[3], out="r.clpi")
    yield "cutclip, into no folder", cut(k[2], k[3], out="no/cut.m2ts")
    yield "cutclip, no clip information", cut(k[2], k[3], i=b"MPLS0200" + bytes(80))
    table = parts[1] + 10
    for pid in (0, 1, 0x0F, 0x10, 0x101, 0x1011, 0x1FFE, 0x1FFF, 0xFFFF):
        for first, to in ((k[3], k[4]), (start, k[1])):
            yield f"cutclip, the map table at PID {pid:#06x}, from {first}", cut(
                first, to, i=info[:table] + pid.to_bytes(2, "big") + info[table + 2:])
    at = 192 * (spn[3] + 40)
    for i, byte, what in ((4, 0, "lost sync"), (7, 0xD0, "scrambled")):
        yield f"cutclip, {what}", cut(k[3], k[4], data[:at + i] + bytes([byte]) + data[at + i + 1:])
    for n in (3, 4):
        at = 192 * spn[n] + 5
        yield f"cutclip, no picture at key frame {n}", cut(k[3], k[4], data[:at] + b"\x10" + data[at + 1:])
    bare = b"".join(data[i:i + 192] for i in range(0, len(data), 192) if data[i + 5:i + 7] != b"\x40\0")
    yield "cutclip, no tables", cut(k[3], k[4], bare, information(str(cut_file(fx, bare))))
    for argv in ([], ["a"], ["a", "b", "1", "2"], ["a", "b", "x", "2", "o"], ["a", "b", "1", "2", "o", "p"], ["-h"]):
        yield f"argv cutclip {' '.join(argv)}", Case(["cutclip", *argv], status_only=True)

    # titles of ready clips
    streams = [[s.pid, s.attributes.hex()] for s in read_clpi(info).streams]
    tracks = {"audio": [{"coding": AC3}, {"coding": LPCM, "default": True}], "subtitles": [{"forced": True}]}
    files = {"r.m2ts": path, "r.clpi": info, "b.m2ts": clip(gops=2), "m.m2ts": clip(gops=1, start=4500)}

    def R(first=start, to=end, **kw):
        return {"clip": "r.m2ts", "clpi": "r.clpi", "streams": streams, "first": first, "end": to, **kw}

    def ready(*pieces, tid="1", **kw):
        return {"id": tid, "ready": list(pieces), **tracks, **kw}

    def disc(titles, *argv, more_files=None, **spec):
        return Case(["program", "p.json", "out", *argv],
                    {**files, **(more_files or {}), "p.json": json.dumps({"titles": titles, **spec}).encode()})
    plain = T("2", "b.m2ts", audio=[{"coding": AC3}])
    yield "ready, a clip", disc([ready(R())])
    yield "ready, a clip moved", disc([ready(R(start, k[2]), R(k[4]))], "--move")
    three = ready(R(start, k[2]), R(k[3] + 9, k[4], connection=5), R(k[5], end, connection=6),
                  chapters=[0, 0.3, 0.5, 1.1, 1.5, 2, 99], tail="b.m2ts", tail_audio=[{"coding": AC3}, {"coding": LPCM}],
                  prohibit=["next"])
    menu = {"id": "m", "clip": "m.m2ts", "buttons": [B("a", "title:1"), B("b", "chapter:1:3"), B("c", "playlist:p")]}
    yield "ready, three pieces, a menu and playlists", disc(
        [three, plain], menus=[menu], first_play="menu:m",
        playlists=[{"id": "p", "items": [{"title": "1", "first": 2, "last": 3}, {"title": "2"}, {"title": "1", "first": 3,
                                                                                                 "last": 3}]},
                   {"id": "q", "items": [{"title": "1", "first": 1, "last": 2}, {"title": "1", "first": 4}],
                    "order": "shuffle"}])
    for order in (0, 1):
        titles = [plain, three, ready(R(k[1], k[3]), tid="3")]
        yield f"ready, after a title ({order})", disc(titles[::-1] if order else titles, "--move")
    yield "ready, another copy of the clip", disc([ready(R(start, k[2]), R(k[2], k[4], clip="r2.m2ts"))],
                                                 more_files={"r2.m2ts": path})
    fra = streams[2][1][:4] + b"fra".hex()
    yield "ready, streams in another order and language", disc(
        [{**ready(R(streams=[[0x1101, fra], streams[0], streams[1]])), "subtitles": []}])
    yield "ready, chapters where a piece starts", disc([ready(R(start, k[2]), R(k[2]), chapters=[0, 1.05, 1.07, 1.06])])
    for name, pieces in (("one piece", [R(start, k[4] + 9)]), ("a part after another", [R(start, k[2]), R(k[2], k[5])]),
                         ("a part without a key frame", [R(start, k[2]), R(k[2] + 5, k[3] - 5)]), ("all of it", [R()])):
        yield f"ready, chapters past the end, {name}", disc([ready(*pieces, chapters=[0, 0.5, 600, 1e6])])
    # its tail: as the last clip, or as the title says
    dark = {"tail": "b.m2ts", "tail_audio": [{"coding": AC3}, {"coding": LPCM}], "end": None}
    for name, more in (("as the clip", {}), ("at another rate", {"fps": [24000, 1001]}), ("at the clip's", {"fps": [30000, 1001]}),
                       ("of 720 lines", {"video": "720"}), ("of 1080 progressive lines", {"video": "1080p"}),
                       ("at a rate of none", {"fps": [60, 1]})):
        yield f"ready, a tail {name}", disc([ready(R(), **dark, **more), ready(R(), tid="2", **dark)])
    yield "ready, a rate that is none", disc([ready(R(streams=[[0x1011, "1b45000000"], *streams[1:]]), **dark)],
                                             menus=[{"id": "m", "clip": "b.m2ts", "buttons": []}])
    fast = R(streams=[[0x1011, "1b67000000"], *streams[1:]])
    yield "ready, a tail at 59.94 of 1080 lines", disc([ready(R(), fast, **dark)])
    main = {"id": "m", "clip": "b.m2ts", "buttons": [{"id": "a", "action": "title:1", "transition": "t"}]}
    for name, menu, more in (("none", main, {}), ("the Program's", main, {"fps": [30000, 1001]}),
                             ("its own", {**main, "fps": [25, 1]}, {}), ("its own, but none for the transition", {
                                 **main, "fps": [25, 1]}, {"transitions": {"t": "b.m2ts"}}),
                             ("one that is none", {**main, "fps": [60000, 1001]}, {}),
                             ("a Program's that is none", main, {"fps": [50, 1]})):
        for first, title in (("a ready clip", ready(fast)), ("a title", {"id": "1", "clip": "b.m2ts", "video": "1080p",
                                                                         "fps": [60000, 1001]})):
            menus = [menu] if "transitions" in more else [{**menu, "buttons": [{"id": "a", "action": "title:1"}]}]
            yield f"program, a menu after {first} at 59.94, a rate: {name}", disc([title], "--move", menus=menus, **more)
    yield "ready, 2160 lines", disc([ready(R(clpi="u.clpi", streams=[[0x1011, "2487120000"], *streams[1:]]))],
                                    video="2160", more_files={"u.clpi": fx / "uhd.clpi"})
    for name, t, spec in (
            ("a clip as well", ready(R(), clip="b.m2ts"), {}), ("angles", ready(R(), angles=["r.m2ts"]), {}),
            ("a pop-up menu", ready(R(), popup=True), {}), ("held", ready(R(), hold=True), {}),
            ("a connection", ready(R(connection=5)), {}), ("a connection of 3", ready(R(), R(connection=3)), {}),
            ("no time", ready(R(k[1], k[1])), {}), ("a time before 0", ready(R(-1)), {}),
            ("a time of 33 bits", ready(R(to=2**32)), {}), ("not in the clip", ready(R(), R(start - 1)), {}),
            ("no streams", ready(R(streams=[])), {}), ("no video", ready(R(streams=streams[1:])), {}),
            ("a stream twice", ready(R(streams=[*streams, streams[1]])), {}),
            ("a short stream", ready(R(streams=[*streams[:3], [0x1200, "90656e67"]])), {}),
            ("an empty stream", ready(R(streams=[*streams, [0x1201, ""]])), {}),
            ("buttons", ready(R(streams=[*streams, [0x1400, "91656e6700"]])), {}),
            ("a stream at a wrong PID", ready(R(streams=[*streams[:3], [0x1300, "90656e6700"]])), {}),
            ("a stream that is not there", ready(R(streams=[*streams[:3], [0x1201, "90656e6700"]])), {}),
            ("another coding", ready(R(streams=[streams[0], [0x1100, "8331656e67"], *streams[2:]])), {}),
            ("fewer sound tracks", ready(R(), R(streams=[*streams[:2], streams[3]])), {}),
            ("more subtitles", ready(R(), subtitles=[]), {}), ("HEVC", ready(R()), {"video": "2160", "fps": [24, 1]}),
            ("a missing clip", ready(R(clip="none.m2ts")), {}), ("a missing clpi", ready(R(clpi="none.clpi")), {}),
            ("no clip information", ready(R(clpi="b.m2ts")), {}), ("another clip", ready(R(clip="b.m2ts")), {}),
            ("a chapter that is not there", ready(R(), chapters=[0], end="chapter:1:2"), {})):
        yield f"ready, {name}", disc([t], **spec)
    hevc = clip(gops=1, pmt=pmt_packets(pmt_section([(0x24, 0x1011, b"")])))
    (fx / "h.m2ts").write_bytes(hevc)
    fill_last_unit(str(fx / "h.m2ts"))
    for colours in ("12", "01", "02", "42", "21"):
        made = information(str(fx / "h.m2ts"), audio=(), pg=(), codes=(8, 7),
                           video=VideoStream(0x24, int(colours[0]), int(colours[1]))).replace(b"HDMV0200", b"HDMV0300")
        have = read_clpi(made)
        title = {"id": "1", "ready": [{"clip": "h.m2ts", "clpi": "h.clpi", "first": have.start, "end": have.end,
                                       "streams": [[0x1011, f"2487{colours}0000"]]}], "tail": "t.m2ts"}
        for more in ({}, {"dynamic_range": "sdr"}, {"dynamic_range": "hdr10"}, {"color_space": "bt2020"},
                     {"color_space": "bt709"}, {"fps": [24, 1]}, {"video": "2160"}):
            yield f"ready, 2160 lines, colours {colours} and a tail {more}", disc(
                [{**title, **more}], video="2160", more_files={"h.m2ts": fx / "h.m2ts", "h.clpi": made, "t.m2ts": hevc})
    yield "ready, 2160 lines on a disc of 1080", disc([ready(R(clpi="u.clpi"))], more_files={"u.clpi": fx / "uhd.clpi"})
    short = data[:-192]
    counted = info[:56] + (len(short) // 192).to_bytes(4, "big") + info[60:]
    yield "ready, a last unit that is not whole", disc([ready(R())], more_files={"r.m2ts": short, "r.clpi": counted})
    for n in (0, 4, 7):
        at = 192 * spn[n] + 4
        yield f"ready, key frame {n} is none", disc([ready(R(), chapters=[0, 0.5 * n + 0.07])], more_files={
            "r.m2ts": data[:at] + b"\0" + data[at + 1:]})

    # subtitles moved
    pic = (bytes([1, 2] * 50), 10, 10, 100, 200)
    pal = pgs.picture_palette([(255, 0, 0, 255), (0, 255, 0, 128)])
    track = fx / "s.sup"
    pgs.write_sup(str(track), [(1.0, 2.0, pic, pal), (3.0, 4.5, pic, pal), (5.0, 6.0, pic, pal)], (1920, 1080), forced=True)
    sup = track.read_bytes()

    def moved(by, d=sup):
        return Case(["shiftsup", "s.sup", str(by), "o.sup"], {"s.sup": d})
    for by in (0, 1, 90000, 2**32 - 540001, 2**32 - 540000, 2**32 - 1, -1, -89999, -90000, -90001, -135000, -180000,
               -200000, -270000, -300000, -540000, -540001, -2**40):
        yield f"shiftsup, {by}", moved(by)
    # as a clip has them: decoding times, and an acquisition point after a normal set
    timed = bytearray(sup[60:])
    i = timed.index(b"PG") if timed[:2] != b"PG" else 0
    timed, n = timed[i:], 0
    pos = 0
    while pos < len(timed):
        timed[pos + 6:pos + 10] = (int.from_bytes(timed[pos + 2:pos + 6], "big") - 900).to_bytes(4, "big")
        if timed[pos + 10] == pgs.PCS:
            timed[pos + 13 + 7] = (0x80, 0x00, 0x40)[n % 3]
            n += 1
        pos += 13 + int.from_bytes(timed[pos + 11:pos + 13], "big")
    for by in (0, 500, -90500, -180001, -280000, -500000, 2**32 - 540000):
        yield f"shiftsup, with decoding times, {by}", moved(by, bytes(timed))
    for n in (0, 1, 2, 12, 13, 20, 24, 40, 60, len(sup) - 1):
        yield f"shiftsup, {n} bytes", moved(5, sup[:n])
    for at in (0, 10, 12, 60, 70):
        yield f"shiftsup, byte {at} changed", moved(5, sup[:at] + bytes([sup[at] ^ 0x91]) + sup[at + 1:])
    for argv in ([], ["a", "1"], ["a", "x", "b"], ["a", "1", "b", "c"], ["-h"]):
        yield f"argv shiftsup {' '.join(argv)}", Case(["shiftsup", *argv], status_only=True)


def cut_file(fx, data):
    path = fx / "x.m2ts"
    path.write_bytes(data)
    return path


@unittest.skipUnless(CARGO, "needs cargo")
class TestReadyClips(Parity):
    def test_cases(self):
        with tempfile.TemporaryDirectory(prefix="bdmvkit-parity-ready-") as tmp:
            n = self.run_cases(ready_cases(Path(tmp)))
        self.assertGreater(n, 250)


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
    enc("two", 4, chapters=[0, 1, 2.5], audio=[AudioTrack(), AudioTrack(None, "lpcm")])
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
    # the subtitle track as ffmpeg reads it back out of the clip, and pictures
    # ffmpeg draws (testsrc2, its alpha from its red) for cues and buttons
    ffmpeg("-i", str(fx / "subs.m2ts"), "-map", "0:s:1", "-c", "copy", str(fx / "ffsubs.sup"))
    alpha = "format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='if(lt(Y,{0}),0,r(X,Y))'"
    for name, size, t, top in (("ffhd", "1920x1080", 1, 800), ("ffbtn", "200x80", 2, 0), ("ffbtn2", "200x80", 7, 0)):
        ffmpeg("-f", "lavfi", "-i", f"testsrc2=s={size}:d=10", "-ss", str(t), "-frames:v", "1",
               "-vf", alpha.format(top), "-pix_fmt", "rgba", "-f", "rawvideo", str(fx / f"{name}.rgba"))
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
    # discs of these clips (the refusals are the synthetic cases')
    clips = {"a.m2ts": fx / "two.m2ts", "b.m2ts": fx / "i30.m2ts", "m.m2ts": fx / "menu.m2ts",
             "n.m2ts": fx / "menu.m2ts", "t.m2ts": fx / "silent.m2ts", "d.m2ts": fx / "dts.m2ts"}
    for name, case in program_cases(fx, clips):
        if "refuses" not in name and "wrap" not in name:       # (those are of synthetic clips)
            yield f"{name} (ffmpeg)", case
    ac3 = {"coding": AC3}
    yield "program, real pop-up, subtitles, 32 tracks, LPCM", prog(
        {"p.m2ts": fx / "popup.m2ts", "s.m2ts": fx / "subs.m2ts", "x.m2ts": fx / "tracks32.m2ts",
         "l.m2ts": fx / "lpcm.m2ts", "r.m2ts": fx / "rate.m2ts", "i.m2ts": fx / "i25.m2ts"},
        [T("1", "p.m2ts", chapters=[0, 1, 2.5], popup=True, popup_buttons=[B("a", "title:2"), B("b", "chapter:1:3")],
           audio=[ac3]),
         T("2", "s.m2ts", audio=[ac3], subtitles=[{"lang": "eng"}, {"lang": "jpn", "forced": True}]),
         T("3", "x.m2ts", audio=[{"coding": AC3, "lang": "eng", "channels": 6}] * 32),
         T("4", "l.m2ts", audio=[{"coding": LPCM, "rate": 48000}]), T("5", "r.m2ts", audio=[ac3]),
         T("6", "i.m2ts", fps=[25, 1], audio=[ac3], chapters=[0, 1.2])],
        first_play="playall")
    yield "readsup, the track ffmpeg read out of a clip", Case(["readsup", "x.sup"], {"x.sup": fx / "ffsubs.sup"})
    pics = {name: fx / name for name in ("ffhd.rgba", "ffbtn.rgba", "ffbtn2.rgba")}
    yield "sup, frames ffmpeg drew", Case(["sup", "spec.json", "out.sup"], {**pics, "spec.json": spec(
        cues=[S(1.0, 2.0, "ffhd.rgba"), S(2.1, 3.0, "ffhd.rgba", fill="#FFFF00"), S(2.9, 4.0, "ffhd.rgba")],
        forced=True)})
    yield "ig, buttons ffmpeg drew", Case(["ig", "spec.json", "out.sup"], {**pics, "spec.json": spec(
        buttons=[Btn("a", 100, 100, 200, 80, "ffbtn.rgba", activated="ffbtn2.rgba", commands=[JUMP]),
                 Btn("b", 400, 100, 200, 80, "ffbtn2.rgba", normal="ffbtn.rgba"),
                 Btn("c", 100, 300, 200, 80, "ffbtn2.rgba", nav={"left": "b"})], frame_rate=1, default="c")})


@unittest.skipUnless(CARGO and ENCODE_OK, "needs cargo and ffmpeg with libx264")
class TestFfmpeg(Parity):
    def test_cases(self):
        with tempfile.TemporaryDirectory(prefix="bdmvkit-parity-ff-") as tmp:
            fx = Path(tmp)
            names = ffmpeg_fixtures(fx)
            n = self.run_cases(ffmpeg_cases(fx, names))
        self.assertGreater(n, 90)


# -- the commands that run ffmpeg: encode and build ------------------------------------------

WRAPPER = """#!{python} -I
# {name} as bdmvkit runs it: its arguments logged to tools.log in the
# working folder (that folder and bdmvkit's temporary folders named
# <cwd> and <tmp>), then the real {name}
import json, os, re, sys
cwd = os.getcwd()
args = [re.sub({tmp!r}, "<tmp>", a.replace(cwd, "<cwd>")) for a in sys.argv[1:]]
with open(os.path.join(cwd, "tools.log"), "a", encoding="utf-8") as f:
    f.write("{name} " + json.dumps(args) + "\\n")
os.execv({real!r}, [{real!r}] + sys.argv[1:])
"""


def tool_fixtures(fx):
    """Clips bdmvkit encodes, sources, pictures and sound, and a folder of
    ffmpeg and ffprobe wrappers that log how they are called."""
    from bdmvkit import pgs
    from bdmvkit.encode import AudioTrack, encode_clip
    tools = fx / "bin"
    tools.mkdir()
    tmp = re.escape(tempfile.gettempdir()) + r"/bdmvkit-[a-z0-9_]{8}"
    for name in ("ffmpeg", "ffprobe"):
        w = tools / name
        w.write_text(WRAPPER.format(python=sys.executable, name=name, tmp=tmp, real=shutil.which(name)))
        w.chmod(0o755)
    (fx / "none").mkdir()

    def enc(name, seconds, rate="24000/1001", fps=(24000, 1001), **kw):
        src = source(fx / f"{name}.mp4", seconds, rate)
        encode_clip(src, str(fx / f"{name}.m2ts"), fps=fps, fast=True, **kw)
        os.remove(src)

    enc("p24", 3, chapters=[0, 1, 2])
    enc("i25", 2, "25", (25, 1))
    enc("two", 2, audio=[AudioTrack(), AudioTrack(None, "lpcm")])
    W, H = 1920, 1080
    rgba = bytearray(W * H * 4)
    for y in range(900, 960):
        rgba[4 * (y * W + 800):4 * (y * W + 1120)] = bytes([255, 255, 255, 255]) * 320
    sup = str(fx / "sub.sup")
    pgs.write_sup(sup, [(0.5, 1.5, pgs.indexed(bytes(rgba), W, H), pgs.palette("#FFFFFF", "#000000"))], (W, H))
    enc("subs", 2, sups=[sup])
    source(fx / "src.mp4", 2)
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24000/1001:duration=2", "-f", "lavfi", "-i",
           "sine=f=440:d=2:r=48000", "-f", "lavfi", "-i", "sine=f=660:d=1:r=48000", "-map", "0", "-map", "1",
           "-map", "2", "-c:a", "ac3", str(fx / "dual.mkv"))
    ffmpeg("-f", "lavfi", "-i", "sine=f=550:d=2:r=48000", "-c:a", "ac3", str(fx / "sound.ac3"))
    source(fx / "quiet.mp4", 2, tone=False)
    source(fx / "src25.mp4", 2, "25")
    source(fx / "motion.mp4", 2, size="320x180")
    ffmpeg("-f", "lavfi", "-i", "sine=f=330:d=2:r=48000", str(fx / "music.wav"))
    for name, colour, size in (("bg.png", "navy", "320x180"), ("btn.png", "red", "120x60"),
                               ("btn2.png", "green", "120x60"), ("btn3.png", "yellow", "60x30"),
                               ("wide.png", "white", "2000x60")):
        ffmpeg("-f", "lavfi", "-i", f"color=c={colour}:s={size}", "-frames:v", "1", str(fx / name))
    (fx / "notapicture.png").write_bytes(b"not a picture")
    (fx / "cut.png").write_bytes((fx / "bg.png").read_bytes()[:60])


def tool_cases(fx):
    path = f"{fx / 'bin'}:{os.environ.get('PATH', '')}"
    media = {n: fx / n for n in ("src.mp4", "quiet.mp4", "src25.mp4", "motion.mp4", "music.wav", "bg.png",
                                 "btn.png", "btn2.png", "btn3.png", "wide.png", "notapicture.png", "cut.png")}

    def encode(*argv, path=path):
        return Case(["encode", *argv], media, python=PYTHON_CLI, path=path)

    yield "encode, chapters", encode("src.mp4", "out.m2ts", "--fast", "--chapters", "0,1,1.5")
    yield "encode, a source without sound", encode("quiet.mp4", "out.m2ts", "--fast")
    yield "encode, 25 fps", encode("src25.mp4", "out.m2ts", "--fps", "25", "--fast", "--chapters", " 0.5 , ,1")
    yield "encode, 29.97 fps", encode("src.mp4", "out.m2ts", "--fps=30000/1001", "--fa")
    yield "encode, at medium", encode("src.mp4", "out.m2ts", "--chapters", "1")
    yield "encode, chapters out of order", encode("src.mp4", "out.m2ts", "--fast", "--chapters", "1.5,0.25,-1,nan,0")
    yield "encode, a chapter at infinity", encode("src.mp4", "out.m2ts", "--fast", "--chapters", "inf")
    yield "encode, 24 fps", encode("src.mp4", "out.m2ts", "--fps", "24")
    yield "encode, 60 fps", encode("src.mp4", "out.m2ts", "--fps", "60/1")
    yield "encode, fps not a number", encode("src.mp4", "out.m2ts", "--fps", "x")
    yield "encode, fps 25.0", encode("src.mp4", "out.m2ts", "--fps", "25.0")
    yield "encode, a chapter not a number", encode("src.mp4", "out.m2ts", "--chapters", "1,x")
    yield "encode, a missing source", encode("nothing.mp4", "out.m2ts", "--fast")
    yield "encode, a picture", encode("bg.png", "out.m2ts", "--fast")
    yield "encode, into a missing folder", encode("src.mp4", "no/out.m2ts", "--fast")
    yield "encode, without ffmpeg", encode("src.mp4", "out.m2ts", path=str(fx / "none"))
    for argv in ([], ["a"], ["a", "b", "c"], ["a", "b", "--fast=1"], ["a", "b", "--f", "25"], ["-h"],
                 ["a", "b", "--chapters"], ["a", "b", "--bogus"]):
        yield f"argv encode {' '.join(argv)}", Case(["encode", *argv], python=PYTHON_CLI, status_only=True)

    clips = {"p24.m2ts": fx / "p24.m2ts", "i25.m2ts": fx / "i25.m2ts", "two.m2ts": fx / "two.m2ts",
             "subs.m2ts": fx / "subs.m2ts"}

    def build(spec, *argv, name="disc.json", files=None, path=path):
        data = spec if isinstance(spec, bytes) else json.dumps(spec).encode()
        return Case(["build", name, "out", *argv], {**media, **clips, **(files or {}), name: data},
                    python=PYTHON_CLI, path=path)

    t24 = {"clip": "p24.m2ts", "chapters": [0, 1, 2]}
    btn = {"id": "play", "x": 160, "y": 700, "selected": "btn.png", "action": "title:1"}
    main = {"id": "main", "background": "bg.png", "buttons": [btn]}
    yield "build, one title", build({"titles": [t24]})
    yield "build, two titles one after the other", build({"titles": [t24, {"clip": "two.m2ts", "audio": [
        ["ac3", 2, "en"], ["lpcm", 2, "ja"]], "default_audio": 2}]})
    yield "build, each on its own", build({"titles": [t24, {"clip": "i25.m2ts", "fps": "25"}], "play_all": False})
    yield "build, a menu", build({"titles": [{**t24, "end": "menu:main"}], "menus": [main]}, "--fast")
    yield "build, a menu at medium", build({"titles": [t24], "menus": [main]})
    yield "build, two menus of many buttons", build({"titles": [t24, {"clip": "two.m2ts", "audio": [
        ["ac3", 2, "en"], ["lpcm", 2, "ja"]]}], "menus": [
        {**main, "buttons": [btn, {"id": "two", "x": 400, "y": 700, "selected": "btn.png", "activated": "btn2.png",
                                    "normal": "btn3.png", "action": "title:2"},
                             {"id": "more", "x": 640, "y": 700.9, "selected": "btn2.png", "action": "menu:more",
                              "nav": {"left": "two"}},
                             {"id": "sound", "x": "880", "y": 700, "selected": "btn3.png", "audio": 2,
                              "action": "title:2", "override": "menu:main"}],
         "default": "two", "prohibit": ["menu_call"]},
        {"id": "more", "background": "bg.png", "fps": "24000/1001",
         "buttons": [{"id": "back", "x": 0, "y": 0, "selected": "btn.png", "action": "menu:main", "auto": True}],
         "loop": 2, "end": "menu:main", "still": True}], "first_play": "title:1", "title_key": "menu:more"},
        "--fast")
    yield "build, a moving menu", build({"titles": [t24], "menus": [
        {**main, "background": "motion.mp4", "loop_point": 0.5, "loop": 2, "end": "title:1"}]}, "--fast")
    yield "build, a moving menu played once", build({"titles": [t24], "menus": [
        {**main, "background": "motion.mp4", "still": True}]}, "--fast")
    yield "build, a menu with music", build({"titles": [t24], "menus": [{**main, "music": "music.wav"}]}, "--fast")
    yield "build, a menu with music, 1.5 s", build({"titles": [t24], "menus": [
        {**main, "music": "music.wav", "seconds": 1.5, "loop_point": 1}]}, "--fast")
    yield "build, a 25 fps menu", build({"titles": [{"clip": "i25.m2ts", "fps": "25"}], "menus": [
        {**main, "fps": "25/1"}]}, "--fast")
    yield "build, a pop-up menu", build({"titles": [
        {"clip": "subs.m2ts", "subtitles": ["en"], "popup": {"buttons": [
            {"id": "sub", "x": 100, "y": 900, "selected": "btn.png", "action": "subtitle:1"},
            {"id": "off", "x": 300, "y": 900, "selected": "btn2.png", "action": "subtitle:0"},
            {"id": "again", "x": 500, "y": 900, "selected": "btn3.png", "action": "chapter:1:1"}],
            "default": "off"}}]}, "--fast")
    yield "build, a pop-up menu and a menu", build({"titles": [
        {**t24, "popup": {"buttons": [{"id": "m", "x": 10, "y": 10, "selected": "btn.png", "action": "menu:main"}]}},
        {"clip": "two.m2ts", "audio": [["ac3", 2, "en"], ["lpcm", 2, "ja"]], "popup": {"buttons": [
            {"id": "s", "x": 10, "y": 10, "selected": "btn.png", "action": "audio:2"}]}}], "menus": [main]}, "--fast")
    yield "build, playlists", build({"titles": [t24, {"clip": "two.m2ts", "audio": [["ac3", 2, "en"], ["lpcm", 2]]}],
                                     "playlists": [{"id": "all", "items": [1, [2], [1, 2], [1, 0, 2], ["2", None, 1]]},
                                                   {"id": "mix", "items": [1, 2], "order": "shuffle",
                                                    "end": "title:1"}],
                                     "first_play": "playlist:all"})
    # refusals and errors
    yield "build, no titles", build({})
    yield "build, a title without its clip", build({"titles": [{"chapters": [0]}]})
    yield "build, a missing clip", build({"titles": [{"clip": "nothing.m2ts"}]})
    yield "build, 24 fps", build({"titles": [{**t24, "fps": 24}]})
    yield "build, fps 25.0", build({"titles": [{**t24, "fps": 25.0}]})
    yield "build, an unknown codec", build({"titles": [{**t24, "audio": [["mp3", 2, "en"]]}]})
    yield "build, a codec that is a number", build({"titles": [{**t24, "audio": [[5, 2, "en"]]}]})
    yield "build, a codec as a word", build({"titles": [{**t24, "audio": ["ac3"]}]})
    yield "build, a track of two values", build({"titles": [{**t24, "audio": [["ac3", 2]]}]})
    yield "build, a track at 96 kHz", build({"titles": [{**t24, "audio": [["ac3", 2, "en", 96000]]}]})
    yield "build, no tracks", build({"titles": [{**t24, "audio": []}]})
    yield "build, default track 3", build({"titles": [{**t24, "default_audio": 3}]})
    yield "build, a subtitle track not in the clip", build({"titles": [{**t24, "subtitles": ["en"]}]})
    yield "build, a sound track not in the clip", build({"titles": [{**t24, "audio": [["ac3", 2, "en"]] * 2}]})
    yield "build, a playlist twice", build({"titles": [t24], "playlists": [{"id": "a", "items": [1]}] * 2})
    yield "build, a playlist without items", build({"titles": [t24], "playlists": [{"id": "a"}]})
    yield "build, a menu without buttons", build({"titles": [t24], "menus": [{**main, "buttons": []}]})
    yield "build, a menu twice", build({"titles": [t24], "menus": [main, main]})
    yield "build, a menu without its background", build({"titles": [t24], "menus": [
        {"id": "main", "buttons": [btn]}]})
    yield "build, a loop point before the start", build({"titles": [t24], "menus": [{**main, "loop_point": -1}]})
    yield "build, a still menu's loop point", build({"titles": [t24], "menus": [
        {**main, "loop_point": 1, "still": True}]})
    yield "build, a button outside the frame", build({"titles": [t24], "menus": [
        {**main, "buttons": [{**btn, "x": 1850}]}]}, "--fast")
    yield "build, a picture wider than the frame", build({"titles": [t24], "menus": [
        {**main, "buttons": [{**btn, "x": 0, "selected": "wide.png"}]}]}, "--fast")
    yield "build, a missing picture", build({"titles": [t24], "menus": [
        {**main, "buttons": [{**btn, "selected": "nothing.png"}]}]}, "--fast")
    yield "build, a file that is not a picture", build({"titles": [t24], "menus": [
        {**main, "buttons": [{**btn, "activated": "notapicture.png"}]}]}, "--fast")
    yield "build, a missing background", build({"titles": [t24], "menus": [{**main, "background": "no.png"}]},
                                               "--fast")
    yield "build, a background that is not a picture", build({"titles": [t24], "menus": [
        {**main, "background": "notapicture.png", "loop": 1}]}, "--fast")
    yield "build, a background cut short", build({"titles": [t24], "menus": [{**main, "background": "cut.png"}]},
                                                 "--fast")
    yield "build, missing music", build({"titles": [t24], "menus": [{**main, "music": "no.wav"}]}, "--fast")
    yield "build, a button without x", build({"titles": [t24], "menus": [
        {**main, "buttons": [{"id": "a", "y": 0, "selected": "btn.png"}]}]})
    yield "build, x not a number", build({"titles": [t24], "menus": [{**main, "buttons": [{**btn, "x": "left"}]}]})
    yield "build, a pop-up menu without buttons", build({"titles": [{**t24, "popup": {"buttons": []}}]})
    yield "build, an unknown action", build({"titles": [t24], "menus": [
        {**main, "buttons": [{**btn, "action": "title:9"}]}]}, "--fast")
    yield "build, without ffmpeg", build({"titles": [t24], "menus": [main]}, path=str(fx / "none"))
    yield "build, without ffmpeg, no menus", build({"titles": [t24]}, path=str(fx / "none"))
    yield "build, into a file", build({"titles": [t24]}, files={"out": b"x"})
    yield "build, a missing description", Case(["build", "nothing.json", "out"], python=PYTHON_CLI, path=path)
    yield "build, a description not JSON", build(b'{"titles": [}')
    yield "build, a description with a BOM", build(b'\xef\xbb\xbf{"titles": []}')
    yield "build, a description not UTF-8", build(b'{"titles": "\xe9"}')
    yield "build, CRLF line ends", build(b'{\r\n"titles": [{"clip": "p24.m2ts"}]\r\n}')
    yield "build, a description in a folder", build({"titles": [{"clip": "../p24.m2ts"}]}, name="d/disc.json")
    for argv in ([], ["a"], ["a", "b", "c"], ["a", "b", "--fast=1"], ["-h"], ["a", "b", "--bogus"]):
        yield f"argv build {' '.join(argv)}", Case(["build", *argv], python=PYTHON_CLI, status_only=True)

    # a disc description of the wrong JSON types: the same BdmvError
    bad = [[], "x", None, 1, {"first_play": 3}, {"titles": {}}, {"titles": None}, {"playlists": "a"},
           {"menus": 1}, {"titles": ["p24.m2ts"]}, {"video": "2160", "titles": [t24]},
           {"video": 2160, "titles": [t24]}]
    for t in ({"clip": None}, {"clip": ""}, {"clip": 5}, {"fps": None}, {"fps": [24000, 1001]}, {"fps": True},
              {"chapters": "0"}, {"chapters": [0, "1"]}, {"chapters": [True]}, {"chapters": None},
              {"audio": "ac3"}, {"audio": ["ac3"]}, {"audio": [[5, 2, "en"]]}, {"audio": [["ac3", 2]]},
              {"audio": [["ac3", 2.0, "en"]]}, {"audio": [["ac3", 2, 5]]}, {"audio": [["ac3", 2, None]]},
              {"audio": [["ac3", 2, "en", 48000.0]]}, {"audio": [["ac3", 2, "en", 48000, 1]]},
              {"audio": [{"codec": "ac3"}]}, {"subtitles": "en"}, {"subtitles": [1]}, {"end": 1},
              {"default_audio": "1"}, {"default_audio": 1.0}, {"default_audio": True}, {"forced_subtitle": "x"},
              {"prohibit": "menu"}, {"prohibit": [1]}, {"popup": [1]}, {"popup": {"buttons": "x"}},
              {"popup": {"buttons": [1]}}, {"popup": {"buttons": [btn], "default": 1}}, {"popup": 0},
              {"angles": "p24.m2ts"}, {"angles": [1]}, {"angles": [""]}, {"angles": [None]}, {"angles": None},
              {"end": None, "default_audio": None, "audio": [["ac3", 2, "en"]], "x": [1]}):
        bad.append({"titles": [{**t24, **t}]})
    for p in ([], {"id": 1, "items": [1]}, {"id": "a", "items": 1}, {"id": "a", "items": [True]},
              {"id": "a", "items": [[]]}, {"id": "a", "items": [[1, 2, 3, 4]]}, {"id": "a", "items": [[1.5]]},
              {"id": "a", "items": [[1, "2"]]}, {"id": "a", "items": [1], "order": None},
              {"id": "a", "items": [1], "end": []}):
        bad.append({"titles": [t24], "playlists": [p]})
    for m in ("m", {"id": None}, {"background": ""}, {"background": 1}, {"buttons": {}}, {"fps": 25.0},
              {"default": 1}, {"loop": 1.5}, {"loop": "2"}, {"end": 1}, {"prohibit": ["x", 2]}, {"seconds": "1"},
              {"music": 1}, {"loop_point": "1"}):
        bad.append({"titles": [t24], "menus": [m if isinstance(m, str) else {**main, **m}]})
    for b in ([], {"id": 1}, {"x": None}, {"x": [1]}, {"y": True}, {"selected": ""}, {"selected": None},
              {"activated": 1}, {"normal": []}, {"action": 1}, {"nav": []}, {"nav": {"up": 1}}, {"audio": 1.0},
              {"subtitle": "1"}, {"override": 1}, {"x": "160", "auto": "yes"}):
        bad.append({"titles": [t24], "menus": [{**main, "buttons": [b if isinstance(b, list) else {**btn, **b}]}]})
    # what only a program can have, and the values that say what is built anyway
    for key, values in (("video", ("1080p", "720", "2160", "1080", 1080, 1080.0, 720, None, "", True)),
                        ("ts_rate", (3_500_000, 0, None)), ("dynamic_range", ("hdr10", "sdr", 1, None)),
                        ("color_space", ("bt2020", "bt709")), ("ready", ([{}], [])), ("tail", ("a.m2ts", None)),
                        ("tail_audio", ([["ac3", 2, "en"]], [])), ("hold", (True, False)), ("transitions", ({"a": "b"}, {}))):
        bad += [{"titles": [{**t24, key: v}]} for v in values]
        if key in ("video", "transitions"):
            bad += [{"titles": [t24], key: v} for v in values]
    bad += [{"titles": [t24], "menus": [{**main, "dynamic_range": v}]} for v in ("hdr10", "sdr")]
    bad += [{"titles": [t24], "menus": [{**main, "buttons": [{**btn, "transition": v}]}]} for v in ("t", None, "")]
    bad.append({"titles": [{**t24, "popup": {"buttons": [{**btn, "transition": "t"}]}}]})
    for k, spec in enumerate(bad):
        yield f"build, strange JSON {k}: {json.dumps(spec)[:60]}", build(spec)

    # the driver's disc (Disc.write's move) and the forced subtitle track
    def disc(spec, *argv):
        return Case(["disc", "disc.json", "out", *argv], {**media, **clips, "disc.json": json.dumps(spec).encode()},
                    path=path)

    forced = {"clip": "subs.m2ts", "subtitles": ["en"], "forced_subtitle": 1}
    yield "build, a forced subtitle track", build({"titles": [forced]})
    yield "build, a forced and default subtitle track", build({"titles": [{**forced, "default_subtitle": 1}]})
    yield "build, forced subtitle track 2", build({"titles": [{**forced, "forced_subtitle": 2}]})
    yield "build, forced subtitle track 0", build({"titles": [{**forced, "forced_subtitle": 0}]})
    yield "disc, copied", disc({"titles": [t24, {"clip": "two.m2ts"}]})
    yield "disc, moved", disc({"titles": [t24, {"clip": "two.m2ts"}]}, "--move")
    yield "disc, a clip moved after its last use", disc({"titles": [t24, forced, t24]}, "--move")
    yield "disc, moved with a menu", disc({"titles": [t24], "menus": [main]}, "--move", "--fast")
    yield "disc, moved with a pop-up menu", disc({"titles": [{**t24, "popup": {"buttons": [btn]}}]}, "--fast",
                                                "--move")
    yield "disc, a refusal before anything moves", disc({"titles": [t24, {**forced, "forced_subtitle": 3}]},
                                                       "--move")
    yield "disc, a missing clip moved", disc({"titles": [{"clip": "nothing.m2ts"}]}, "--move")
    # written into the folder its clips are in
    inside = [f"out/BDMV/STREAM/{k:05d}.m2ts" for k in range(1, 4)]
    for name, spec in (
            ("a title's", {"titles": [t24, {**t24, "clip": inside[0]}]}),
            ("a menu made over a title's", {"titles": [{**t24, "clip": inside[1]}], "menus": [main]}),
            ("a pop-up menu made over a title's", {"titles": [{**t24, "popup": {"buttons": [btn]}},
                                                              {**t24, "clip": inside[0]}]}),
            ("a title over an angle", {"titles": [{**t24, "angles": [inside[0]]}]}),
            ("a menu's background", {"titles": [t24, t24], "menus": [{**main, "background": inside[2]}]}),
            ("one left where it is", {"titles": [{**t24, "clip": inside[0]}, t24]})):
        case = disc(spec, "--fast")
        case.files.update({path_: clips["p24.m2ts"] for path_ in inside})
        yield f"disc, over its own clips: {name}", case
    # multi-angle titles (each angle a clip of the title's length and tracks)
    angles = {"clip": "p24.m2ts", "chapters": [0, 1, 2], "angles": ["p24.m2ts", "p24.m2ts"]}
    yield "build, a title with angles", build({"titles": [angles, {"clip": "two.m2ts", "audio": [
        ["ac3", 2, "en"], ["lpcm", 2, "ja"]], "angles": ["two.m2ts"]}], "menus": [main],
        "playlists": [{"id": "p", "items": [[1, 2], 2]}]}, "--fast")
    yield "build, angles of no angles", build({"titles": [{**angles, "angles": []}]})
    yield "build, an angle of another length", build({"titles": [{**angles, "angles": ["two.m2ts"]}]})
    yield "build, an angle without the title's subtitles", build({"titles": [
        {"clip": "subs.m2ts", "subtitles": ["en"], "angles": ["subs.m2ts", "p24.m2ts"]}]})
    yield "build, an angle missing", build({"titles": [{**angles, "angles": ["nothing.m2ts"]}]})
    yield "build, angles and a pop-up menu", build({"titles": [{**angles, "popup": {"buttons": [btn]}}]})
    yield "disc, angles moved", disc({"titles": [angles, t24]}, "--move")
    for argv in ([], ["a"], ["a", "b", "c"], ["a", "b", "--move=1"], ["a", "b", "--bogus"], ["-h"]):
        yield f"argv disc {' '.join(argv)}", Case(["disc", *argv], status_only=True)

    # the driver's encodeclip: encode_clip's options
    sources = {**media, "dual.mkv": fx / "dual.mkv", "sound.ac3": fx / "sound.ac3", "sub.sup": fx / "sub.sup"}

    def clip(source="src.mp4", **spec):
        return Case(["encodeclip", "clip.json"],
                    {**sources, "clip.json": json.dumps({"source": source, "out": "out.m2ts", "fast": True,
                                                         **spec}).encode()}, path=path,
                    unread=["out.m2ts"] if spec.get("bitrate") else [])

    yield "encodeclip, the defaults", clip()
    yield "encodeclip, LPCM", clip(audio="lpcm")
    yield "encodeclip, 5.1 AC-3", clip(audio="ac3", channels=6)
    yield "encodeclip, copied sound", clip(audio="copy", source="dual.mkv")
    yield "encodeclip, three tracks", clip(audio=[{}, {"codec": "lpcm"}, {"source": "music.wav", "bitrate": 256000}])
    yield "encodeclip, a copied file", clip(audio=[{"source": "sound.ac3", "codec": "copy"}])
    yield "encodeclip, the second stream", clip(source="dual.mkv", audio=[{"stream": 1, "codec": "copy"},
                                                                           {"stream": 0, "channels": 6}])
    yield "encodeclip, the same file twice", clip(audio=[{"source": "music.wav"}, {"source": "music.wav",
                                                                                   "codec": "lpcm"}])
    yield "encodeclip, silence twice", clip(source="quiet.mp4", audio=[{}, {"codec": "lpcm"}])
    yield "encodeclip, a stream that is not there", clip(audio=[{"stream": 3}, {}])
    yield "encodeclip, a missing sound file", clip(audio=[{"source": "nothing.wav"}])
    yield "encodeclip, nothing to copy", clip(source="quiet.mp4", audio=[{"codec": "copy"}])
    yield "encodeclip, no stream 2 to copy", clip(audio=[{}, {"codec": "copy", "stream": 2}])
    yield "encodeclip, an unknown codec", clip(audio=[{}, {"codec": "dts"}])
    yield "encodeclip, an unknown codec as a word", clip(audio="mp3")
    yield "encodeclip, no tracks", clip(audio=[])
    yield "encodeclip, an empty source name", clip(audio=[{"source": ""}])
    yield "encodeclip, a subtitle stream", clip(sups=["sub.sup"], chapters=[0, 1])
    yield "encodeclip, two subtitle streams and two tracks", clip(sups=["sub.sup", "sub.sup"],
                                                                 audio=[{}, {"codec": "lpcm"}])
    yield "encodeclip, a missing subtitle stream", clip(sups=["nothing.sup"])
    yield "encodeclip, an average bit rate", clip(bitrate=4000000)
    yield "encodeclip, a bit rate with a fraction", clip(bitrate=4000000.5, fps=[25, 1], source="src25.mp4")
    yield "encodeclip, a bit rate of 0", clip(bitrate=0)
    yield "encodeclip, a bit rate over the peak", clip(bitrate=30000000, max_bps=20000000)
    yield "encodeclip, a bit rate of 0.0", clip(bitrate=0.0)
    yield "encodeclip, a lower peak", clip(max_bps=20000000, fast=False, chapters=[0.5])
    yield "encodeclip, 60 fps", clip(fps=[60, 1])
    yield "encodeclip, without ffmpeg", Case(["encodeclip", "clip.json"], {"clip.json": json.dumps(
        {"source": "src.mp4", "out": "out.m2ts", "audio": []}).encode()}, path=str(fx / "none"))
    for argv in ([], ["a", "b"], ["-h"]):
        yield f"argv encodeclip {' '.join(argv)}", Case(["encodeclip", *argv], status_only=True)


@unittest.skipUnless(CARGO and ENCODE_OK, "needs cargo and ffmpeg with libx264")
class TestTools(Parity):
    def test_cases(self):
        with tempfile.TemporaryDirectory(prefix="bdmvkit-parity-tools-") as tmp:
            fx = Path(tmp)
            tool_fixtures(fx)
            n = self.run_cases(tool_cases(fx))
        self.assertGreater(n, 80)


if __name__ == "__main__":
    unittest.main()
