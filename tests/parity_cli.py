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
  `m2ts.set_stream_types`, the clip changed in place.

Any other command line goes to `python -m bdmvkit` (`contract`,
`--version`). A BdmvError or an OSError is printed as `bdmvkit: ...` with
exit status 1, as bdmvkit's own command prints them."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bdmvkit import BdmvError, m2ts  # noqa: E402

COMMANDS = ("scan", "pids", "retype")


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
    args = p.parse_args(argv)
    try:
        {"scan": scan, "pids": pids, "retype": retype}[args.command](args)
    except (BdmvError, OSError) as e:
        print(f"bdmvkit: {getattr(e, 'message', e)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
