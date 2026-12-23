"""A Program (program.py) written as a BDMV folder: its titles, playlists and
menus as Blu-ray titles, the movie objects that play them, and the HDMV
commands every action turns into.

Blu-ray titles, in order: one per title, one per playlist, "play all" when
an action starts it, one per menu, then one per link transition (a clip a
button plays before doing what it does). Movie objects: one per Blu-ray
title, in title order; then first play; then the Top Menu key; then one per
(title, chapter) an action starts from; then one per end-action override.
The general registers the commands keep their state in are the *_REG
numbers below.
"""

import bisect
import dataclasses
import math
import os
import shutil

from .clip import clpi, read_clpi
from .cut import check_sequences, check_size, key_time
from .errors import BdmvError
from . import formats
from .formats import (AUDIO_PID, CODING_AC3, CODING_HEVC, DTS_CODINGS, H264, VERSION_2160,
                      VIDEO_PID, video_codes, video_stream)
from .hdmv import (add, goto, if_at_least, if_equal, if_not_equal, index_bdmv, jump_object,
                   jump_title, jump_title_reg, move, movie_objects, play_pl, play_pl_mark, resume,
                   rnd, set_button, set_streams, set_subtitles)
from .m2ts import fill_last_unit, missing_packets, scan_m2ts, set_stream_types, stream_pids
from .playlist import mpls
from .program import parse_action, transition_key
from .uops import mask

LAST_MENU_REG = 1              # GPR: title number of the menu shown last
ENTRY_REG = 2                  # GPR: button a link selects in the menu it opens (0 = none)
LOOP_REG = 3                   # GPR: times the current menu has played (menus with a loop count)
OVERRIDE_REG = 4               # GPR: end-action override k of the playing title (0 = none)
STREAMS_REG = 5                # GPR: 1 = the link chose the streams, the title keeps them
COUNT_REG = 6                  # GPR: items a random or shuffled playlist has played
PICK_REG = 7                   # GPR: the item it picked (1-based)
PLAYED_REG = 8                 # GPRs 8..: 1 = shuffle has played that item

PLAYS = ("title", "chapter", "playlist", "playall")      # actions that start playing

DIRS = ["BDMV/PLAYLIST", "BDMV/CLIPINF", "BDMV/STREAM", "BDMV/AUXDATA", "BDMV/BDJO",
        "BDMV/JAR", "BDMV/META", "BDMV/BACKUP/PLAYLIST", "BDMV/BACKUP/CLIPINF",
        "BDMV/BACKUP/BDJO", "CERTIFICATE/BACKUP"]


def _write(out_dir, rel, data):
    for base in ("BDMV", os.path.join("BDMV", "BACKUP")):
        with open(os.path.join(out_dir, base, rel), "wb") as f:
            f.write(data)


def chapter_marks(chapters, scan):
    """Chapter marks (45 kHz): each chapter on the key frame nearest to it,
    the first at the start of the clip."""
    marks = [scan.first_pts // 2]
    keys = [pts for pts, _, _ in scan.entries]
    for t in sorted(c for c in chapters if c > 0):
        want = scan.first_pts + round(t * 90000)
        near = min(keys, key=lambda k: abs(k - want))
        if near // 2 > marks[-1]:
            marks.append(near // 2)
    return marks


@dataclasses.dataclass
class Piece:
    """An encoded clip as the playlists see it."""
    clip: str             # clip name, e.g. "00001"
    video_format: int
    frame_rate: int
    audio: list           # [(coding, channels, lang3, rate)]
    pg: list              # subtitle tracks [lang3]
    marks: list           # chapter starts, 45 kHz on the clip's time line
    end: int              # end of the clip, 45 kHz
    ig: bool = False      # the clip carries buttons (a menu, or a pop-up menu)
    hold: bool = False    # every chapter its own item held as a still (a slideshow)
    still: object = 0     # 2: hold the last picture (a still menu); (1, s): for s seconds
    uo: int = 0           # UO mask: the remote keys it does not allow (uops.mask)
    angles: list = dataclasses.field(default_factory=list)   # clip names of angles 2, 3 ...
    tail: object = None   # the Piece played after it (with_tail)
    marked: bool = True   # its chapters are marks of the playlist (a tail's are not)
    video: object = H264  # formats.VideoStream: the clip's coding and colours
    ready: list = dataclasses.field(default_factory=list)    # a title of clips used as they are:
    # ((clip name, program.ReadyPiece) of each; `marks` are then on the time
    # line of the one that `places` names, 0 the first)
    places: list = dataclasses.field(default_factory=list)

    def item(self, first=1, last=None):
        """PlayItem covering chapters first..last (1-based, inclusive)."""
        start = self.marks[first - 1]
        stop = self.marks[last] if last and last < len(self.marks) else self.end
        item = (self.clip, start, stop, self.video_format, self.frame_rate, self.audio, self.pg,
                self.ig, self.still, self.uo)
        if self.video != H264:
            return item + (self.angles, self.video)
        return item + (self.angles,) if self.angles else item

    def items(self, first=1, last=None):
        """[(play item, the marks in it)] of chapters first..last."""
        if not self.ready:
            item = self.item(first, last)
            return [(item, [m for m in self.marks if self.marked and item[1] <= m < item[2]])]
        a, start = self.places[first - 1], self.marks[first - 1]
        b, stop = (self.places[last], self.marks[last]) if last and last < len(self.marks) else \
            (len(self.ready) - 1, self.end)
        out = []
        for k in range(a, b + 1):
            name, piece = self.ready[k]
            begin = start if k == a else piece.first
            end = stop if k == b else piece.end
            if begin < end:             # (a chapter may start with a clip, and the one before end there)
                # (joined as it says only to the clip before it, played to its end)
                out.append(((name, begin, end, self.video_format, self.frame_rate, [], [], False, 0, self.uo,
                             (), self.video, piece.streams, piece.connection if k > a else 1),
                            [m for p, m in zip(self.places, self.marks) if p == k and begin <= m < end]))
        return out


class Navigation:
    """The disc's Blu-ray titles, the movie objects that play them, and the
    commands an action (a button's, an end action, first play) turns into.
    A link transition's object plays it and then does what its button would
    have done."""

    def __init__(self, program):
        self.program = p = program
        titles = [("title", t.id, t.end) for t in p.titles]
        titles += [("playlist", x.id, x.end) for x in p.playlists]
        if p.uses_playall:
            titles.append(("playall", None, p.titles[-1].end))
        titles += [("menu", m.id, None) for m in p.menus]
        self.transitions = p.link_transitions
        titles += [("transition", k, None) for k in range(1, len(self.transitions) + 1)]
        self.titles = titles
        self.numbers = {f"{k}:{i}" if i is not None else k: n for n, (k, i, _) in enumerate(titles, 1)}
        chapters = []
        for a in p.actions():           # buttons, end actions, first play ...
            kind, tid, n = parse_action(a)
            if kind == "chapter" and (tid, n) not in chapters:
                chapters.append((tid, n))
        # random and shuffled playlists: a playlist file per item (after the
        # titles' own), played one by one in the order the object picks
        self.item_playlists = {}
        k = len(titles) + 1
        for x in p.playlists:
            if x.order != "sequential":
                self.item_playlists[x.id] = list(range(k, k + len(x.items)))
                k += len(x.items)
        self.first_play = len(titles)
        self.top_menu = len(titles) + 1
        self.chapter_objects = {key: len(titles) + 2 + k for k, key in enumerate(chapters)}
        # links that switch streams and then play: the title must not set its
        # own default subtitles over the chosen ones (_start)
        self.stream_links = any(
            (b.audio or b.subtitle is not None) and b.action and parse_action(b.action)[0] in PLAYS
            for b in p.buttons())

    def menu_number(self, menu_id):
        return self.numbers.get(f"menu:{menu_id}")

    def go(self, action):
        """Commands that go where `action` says, or [] (stop, or nowhere)."""
        kind, ident, n = parse_action(action or "stop")
        if kind == "chapter":
            if n == 1:
                return [jump_title(self.numbers[f"title:{ident}"])]
            return [jump_object(self.chapter_objects[(ident, n)])]
        if kind == "lastmenu":
            return [jump_title_reg(LAST_MENU_REG)] if self.program.menus else []
        if kind == "resume":
            return [resume()]
        if kind == "menu" and n:
            # that button selected: the menu's object picks it up (objects)
            ids = [b.id for b in self.program.menu(ident).buttons]
            return [move(ENTRY_REG, ids.index(n)), jump_title(self.numbers[f"menu:{ident}"])]
        key = f"{kind}:{ident}" if ident is not None else kind
        return [jump_title(self.numbers[key])] if key in self.numbers else []

    def button(self, b):
        """A menu button's commands: its streams, then its action; or, with a
        link transition, the transition (whose object then does them)."""
        if b.transition:
            k = self.transitions.index(transition_key(b)) + 1
            return [jump_title(self.numbers[f"transition:{k}"])]
        return self.link(b.action, b.override, b.audio, b.subtitle)

    def link(self, action, override=None, audio=None, subtitle=None):
        kind, _, n = parse_action(action or "stop")
        cmds = []
        audio = n if kind == "audio" else audio
        sub = n if kind == "subtitle" else subtitle
        if audio or sub is not None:
            cmds.append(set_streams(audio, sub))
            if kind in PLAYS:
                cmds.append(move(STREAMS_REG, 1))
        if kind not in ("audio", "subtitle"):
            if override:
                # the title's object takes the override when it ends (_ends)
                cmds.append(move(OVERRIDE_REG, self.program.overrides.index(override) + 1))
            elif self.program.overrides and kind in PLAYS:
                cmds.append(move(OVERRIDE_REG, 0))
            cmds += self.go(action)
        return cmds

    def _ends(self, end):
        """A title's commands after it played: an override a button set, else
        `end`. Overrides are objects of their own after the chapter ones."""
        p = self.program
        first = len(self.titles) + 2 + len(self.chapter_objects)
        out = []
        for k in range(1, len(p.overrides) + 1):
            out += [if_equal(OVERRIDE_REG, k), jump_object(first + k - 1)]
        return out + self.go(end)

    def _entry(self, menu):
        """For a menu that links open on a particular button: select that
        button, or else its default one, before it plays (its buttons follow
        the selection: igs.ig_stream(follow_selection=True))."""
        if menu.id not in self.program.entry_buttons:
            return []
        ids = [b.id for b in menu.buttons]
        default = ids.index(menu.default) if menu.default else 0
        return [if_not_equal(ENTRY_REG, 0), set_button(reg=ENTRY_REG),
                if_equal(ENTRY_REG, 0), set_button(default), move(ENTRY_REG, 0)]

    def follows_selection(self, menu_id):
        """Whether the menu's IG stream must take the selected button from
        the player (it is opened on a button)."""
        return menu_id in self.program.entry_buttons

    def _start(self, title):
        """Subtitles as the title starts: its default track, or none (with
        a forced track, that one selected and not shown, so that its forced
        subtitles appear); unless the link that started it chose them (a
        button with `subtitle`)."""
        keep = [move(STREAMS_REG, 0)] if self.stream_links else []
        if not title.subtitles:
            return keep
        on = next((k for k, sub in enumerate(title.subtitles, 1) if sub.default), 0)
        forced = next((k for k, sub in enumerate(title.subtitles, 1)
                       if getattr(sub, "forced", False)), 0)
        cmd = set_subtitles(on) if on or not forced else set_subtitles(forced, shown=False)
        if keep:
            return [if_equal(STREAMS_REG, 0), cmd] + keep
        return [cmd]

    def _picked(self, pl, numbers, base):
        """Commands playing a random or shuffled playlist's items, each its
        own playlist file (`numbers`), from command `base` of the object on.
        Random: as many picks as there are items, an item may come again;
        shuffle: each item once (a pick already played is picked again)."""
        n, shuffle = len(numbers), pl.order == "shuffle"
        cmds = [move(COUNT_REG, 0)] + ([move(PLAYED_REG + k, 0) for k in range(n)]
                                       if shuffle else [])
        top = base + len(cmds)
        size = 6 if shuffle else 3
        blocks = top + 3 + 2 * n + 1
        end = blocks + size * n
        cmds += [if_at_least(COUNT_REG, n), goto(end), rnd(PICK_REG, n)]
        for k in range(n):
            cmds += [if_equal(PICK_REG, k + 1), goto(blocks + size * k)]
        cmds.append(goto(top))
        for k, number in enumerate(numbers):
            if shuffle:
                cmds += [if_equal(PLAYED_REG + k, 1), goto(top + 2),
                         move(PLAYED_REG + k, 1)]
            cmds += [play_pl(number), add(COUNT_REG, 1), goto(top)]
        assert base + len(cmds) == end
        return cmds

    def objects(self, menus=None):
        """All movie objects. menus: {menu id: (still, loop_mark)} for the
        menus' own objects (a still menu holds its picture; others play
        again from the loop point, mark 1, or from the start)."""
        p = self.program
        menus = menus or {}
        out = []
        for n, (kind, ident, end) in enumerate(self.titles, 1):
            if kind == "transition":
                _, action, override, audio, subtitle = self.transitions[ident - 1]
                out.append([play_pl(n)] + self.link(action, override, audio, subtitle))
                continue
            if kind == "menu":
                still, loop_mark = menus.get(ident, (True, 0))
                m = p.menu(ident)
                cmds = self._entry(m) + [move(LAST_MENU_REG, n)]
                if m.loop is not None:
                    # played m.loop times (a still one holds its picture for its
                    # length each time), then its end action
                    cmds += [move(LOOP_REG, 1), play_pl(n)]
                    top = len(cmds)
                    end = self.go(m.end)
                    cmds += [if_at_least(LOOP_REG, m.loop), goto(top + 5), add(LOOP_REG, 1),
                             play_pl_mark(n, loop_mark), goto(top)] + end
                    out.append(cmds)
                    continue
                cmds.append(play_pl(n))
                if not still:
                    cmds += [play_pl_mark(n, loop_mark), goto(len(cmds))]
                out.append(cmds)
                continue
            first = p.title(ident) if kind == "title" else \
                p.title(p.playlist(ident).items[0].title) if kind == "playlist" \
                else p.titles[0]
            ends = self._ends(end) if kind == "title" else self.go(end)
            start = self._start(first)
            if kind == "playlist" and ident in self.item_playlists:
                out.append(start + self._picked(p.playlist(ident), self.item_playlists[ident],
                                                len(start)) + ends)
                continue
            out.append(start + [play_pl(n)] + ends)
        # first play: the disc's starting sound track, once (titles set their
        # own subtitles as they start, _start)
        aud = next((j for t in p.titles for j, tr in enumerate(t.audio, 1) if tr.default), None)
        out.append(([set_streams(audio=aud)] if aud else []) +
                   (self.go(p.first_play) or [jump_title(1)]))
        top = p.title_key or (f"menu:{p.menus[0].id}" if p.menus else None)
        out.append(self.go(top) or [jump_title(1)])
        for (tid, n), _ in sorted(self.chapter_objects.items(), key=lambda kv: kv[1]):
            t = p.title(tid)
            out.append(self._start(t) + [play_pl_mark(self.numbers[f"title:{tid}"], n - 1)] +
                       self._ends(t.end))
        for action in p.overrides:
            out.append([move(OVERRIDE_REG, 0)] + self.go(action))
        return out


def parts_items(parts):
    """(items, marks) of a playlist of (piece, first chapter, last chapter)."""
    if any(piece.hold for piece, _, _ in parts):
        # (a slideshow advanced by hand: one item per picture, each held)
        split = []
        for piece, first, last in parts:
            if piece.hold:
                last = last or len(piece.marks)
                split += [(piece, k, k) for k in range(first, last + 1)]
            else:
                split.append((piece, first, last))
        parts = split
    items, marks = [], []
    for piece, first, last in parts:
        for item, inside in piece.items(first, last):
            if piece.hold:
                item = item[:8] + (2,) + item[9:]
            marks += [(len(items), m) for m in inside]
            items.append(item)
    return items, marks


def with_tail(parts, end):
    """`parts` with the last title's tail after it, when what plays goes on
    to a menu or a stop (`end`, its end action) and not to another title, and
    when it plays that title to its end (not a slideshow, which is held)."""
    piece, _, last = parts[-1]
    if not piece.tail or piece.hold or parse_action(end or "stop")[0] in PLAYS or \
            (last and last < len(piece.marks)):
        return parts
    return parts + [(piece.tail, 1, None)]


def tailed(program):
    """The ids of the titles whose tail the disc plays (with_tail), so the
    ones worth giving one, in the disc's order; the clips need not exist yet."""
    p = program
    out = {t.id for t in p.titles if parse_action(t.end or "stop")[0] not in PLAYS}
    if p.uses_playall and parse_action(p.titles[-1].end or "stop")[0] not in PLAYS:
        out.add(p.titles[-1].id)
    for x in p.playlists:
        if x.order == "sequential" and parse_action(x.end or "stop")[0] not in PLAYS:
            t = p.title(x.items[-1].title)
            # (a chapter starts at 0 whether it is listed or not: chapter_marks)
            if (x.items[-1].last or math.inf) > len({c for c in t.chapters if c > 0}):
                out.add(t.id)
    return [t.id for t in p.titles if t.id in out and not t.hold]


def _codes(fps, video, whose, why=""):
    """The codes of pictures at `fps` of the kind `video`; `whose` they are
    and `why` they have that rate, for the error when there are none."""
    codes = video_codes(fps, video)
    if codes is None:
        raise BdmvError(f"{whose}: {fps[0]}/{fps[1]} fps has no Blu-ray {video} format{why}")
    return codes


def _title_codes(title, program):
    """The codes of a title's clips; of a title of ready clips, those of its
    tail: the last of these clips' own, unless the title says another rate or
    kind of picture."""
    rate = _ready_rate(title.ready[-1]) if title.ready else None
    fps = title.fps or rate or (24000, 1001)
    if fps == rate and not title.video:
        return divmod(_ready_video(title.ready[-1])[1], 16)
    return _codes(fps, title.video or program.video, f"title {title.id!r}")


def _menu_codes(menu, program, fps):
    """The codes of a menu's clip; `fps`: the rate of the menus that say none."""
    why = "" if menu.fps or program.fps else (
        " (the first title's rate, as neither the menu nor the Program gives one: set Menu.fps or Program.fps)")
    return _codes(menu.fps or fps, program.video, f"menu {menu.id!r}", why)


def _transition_codes(name, program, fps):
    """... of the clip of the transition `name`."""
    why = "" if program.fps else " (the first title's rate, as the Program gives none: set Program.fps)"
    return _codes(fps, program.video, f"transition {name!r}", why)


def _title_stream(title, program):
    """What a title's clips say of their colours; of a title of ready clips,
    its tail: as the last of these clips, unless the title says."""
    dynamic_range, space = title.dynamic_range, title.color_space
    if title.ready and program.video == "2160" and dynamic_range is None and space is None:
        # (HDR10 is the one bdmvkit writes: its picture is in what other kinds add to)
        code = _ready_video(title.ready[-1])[2]
        dynamic_range, space = "hdr10" if code >> 4 else "sdr", "bt2020" if code & 15 == 2 else None
    return video_stream(program.video, dynamic_range or "sdr", space)


def _file(path):
    """What tells one file from another, whatever the path to it."""
    try:
        s = os.stat(path)
    except OSError:
        return os.path.abspath(path)
    return s.st_dev, s.st_ino


def check_overwritten(plan, out_dir):
    """BdmvError when a clip of `plan`, [(a file, the number it is written
    under in `out_dir`, or None when it is only read)] in the order this
    happens, would be written over one that is still to be read."""
    plan = [(src, _file(src), number) for src, number in plan]
    for k, (_, own, number) in enumerate(plan):
        if number is None:
            continue
        name = f"{number:05d}.m2ts"
        there = _file(os.path.join(out_dir, "BDMV", "STREAM", name))
        src = next((s for s, f, _ in plan[k + 1:] if f == there), None)
        if src is not None and own != there:
            raise BdmvError(f"{src} is in the folder this disc is written into, where the disc's own clip {name} "
                            "would be written over it before it is read; write the disc into another folder")


def _plan(p, tails):
    """[(a clip of the Program `p`, the number it gets, whether it is used as
    it is)], in the order they are written: the titles', the menus', the
    transitions', the angles', the tails' (`tails`), then the later clips of
    titles of ready ones. A clip used as it is that several pieces play is
    on the disc once."""
    out, seen, k = [], set(), 0

    def ready(piece, number):
        if _ready_key(piece) in seen:
            return False
        seen.add(_ready_key(piece))
        out.append((piece.clip, number, True))
        return True

    for k, t in enumerate(p.titles, 1):
        if t.ready:
            ready(t.ready[0], k)
        else:
            out.append((t.clip, k, False))
    for k, src in enumerate([m.clip for m in p.menus] +
                            [p.transitions[key] for key in sorted({key[0] for key in p.link_transitions})] +
                            [a for t in p.titles for a in t.angles] + [t.tail for t in tails], k + 1):
        out.append((src, k, False))
    for t in p.titles:
        for piece in t.ready:
            k += ready(piece, k + 1)
    return out


def write_program(program, out_dir, move=None):
    """Write `program` as the BDMV folder in `out_dir`: the clips go into
    BDMV/STREAM. They are moved there, but for those used as they are
    (Title.ready), which are copied, as they may be another disc's own; with
    `move` true these are moved too, with false every clip is copied.
    `out_dir` is another folder than that of a disc the clips are on: a clip
    that would be written over one still to be read is refused, before
    anything is written. Returns {"titles", "playlists", "chapters"}."""
    program.check()
    p = program
    infos = {t.id: _ready_infos(t, p.video) for t in p.titles if t.ready}
    head = p.titles[0]
    fps = p.fps or (_ready_rate(head.ready[0]) if head.ready else None) or head.fps or (24000, 1001)
    # (every rate, before a clip is moved)
    for t in p.titles:
        if t.tail or not t.ready:
            _title_codes(t, p)
    for m in p.menus:
        _menu_codes(m, p, fps)
    for key in sorted({key[0] for key in p.link_transitions}):
        _transition_codes(key, p, fps)
    # a clip used more than once is copied for all but its last use (moved
    # then, with `move`), and not moved at all when one use is in place
    tails = {}                    # (clip, its streams): the first title with it
    for t in p.titles:
        if t.tail:
            tails.setdefault(_tail_key(t, p), t)
    plan = _plan(p, tails.values())
    check_overwritten([(src, number) for src, number, _ in plan], out_dir)
    if p.video == "2160":
        for src, _, ready in plan:
            if not ready:
                _check_hevc(src)
    ready_marks = {t.id: _ready_marks(t, infos[t.id]) for t in p.titles if t.ready}
    for d in DIRS:
        os.makedirs(os.path.join(out_dir, d), exist_ok=True)
    version, disc_ts_rate = formats.version(p.video), formats.ts_rate(p.video)
    uses = {}
    for src, _, _ in plan:
        uses[_file(src)] = uses.get(_file(src), 0) + 1
    kept = {_file(r.clip) for t in p.titles for r in t.ready} if move is None else set()
    in_place = {_file(os.path.join(out_dir, "BDMV", "STREAM", f"{k:05d}.m2ts")) for _, k, _ in plan}

    def clip(src, name, ts_rate=disc_ts_rate, fill=True):
        dest = os.path.join(out_dir, "BDMV", "STREAM", f"{name}.m2ts")
        full = _file(src)
        uses[full] -= 1
        if full != _file(dest):
            if (move or move is None) and not uses[full] and full not in in_place and full not in kept:
                shutil.move(src, dest)
            else:
                shutil.copyfile(src, dest)
        if fill:
            fill_last_unit(dest, ts_rate)
        return dest

    ready_names = {}              # _ready_key -> clip name

    def ready_clip(piece, name):
        """The name of the ready clip `piece` on the disc: that of the first
        use of it, else `name`, under which it is then written."""
        key = _ready_key(piece)
        if key not in ready_names:
            ready_names[key] = name
            _write(out_dir, os.path.join("CLIPINF", f"{name}.clpi"), piece.clpi)
            clip(piece.clip, name, fill=False)
        return ready_names[key]

    def scanned(src):
        """The clip's scan, with the null packets clip() fills its last unit with."""
        scan = scan_m2ts(src)
        return dataclasses.replace(scan, packets=scan.packets + missing_packets(scan.packets))

    pieces, chapters, spans = {}, [], {}
    for n, t in enumerate(p.titles, 1):
        name = f"{n:05d}"
        if t.ready:
            places, marks = ready_marks[t.id]
            video = _ready_video(t.ready[0])
            pieces[t.id] = Piece(ready_clip(t.ready[0], name), video[1] >> 4, video[1] & 15, [], [], marks,
                                 t.ready[-1].end, uo=mask(t.prohibit), places=places)
            chapters.append(len(marks))
            continue
        scan = scanned(t.clip)
        spans[t.id] = (scan.first_pts, scan.end_pts)
        video_format, frame_rate = _title_codes(t, p)
        video, ts_rate = _title_stream(t, p), t.ts_rate or disc_ts_rate
        audio = [(a.coding, a.channels, a.lang, a.rate) for a in t.audio]
        pg = [s.lang for s in t.subtitles]
        marks = chapter_marks(t.chapters, scan)
        chapters.append(len(marks))
        pieces[t.id] = Piece(name, video_format, frame_rate, audio, pg, marks,
                             scan.end_pts // 2, ig=t.popup, hold=t.hold, uo=mask(t.prohibit), video=video)
        types = audio_stream_types(t)
        _write(out_dir, os.path.join("CLIPINF", f"{name}.clpi"),
               clpi(scan, video_format, frame_rate, audio, pg, ig=t.popup, video=video,
                    ts_rate=ts_rate, version=version))
        if types:
            set_stream_types(clip(t.clip, name, ts_rate), types)
        else:
            clip(t.clip, name, ts_rate)
    for a in p.actions():
        kind, tid, c = parse_action(a)
        if kind == "chapter" and c > chapters[p.titles.index(p.title(tid))]:
            raise BdmvError(f"{a!r}: title {tid!r} has fewer chapters")
    for pl in p.playlists:
        for it in pl.items:
            n = chapters[p.titles.index(p.title(it.title))]
            for where, c in (("start", it.first), ("end", it.last)):
                if c is not None and c > n:
                    raise BdmvError(f"playlist {pl.id!r}: title {it.title!r} has {n} chapter(s), so "
                                    f"an item cannot {where} at chapter {c}")
    loops = {}
    for k, m in enumerate(p.menus, len(p.titles) + 1):
        name = f"{k:05d}"
        scan = scanned(m.clip)
        video_format, frame_rate = _menu_codes(m, p, fps)
        video = video_stream(p.video, m.dynamic_range)
        audio = [(CODING_AC3, 2, "und")] if m.music else []
        marks = [scan.first_pts // 2]
        if m.loop_point:
            # the second time round the menu plays from its loop point
            want = scan.first_pts + round(m.loop_point * 90000)
            marks.append(min((e[0] for e in scan.entries), key=lambda x: abs(x - want)) // 2)
        still = ((1, m.still_time) if m.still_time else 2) if m.still else 0
        pieces[f"menu:{m.id}"] = Piece(name, video_format, frame_rate, audio, [], marks,
                                       scan.end_pts // 2, ig=True, still=still,
                                       uo=mask(m.prohibit), video=video)
        loops[m.id] = (m.still, len(marks) - 1)
        _write(out_dir, os.path.join("CLIPINF", f"{name}.clpi"),
               clpi(scan, video_format, frame_rate, audio, (), ig=True, video=video,
                    ts_rate=disc_ts_rate, version=version))
        clip(m.clip, name)
    first = len(p.titles) + len(p.menus) + 1
    for k, key in enumerate(sorted({key[0] for key in p.link_transitions}), first):
        name = f"{k:05d}"
        scan = scanned(p.transitions[key])
        video_format, frame_rate = _transition_codes(key, p, fps)
        # (a clip between a menu and what its button starts: of the menu's range)
        video = video_stream(p.video, p.transition_menus(key)[0].dynamic_range)
        audio = [(CODING_AC3, 2, "und")]
        pieces[key] = Piece(name, video_format, frame_rate, audio, [], [scan.first_pts // 2],
                            scan.end_pts // 2, video=video)
        _write(out_dir, os.path.join("CLIPINF", f"{name}.clpi"),
               clpi(scan, video_format, frame_rate, audio, video=video, ts_rate=disc_ts_rate,
                    version=version))
        clip(p.transitions[key], name)
    # the angles' clips, after all the others (a disc without angles keeps
    # its clip numbers): each its own clip with the title's streams, played
    # from the same IN to OUT time as angle 1, so its pictures must span the
    # same times
    k = first + len({key[0] for key in p.link_transitions})
    for t in p.titles:
        piece = pieces[t.id]
        first_pts, end_pts = spans.get(t.id, (0, 0))
        for n, src in enumerate(t.angles, 2):
            name = f"{k:05d}"
            k += 1
            scan = scanned(src)
            if (scan.first_pts, scan.end_pts) != (first_pts, end_pts):
                raise BdmvError(f"title {t.id!r}: angle {n} ({src}) has pictures from "
                                f"{scan.first_pts / 90000:.3f} s to {scan.end_pts / 90000:.3f} s, "
                                f"angle 1 from {first_pts / 90000:.3f} s to {end_pts / 90000:.3f} s; "
                                "the angles of a title must start and end together")
            _write(out_dir, os.path.join("CLIPINF", f"{name}.clpi"),
                   clpi(scan, piece.video_format, piece.frame_rate, piece.audio, piece.pg,
                        video=piece.video, ts_rate=t.ts_rate or disc_ts_rate, version=version))
            types = audio_stream_types(t, src)
            if types:
                set_stream_types(clip(src, name, t.ts_rate or disc_ts_rate), types)
            else:
                clip(src, name, t.ts_rate or disc_ts_rate)
            piece.angles.append(name)
    # the tails' clips, after the angles: one for all the titles that share it
    names = {}
    for key, t in tails.items():
        name = names[key] = f"{k:05d}"
        k += 1
        scan = scanned(t.tail)
        spans[key] = (scan.first_pts, scan.end_pts)
        video_format, frame_rate = _title_codes(t, p)
        ts_rate = t.ts_rate or disc_ts_rate
        _write(out_dir, os.path.join("CLIPINF", f"{name}.clpi"),
               clpi(scan, video_format, frame_rate, list(key[2]), video=_title_stream(t, p),
                    ts_rate=ts_rate, version=version))
        types = audio_stream_types(t, t.tail, _tail_audio(t))
        if types:
            set_stream_types(clip(t.tail, name, ts_rate), types)
        else:
            clip(t.tail, name, ts_rate)
    for t in p.titles:
        if t.tail:
            key, piece = _tail_key(t, p), pieces[t.id]
            piece.tail = Piece(names[key], *key[1], list(key[2]), [], [spans[key][0] // 2],
                               spans[key][1] // 2, uo=piece.uo, marked=False, video=key[3])
    # the second and later clips of titles made of ready ones, after the tails
    for t in p.titles:
        for r in t.ready:
            name = ready_clip(r, f"{k:05d}")
            if name == f"{k:05d}":
                k += 1
            pieces[t.id].ready.append((name, r))
    nav = Navigation(p)
    for n, (kind, ident, end) in enumerate(nav.titles, 1):
        parts = _parts(p, nav, kind, ident, pieces)
        if kind in PLAYS and (kind != "playlist" or p.playlist(ident).order == "sequential"):
            parts = with_tail(parts, end)
        items, marks = parts_items(parts)
        # a title's or a menu's keys are off for its whole playlist; in a
        # playlist or play all, each item keeps its own title's
        whole = pieces[ident if kind == "title" else f"menu:{ident}"].uo \
            if kind in ("title", "menu") else 0
        _write(out_dir, os.path.join("PLAYLIST", f"{n:05d}.mpls"),
               mpls(items, marks, whole, version))
    for pid, numbers in nav.item_playlists.items():
        for it, n in zip(p.playlist(pid).items, numbers):
            items, marks = parts_items([(pieces[it.title], it.first, it.last)])
            _write(out_dir, os.path.join("PLAYLIST", f"{n:05d}.mpls"),
                   mpls(items, marks, version=version))
    first_piece = pieces[p.titles[0].id]
    interactive = {n for n, (kind, _, _) in enumerate(nav.titles, 1) if kind == "menu"}
    _write(out_dir, "index.bdmv", index_bdmv(list(range(len(nav.titles))), nav.first_play,
                                             nav.top_menu, first_piece.video_format,
                                             first_piece.frame_rate, interactive,
                                             _first_range(p.plays_first),
                                             version))
    _write(out_dir, "MovieObject.bdmv", movie_objects(nav.objects(loops), version))
    return {"titles": len(nav.titles),
            "playlists": [f"{n:05d}.mpls" for n in range(1, len(nav.titles) + 1)],
            "chapters": chapters}


def _first_range(played):
    """The dynamic range code of the title or menu the disc starts with."""
    if getattr(played, "ready", None):
        return _ready_video(played.ready[0])[2] >> 4
    return formats.DYNAMIC_RANGES[played.dynamic_range or "sdr"]


def _ready_key(piece):
    """What makes two ready clips the same clip on the disc."""
    return os.path.abspath(piece.clip), piece.clpi


def _ready_video(piece):
    return next(s.attributes for s in piece.streams if s.kind == "video")


def _ready_rate(piece):
    """The rate of a ready clip, or None."""
    return formats.RATES.get(_ready_video(piece)[1] & 15)


def check_ready(piece, video="1080"):
    """Whether the ReadyPiece `piece` can go as it is on a disc of the kind
    `video`: its clip.ClipInfo, or a BdmvError that says why not. (What it is
    made of is checked against its clip information, and that against the
    clip; the clip itself is not read through.)"""
    info, path = read_clpi(piece.clpi), piece.clip
    check_size(path, info)
    if missing_packets(info.packets):
        raise BdmvError(f"{path} does not end on a whole aligned unit (32 packets), as a clip on a disc "
                        "must; cut_clip over all of it makes one that does")
    check_sequences(path, info)
    if not info.start <= piece.first < piece.end <= info.end:
        raise BdmvError(f"{path}: from {piece.first} to {piece.end} (45 kHz) is not within the clip, which "
                        f"goes from {info.start} to {info.end}")
    uhd, version = video == "2160", info.version.decode("ascii")
    if (info.version == VERSION_2160) != uhd:
        raise BdmvError(f"{path}: its clip information is of version {version}; a clip of a disc of "
                        + ("2160 lines has version 0300" if uhd else "2160 lines cannot go on one of "
                           f"{video} as it is"))
    have = {s.pid: s for s in info.streams}
    for s in piece.streams:
        if s.pid not in have:
            raise BdmvError(f"{path}: it has no stream {s.pid:#06x}")
        if have[s.pid].attributes[0] != s.attributes[0]:
            raise BdmvError(f"{path}: stream {s.pid:#06x} is of type {have[s.pid].attributes[0]:#04x}, not "
                            f"{s.attributes[0]:#04x}")
        if s.kind == "video" and ((s.attributes[0] == CODING_HEVC) != uhd or
                                  (s.attributes[1] >> 4 == formats.FORMATS_2160[(24, 1)][0]) != uhd):
            raise BdmvError(f"{path}: its video (type {s.attributes[0]:#04x}, format {s.attributes[1] >> 4}) "
                            f"cannot be on a disc of {video}")
    with open(path, "rb") as f:
        for _, spn, _ in (info.entries[0], info.entries[-1]):
            key_time(f, spn, path)
    return info


def _ready_infos(title, video):
    out = []
    for k, piece in enumerate(title.ready, 1):
        try:
            out.append(check_ready(piece, video))
        except BdmvError as e:
            raise BdmvError(f"title {title.id!r}, ready clip {k}: {e.message}") from e
    return out


def _ready_marks(title, infos):
    """The chapters of a title of ready clips: (which clip each is in, its
    time there in 45 kHz), each on the key frame nearest to it or where a clip
    starts to play, the first at the start of the title; one past the end on
    the last key frame played, as in any title (chapter_marks)."""
    places, marks = [0], [title.ready[0].first]
    for t in sorted(c for c in title.chapters if c > 0):
        # `want`: 90 kHz, on the time line of the clip it falls in
        k, want = 0, round(t * 90000)
        while k + 1 < len(title.ready) and want >= 2 * (title.ready[k].end - title.ready[k].first):
            want -= 2 * (title.ready[k].end - title.ready[k].first)
            k += 1
        piece, info = title.ready[k], infos[k]
        want = min(want + 2 * piece.first, 2 * piece.end)
        near = [(k, piece.first, 2 * piece.first)]
        # (an entry leaves out the low bits of its time: the nearest key frame
        # is one of the two entries before it or the one after)
        i = bisect.bisect_right([e[0] for e in info.entries], want)
        with open(piece.clip, "rb") as f:
            for _, spn, _ in info.entries[max(0, i - 2):i + 1]:
                pts = key_time(f, spn, piece.clip)
                if piece.first < pts // 2 < piece.end:
                    near.append((k, pts // 2, pts))
        if k + 1 < len(title.ready):
            near.append((k + 1, title.ready[k + 1].first, 2 * piece.end))
        place, mark, _ = min(near, key=lambda n: abs(n[2] - want))
        if (place, mark) > (places[-1], marks[-1]):
            places.append(place)
            marks.append(mark)
    return places, marks


def _check_hevc(clip):
    """A disc of 2160 lines says its clips are HEVC: this one must be."""
    got = stream_pids(clip).get(VIDEO_PID)
    if got != CODING_HEVC:
        what = f"video of stream type {got:#04x}" if got is not None else "no video"
        raise BdmvError(f"{clip}: a disc of 2160 lines needs HEVC (stream type {CODING_HEVC:#04x}), "
                        f"and this clip has {what}")


def _tail_audio(title):
    return title.audio if title.tail_audio is None else title.tail_audio


def _tail_key(title, program):
    """What makes two titles' tails the same clip on the disc."""
    return (os.path.abspath(title.tail), _title_codes(title, program),
            tuple((a.coding, a.channels, a.lang, a.rate) for a in _tail_audio(title)),
            _title_stream(title, program), title.ts_rate or formats.ts_rate(program.video))


def audio_stream_types(title, clip=None, audio=None):
    """{PID: stream type} the title's clip (or `clip`, one of its angles' or
    its tail with the tracks `audio`) needs changed so that its sound
    tracks are marked as the title declares them. ffmpeg marks DTS by its
    channels (0x85 above 6, else 0x82), not by the extensions it carries, so
    a DTS track takes the declared DTS, DTS-HD or DTS-HD Master Audio type; a
    track of another kind than declared is an error."""
    clip = clip or title.clip
    have = stream_pids(clip)
    out = {}
    for k, a in enumerate(title.audio if audio is None else audio):
        got = have.get(AUDIO_PID + k)
        if got is None or got == a.coding:
            continue
        if got in DTS_CODINGS and a.coding in DTS_CODINGS:
            out[AUDIO_PID + k] = a.coding
        else:
            raise BdmvError(f"title {title.id!r}: sound track {k + 1} has stream type "
                            f"{got:#04x} in {clip}, not the declared {a.coding:#04x}")
    return out


def _parts(p, nav, kind, ident, pieces):
    """(piece, first chapter, last chapter) of one Blu-ray title's playlist."""
    if kind == "title":
        return [(pieces[ident], 1, None)]
    if kind == "playlist":
        return [(pieces[it.title], it.first, it.last) for it in p.playlist(ident).items]
    if kind == "menu":
        return [(pieces[f"menu:{ident}"], 1, None)]
    if kind == "transition":
        return [(pieces[nav.transitions[ident - 1][0]], 1, None)]
    return [(pieces[t.id], 1, None) for t in p.titles]
