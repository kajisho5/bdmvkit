"""A disc that asks for nothing 0.14 added (a title's own kind of picture or
transport rate, 2160 lines, a dynamic range) is written as 0.13.0 wrote it,
byte for byte: the navigation files and the clips, with their last units
filled. (That Rust writes the same as Python is tests/test_rust_parity.py's
matter.)"""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from bdmvkit import nav

from . import parity_cli
from .test_rust_parity import AC3, LPCM, B, T, clip, more

ENG = {"coding": AC3, "lang": "eng"}

# A disc of every kind of thing: titles with sound, subtitles, angles, tails
# and a pop-up menu, playlists in order and shuffled, menus with and without
# a loop, link transitions, at 23.976, 25 and 29.97; and a 720p disc
PROGRAMS = {
    "1080": {
        "titles": [
            T("1", chapters=[0, 1.0, 2.5], audio=[ENG, {"coding": LPCM, "lang": "jpn", "channels": 6}],
              subtitles=[{"lang": "eng"}, {"lang": "jpn", "default": True}], end="menu:main",
              angles=["a.m2ts", "a.m2ts"], tail="b.m2ts"),
            T("2", "b.m2ts", fps=[25, 1], audio=[ENG], prohibit=["next"], popup=True,
              popup_buttons=[B("s", "menu:main"), B("c", "chapter:1:2")]),
            T("3", "b.m2ts", fps=[30000, 1001], audio=[ENG], end="menu:main", tail="b.m2ts")],
        "menus": [
            {"id": "main", "clip": "m.m2ts", "buttons": [
                B("p", "title:1", transition="wipe"), B("q", "playlist:p"), B("r", "playlist:s"), B("a", "playall")]},
            {"id": "moving", "clip": "a.m2ts", "still": False, "loop_point": 0.5, "loop": 2, "end": "menu:main",
             "music": True, "buttons": [B("x", "title:2", override="menu:main", audio=1, subtitle=0)]}],
        "playlists": [{"id": "p", "items": [{"title": "2"}, {"title": "1", "first": 2}], "end": "menu:main"},
                      {"id": "s", "items": [{"title": "1"}, {"title": "3"}], "order": "shuffle"}],
        "transitions": {"wipe": "b.m2ts"}, "first_play": "menu:main"},
    "720": {
        "titles": [T("1", audio=[ENG]), T("2", "b.m2ts", fps=[25, 1]), T("3", "b.m2ts", fps=[60000, 1001])],
        "menus": [{"id": "m", "clip": "m.m2ts", "buttons": [B("p", "title:2")]}], "video": "720"},
}

# recorded with 0.13.0's code (git f2f735a)
DIGESTS = {"1080": "b88580b7b193a83fdc02ced2a0740874dead9896ee35ada6bbf5cc2de0551333",
           "720": "44cee5c92fd8136a5175a5adc2dda212d3ea94a1fd6b8fcf2c8b3cbee37444d6"}


def digest(root):
    h = hashlib.sha256()
    for path in sorted(p for p in Path(root).rglob("*") if p.is_file()):
        h.update(path.relative_to(root).as_posix().encode() + b"\0" + path.read_bytes())
    return h.hexdigest()


class OldBytes(unittest.TestCase):
    def test_a_program_without_the_new_fields(self):
        for name, spec in PROGRAMS.items():
            with self.subTest(name), tempfile.TemporaryDirectory(prefix="bdmvkit-old-") as tmp:
                for clip_name, data in (("a", clip(gops=30, every=7)), ("b", clip(gops=3) + more(n=5)),
                                        ("m", clip(gops=1, per_gop=1))):
                    Path(tmp, f"{clip_name}.m2ts").write_bytes(data)
                spec = json.loads(json.dumps(spec))
                for t in spec["titles"] + spec["menus"]:
                    t["clip"] = os.path.join(tmp, t["clip"])
                for t in spec["titles"]:
                    t["angles"] = [os.path.join(tmp, a) for a in t.get("angles", [])]
                    if "tail" in t:
                        t["tail"] = os.path.join(tmp, t["tail"])
                spec["transitions"] = {k: os.path.join(tmp, v) for k, v in spec.get("transitions", {}).items()}
                nav.write_program(parity_cli._program(spec), os.path.join(tmp, "out"), move=False)
                self.assertEqual(digest(os.path.join(tmp, "out")), DIGESTS[name])


if __name__ == "__main__":
    unittest.main()
