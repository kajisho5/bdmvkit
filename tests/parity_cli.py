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
  into OUT/BDMV/STREAM); prints what it returns.

The JSON of `program`: {"titles": [TITLE], "playlists": [{"id", "items":
[{"title", "first", "last"}], "order", "end"}], "menus": [{"id", "clip",
"buttons": [BUTTON], "fps", "default", "still", "still_time",
"loop_point", "loop", "end", "music", "prohibit"}], "first_play",
"title_key", "fps", "video", "transitions": {name: clip}}, a TITLE {"id",
"clip", "fps": [num, den], "chapters", "audio": [{"coding", "channels",
"lang", "default", "rate"}], "subtitles": [{"lang", "default", "forced"}],
"end", "prohibit", "popup", "popup_buttons": [BUTTON], "hold"}, a BUTTON
{"id", "action", "audio", "subtitle", "transition", "override"}; ids and
clips are required, every other key may be left out (the dataclasses'
defaults).

Any other command line goes to `python -m bdmvkit` (`contract`,
`--version`). A BdmvError or an OSError is printed as `bdmvkit: ...` with
exit status 1, as bdmvkit's own command prints them."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bdmvkit import BdmvError, m2ts, nav, program  # noqa: E402

COMMANDS = ("scan", "pids", "retype", "program")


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


def _program(spec):
    titles = [program.Title(
        t["id"], t["clip"], _fps(t.get("fps", [24000, 1001])), list(t.get("chapters", [0.0])),
        [program.Audio(a["coding"], a.get("channels", 2), a.get("lang", "und"), bool(a.get("default", False)),
                       a.get("rate", 48000)) for a in t.get("audio", [])],
        [program.Subtitle(s.get("lang", "und"), bool(s.get("default", False)), bool(s.get("forced", False)))
         for s in t.get("subtitles", [])],
        t.get("end"), list(t.get("prohibit", [])), bool(t.get("popup", False)),
        [_button(b) for b in t.get("popup_buttons", [])], bool(t.get("hold", False))) for t in spec["titles"]]
    playlists = [program.Playlist(p["id"], [program.PlaylistItem(i["title"], i.get("first", 1), i.get("last"))
                                            for i in p["items"]], p.get("order", "sequential"), p.get("end"))
                 for p in spec.get("playlists", [])]
    menus = [program.Menu(m["id"], m["clip"], [_button(b) for b in m["buttons"]], _fps(m.get("fps")),
                          m.get("default"), bool(m.get("still", True)), m.get("still_time"), m.get("loop_point"),
                          m.get("loop"), m.get("end"), bool(m.get("music", False)), list(m.get("prohibit", [])))
             for m in spec.get("menus", [])]
    return program.Program(titles, playlists, menus, spec.get("first_play"), spec.get("title_key"),
                           _fps(spec.get("fps")), spec.get("video", "1080"), dict(spec.get("transitions", {})))


def write_program(args):
    with open(args.spec, encoding="utf-8") as f:
        spec = json.load(f)
    out = nav.write_program(_program(spec), args.out, move=args.move)
    print("\n".join([f"titles {out['titles']}", "playlists " + " ".join(out["playlists"]),
                     "chapters " + " ".join(map(str, out["chapters"]))]))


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
    args = p.parse_args(argv)
    try:
        {"scan": scan, "pids": pids, "retype": retype, "program": write_program}[args.command](args)
    except (BdmvError, OSError) as e:
        print(f"bdmvkit: {getattr(e, 'message', e)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
