"""Time the Python and the Rust implementations on the same clip.

    python rust/tools/bench.py [--minutes 3] [--runs 5] [--bitrate 20000000] [CLIP.m2ts]

Without CLIP, a 1080p clip of the given length is encoded with bdmvkit's own
encode_clip (ffmpeg and x264, 23.976 fps, AC-3, a key frame a second) at the
given video bit rate. Each command runs `--runs` times, Python
(tests/parity_cli.py) and Rust (rust/target/release/bdmvkit) in turn:
`scan` (m2ts.scan_m2ts: the key frames and the span of the pictures, what
the clip information and the chapter marks are made from) and `retype`
(m2ts.set_stream_types over the whole clip, a copy of it, as a disc with a
DTS-HD track does) and `program` (nav.write_program: one title of the clip
with a chapter a minute and an AC-3 track, the clip moved into place by a
hard link's rename, so what is timed is the scan and the navigation files).
Then `sup` (a subtitle track as oncemore's build makes one: 120 cues of HD
text frames, pgs.indexed, pgs.palette and pgs.write_sup) and `ig` (a menu
of 8 buttons, 400 x 100, in three states each of many colours:
igs.ig_stream with igs.quantize), on pictures ffmpeg draws, and `plan`
(the bdmvkit command: a chapter list of 1000 sessions on a BD-25, below
their floors, with its warnings), `encode` (the bdmvkit command: a
30-second 1080p source, --fast, a chapter every 10 seconds) and `build` (the
bdmvkit command: the clip as a title with a menu of 4 buttons, --fast),
whose time is mostly ffmpeg's. The outputs are checked to be the same
bytes."""

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def machine():
    cpu = platform.processor() or "?"
    try:
        for line in open("/proc/cpuinfo"):
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        out = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True)
        cpu = out.stdout.strip() or cpu
    return f"{platform.system()} {platform.machine()}, {os.cpu_count()} CPUs, {cpu}, Python {platform.python_version()}"


def timed(cmd, cwd):
    t = time.perf_counter()
    out = subprocess.run(cmd, cwd=cwd, check=True, capture_output=True,
                         env={**os.environ, "PYTHONPATH": str(ROOT)}).stdout
    return time.perf_counter() - t, out


def graphics(tmp):
    """The pictures and specs of `sup` and `ig`: white text with a black
    outline on a transparent HD frame (drawtext; testsrc2 without a font),
    and testsrc2 pictures for the buttons."""
    font = next((f for f in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                             "/System/Library/Fonts/Supplemental/Arial.ttf") if os.path.exists(f)), None)
    lines = ["The quick brown fox jumps over the lazy dog", "A subtitle of two lines, as most are",
             "Short", "Another line of text, near the bottom of the frame"]
    for k, text in enumerate(lines):
        if font:
            vf = (f"format=rgba,drawtext=fontfile={font}:text='{text}':fontsize=64:fontcolor=white:"
                  f"borderw=4:bordercolor=black:x=(w-text_w)/2:y=900")
            src = "color=c=black@0.0:s=1920x1080"
        else:
            vf = "format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='if(lt(Y,880),0,r(X,Y))'"
            src = "testsrc2=s=1920x1080"
        subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-f", "lavfi", "-i", src, "-frames:v", "1",
                        "-vf", vf, "-pix_fmt", "rgba", "-f", "rawvideo", str(tmp / f"cue{k}.rgba")], check=True)
    cues = [{"start": 2.0 * n, "end": 2.0 * n + 1.9, "rgba": f"cue{n % 4}.rgba"} for n in range(120)]
    (tmp / "sup.json").write_text(json.dumps({"cues": cues}))
    for k in range(24):
        subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=400x100:d=30",
                        "-ss", str(k), "-frames:v", "1", "-pix_fmt", "rgba", "-f", "rawvideo",
                        str(tmp / f"btn{k}.rgba")], check=True)
    buttons = [{"id": f"b{k}", "x": 200 + 600 * (k % 2), "y": 100 + 200 * (k // 2), "w": 400, "h": 100,
                "normal": f"btn{3 * k}.rgba", "selected": f"btn{3 * k + 1}.rgba", "activated": f"btn{3 * k + 2}.rgba",
                "commands": ["218100000000000100000000"]} for k in range(8)]
    (tmp / "ig.json").write_text(json.dumps({"buttons": buttons, "frame_rate": 1}))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("clip", nargs="?")
    ap.add_argument("--minutes", type=float, default=3)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--bitrate", type=int, default=20_000_000)
    args = ap.parse_args()
    subprocess.run(["cargo", "build", "--release", "--quiet", "--manifest-path", str(ROOT / "rust" / "Cargo.toml")],
                   check=True)
    rust = [str(ROOT / "rust" / "target" / "release" / "bdmvkit")]
    python = [sys.executable, str(ROOT / "tests" / "parity_cli.py")]
    tmp = Path(tempfile.mkdtemp(prefix="bdmvkit-bench-"))
    try:
        clip = args.clip
        if not clip:
            sys.path.insert(0, str(ROOT))
            from bdmvkit.encode import encode_clip
            seconds = int(args.minutes * 60)
            src = str(tmp / "source.mkv")
            subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-f", "lavfi", "-i",
                            f"testsrc2=size=1920x1080:rate=24000/1001:duration={seconds}", "-f", "lavfi", "-i",
                            f"sine=f=440:d={seconds}:r=48000", "-c:v", "libx264", "-preset", "ultrafast",
                            "-crf", "16", "-c:a", "flac", src], check=True)
            clip = str(tmp / "title.m2ts")
            encode_clip(src, clip, chapters=list(range(0, seconds, 60)), fast=True, bitrate=args.bitrate)
            os.remove(src)
        clip = os.path.abspath(clip)
        size = os.path.getsize(clip)
        print(f"machine: {machine()}")
        print(f"clip: {size / 2**20:.0f} MiB ({size // 192} source packets), {args.runs} runs each\n")
        print(f"{'command':8} {'python median':>14} {'min':>8} {'rust median':>12} {'min':>8} {'speed-up':>9}")
        scan = dict(line.split(" ", 1) for line in timed(rust + ["scan", clip], tmp)[1].decode().splitlines()[:3])
        seconds = int((int(scan["end_pts"]) - int(scan["first_pts"])) / 90000)
        spec = {"titles": [{"id": "1", "clip": "t.m2ts", "chapters": list(range(0, max(seconds, 1), 60)),
                            "audio": [{"coding": 0x81, "lang": "eng"}]}]}
        (tmp / "spec.json").write_text(json.dumps(spec))
        graphics(tmp)
        subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=size=1920x1080:rate=24000/1001:duration=30", "-f", "lavfi", "-i",
                        "sine=f=440:d=30:r=48000", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16",
                        "-c:a", "flac", str(tmp / "enc.mkv")], check=True)
        for k, colour in enumerate(("red", "green", "blue", "yellow")):
            subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-f", "lavfi", "-i",
                            f"color=c={colour}:s=300x80", "-frames:v", "1", str(tmp / f"b{k}.png")], check=True)
        os.link(clip, tmp / "feature.m2ts")
        (tmp / "disc.json").write_text(json.dumps({
            "titles": [{"clip": "feature.m2ts", "chapters": list(range(0, max(seconds, 1), 60)), "end": "menu:main"}],
            "menus": [{"id": "main", "background": "b0.png", "buttons": [
                {"id": f"b{k}", "x": 200 + 400 * k, "y": 800, "selected": f"b{k}.png",
                 "activated": f"b{(k + 1) % 4}.png", "action": "title:1"} for k in range(4)]}]}))
        (tmp / "chapters.txt").write_text("".join(f"{k // 6}:{k % 6 * 10:02d}:00 Session {k + 1}\n"
                                                  for k in range(1000)), encoding="utf-8")
        for name in ("scan", "retype", "program", "sup", "ig", "plan", "encode", "build"):
            times = {"python": [], "rust": []}
            outs = {}
            for _ in range(args.runs):
                for impl, cmd in (("python", python), ("rust", rust)):
                    if name in ("encode", "build"):
                        cmd = [sys.executable, "-m", "bdmvkit"] if impl == "python" else rust
                        target = tmp / f"{name}-{impl}"
                        shutil.rmtree(target, ignore_errors=True)
                        argv = (["encode", "enc.mkv", f"{target.name}.m2ts", "--fast", "--chapters", "0,10,20"]
                                if name == "encode" else ["build", "disc.json", target.name, "--fast"])
                        t, _ = timed(cmd + argv, tmp)
                        if name == "encode":
                            out = (tmp / f"{target.name}.m2ts").read_bytes()
                        else:
                            out = b"".join(p.relative_to(target).as_posix().encode() + b"\0" + p.read_bytes()
                                           for p in sorted(target.rglob("*")) if p.is_file())
                    elif name == "plan":
                        cmd = [sys.executable, "-m", "bdmvkit"] if impl == "python" else rust
                        t0 = time.perf_counter()
                        r = subprocess.run(cmd + ["plan", "chapters.txt", "--disc", "bd25", "--duration", "170:00:00"],
                                           cwd=tmp, capture_output=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
                        t, out = time.perf_counter() - t0, r.stdout + r.stderr + bytes([r.returncode])
                    elif name == "scan":
                        t, out = timed(cmd + ["scan", clip], tmp)
                    elif name in ("sup", "ig"):
                        t, out = timed(cmd + [name, f"{name}.json", f"out-{impl}.sup"], tmp)
                        out += (tmp / f"out-{impl}.sup").read_bytes()
                    elif name == "program":
                        out_dir = tmp / f"out-{impl}"
                        shutil.rmtree(out_dir, ignore_errors=True)
                        if os.path.exists(tmp / "t.m2ts"):
                            os.remove(tmp / "t.m2ts")
                        os.link(clip, tmp / "t.m2ts")
                        t, out = timed(cmd + ["program", "spec.json", out_dir.name, "--move"], tmp)
                        out = out + b"".join(p.relative_to(out_dir).as_posix().encode() + b"\0" + p.read_bytes()
                                             for p in sorted(out_dir.rglob("*"))
                                             if p.is_file() and p.suffix != ".m2ts")
                    else:
                        copy = tmp / f"{impl}.m2ts"
                        shutil.copyfile(clip, copy)
                        t, out = timed(cmd + ["retype", copy.name, "4352", "134"], tmp)
                        out = copy.read_bytes()
                    times[impl].append(t)
                    outs[impl] = out
            assert outs["python"] == outs["rust"], name
            p, r = statistics.median(times["python"]), statistics.median(times["rust"])
            print(f"{name:8} {p:13.2f}s {min(times['python']):7.2f}s {r:11.2f}s {min(times['rust']):7.2f}s "
                  f"{p / r:8.1f}x")
    finally:
        shutil.rmtree(tmp)


if __name__ == "__main__":
    main()
