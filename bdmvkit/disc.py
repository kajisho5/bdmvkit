"""A BDMV folder from encoded clips: titles with chapters, played from the
first one on (or each on its own), with their sound and subtitle tracks.

    disc = Disc()
    disc.add_title("feature.m2ts", chapters=[0, 300, 600], audio=[("ac3", 6, "en")],
                   subtitles=["en", "ja"])
    disc.add_title("extras.m2ts")
    disc.write("out")            # out/BDMV/...

Each title is a playlist with a chapter mark at every chapter (on the key
frame nearest to it: encode the clip with key frames there, as
encode.encode_clip does) and a movie object that plays it. First play and
the Top Menu key start title 1; with `play_all`, each title goes on to the
next when it ends. Clips are BDAV streams with the PIDs formats.py names.

Menus: a picture with buttons, each linked to a title, a chapter or
another menu:

    disc.add_menu("main", "menu.png", [
        MenuButton("play", 160, 700, "play.png", action="title:1"),
        MenuButton("scenes", 160, 800, "scenes.png", "scenes-lit.png", action="menu:scenes"),
    ])
    disc.add_title("feature.m2ts", end="menu:main")     # back to the menu at the end

A button's pictures are its selected (and activated) look, drawn over the
menu where it is; with a `normal` picture it is drawn there before it is
selected too. The arrow keys go to the nearest button that way unless
`nav` says otherwise. Each menu is an interactive title after the titles:
its picture held as a still, its buttons an IG stream (igs.py) in its clip.
With menus, first play and the Top Menu key open the first menu.
"""

import dataclasses
import os
import tempfile

from . import encode, hdmv, igs, program
from .errors import BdmvError
from .formats import AUDIO_PID, CODECS, FORMATS, HEIGHT, PG_PID, WIDTH, lang3, rate_code
from .m2ts import stream_pids
from .program import parse_action
from .nav import DIRS, Navigation, _write, chapter_marks, check_overwritten, write_program  # noqa: F401


@dataclasses.dataclass
class Title:
    clip: str                    # an encoded .m2ts
    fps: tuple = (24000, 1001)   # its frame rate: 24000/1001, 25/1 or 30000/1001
    chapters: list = dataclasses.field(default_factory=lambda: [0.0])   # starts, seconds
    audio: list = dataclasses.field(default_factory=lambda: [("ac3", 2, "und")])
    subtitles: list = dataclasses.field(default_factory=list)          # PG tracks: languages
    end: str = None              # the action after it (None: the next title with play_all)
    default_audio: int = None    # the sound track the disc starts with (1-based)
    default_subtitle: int = None  # the subtitle track shown when it starts (None: off)
    prohibit: list = dataclasses.field(default_factory=list)           # uops.KEYS names
    forced_subtitle: int = None  # the track of forced subtitles (pgs.write_sup forced)
    angles: list = dataclasses.field(default_factory=list)   # clips of angles 2, 3 ...


@dataclasses.dataclass
class MenuButton:
    id: str
    x: int                       # top-left on the 1920 x 1080 menu
    y: int
    selected: str                # picture files (PNG ...): selected,
    activated: str = None        # activated (default: the selected one),
    normal: str = None           # and before it is selected (default: nothing)
    action: str = None           # where it goes: an action (program.py), e.g. "title:2"
    nav: dict = dataclasses.field(default_factory=dict)    # direction -> button id
    auto: bool = False           # runs as soon as it is selected
    audio: int = None            # switch to this sound track (1-based) first
    subtitle: int = None         # ... and to this subtitle track (0: off)
    override: str = None         # the end action of the title it starts, instead of its own


@dataclasses.dataclass
class Menu:
    id: str
    background: str              # picture (or video) file, fitted into the HD frame
    buttons: list
    fps: tuple = (24000, 1001)
    default: str = None          # the button selected first (default: the first)
    loop: int = None             # held this many times its length, then `end`
    end: str = None
    prohibit: list = dataclasses.field(default_factory=list)
    seconds: float = None        # its clip's length (default: 1, or the video's or music's)
    music: str = None            # sound file played with it
    loop_point: float = None     # where it plays again from (seconds), with motion or music
    still: bool = False          # a video or music played once, its last picture held


def _check_streams(n, title):
    """The title's sound and subtitle tracks must be in its clip, and in
    each of its angles' clips, with the PIDs the playlist gives them
    (encode.encode_clip makes them so)."""
    want = [("audio", AUDIO_PID, k) for k in range(len(title.audio))] + \
        [("subtitle", PG_PID, k) for k in range(len(title.subtitles))]
    for clip in [title.clip] + list(title.angles):
        pids = stream_pids(clip)
        for kind, first, k in want:
            if first + k not in pids:
                raise BdmvError(f"title {n}: {kind} track {k + 1} is not in {clip} "
                                f"(no stream with PID {first + k:#06x})")


class Disc:
    """first_play: the action the disc starts with (default: the first menu,
    or title 1); title_key: the Top Menu key's (default: the same)."""

    def __init__(self, first_play=None, title_key=None):
        self.titles = []
        self.menus = []
        self.playlists = []
        self.popups = {}                 # title number -> (buttons, default)
        self.first_play = first_play
        self.title_key = title_key

    def add_title(self, clip, fps=(24000, 1001), chapters=(0.0,), audio=(("ac3", 2, "und"),),
                  subtitles=(), end=None, default_audio=None, default_subtitle=None,
                  prohibit=(), forced_subtitle=None, angles=()):
        """Add a title; returns its number (1-based), its id in actions
        ("title:2"). audio: (codec, channels, language[, rate]) per track,
        codec "ac3", "lpcm", "dts", "dtshd" (DTS-HD High Resolution) or
        "dtshd_ma" (DTS-HD Master Audio); languages are ISO 639-1 ("en") or
        639-2 ("eng") codes; rate 48000 (the default), or 96000 or 192000
        for LPCM and DTS-HD. end: the action when it ends (default: the next title
        with play_all). default_audio: the sound track the disc starts with;
        default_subtitle: the subtitle track shown from its start (else
        none); prohibit: remote keys it does not allow (uops.KEYS);
        forced_subtitle: the track of forced subtitles (written with
        pgs.write_sup(..., forced=True)), selected and not shown as the title
        starts when no track is the default, so that they appear.
        angles: the clips of the title's angles 2, 3 ... (the same scene
        seen otherwise, switched with the remote's Angle key; `clip` is
        angle 1), each encoded as `clip` is, with its tracks, frame rate and
        chapter key frames, and as long; an angle change is not seamless."""
        if tuple(fps) not in FORMATS:
            raise BdmvError(f"{fps[0]}/{fps[1]} fps has no Blu-ray format")
        for codec, _, _, *rate in audio:
            if codec not in CODECS:
                raise BdmvError(f"unknown audio codec {codec!r} "
                                f"({', '.join(CODECS)})")
            rate_code(CODECS[codec], *rate)
        if not audio:
            raise BdmvError("a title needs at least one audio track")
        for name, k, n in (("default_audio", default_audio, len(audio)),
                           ("default_subtitle", default_subtitle, len(subtitles)),
                           ("forced_subtitle", forced_subtitle, len(subtitles))):
            if k is not None and not 1 <= k <= n:
                raise BdmvError(f"{name} {k}: the title has {n} such tracks")
        self.titles.append(Title(clip, tuple(fps), list(chapters) or [0.0], list(audio),
                                 list(subtitles), end, default_audio, default_subtitle,
                                 list(prohibit), forced_subtitle, list(angles)))
        return len(self.titles)

    def add_playlist(self, playlist_id, items, order="sequential", end=None):
        """Add a playlist: items (title, first chapter, last chapter), or
        title numbers for whole titles, played one after another
        ("sequential"), picked at random as many times as there are items
        ("random"), or each once in a random order ("shuffle"). It is
        started by "playlist:<id>"."""
        if any(p.id == playlist_id for p in self.playlists):
            raise BdmvError(f"there is a playlist {playlist_id!r} already")
        out = []
        for it in items:
            n, first, last = (it, 1, None) if isinstance(it, int) else tuple(it) + (None,) * \
                (3 - len(it))
            out.append(program.PlaylistItem(str(n), first or 1, last))
        self.playlists.append(program.Playlist(playlist_id, out, order, end))

    def add_menu(self, menu_id, background, buttons, fps=(24000, 1001), default=None, loop=None,
                 end=None, prohibit=(), seconds=None, music=None, loop_point=None,
                 still=False):
        """Add a menu: `background` a picture or a video, `buttons`
        MenuButtons, `music` a sound file. The menu's clip (`seconds` long:
        by default 1, or as long as the video, else the music) is made when
        the disc is written (ffmpeg). A still menu holds its last picture;
        one with a video or music plays again, from `loop_point` (seconds)
        the second time round. With `loop`, it does so `loop` times (a
        still one holds its picture for its length each time), then `end`.
        With `still`, a menu with a video or music plays once and holds
        its last picture, its buttons working, instead of playing again (its
        play item's still mode: infinite, or its length with `loop`)."""
        if tuple(fps) not in FORMATS:
            raise BdmvError(f"{fps[0]}/{fps[1]} fps has no Blu-ray format")
        if any(m.id == menu_id for m in self.menus):
            raise BdmvError(f"there is a menu {menu_id!r} already")
        if not buttons:
            raise BdmvError(f"menu {menu_id!r} needs at least one button")
        if loop_point is not None and loop_point < 0:
            raise BdmvError(f"menu {menu_id!r}: loop point {loop_point} before the start")
        if still and loop_point is not None:
            raise BdmvError(f"menu {menu_id!r}: a still menu does not play again, "
                            "so it has no loop point")
        self.menus.append(Menu(menu_id, background, list(buttons), tuple(fps), default, loop,
                               end, list(prohibit), seconds, music, loop_point, bool(still)))

    def add_popup(self, title, buttons, default=None):
        """Give title `title` (its number) a pop-up menu: `buttons`
        (MenuButtons, their pictures placed on the 1920 x 1080 picture over
        the playing title) shown by the remote's Pop-up Menu key. A button
        that switches the sound or subtitle track closes the menu; one that
        goes elsewhere goes there. The menu's IG stream is muxed into the
        title's clip when the disc is written."""
        if not 1 <= title <= len(self.titles):
            raise BdmvError(f"there is no title {title}")
        if not buttons:
            raise BdmvError(f"title {title}: a pop-up menu needs at least one button")
        self.popups[title] = (list(buttons), default)

    def program(self, play_all=True, probe=False):
        """The disc as a program.Program (titles "1", "2" ...; menus with no
        clip yet: write makes them). With `probe`, menu backgrounds are read
        to tell videos from pictures (else they count as pictures)."""
        n_titles = len(self.titles)
        titles = []
        for n, t in enumerate(self.titles, 1):
            end = t.end or (f"title:{n + 1}" if play_all and n < n_titles else None)
            titles.append(program.Title(
                str(n), t.clip, t.fps, list(t.chapters),
                [program.Audio(CODECS[c], ch, _lang(lang), k == t.default_audio, *rate)
                 for k, (c, ch, lang, *rate) in enumerate(t.audio, 1)],
                [program.Subtitle(_lang(lang), k == t.default_subtitle, k == t.forced_subtitle)
                 for k, lang in enumerate(t.subtitles, 1)], end, list(t.prohibit),
                popup=n in self.popups,
                popup_buttons=[_button(b) for b in self.popups.get(n, ((), None))[0]],
                angles=list(t.angles)))
        menus = []
        for m in self.menus:
            still = m.still or not (m.music or (probe and _motion(m)))
            menus.append(program.Menu(
                m.id, None, [_button(b) for b in m.buttons], fps=m.fps, default=m.default,
                still=still,
                still_time=max(1, round(_seconds(m))) if still and m.loop is not None else None,
                loop_point=m.loop_point if not still else None, loop=m.loop, end=m.end,
                music=bool(m.music), prohibit=list(m.prohibit)))
        first_menu = f"menu:{self.menus[0].id}" if self.menus else None
        return program.Program(titles, list(self.playlists), menus,
                               first_play=self.first_play or first_menu,
                               title_key=self.title_key)

    def write(self, out_dir, move=False, play_all=True, fast=False):
        """Write the BDMV folder into `out_dir` (copying the clips into
        BDMV/STREAM, or moving them with `move`; menu clips are encoded,
        quickly with `fast`). Returns {"titles", "menus", "playlists",
        "chapters"}. `out_dir` is another folder than that of a disc the
        clips are on: a clip that would be written over one still to be read
        is refused, before anything is written."""
        if not self.titles:
            raise BdmvError("a disc needs at least one title")
        self.program(play_all).check()   # (before any file is read)
        prog = self.program(play_all, probe=True)
        for n, t in enumerate(self.titles, 1):
            _check_streams(n, t)
        nav = Navigation(prog)
        self._check_overwritten(out_dir)
        os.makedirs(os.path.join(out_dir, "BDMV", "STREAM"), exist_ok=True)
        for k, (m, pm) in enumerate(zip(self.menus, prog.menus), len(self.titles) + 1):
            pm.clip = os.path.join(out_dir, "BDMV", "STREAM", f"{k:05d}.m2ts")
            self._encode_menu(m, pm, nav, fast)
        for n, (buttons, default) in sorted(self.popups.items()):
            pt = prog.titles[n - 1]
            pt.clip = os.path.join(out_dir, "BDMV", "STREAM", f"{n:05d}.m2ts")
            self._add_popup(self.titles[n - 1], buttons, default, pt, nav)
        out = write_program(prog, out_dir, move=move)
        return {"titles": len(self.titles), "menus": len(self.menus),
                "playlists": out["playlists"], "chapters": out["chapters"]}

    def _check_overwritten(self, out_dir):
        """nav.check_overwritten for all that write does: the menus' clips
        and those with a pop-up menu are made in `out_dir` before
        write_program puts the others there."""
        plan = []
        for k, m in enumerate(self.menus, len(self.titles) + 1):
            plan += [("", k), (m.background, None)] + ([(m.music, None)] if m.music else [])
        for n in sorted(self.popups):
            plan += [("", n), (self.titles[n - 1].clip, None)]
        plan += [(t.clip, n) for n, t in enumerate(self.titles, 1) if n not in self.popups]
        angles = [a for t in self.titles for a in t.angles]
        check_overwritten(plan + list(zip(angles, range(len(self.titles) + len(self.menus) + 1, 1 << 30))),
                          out_dir)

    def _encode_menu(self, m, pm, nav, fast):
        """Menu `m`'s clip (pm.clip): its buttons' pictures read, the IG
        stream made with their commands and encoded with its picture."""
        buttons = _ig_buttons(f"menu {m.id!r}", m.buttons, pm.buttons, nav)
        _, frame_rate = FORMATS[m.fps]
        with tempfile.TemporaryDirectory(prefix="bdmvkit-") as work:
            sup = os.path.join(work, "menu.sup")
            with open(sup, "wb") as f:
                f.write(igs.ig_stream(buttons, frame_rate, default=m.default,
                                      follow_selection=nav.follows_selection(m.id)))
            encode.encode_menu(m.background, sup, pm.clip, m.fps, seconds=_seconds(m), fast=fast,
                               motion=_motion(m), music=m.music,
                               keys=[m.loop_point] if m.loop_point else [])


    def _add_popup(self, t, buttons, default, pt, nav):
        """The title's clip with its pop-up menu's IG stream, as pt.clip."""
        _, frame_rate = FORMATS[t.fps]
        ig = _ig_buttons(f"title {pt.id}'s pop-up menu", buttons, pt.popup_buttons, nav,
                         popup=True)
        with tempfile.TemporaryDirectory(prefix="bdmvkit-") as work:
            sup = os.path.join(work, "popup.sup")
            with open(sup, "wb") as f:
                f.write(igs.ig_stream(ig, frame_rate, default=default, popup=True))
            encode.add_ig_stream(t.clip, sup, pt.clip)


def _motion(m):
    """Whether menu m's background is a video (asked once)."""
    if not hasattr(m, "_motion"):
        m._motion = encode.is_video(m.background)
    return m._motion


def _seconds(m):
    if m.seconds is not None:
        return m.seconds
    if _motion(m):
        return encode.media_seconds(m.background)
    return encode.media_seconds(m.music) if m.music else 1.0


def _button(b):
    return program.Button(b.id, b.action, b.audio, b.subtitle, override=b.override)


def _ig_buttons(where, buttons, program_buttons, nav, popup=False):
    """MenuButtons as igs.Buttons: their pictures read, their commands the
    navigation's (in a pop-up menu, a button that only switches streams
    closes the menu too)."""
    out = []
    for b, pb in zip(buttons, program_buttons):
        w, h, sel = encode.picture(b.selected)
        if b.x < 0 or b.y < 0 or b.x + w > WIDTH or b.y + h > HEIGHT:
            raise BdmvError(f"{where}: button {b.id!r} ({w} x {h} at {b.x}, {b.y}) "
                            f"is not inside the {WIDTH} x {HEIGHT} frame")
        act = encode.picture(b.activated, (w, h))[2] if b.activated else None
        nor = encode.picture(b.normal, (w, h))[2] if b.normal else None
        commands = nav.button(pb) if b.action else []
        if popup and b.action and parse_action(b.action)[0] in ("audio", "subtitle"):
            commands.append(hdmv.popup_off())
        out.append(igs.Button(b.id, b.x, b.y, w, h, sel, act, nor, commands, dict(b.nav),
                              b.auto))
    return out


def _lang(code):
    code = (code or "").lower()
    return code if len(code) == 3 and code.isalpha() else lang3(code)


# -- a disc described as JSON (the `build` command) ----------------------------------------

def _fps(text):
    num, _, den = str(text).partition("/")
    return int(num), int(den or 1)


def _kind(v):
    """What a JSON value is, in words."""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true or false"
    if isinstance(v, (int, float)):
        return "a number"
    if isinstance(v, str):
        return "a string" if v else "an empty string"
    return "a list" if isinstance(v, list) else "an object"


# what a program.Program can say and a disc description cannot: key -> the
# values that ask for nothing else than what is built
_PROGRAM_ONLY = {"Program": {"video": ("1080", 1080), "transitions": ()},
                 "Title": {"video": ("1080", 1080), "ts_rate": (), "dynamic_range": ("sdr",),
                           "color_space": ("bt709",), "ready": (), "tail": (), "tail_audio": (), "hold": ()},
                 "Menu": {"dynamic_range": ("sdr",)}, "Button": {"transition": ()}}


def _check(spec):
    """The JSON types of a disc description, before anything is made: a
    BdmvError names the first value of the wrong type (a missing key that
    is needed is still a KeyError), or a key that only a Program can have,
    which would do nothing. Flags ("play_all", "auto", "still") are
    read as true or false whatever they are."""
    def fail(where, what, v):
        kind = _kind(v)
        if isinstance(v, list) and v:
            kind = f"a list of {len(v)} value{'s' if len(v) > 1 else ''}"
        raise BdmvError(f"the disc description: {where} must be {what}, not {kind}")

    def number(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    def whole(v):
        return isinstance(v, int) and not isinstance(v, bool)

    def text(v):
        return isinstance(v, str)

    def name(v):
        return isinstance(v, str) and v != ""

    def nav(v):
        return isinstance(v, dict) and all(text(x) for x in v.values())

    def is_list(v):
        return isinstance(v, list)

    def is_object(v):
        return isinstance(v, dict)

    def values(where, v, low, what, parts):
        """A list of `low` to len(parts) values, each (check, what, null)."""
        if not isinstance(v, list) or not low <= len(v) <= len(parts):
            fail(where, what, v)
        for k, (x, (ok, part, null)) in enumerate(zip(v, parts)):
            if not (x is None and null) and not ok(x):
                fail(f"{where}[{k}]", part, x)

    def each(where, v, ok, what):
        """Each value of list v: ok(where, value) checks it, or with `what`,
        ok(value) says whether it is that."""
        for k, x in enumerate(v):
            if what is None:
                ok(f"{where}[{k}]", x)
            elif not ok(x):
                fail(f"{where}[{k}]", what, x)

    TRACK = [(text, "a codec name", False), (whole, "a whole number", False),
             (text, "a language code", True), (whole, "a whole number", False)]
    ITEM = [(lambda v: whole(v) or text(v), "a title number", False),
            (whole, "a whole number", True), (whole, "a whole number", True)]

    def track(where, v):
        values(where, v, 3, "[codec, channels, language] or [codec, channels, language, rate]",
               TRACK)

    def item(where, v):
        if not whole(v):
            values(where, v, 1, "a title number or [title, first chapter, last chapter]", ITEM)

    LIST = (is_list, "a list", False)
    FPS = (lambda v: text(v) or number(v), 'a frame rate ("24000/1001")', False)
    WHOLE = (whole, "a whole number", True)
    ACTION = (text, "an action", True)
    # key: (check, what it must be, whether null is allowed, then for a list
    # what each value must be: a check and its words, or a check of its own)
    TOP = {"first_play": ACTION, "title_key": ACTION, "titles": LIST, "playlists": LIST,
           "menus": LIST}
    BUTTON = {"id": (text, "a string", False),
              "x": (lambda v: number(v) or text(v), "a number", False),
              "y": (lambda v: number(v) or text(v), "a number", False),
              "selected": (name, "a file name", False), "activated": (text, "a file name", True),
              "normal": (text, "a file name", True), "action": ACTION,
              "nav": (nav, "an object of button ids", False), "audio": WHOLE, "subtitle": WHOLE,
              "override": (text, "a string", True)}
    TITLE = {"clip": (name, "a file name", False), "fps": FPS,
             "chapters": (*LIST, number, "a number"), "audio": (*LIST, track, None),
             "subtitles": (*LIST, lambda x: x is None or text(x), "a language code"),
             "end": ACTION, "default_audio": WHOLE, "default_subtitle": WHOLE,
             "forced_subtitle": WHOLE, "prohibit": (*LIST, text, "a key name"),
             "angles": (*LIST, name, "a file name")}
    POPUP = {"buttons": LIST, "default": (text, "a button id", True)}
    PLAYLIST = {"id": (text, "a string", False), "items": (*LIST, item, None),
                "order": (text, "a string", False), "end": ACTION}
    MENU = {"id": (text, "a string", False), "background": (name, "a file name", False),
            "buttons": LIST, "fps": FPS, "default": (text, "a button id", True), "loop": WHOLE,
            "end": ACTION, "prohibit": (*LIST, text, "a key name"),
            "seconds": (number, "a number", True), "music": (text, "a file name", True),
            "loop_point": (number, "a number", True)}

    def check(where, o, keys):
        if not is_object(o):
            fail(where, "an object", o)
        for key, (ok, what, null, *elem) in keys.items():
            w = f"{where}.{key}" if where else key
            if key not in o or (o[key] is None and null):
                continue
            if not ok(o[key]):
                fail(w, what, o[key])
            if elem:
                each(w, o[key], *elem)

    def program_only(where, o, kind):
        for key, same in _PROGRAM_ONLY[kind].items():
            if o.get(key) and o[key] not in same:
                raise BdmvError(f"the disc description: {where + '.' if where else ''}{key} cannot be set in it; write "
                                f"such a disc with bdmvkit.nav.write_program (program.{kind}.{key})")

    def button(where, b):
        check(where, b, BUTTON)
        program_only(where, b, "Button")

    def buttons(where, o):
        each(where, o, button, None)

    if not is_object(spec):
        raise BdmvError(f"the disc description must be an object, not {_kind(spec)}")
    check("", spec, TOP)
    if spec.get("video") in ("2160", 2160):
        raise BdmvError('the disc description: a disc of 2160 lines cannot be built from it, as bdmvkit\'s own '
                        'encoder makes H.264 alone. Encode HEVC clips and write them with '
                        'bdmvkit.nav.write_program (Program.video "2160")')
    program_only("", spec, "Program")
    for n, t in enumerate(spec.get("titles", [])):
        check(f"titles[{n}]", t, TITLE)
        program_only(f"titles[{n}]", t, "Title")
        if t.get("popup"):
            check(f"titles[{n}].popup", t["popup"], POPUP)
            buttons(f"titles[{n}].popup.buttons", t["popup"].get("buttons", []))
    for n, p in enumerate(spec.get("playlists", [])):
        check(f"playlists[{n}]", p, PLAYLIST)
    for n, m in enumerate(spec.get("menus", [])):
        check(f"menus[{n}]", m, MENU)
        program_only(f"menus[{n}]", m, "Menu")
        buttons(f"menus[{n}].buttons", m.get("buttons", []))


def from_description(spec, base):
    """A Disc from a disc description (the JSON `build` reads: see
    __main__), its files relative to `base`; returns (disc, play_all)."""
    _check(spec)
    disc = Disc(spec.get("first_play"), spec.get("title_key"))
    for t in spec.get("titles", []):
        disc.add_title(os.path.join(base, t["clip"]), fps=_fps(t.get("fps", "24000/1001")),
                       chapters=t.get("chapters", [0]),
                       audio=[tuple(a) for a in t.get("audio", [["ac3", 2, "und"]])],
                       subtitles=t.get("subtitles", []), end=t.get("end"),
                       default_audio=t.get("default_audio"),
                       default_subtitle=t.get("default_subtitle"),
                       prohibit=t.get("prohibit", []), forced_subtitle=t.get("forced_subtitle"),
                       angles=[os.path.join(base, a) for a in t.get("angles", [])])
    for p in spec.get("playlists", []):
        disc.add_playlist(p["id"], p["items"], p.get("order", "sequential"), p.get("end"))

    def file(name):
        return os.path.join(base, name) if name else None

    def buttons(spec_buttons):
        return [MenuButton(b["id"], int(b["x"]), int(b["y"]), file(b["selected"]),
                           file(b.get("activated")), file(b.get("normal")), b.get("action"),
                           dict(b.get("nav", {})), bool(b.get("auto")), b.get("audio"),
                           b.get("subtitle"), b.get("override")) for b in spec_buttons]

    for n, t in enumerate(spec.get("titles", []), 1):
        if t.get("popup"):
            disc.add_popup(n, buttons(t["popup"]["buttons"]), t["popup"].get("default"))
    for m in spec.get("menus", []):
        disc.add_menu(m["id"], file(m["background"]), buttons(m["buttons"]),
                      fps=_fps(m.get("fps", "24000/1001")), default=m.get("default"),
                      loop=m.get("loop"), end=m.get("end"), prohibit=m.get("prohibit", []),
                      seconds=m.get("seconds"), music=file(m.get("music")),
                      loop_point=m.get("loop_point"), still=bool(m.get("still")))
    return disc, spec.get("play_all", True)
