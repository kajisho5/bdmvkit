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
from .formats import MAX_ANGLES, MAX_AUDIO_TRACKS, rate_code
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
class Title:
    id: str
    clip: str                    # an encoded .m2ts
    fps: tuple = (24000, 1001)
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
    fps: tuple = None            # (None: the Program's)
    default: str = None          # button selected first (None: the first)
    still: bool = True           # its last picture held; else it plays again
    still_time: int = None       # a still menu that waits this long (whole seconds)
    loop_point: float = None     # where it plays again from (seconds)
    loop: int = None             # played this many times, then `end`
    end: str = None
    music: bool = False          # its clip carries a sound track
    prohibit: list = dataclasses.field(default_factory=list)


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
    video: str = "1080"          # "1080" or "720"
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
            for k, a in enumerate(t.audio, 1):
                try:
                    rate_code(a.coding, a.rate)
                except BdmvError as e:
                    raise BdmvError(f"title {t.id!r}, sound track {k}: {e.message}") from e
            if t.tail and t.tail_audio is not None and len(t.tail_audio) != len(t.audio):
                raise BdmvError(f"title {t.id!r}: its tail has {len(t.tail_audio)} sound tracks "
                                f"and the title {len(t.audio)}; the track a viewer chose must "
                                "be in both")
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
        if self.video not in ("1080", "720"):
            raise BdmvError(f"video {self.video!r}: a disc is \"1080\" or \"720\"")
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


_LANG = re.compile(r"[A-Za-z]{3}")


def _finite(t):
    """Whether a time is a number Python can round (not infinity or NaN)."""
    return not isinstance(t, float) or math.isfinite(t)


def transition_key(button):
    """What a button with a transition does: buttons that play the same clip
    and then do the same share one transition on the disc."""
    return (button.transition, button.action, button.override, button.audio, button.subtitle)
