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

import dataclasses
import math
import os
import shutil

from .clip import clpi
from .errors import BdmvError
from . import formats
from .formats import (AUDIO_PID, CODING_AC3, CODING_HEVC, DTS_CODINGS, H264, VIDEO_PID,
                      video_codes, video_stream)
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

    def item(self, first=1, last=None):
        """PlayItem covering chapters first..last (1-based, inclusive)."""
        start = self.marks[first - 1]
        stop = self.marks[last] if last and last < len(self.marks) else self.end
        item = (self.clip, start, stop, self.video_format, self.frame_rate, self.audio, self.pg,
                self.ig, self.still, self.uo)
        if self.video != H264:
            return item + (self.angles, self.video)
        return item + (self.angles,) if self.angles else item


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
    for k, (piece, first, last) in enumerate(parts):
        item = piece.item(first, last)
        if piece.hold:
            item = item[:8] + (2,) + item[9:]
        items.append(item)
        marks += [(k, m) for m in piece.marks if piece.marked and item[1] <= m < item[2]]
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


def _codes(fps, program, video=None):
    """The codes of pictures at `fps`, of a title's own kind `video` or the
    program's."""
    video = video or program.video
    codes = video_codes(fps, video)
    if codes is None:
        raise BdmvError(f"{fps[0]}/{fps[1]} fps has no Blu-ray {video} format")
    return codes


def _title_stream(title, program):
    return video_stream(program.video, title.dynamic_range, title.color_space)


def write_program(program, out_dir, move=True):
    """Write `program` as the BDMV folder in `out_dir`: the clips go into
    BDMV/STREAM (moved, or copied when `move` is false). Returns {"titles",
    "playlists", "chapters"}."""
    program.check()
    p = program
    fps = p.fps or p.titles[0].fps
    # a clip used more than once is copied for all but its last use (moved
    # then, with `move`), and not moved at all when one use is in place
    tails = {}                    # (clip, its streams): the first title with it
    for t in p.titles:
        if t.tail:
            tails.setdefault(_tail_key(t, p), t)
    sources = [t.clip for t in p.titles] + [m.clip for m in p.menus] + \
        [p.transitions[key] for key in sorted({key[0] for key in p.link_transitions})] + \
        [a for t in p.titles for a in t.angles] + [t.tail for t in tails.values()]
    if p.video == "2160":
        for src in sources:
            _check_hevc(src)
    for d in DIRS:
        os.makedirs(os.path.join(out_dir, d), exist_ok=True)
    version, disc_ts_rate = formats.version(p.video), formats.ts_rate(p.video)
    uses = {}
    for src in sources:
        uses[os.path.abspath(src)] = uses.get(os.path.abspath(src), 0) + 1
    in_place = {os.path.abspath(os.path.join(out_dir, "BDMV", "STREAM", f"{k:05d}.m2ts"))
                for k in range(1, len(sources) + 1)}

    def clip(src, name, ts_rate=disc_ts_rate):
        dest = os.path.join(out_dir, "BDMV", "STREAM", f"{name}.m2ts")
        full = os.path.abspath(src)
        uses[full] -= 1
        if full != os.path.abspath(dest):
            if move and not uses[full] and full not in in_place:
                shutil.move(src, dest)
            else:
                shutil.copyfile(src, dest)
        fill_last_unit(dest, ts_rate)
        return dest

    def scanned(src):
        """The clip's scan, with the null packets clip() fills its last unit with."""
        scan = scan_m2ts(src)
        return dataclasses.replace(scan, packets=scan.packets + missing_packets(scan.packets))

    pieces, chapters, spans = {}, [], {}
    for n, t in enumerate(p.titles, 1):
        name = f"{n:05d}"
        scan = scanned(t.clip)
        spans[t.id] = (scan.first_pts, scan.end_pts)
        video_format, frame_rate = _codes(t.fps, p, t.video)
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
        video_format, frame_rate = _codes(m.fps or fps, p)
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
        video_format, frame_rate = _codes(fps, p)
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
        first_pts, end_pts = spans[t.id]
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
        video_format, frame_rate = _codes(t.fps, p, t.video)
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
            piece.tail = Piece(names[key], piece.video_format, piece.frame_rate, list(key[2]), [],
                               [spans[key][0] // 2], spans[key][1] // 2, uo=piece.uo, marked=False,
                               video=piece.video)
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
                                             formats.DYNAMIC_RANGES[p.plays_first.dynamic_range],
                                             version))
    _write(out_dir, "MovieObject.bdmv", movie_objects(nav.objects(loops), version))
    return {"titles": len(nav.titles),
            "playlists": [f"{n:05d}.mpls" for n in range(1, len(nav.titles) + 1)],
            "chapters": chapters}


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
    return (os.path.abspath(title.tail), _codes(title.fps, program, title.video),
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
