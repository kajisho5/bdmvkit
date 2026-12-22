"""The command line of the Rust implementation (rust/), in Python: the same
commands, calling bdmvkit's own functions, so that tests/test_rust_parity.py
can run both on the same inputs and compare their bytes.

bdmvkit's own command (`python -m bdmvkit`) encodes clips and builds discs
with ffmpeg; the layers ported to Rust so far have no command of their own.
This driver adds, for them:

* `scan CLIP.m2ts [--video-pid N]`: what `m2ts.scan_m2ts` reads from a
  clip (its packets, the span of its pictures, its key frames), as text;
* `pids CLIP.m2ts`: `m2ts.stream_pids`, the streams of its program map
  table and their stream types;
* `retype CLIP.m2ts PID TYPE [PID TYPE ...] [--chunk BYTES]`:
  `m2ts.set_stream_types`, the clip changed in place;
* `program SPEC.json OUT [--move]`: `nav.write_program` for the
  `program.Program` a JSON file describes (its clips copied, or moved,
  into OUT/BDMV/STREAM); prints what it returns, and `nav.tailed`;
* `sup SPEC.json OUT`: a subtitle track as oncemore's build makes it
  (pgs.timeline over the cues, pgs.indexed and pgs.palette for a text cue's
  RGBA frame, pgs.picture_palette for a picture cue's own colours, then
  pgs.write_sup); prints the timeline;
* `readsup FILE.sup`: pgs.forced_flags and pgs.decode (which reads back
  with pgs.unrle), as text, each object's pixels as their zlib CRC-32;
* `ig SPEC.json OUT`: igs.ig_stream for buttons whose state pictures are
  raw RGBA files (igs.quantize and igs.auto_nav within), written to OUT;
* `readclpi FILE.clpi`: clip.read_clpi, as text;
* `cutclip CLIP.m2ts FILE.clpi FIRST END OUT.m2ts`: cut.cut_clip, the new
  clip's information written to OUT.m2ts.clpi; prints the rest of its Cut and
  what its `progress` was told;
* `shiftsup FILE.sup BY OUT.sup`: pgs.shift;
* `encodeclip SPEC.json`: encode.encode_clip with the options the `encode`
  command does not give (several sound tracks, LPCM or copied sound,
  subtitle streams, a peak and an average video bit rate);
* `disc DISC.json OUT [--move] [--fast]`: what `build` does, with
  Disc.write's `move` (the clips moved into OUT, not copied).

The JSON of `program`: {"titles": [TITLE], "playlists": [{"id", "items":
[{"title", "first", "last"}], "order", "end"}], "menus": [{"id", "clip",
"buttons": [BUTTON], "fps", "default", "still", "still_time",
"loop_point", "loop", "end", "music", "prohibit", "dynamic_range"}], "first_play",
"title_key", "fps", "video", "transitions": {name: clip}}, a TITLE {"id",
"clip", "fps": [num, den], "chapters", "audio": [{"coding", "channels",
"lang", "default", "rate"}], "subtitles": [{"lang", "default", "forced"}],
"end", "prohibit", "popup", "popup_buttons": [BUTTON], "hold", "angles":
[clip], "tail": clip, "tail_audio": as "audio", "video", "ts_rate",
"dynamic_range", "color_space", "ready": [{"clip", "clpi": FILE,
"streams": [[PID, the attributes in hex]], "first", "end", "connection"}]}
(of a ready one "connection" alone may be left out, and the title's "clip"
then), a BUTTON
{"id", "action", "audio", "subtitle", "transition", "override"}; ids and
clips are required, every other key may be left out (the dataclasses'
defaults).

The JSON of `sup`: {"size": [W, H], "forced", "cues": [{"start", "end",
"rgba": FILE, "fill", "outline"} or {"start", "end", "picture": FILE or
null, "w", "h", "x", "y", "colours": [[r, g, b, a]]}]}: a cue with "rgba"
is a text cue (a W x H RGBA frame), any other a picture cue (index bytes).
The JSON of `ig`: {"buttons": [{"id", "x", "y", "w", "h", "selected":
FILE, "activated": FILE, "normal": FILE, "commands": [24 hex digits],
"nav": {direction: id}, "auto"}], "frame_rate", "default", "popup",
"button_offset", "follow_selection", "size": [W, H]}.
The JSON of `encodeclip`: {"source", "out", "fps": [num, den], "chapters",
"audio": a codec or [{"source", "codec", "channels", "stream",
"bitrate"}], "channels", "sups", "max_bps", "fast", "bitrate"}; only
"source" and "out" are required. `disc` reads what `build` reads.

Any other command line goes to `python -m bdmvkit` (`contract`,
`--version`). A BdmvError or an OSError is printed as `bdmvkit: ...` with
exit status 1, as bdmvkit's own command prints them."""

import argparse
import json
import os
import sys
import types
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bdmvkit import BdmvError, clip, cut, encode, igs, m2ts, nav, pgs, program  # noqa: E402
from bdmvkit.disc import from_description  # noqa: E402
from bdmvkit.formats import MAX_VIDEO_BPS  # noqa: E402
from bdmvkit.playlist import StreamEntry  # noqa: E402

COMMANDS = ("scan", "pids", "retype", "program", "sup", "readsup", "ig", "readclpi", "cutclip", "shiftsup",
            "encodeclip", "disc")


def scan(args):
    s = m2ts.scan_m2ts(args.clip, args.video_pid)
    out = [f"packets {s.packets}", f"first_pts {s.first_pts}", f"end_pts {s.end_pts}",
           f"pcr_pid {s.pcr_pid}", f"entries {len(s.entries)}"]
    out += [f"{pts} {spn} {size}" for pts, spn, size in s.entries]
    print("\n".join(out))


def pids(args):
    print("\n".join(f"{pid:#06x} {t:#04x}" for pid, t in m2ts.stream_pids(args.clip).items()))


def retype(args):
    if len(args.pid_type) % 2:
        raise BdmvError("a PID and a stream type each")
    pairs = args.pid_type
    m2ts.set_stream_types(args.clip, dict(zip(pairs[::2], pairs[1::2])), chunk=args.chunk)


def _fps(v):
    return None if v is None else tuple(v)


def _button(b):
    return program.Button(b["id"], b.get("action"), b.get("audio"), b.get("subtitle"), b.get("transition"),
                          b.get("override"))


def _audio(tracks):
    return [program.Audio(a["coding"], a.get("channels", 2), a.get("lang", "und"), bool(a.get("default", False)),
                          a.get("rate", 48000)) for a in tracks]


def _ready(r):
    return program.ReadyPiece(r["clip"], _read(r["clpi"]), [StreamEntry(p, bytes.fromhex(a)) for p, a in r["streams"]],
                              r["first"], r["end"], r.get("connection", 1))


def _program(spec):
    titles = [program.Title(
        t["id"], t.get("clip") if t.get("ready") else t["clip"], _fps(t.get("fps", [24000, 1001])), list(t.get("chapters", [0.0])),
        _audio(t.get("audio", [])),
        [program.Subtitle(s.get("lang", "und"), bool(s.get("default", False)), bool(s.get("forced", False)))
         for s in t.get("subtitles", [])],
        t.get("end"), list(t.get("prohibit", [])), bool(t.get("popup", False)),
        [_button(b) for b in t.get("popup_buttons", [])], bool(t.get("hold", False)),
        list(t.get("angles", [])), t.get("tail"),
        None if t.get("tail_audio") is None else _audio(t["tail_audio"]), t.get("video"), t.get("ts_rate"),
        t.get("dynamic_range", "sdr"), t.get("color_space"), [_ready(r) for r in t.get("ready", [])])
        for t in spec["titles"]]
    playlists = [program.Playlist(p["id"], [program.PlaylistItem(i["title"], i.get("first", 1), i.get("last"))
                                            for i in p["items"]], p.get("order", "sequential"), p.get("end"))
                 for p in spec.get("playlists", [])]
    menus = [program.Menu(m["id"], m["clip"], [_button(b) for b in m["buttons"]], _fps(m.get("fps")),
                          m.get("default"), bool(m.get("still", True)), m.get("still_time"), m.get("loop_point"),
                          m.get("loop"), m.get("end"), bool(m.get("music", False)), list(m.get("prohibit", [])),
                          m.get("dynamic_range", "sdr"))
             for m in spec.get("menus", [])]
    return program.Program(titles, playlists, menus, spec.get("first_play"), spec.get("title_key"),
                           _fps(spec.get("fps")), spec.get("video", "1080"), dict(spec.get("transitions", {})))


def write_program(args):
    with open(args.spec, encoding="utf-8") as f:
        spec = json.load(f)
    made = _program(spec)
    out = nav.write_program(made, args.out, move=args.move)
    print("\n".join([f"titles {out['titles']}", "playlists " + " ".join(out["playlists"]),
                     "chapters " + " ".join(map(str, out["chapters"])), "tailed " + " ".join(nav.tailed(made))]))


def _json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _read(path):
    if path is None:
        return None
    with open(path, "rb") as f:
        return f.read()


def sup(args):
    spec = _json(args.spec)
    size = spec.get("size", [1920, 1080])
    W, H = size[0], size[1]
    cues = [types.SimpleNamespace(start=c["start"], end=c["end"]) for c in spec["cues"]]
    times = pgs.timeline(cues)
    frames = []
    for c in spec["cues"]:
        if "rgba" in c:
            frames.append((pgs.indexed(_read(c["rgba"]), W, H),
                           pgs.palette(c.get("fill", "#FFFFFF"), c.get("outline", "#000000"))))
        else:
            idx = _read(c.get("picture"))
            frames.append((None if idx is None else (idx, c["w"], c["h"], c["x"], c["y"]),
                           pgs.picture_palette([tuple(k) for k in c.get("colours", [])])))
    pictures = [(span[0], span[1], pic, entries) for span, (pic, entries) in zip(times, frames) if span is not None]
    pgs.write_sup(args.out, pictures, (W, H), bool(spec.get("forced", False)))
    print("\n".join(["-" if span is None else f"{span[0]} {span[1]}" for span in times]
                    + [f"pictures {sum(p[2] is not None for p in pictures)}"]))


def readsup(args):
    data = _read(args.sup)
    flags = pgs.forced_flags(data)
    out = ["forced " + "".join("1" if f else "0" for f in flags)]
    for pts, pics, pal in pgs.decode(data):
        out.append(f"{pts} objects {len(pics)} palette {len(pal)}")
        out += [f"  {x} {y} {w} {h} {zlib.crc32(px):08x}" for x, y, w, h, px in pics]
        out += [f"  {k}: " + " ".join(map(str, v)) for k, v in pal.items()]
    print("\n".join(out))


def ig(args):
    spec = _json(args.spec)
    buttons = [igs.Button(b["id"], b["x"], b["y"], b["w"], b["h"], _read(b["selected"]), _read(b.get("activated")),
                          _read(b.get("normal")), [bytes.fromhex(c) for c in b.get("commands", [])],
                          dict(b.get("nav", {})), bool(b.get("auto", False))) for b in spec["buttons"]]
    size = spec.get("size", [1920, 1080])
    data = igs.ig_stream(buttons, spec["frame_rate"], default=spec.get("default"), popup=bool(spec.get("popup")),
                         button_offset=spec.get("button_offset", 0),
                         follow_selection=bool(spec.get("follow_selection")), size=(size[0], size[1]))
    with open(args.out, "wb") as f:
        f.write(data)
    print(f"buttons {len(buttons)} bytes {len(data)}")


def readclpi(args):
    c = clip.read_clpi(_read(args.clpi))
    out = [f"version {c.version.decode()} rate {c.ts_rate} packets {c.packets}",
           f"sequences {' '.join(map(str, c.sequences))} pcr {c.pcr_pid:#06x} pmt {c.pmt_pid:#06x}",
           f"from {c.start} to {c.end}", f"{c.kind.hex()} {c.ts_type.hex()}", c.program.hex()]
    out += [f"{s.pid:#06x} {s.kind or '-'} {s.lang.hex()} {s.attributes.hex()}" for s in c.streams]
    out += [f"{pts} {spn} {code}" for pts, spn, code in c.entries]
    print("\n".join(out))


def cutclip(args):
    seen = []
    made = cut.cut_clip(args.clip, _read(args.clpi), args.first, args.end, args.out,
                        lambda done, of: seen.append(f"{done} of {of}"))
    with open(args.out + ".clpi", "wb") as f:
        f.write(made.clpi)
    print("\n".join([f"packets {made.packets} from {made.start} to {made.end}"] + seen))


def shiftsup(args):
    data = pgs.shift(_read(args.sup), args.by)
    with open(args.out, "wb") as f:
        f.write(data)
    print(f"bytes {len(data)}")


def encodeclip(args):
    spec = _json(args.spec)
    audio = spec.get("audio", "ac3")
    if not isinstance(audio, str):
        audio = [encode.AudioTrack(a.get("source"), a.get("codec", "ac3"), a.get("channels", 2),
                                   a.get("stream", 0), a.get("bitrate")) for a in audio]
    encode.encode_clip(spec["source"], spec["out"], fps=tuple(spec.get("fps", [24000, 1001])),
                       chapters=spec.get("chapters", []), audio=audio, channels=spec.get("channels", 2),
                       sups=spec.get("sups", []), max_bps=spec.get("max_bps", MAX_VIDEO_BPS),
                       fast=bool(spec.get("fast")), bitrate=spec.get("bitrate"))
    print(spec["out"])


def disc(args):
    spec = _json(args.spec)
    d, play_all = from_description(spec, os.path.dirname(os.path.abspath(args.spec)))
    res = d.write(args.out, move=args.move, play_all=play_all, fast=args.fast)
    print(f"{args.out}: {res['titles']} title(s), {res['menus']} menu(s), chapters {res['chapters']}")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in COMMANDS:
        from bdmvkit.__main__ import main as bdmvkit_main
        return bdmvkit_main(argv)
    p = argparse.ArgumentParser(prog="bdmvkit")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("scan")
    s.add_argument("clip")
    s.add_argument("--video-pid", type=int, default=m2ts.VIDEO_PID)
    s = sub.add_parser("pids")
    s.add_argument("clip")
    s = sub.add_parser("retype")
    s.add_argument("clip")
    s.add_argument("pid_type", type=int, nargs="+")
    s.add_argument("--chunk", type=int, default=1 << 22)
    s = sub.add_parser("program")
    s.add_argument("spec")
    s.add_argument("out")
    s.add_argument("--move", action="store_true")
    s = sub.add_parser("readclpi")
    s.add_argument("clpi")
    s = sub.add_parser("cutclip")
    s.add_argument("clip")
    s.add_argument("clpi")
    s.add_argument("first", type=int)
    s.add_argument("end", type=int)
    s.add_argument("out")
    s = sub.add_parser("shiftsup")
    s.add_argument("sup")
    s.add_argument("by", type=int)
    s.add_argument("out")
    for name in ("sup", "ig"):
        s = sub.add_parser(name)
        s.add_argument("spec")
        s.add_argument("out")
    s = sub.add_parser("readsup")
    s.add_argument("sup")
    s = sub.add_parser("encodeclip")
    s.add_argument("spec")
    s = sub.add_parser("disc")
    s.add_argument("spec")
    s.add_argument("out")
    s.add_argument("--move", action="store_true")
    s.add_argument("--fast", action="store_true")
    args = p.parse_args(argv)
    try:
        {"scan": scan, "pids": pids, "retype": retype, "program": write_program, "sup": sup, "readsup": readsup,
         "readclpi": readclpi, "cutclip": cutclip, "shiftsup": shiftsup, "ig": ig, "encodeclip": encodeclip, "disc": disc}[args.command](args)
    except (BdmvError, OSError) as e:
        print(f"bdmvkit: {getattr(e, 'message', e)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
