"""What a disc holds and where each thing leads: the model nav.py writes.

A Program is the disc's titles (encoded clips with chapters, sound and
subtitle tracks), its playlists (titles or ranges of their chapters played
one after another, in order, at random or shuffled), its menus (clips that
carry their buttons as an IG stream, igs.ig_stream) and where everything
goes: actions.

Actions are strings:

    title:<id>            play a title from its start
    chapter:<id>:<n>      play a title from its chapter n (1-based)
    playlist:<id>         play a playlist
    playall               play every title, in order
    menu:<id>             open a menu
    menu:<id>:<button>    open a menu with that button selected
    lastmenu              the menu shown last
    resume                go on with the title a menu was opened over
    audio:<n>             switch to sound track n (a button's action)
    subtitle:<n> | off    switch to subtitle track n, or off
    stop                  stop
"""

import dataclasses
import math
import re

from .errors import BdmvError
from .formats import (AUDIO_PID, COLOR_SPACES, DYNAMIC_RANGES, MAX_ANGLES, MAX_AUDIO_TRACKS, PG_PID,
                      TS_RATE, VIDEO_PID, rate_code)
from .uops import KEYS


def parse_action(s):
    """'menu:x' -> ('menu', 'x', None); 'menu:x:b' -> ('menu', 'x', 'b') (button b
    selected); 'chapter:t:2' -> ('chapter', 't', 2); 'stop';
    'audio:2' -> ('audio', None, 2); 'subtitle:off' -> ('subtitle', None, 0);
    'playall' -> ('playall', None, None); 'playlist:p' -> ('playlist', 'p', None);
    'resume' -> ('resume', None, None); 'lastmenu' -> ('lastmenu', None, None)."""
    if s in ("stop", "playall", "resume", "lastmenu"):
        return (s, None, None)
    kind, _, rest = s.partition(":")
    if kind == "chapter":
        tid, _, n = rest.rpartition(":")
        return ("chapter", tid, int(n))
    if kind in ("audio", "subtitle"):
        return (kind, None, 0 if rest == "off" else int(rest))
    if kind == "menu":
        mid, _, button = rest.partition(":")
        return ("menu", mid, button or None)
    return (kind, rest, None)


@dataclasses.dataclass
class Audio:
    """A sound track as the playlist declares it (the clip carries it with
    PID AUDIO_PID + its index, as encode.encode_clip muxes it)."""
    coding: int                  # formats.CODING_AC3, CODING_LPCM, CODING_DTS,
                                 # CODING_DTSHD or CODING_DTSHD_MA
    channels: int = 2
    lang: str = "und"            # ISO 639-2 ("eng")
    default: bool = False        # the disc starts with it (first play)
    rate: int = 48000            # 96000 or 192000: LPCM and DTS-HD only


@dataclasses.dataclass
class Subtitle:
    lang: str = "und"            # ISO 639-2
    default: bool = False        # shown when its title starts (else: subtitles off)
    forced: bool = False         # forced subtitles: selected, not shown, when its title
                                 # starts and no track is the default (pgs.write_sup forced)


@dataclasses.dataclass
class ReadyPiece:
    """A clip that is on a disc already, or a part of one (cut.cut_clip), used
    again as it is: a play item of its own in its title."""
    clip: str                    # the .m2ts, whole aligned units
    clpi: bytes                  # its clip information, written byte for byte
    streams: list                # playlist.StreamEntry: its video and the sound tracks and
    # (subtitle tracks the title has, each kind in the title's order. What is
    # not listed stays in the clip, and no player shows it)
    first: int                   # where it plays from (IN) and to (OUT): 45 kHz, on its own
    end: int                     # time line
    connection: int = 1          # connection_condition: 1, or 5 or 6 of a seamless join
    # (5 and 6 are for two clips that a disc plays one after the other so and
    # that follow each other here too, neither of them cut in between: what
    # such clips must fulfil is not checked. JP 4228767 B2, [0199], says that
    # the field tells whether two play items play on without a seam. No public
    # description found names its numbers, so that these are 5 and 6 rests on
    # none: hand on the number the clip's own disc has)


@dataclasses.dataclass
class Title:
    id: str
    clip: str                    # an encoded .m2ts
    fps: tuple = None            # its pictures' rate (None: 24000/1001)
    chapters: list = dataclasses.field(default_factory=lambda: [0.0])   # starts, seconds
    audio: list = dataclasses.field(default_factory=list)              # Audio
    subtitles: list = dataclasses.field(default_factory=list)          # Subtitle
    end: str = None              # action after it (None: stop)
    prohibit: list = dataclasses.field(default_factory=list)           # uops.KEYS names
    popup: bool = False          # its clip carries a pop-up menu (an IG stream)
    popup_buttons: list = dataclasses.field(default_factory=list)
    # (Buttons of a pop-up menu the Program writes into the clip, as
    # Disc.add_popup does; empty when the clip's IG stream is made elsewhere
    # from a menu's buttons)
    hold: bool = False           # each chapter a picture held until Next (a slideshow)
    angles: list = dataclasses.field(default_factory=list)
    # (Clips of its angles 2, 3 ...: the same scene seen otherwise, switched
    # with the remote's Angle key; `clip` is angle 1. Each is its own clip,
    # with the title's streams and the same span of picture times)
    tail: str = None             # a clip played after it (some seconds of black and silence)
    tail_audio: list = None      # Audio of that clip (None: the title's own)
    # (The tail is a play item of its own at the end of what plays, where a
    # menu or a stop follows, nav.with_tail: a player that goes on as soon as
    # it has read the last clip then cuts the tail and not the title. Titles
    # may share one clip)
    video: str = None            # its own kind of picture (None: the Program's video)
    # (TITLE_VIDEO: "1080p", 1080 lines progressive at 23.976, 50 or 59.94,
    # for a player of AVCHD Progressive; "1080" or "720" too)
    ts_rate: int = None          # its clips' transport rate, bytes/s (None: formats.ts_rate)
    dynamic_range: str = None    # "sdr" (None too) or "hdr10": on a disc of 2160 lines
    color_space: str = None      # "bt709" or "bt2020" there (None: HDR10 bt2020, SDR bt709)
    # (The picture, rate and range are those of all its clips: its angles'
    # and its tail's too)
    ready: list = dataclasses.field(default_factory=list)
    # (ReadyPiece: the title is these clips, used as they are, one after the
    # other, and has no `clip`, angles or pop-up menu. `chapters` count from
    # its start over all of them. `audio` and `subtitles` say which track is
    # the default or forced, one for each that the pieces list; fps, video,
    # ts_rate, dynamic_range, color_space and tail_audio are its tail's, whose
    # rate, picture and range are those of the last piece when it says none)


@dataclasses.dataclass
class Button:
    id: str
    action: str = None
    audio: int = None            # switch to this sound track (1-based) first
    subtitle: int = None         # ... and to this subtitle track (0: off)
    transition: str = None       # a clip (Program.transitions key) played before
    override: str = None         # the end action of the title it starts, instead of its own


@dataclasses.dataclass
class Menu:
    id: str
    clip: str                    # its picture and its buttons (IG stream), encoded
    buttons: list                # Button, in the order of the IG stream's buttons
    fps: tuple = None            # (None: the Program's; one is needed where
    # the first title's rate, the last resort, is none of the disc's `video`,
    # as after a "1080p" title at 59.94 on a "1080" disc)
    default: str = None          # button selected first (None: the first)
    still: bool = True           # its last picture held; else it plays again
    still_time: int = None       # a still menu that waits this long (whole seconds)
    loop_point: float = None     # where it plays again from (seconds)
    loop: int = None             # played this many times, then `end`
    end: str = None
    music: bool = False          # its clip carries a sound track
    prohibit: list = dataclasses.field(default_factory=list)
    dynamic_range: str = "sdr"   # "sdr" or "hdr10", its transitions' too: 2160 lines only


@dataclasses.dataclass
class PlaylistItem:
    title: str
    first: int = 1               # chapters first..last of it (1-based, inclusive)
    last: int = None


@dataclasses.dataclass
class Playlist:
    id: str
    items: list                  # PlaylistItem
    order: str = "sequential"    # "sequential", "random" or "shuffle"
    end: str = None


@dataclasses.dataclass
class Program:
    titles: list
    playlists: list = dataclasses.field(default_factory=list)
    menus: list = dataclasses.field(default_factory=list)
    first_play: str = None       # (None: title 1)
    title_key: str = None        # the Top Menu key (None: the first menu, or title 1)
    fps: tuple = None            # menus' and transitions' rate (None: the first title's)
    video: str = "1080"          # "1080", "720" or "2160" (Ultra HD Blu-ray: HEVC clips)
    transitions: dict = dataclasses.field(default_factory=dict)   # name -> encoded .m2ts

    def title(self, tid):
        return next(t for t in self.titles if t.id == tid)

    def menu(self, mid):
        return next(m for m in self.menus if m.id == mid)

    def playlist(self, pid):
        return next(p for p in self.playlists if p.id == pid)

    def actions(self):
        """Every action of the disc: first play, Title key, buttons and their
        overrides, menu, title and playlist end actions."""
        out = [self.first_play, self.title_key]
        for m in self.menus:
            out += [b.action for b in m.buttons] + [b.override for b in m.buttons]
            if m.loop is not None:
                out.append(m.end)
        out += [t.end for t in self.titles] + [p.end for p in self.playlists]
        for t in self.titles:
            out += [b.action for b in t.popup_buttons] + [b.override for b in t.popup_buttons]
        return [a for a in out if a]

    def buttons(self):
        """Every button: the menus', then the pop-up menus' of the titles."""
        return [b for m in self.menus for b in m.buttons] + \
            [b for t in self.titles for b in t.popup_buttons]

    @property
    def uses_playall(self):
        return "playall" in self.actions()

    @property
    def overrides(self):
        """End-action overrides buttons use, in a fixed order (1-based numbers
        in the override register)."""
        return sorted({b.override for b in self.buttons() if b.override})

    @property
    def link_transitions(self):
        """The transitions the disc plays: one per (clip, action, override,
        audio, subtitle) of a button, in menu and button order."""
        out = []
        for m in self.menus:
            for b in m.buttons:
                if b.transition and transition_key(b) not in out:
                    out.append(transition_key(b))
        return out

    def transition_menus(self, name):
        """The menus with a button that plays transition `name`."""
        return [m for m in self.menus if any(b.transition == name for b in m.buttons)]

    @property
    def plays_first(self):
        """The title or menu the disc starts with (first play; where that
        leads nowhere, or to a playlist, the title played)."""
        def reach(action):
            kind, ident, _ = parse_action(action or "stop")
            if kind == "menu":
                return self.menu(ident)
            if kind == "playlist":
                return self.title(self.playlist(ident).items[0].title)
            return self.title(ident) if kind in ("title", "chapter") else self.titles[0]

        if self.first_play == "lastmenu" and self.menus:
            # (no menu was shown yet: the player goes to the Top Menu)
            return reach(self.title_key or f"menu:{self.menus[0].id}")
        return reach(self.first_play)

    @property
    def entry_buttons(self):
        """{menu id: {button ids}} that links open with that button selected."""
        out = {}
        for a in self.actions():
            kind, mid, button = parse_action(a)
            if kind == "menu" and button:
                out.setdefault(mid, set()).add(button)
        return out

    def check(self):
        """BdmvError for what cannot be written: no titles, ids used twice,
        actions that lead nowhere, more sound tracks than a title can have,
        unknown keys."""
        if not self.titles:
            raise BdmvError("a disc needs at least one title")
        for kind, things in (("title", self.titles), ("menu", self.menus),
                             ("playlist", self.playlists)):
            ids = [x.id for x in things]
            for i in ids:
                if ids.count(i) > 1:
                    raise BdmvError(f"there are two {kind}s {i!r}")
        titles = {t.id: t for t in self.titles}
        menus = {m.id: m for m in self.menus}
        playlists = {p.id for p in self.playlists}
        for a in self.actions():
            kind, ident, n = parse_action(a)
            ok = (kind in ("stop", "playall", "resume", "lastmenu", "audio", "subtitle")
                  or (kind == "title" and ident in titles)
                  or (kind == "chapter" and ident in titles and n >= 1)
                  or (kind == "playlist" and ident in playlists)
                  or (kind == "menu" and ident in menus and
                      (n is None or n in [b.id for b in menus[ident].buttons])))
            if not ok:
                raise BdmvError(f"{a!r} leads nowhere on this disc")
        for p in self.playlists:
            if not p.items:
                raise BdmvError(f"playlist {p.id!r} has no items")
            if p.order not in ("sequential", "random", "shuffle"):
                raise BdmvError(f"playlist {p.id!r}: order {p.order!r}")
            for it in p.items:
                if it.title not in titles:
                    raise BdmvError(f"playlist {p.id!r}: no title {it.title!r}")
        for t in self.titles:
            if len(t.audio) > MAX_AUDIO_TRACKS:
                raise BdmvError(f"title {t.id!r} has {len(t.audio)} sound tracks; a Blu-ray "
                                f"title has at most {MAX_AUDIO_TRACKS}")
            for k, a in enumerate(() if t.ready else t.audio, 1):
                try:
                    rate_code(a.coding, a.rate)
                except BdmvError as e:
                    raise BdmvError(f"title {t.id!r}, sound track {k}: {e.message}") from e
            if t.tail and t.tail_audio is not None and len(t.tail_audio) != len(t.audio):
                raise BdmvError(f"title {t.id!r}: its tail has {len(t.tail_audio)} sound tracks "
                                f"and the title {len(t.audio)}; the track a viewer chose must "
                                "be in both")
            if t.ready:
                _check_ready(t)
        for x in self.titles + self.menus:
            for k in x.prohibit:
                if k not in KEYS:
                    raise BdmvError(f"{x.id!r}: unknown key {k!r} ({', '.join(KEYS)})")
        for m in self.menus:
            for b in m.buttons:
                if b.transition and b.transition not in self.transitions:
                    raise BdmvError(f"menu {m.id!r}, button {b.id!r}: no transition "
                                    f"{b.transition!r}")
        for t in self.titles:
            for b in t.popup_buttons:
                if b.transition:
                    raise BdmvError(f"title {t.id!r}: a pop-up menu's button ({b.id!r}) "
                                    "cannot play a transition")
        for t in self.titles:
            if len(t.angles) + 1 > MAX_ANGLES:
                raise BdmvError(f"title {t.id!r} has {len(t.angles) + 1} angles; a play item "
                                f"has at most {MAX_ANGLES} (number_of_angles is 8 bits)")
            if t.angles and t.popup:
                raise BdmvError(f"title {t.id!r}: a title with angles cannot have a pop-up menu "
                                "(its buttons would be in angle 1's clip alone)")
        if self.video not in TITLE_VIDEO:
            raise BdmvError(f"video {self.video!r}: a disc is \"1080\", \"720\" or \"2160\"")
        self._check_pictures()
        for t in self.titles:
            for c in t.chapters:
                if not _finite(c):
                    raise BdmvError(f"title {t.id!r}: a chapter at {c!r} is not a time in seconds")
            for lang in [a.lang for a in t.audio] + [s.lang for s in t.subtitles]:
                if not _LANG.fullmatch(lang):
                    raise BdmvError(f"title {t.id!r}: language {lang!r} is not a code of three "
                                    "letters (ISO 639-2)")
        for m in self.menus:
            if m.default and m.default not in [b.id for b in m.buttons]:
                raise BdmvError(f"menu {m.id!r}: its default {m.default!r} is not one of its buttons")
            if m.still_time is not None and not 0 <= m.still_time <= 0xFFFF:
                raise BdmvError(f"menu {m.id!r}: a still time of {m.still_time} s is outside "
                                "0 to 65535")
            if m.loop is not None and not 0 <= m.loop <= 0xFFFFFFFF:
                raise BdmvError(f"menu {m.id!r}: a loop count of {m.loop} is outside "
                                "0 to 4294967295")
            if m.loop_point is not None and not _finite(m.loop_point):
                raise BdmvError(f"menu {m.id!r}: a loop point at {m.loop_point!r} is not a time "
                                "in seconds")
        for p in self.playlists:
            for it in p.items:
                if it.first < 1 or (it.last is not None and it.last < it.first):
                    raise BdmvError(f"playlist {p.id!r}: chapters {it.first} to "
                                    f"{'the end' if it.last is None else it.last} of title "
                                    f"{it.title!r} are not a range (chapters count from 1)")


    def _check_pictures(self):
        """BdmvError for a title's or menu's picture that this disc cannot
        have: its kind, its transport rate, its dynamic range."""
        kinds, uhd = TITLE_VIDEO[self.video], self.video == "2160"
        for t in self.titles:
            if t.video is not None and t.video not in kinds:
                raise BdmvError(f"title {t.id!r}: video {t.video!r}: a title of a \"{self.video}\" disc is " +
                                " or ".join(f'"{k}"' for k in kinds))
            # (2160 lines: up to what the 32-bit field holds; no public
            # description named in the README gives a maximum)
            top = 0xFFFFFFFF if uhd else TS_RATE
            if t.ts_rate is not None and not (isinstance(t.ts_rate, int) and 0 < t.ts_rate <= top):
                raise BdmvError(f"title {t.id!r}: a transport rate of {t.ts_rate} bytes/s is outside "
                                f"1 to {top}")
        for kind, things in (("title", self.titles), ("menu", self.menus)):
            for x in things:
                dynamic_range = x.dynamic_range
                if dynamic_range is None and kind == "title":
                    dynamic_range = "sdr"
                if dynamic_range not in DYNAMIC_RANGES:
                    raise BdmvError(f"{kind} {x.id!r}: dynamic range {x.dynamic_range!r} is not "
                                    "\"sdr\" or \"hdr10\"")
                space = getattr(x, "color_space", None)
                if space is not None and space not in COLOR_SPACES:
                    raise BdmvError(f"{kind} {x.id!r}: colour space {space!r} is not \"bt709\" or "
                                    "\"bt2020\"")
                if not uhd and (dynamic_range != "sdr" or space == "bt2020"):
                    raise BdmvError(f"{kind} {x.id!r}: HDR10 and BT.2020 are for a disc of 2160 lines "
                                    f"(video \"2160\"), not \"{self.video}\"")
                if dynamic_range == "hdr10" and space == "bt709":
                    raise BdmvError(f"{kind} {x.id!r}: HDR10 is in BT.2020, not BT.709")
        for name in sorted({b.transition for m in self.menus for b in m.buttons if b.transition}):
            if len({m.dynamic_range for m in self.transition_menus(name)}) > 1:
                raise BdmvError(f"transition {name!r}: SDR and HDR10 menus share it; each needs a "
                                "clip of its own")


# the kinds of picture a title may have on a disc of each kind. A disc of 1080
# or 720 lines may hold titles of the other. One of 2160 lines has HEVC at
# 2160 alone here: how version 0300 says others is in no public description
TITLE_VIDEO = {"1080": ("1080", "1080p", "720"), "720": ("1080", "1080p", "720"),
               "2160": ("2160",)}

_LANG = re.compile(r"[A-Za-z]{3}")


# the PIDs of the streams a ready clip may list, by kind: the first and how many
READY_PIDS = {"video": (VIDEO_PID, 1), "audio": (AUDIO_PID, MAX_AUDIO_TRACKS), "pg": (PG_PID, 32)}


def _check_ready(title):
    """BdmvError for a title of ready clips that cannot be written, as far as
    it can be said without its files (nav.check_ready)."""
    for what, there in (("a clip of its own", title.clip), ("a pop-up menu", title.popup or title.popup_buttons),
                        ("pictures held until Next", title.hold), ("angles", title.angles)):
        if there:
            raise BdmvError(f"title {title.id!r} is made of clips used as they are; it cannot have {what} "
                            "as well")
    for k, piece in enumerate(title.ready, 1):
        where = f"title {title.id!r}, ready clip {k}"
        if piece.connection not in (1, 5, 6):
            raise BdmvError(f"{where}: a connection of {piece.connection}; it is 1, 5 or 6")
        if k == 1 and piece.connection != 1:
            raise BdmvError(f"{where}: a connection of {piece.connection}; the first clip joins none before "
                            "it, so its own is 1")
        if not 0 <= piece.first < piece.end <= 0xFFFFFFFF:
            raise BdmvError(f"{where}: from {piece.first} to {piece.end} (45 kHz) is not a span of time")
        pids, counts = [], dict.fromkeys(READY_PIDS, 0)
        for s in piece.streams:
            if len(s.attributes) != 5:
                raise BdmvError(f"{where}: stream {s.pid:#06x} has {len(s.attributes)} bytes of attributes, "
                                "not 5")
            if s.kind is None:
                raise BdmvError(f"{where}: stream {s.pid:#06x} is of type {s.attributes[0]:#04x}; a clip used "
                                "as it is lists its video, sound tracks and picture subtitles (buttons lead "
                                "into the disc they come from)")
            first, n = READY_PIDS[s.kind]
            if not first <= s.pid < first + n:
                raise BdmvError(f"{where}: stream {s.pid:#06x} of type {s.attributes[0]:#04x} is not in the "
                                f"PIDs {first:#06x} to {first + n - 1:#06x}")
            if s.pid in pids:
                raise BdmvError(f"{where}: stream {s.pid:#06x} is listed twice")
            pids.append(s.pid)
            counts[s.kind] += 1
        if not counts["video"]:
            raise BdmvError(f"{where}: its video (stream {VIDEO_PID:#06x}) is not listed")
        for kind, what, tracks in (("audio", "sound", title.audio), ("pg", "subtitle", title.subtitles)):
            if counts[kind] != len(tracks):
                raise BdmvError(f"{where} lists {counts[kind]} {what} track(s) and the title has "
                                f"{len(tracks)}; a track a viewer chose must be in every clip")


def _finite(t):
    """Whether a time is a number Python can round (not infinity or NaN)."""
    return not isinstance(t, float) or math.isfinite(t)


def transition_key(button):
    """What a button with a transition does: buttons that play the same clip
    and then do the same share one transition on the disc."""
    return (button.transition, button.action, button.override, button.audio, button.subtitle)
