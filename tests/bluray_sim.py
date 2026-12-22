"""Read a BDMV folder back with libbluray (via ctypes).

libbluray is what VLC, mpv and Kodi play Blu-ray discs with: it parses
index.bdmv, MovieObject.bdmv, the playlists and the clip information, and
runs the HDMV navigation commands. If it lists our titles with the right
lengths and chapters, and following first play through its navigation
engine reaches the titles in the right order, the disc is laid out right.

Only used by tests; skipped when libbluray is not installed. The structs
are those of libbluray 1.x. BDMVKIT_LIBBLURAY names another library file
than the system's (one of 1.5 or newer says a playlist's dynamic range too).
"""

import ctypes
import ctypes.util
import os

BD_EVENT_ERROR = 1
BD_EVENT_ANGLE = 4                # param: the angle playing, 1...N
BD_EVENT_TITLE = 5
BD_EVENT_PLAYLIST = 6
BD_EVENT_CHAPTER = 8
BD_EVENT_END_OF_TITLE = 10
BD_EVENT_AUDIO_STREAM = 11
BD_EVENT_PG_TEXTST_STREAM = 13
BD_EVENT_PG_TEXTST = 17
BD_EVENT_STILL = 25
BD_EVENT_STILL_TIME = 26

# remote keys (bd_vk_key_e)
KEYS = {"popup": 11, "up": 12, "down": 13, "left": 14, "right": 15, "enter": 16,
        **{str(d): d for d in range(10)}}           # (BD_VK_0 ... BD_VK_9: the number keys)
OVERLAY_IG, OVERLAY_DRAW, OVERLAY_CLEAR, OVERLAY_WIPE = 1, 3, 2, 4
BD_EVENT_IDLE = 28
BD_EVENT_UO_MASK_CHANGED = 33     # param: BLURAY_UO_* bits (0x1 menu call, 0x10 skip next ...)

_CANDIDATES = ("libbluray.so.4", "libbluray.so.3", "libbluray.so.2", "libbluray.so", "libbluray.2.dylib", "libbluray.dylib",
               "/opt/homebrew/lib/libbluray.dylib", "/usr/local/lib/libbluray.dylib")

u8, u16, u32, u64 = ctypes.c_uint8, ctypes.c_uint16, ctypes.c_uint32, ctypes.c_uint64


def structs(v15):
    """The title-info structs; libbluray 1.5 added fields to several of them."""

    class StreamInfo(ctypes.Structure):
        _fields_ = [("coding_type", u8), ("format", u8), ("rate", u8), ("char_code", u8),
                    ("lang", ctypes.c_char * 4), ("pid", u16), ("aspect", u8),
                    ("subpath_id", u8)] + \
            ([("dynamic_range_type", u8), ("color_space", u8), ("cr_flag", u8),
              ("hdr_plus_flag", u8)] if v15 else [])

    SP = ctypes.POINTER(StreamInfo)

    class ClipInfo(ctypes.Structure):
        _fields_ = [("pkt_count", u32), ("still_mode", u8), ("still_time", u16),
                    ("video_stream_count", u8), ("audio_stream_count", u8),
                    ("pg_stream_count", u8), ("ig_stream_count", u8),
                    ("sec_audio_stream_count", u8), ("sec_video_stream_count", u8)] + \
            ([("dv_stream_count", u8)] if v15 else []) + \
            [("video_streams", SP), ("audio_streams", SP), ("pg_streams", SP),
             ("ig_streams", SP), ("sec_audio_streams", SP), ("sec_video_streams", SP)] + \
            ([("dv_streams", SP)] if v15 else []) + \
            [("start_time", u64), ("in_time", u64), ("out_time", u64),
             ("clip_id", ctypes.c_char * 6)]

    class Chapter(ctypes.Structure):
        _fields_ = [("idx", u32), ("start", u64), ("duration", u64), ("offset", u64),
                    ("clip_ref", ctypes.c_uint)] + \
            ([("chapter_name", ctypes.c_char_p)] if v15 else [])

    class Mark(ctypes.Structure):
        _fields_ = [("idx", u32), ("type", ctypes.c_int), ("start", u64), ("duration", u64),
                    ("offset", u64), ("clip_ref", ctypes.c_uint)]

    class TitleInfo(ctypes.Structure):
        _fields_ = [("idx", u32), ("playlist", u32), ("duration", u64), ("clip_count", u32),
                    ("angle_count", u8), ("chapter_count", u32), ("mark_count", u32),
                    ("clips", ctypes.POINTER(ClipInfo)), ("chapters", ctypes.POINTER(Chapter)),
                    ("marks", ctypes.POINTER(Mark)), ("mvc_base_view_r_flag", u8)] + \
            ([("sdr_conversion_notification_flag", u8)] if v15 else [])

    return TitleInfo


class Title(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char_p), ("interactive", u8), ("accessible", u8),
                ("hidden", u8), ("bdj", u8), ("id_ref", u32)]


class DiscInfo(ctypes.Structure):
    _fields_ = [("bluray_detected", u8), ("disc_name", ctypes.c_char_p),
                ("udf_volume_id", ctypes.c_char_p), ("disc_id", u8 * 20),
                ("no_menu_support", u8), ("first_play_supported", u8),
                ("top_menu_supported", u8), ("num_titles", u32),
                ("titles", ctypes.POINTER(ctypes.POINTER(Title))),
                ("first_play", ctypes.POINTER(Title)), ("top_menu", ctypes.POINTER(Title)),
                ("num_hdmv_titles", u32), ("num_bdj_titles", u32),
                ("num_unsupported_titles", u32),
                ("bdj_detected", u8), ("bdj_supported", u8), ("libjvm_detected", u8),
                ("bdj_handled", u8), ("bdj_org_id", ctypes.c_char * 9),
                ("bdj_disc_id", ctypes.c_char * 33), ("video_format", u8), ("frame_rate", u8),
                ("content_exist_3D", u8), ("initial_output_mode_preference", u8),
                ("provider_data", u8 * 32), ("aacs_detected", u8), ("libaacs_detected", u8),
                ("aacs_handled", u8), ("aacs_error_code", ctypes.c_int),
                ("aacs_mkbv", ctypes.c_int), ("bdplus_detected", u8), ("libbdplus_detected", u8),
                ("bdplus_handled", u8), ("bdplus_gen", u8), ("bdplus_date", u32),
                ("initial_dynamic_range_type", u8)]


# clpi_data.h (bd_read_clpi), as far as its programs
class ClpiTsType(ctypes.Structure):
    _fields_ = [("validity", u8), ("format_id", ctypes.c_char * 5)]


class ClpiClipInfo(ctypes.Structure):
    _fields_ = [("clip_stream_type", u8), ("application_type", u8), ("is_atc_delta", u8),
                ("ts_recording_rate", u32), ("num_source_packets", u32),
                ("ts_type_info", ClpiTsType), ("atc_delta_count", u8),
                ("atc_delta", ctypes.c_void_p), ("font_count", u8), ("font", ctypes.c_void_p)]


class ClpiSeqInfo(ctypes.Structure):
    _fields_ = [("num_atc_seq", u8), ("atc_seq", ctypes.c_void_p)]


class ClpiStream(ctypes.Structure):
    _fields_ = [("pid", u16), ("coding_type", u8), ("format", u8), ("rate", u8), ("aspect", u8),
                ("oc_flag", u8), ("char_code", u8), ("lang", ctypes.c_char * 4), ("cr_flag", u8),
                ("dynamic_range_type", u8), ("color_space", u8), ("hdr_plus_flag", u8),
                ("isrc", u8 * 12)]


class ClpiProg(ctypes.Structure):
    _fields_ = [("spn_program_sequence_start", u32), ("program_map_pid", u16),
                ("num_streams", u8), ("num_groups", u8), ("streams", ctypes.POINTER(ClpiStream))]


class ClpiProgInfo(ctypes.Structure):
    _fields_ = [("num_prog", u8), ("progs", ctypes.POINTER(ClpiProg))]


class Clpi(ctypes.Structure):
    _fields_ = [("type_indicator", u32), ("type_indicator2", u32), ("starts", u32 * 5),
                ("clip", ClpiClipInfo), ("sequence", ClpiSeqInfo), ("program", ClpiProgInfo)]


class Event(ctypes.Structure):
    _fields_ = [("event", u32), ("param", u32)]


class PaletteEntry(ctypes.Structure):
    _fields_ = [("Y", u8), ("Cr", u8), ("Cb", u8), ("T", u8)]


class RleElem(ctypes.Structure):
    _fields_ = [("len", u16), ("color", u16)]


class Overlay(ctypes.Structure):
    _fields_ = [("pts", ctypes.c_int64), ("plane", u8), ("cmd", u8),
                ("palette_update_flag", u8), ("x", u16), ("y", u16), ("w", u16), ("h", u16),
                ("palette", ctypes.POINTER(PaletteEntry)), ("img", ctypes.POINTER(RleElem))]


OVERLAY_PROC = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(Overlay))


def load_library():
    names = [n for n in (os.environ.get("BDMVKIT_LIBBLURAY"), ctypes.util.find_library("bluray"))
             if n] + list(_CANDIDATES)
    for n in names:
        try:
            lib = ctypes.CDLL(n)
        except OSError:
            continue
        P = ctypes.c_void_p
        version = [ctypes.c_int() for _ in range(3)]
        lib.bd_get_version(*(ctypes.byref(v) for v in version))
        # (1.5.0's playlists say their pictures' dynamic range and colour space)
        lib.v15 = tuple(v.value for v in version) >= (1, 5, 0)
        TitleInfo = structs(lib.v15)
        lib.bd_read_clpi.restype = ctypes.POINTER(Clpi)
        lib.bd_read_clpi.argtypes = [ctypes.c_char_p]
        lib.bd_free_clpi.argtypes = [ctypes.POINTER(Clpi)]
        lib.bd_open.restype, lib.bd_open.argtypes = P, [ctypes.c_char_p, ctypes.c_char_p]
        lib.bd_close.argtypes = [P]
        lib.bd_get_disc_info.restype = ctypes.POINTER(DiscInfo)
        lib.bd_get_disc_info.argtypes = [P]
        lib.bd_get_titles.restype, lib.bd_get_titles.argtypes = u32, [P, u8, u32]
        lib.bd_get_playlist_info.restype = ctypes.POINTER(TitleInfo)
        lib.bd_get_playlist_info.argtypes = [P, u32, ctypes.c_uint]
        lib.bd_free_title_info.argtypes = [ctypes.POINTER(TitleInfo)]
        lib.bd_play.restype, lib.bd_play.argtypes = ctypes.c_int, [P]
        lib.bd_read_ext.restype = ctypes.c_int
        lib.bd_read_ext.argtypes = [P, ctypes.c_char_p, ctypes.c_int, ctypes.POINTER(Event)]
        lib.bd_user_input.restype = ctypes.c_int
        lib.bd_user_input.argtypes = [P, ctypes.c_int64, u32]
        lib.bd_register_overlay_proc.argtypes = [P, P, OVERLAY_PROC]
        lib.bd_menu_call.restype = ctypes.c_int
        lib.bd_menu_call.argtypes = [P, ctypes.c_int64]
        lib.bd_read_skip_still.restype, lib.bd_read_skip_still.argtypes = ctypes.c_int, [P]
        lib.bd_get_current_chapter.restype = u32
        lib.bd_get_current_chapter.argtypes = [P]
        # (multi-angle titles: bluray.h's bd_select_playlist, bd_select_angle,
        # bd_get_current_angle, bd_read, bd_seek_time, bd_tell_time, bd_get_event)
        lib.bd_select_playlist.restype = ctypes.c_int
        lib.bd_select_playlist.argtypes = [P, u32]
        lib.bd_select_angle.restype = ctypes.c_int
        lib.bd_select_angle.argtypes = [P, ctypes.c_uint]
        lib.bd_get_current_angle.restype = ctypes.c_uint
        lib.bd_get_current_angle.argtypes = [P]
        lib.bd_read.restype = ctypes.c_int
        lib.bd_read.argtypes = [P, ctypes.c_char_p, ctypes.c_int]
        lib.bd_seek_time.restype = ctypes.c_int64
        lib.bd_seek_time.argtypes = [P, u64]
        lib.bd_tell_time.restype = u64
        lib.bd_tell_time.argtypes = [P]
        lib.bd_get_event.restype = ctypes.c_int
        lib.bd_get_event.argtypes = [P, ctypes.POINTER(Event)]
        # (its notes about the end of the disc would fill the test output)
        lib.bd_set_debug_mask.argtypes = [u32]
        lib.bd_set_debug_mask(0)
        return lib
    return None


def clip_information(lib, path):
    """What bd_read_clpi says of a .clpi: its transport rate (bytes/s) and its
    video stream as (coding, format, rate, dynamic range, colour space,
    cr_flag, hdr_plus_flag)."""
    p = lib.bd_read_clpi(path.encode())
    if not p:
        raise RuntimeError(f"libbluray cannot read {path}")
    c = p.contents
    video = [(s.coding_type, s.format, s.rate, s.dynamic_range_type, s.color_space, s.cr_flag,
              s.hdr_plus_flag)
             for s in c.program.progs[0].streams[:c.program.progs[0].num_streams] if s.pid == 0x1011]
    out = {"ts_rate": c.clip.ts_recording_rate, "video": video[0]}
    lib.bd_free_clpi(p)
    return out


class Disc:
    """An opened BDMV folder (or image)."""

    def __init__(self, lib, path):
        self.lib = lib
        self.bd = lib.bd_open(path.encode(), None)
        if not self.bd:
            raise RuntimeError(f"libbluray cannot open {path}")

    def close(self):
        if self.bd:
            self.lib.bd_close(self.bd)
            self.bd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def info(self):
        d = self.lib.bd_get_disc_info(self.bd).contents
        return {"bluray": bool(d.bluray_detected), "titles": d.num_titles,
                "hdmv_titles": d.num_hdmv_titles, "first_play": bool(d.first_play_supported),
                "top_menu": bool(d.top_menu_supported),
                "video": (d.video_format, d.frame_rate, d.initial_dynamic_range_type)}

    def playlist(self, n):
        """Length (s), chapter starts (s) and streams of playlist n (xxxxx.mpls)."""
        self.lib.bd_get_titles(self.bd, 0, 0)
        p = self.lib.bd_get_playlist_info(self.bd, n, 0)
        if not p:
            return None
        t = p.contents
        clip = t.clips[0]
        out = {"duration": t.duration / 90000,
               "chapters": [t.chapters[i].start / 90000 for i in range(t.chapter_count)],
               "clip": clip.clip_id.decode(),
               "video": [(clip.video_streams[i].coding_type, clip.video_streams[i].format,
                          clip.video_streams[i].rate)
                         for i in range(clip.video_stream_count)],
               "audio": [(clip.audio_streams[i].coding_type, clip.audio_streams[i].format,
                          clip.audio_streams[i].lang.decode())
                         for i in range(clip.audio_stream_count)],
               "audio_rate": [clip.audio_streams[i].rate for i in range(clip.audio_stream_count)],
               "pg": [(clip.pg_streams[i].coding_type, clip.pg_streams[i].lang.decode())
                      for i in range(clip.pg_stream_count)]}
        if self.lib.v15:
            v = clip.video_streams[0]
            out["colours"] = (v.dynamic_range_type, v.color_space, v.cr_flag, v.hdr_plus_flag)
            out["sdr_conversion_notification_flag"] = t.sdr_conversion_notification_flag
        self.lib.bd_free_title_info(p)
        return out

    def angles(self, n):
        """Playlist n's angle count (bd_get_playlist_info's angle_count)."""
        self.lib.bd_get_titles(self.bd, 0, 0)
        p = self.lib.bd_get_playlist_info(self.bd, n, 0)
        if not p:
            return None
        count = p.contents.angle_count
        self.lib.bd_free_title_info(p)
        return count

    def read_angle(self, n, angle, units=40, switch_after=None):
        """Read playlist n (not through the navigation commands) the way a
        player that is not running the disc's menus does: angle `angle`
        (0-based) selected before reading, or, with `switch_after`
        (units read first), selected then and the reading taken back to
        the time it had reached (bd_seek_time). Returns (the data read after
        the angle was selected, the angle libbluray says plays, the angle
        events' params, the time reached before switching in 90 kHz)."""
        lib, bd = self.lib, self.bd
        lib.bd_get_titles(bd, 0, 0)
        if not lib.bd_select_playlist(bd, n):
            raise RuntimeError(f"bd_select_playlist {n} failed")
        buf = ctypes.create_string_buffer(6144)
        before = 0
        if switch_after:
            for _ in range(switch_after):
                lib.bd_read(bd, buf, 6144)
            before = lib.bd_tell_time(bd)
        if not lib.bd_select_angle(bd, angle):
            raise RuntimeError(f"bd_select_angle {angle} failed")
        if switch_after:
            lib.bd_seek_time(bd, before)
        data = bytearray()
        for _ in range(units):
            got = lib.bd_read(bd, buf, 6144)
            if got <= 0:
                break
            data += buf.raw[:got]
        ev, events = Event(), []
        while lib.bd_get_event(bd, ctypes.byref(ev)):
            if ev.event == BD_EVENT_ANGLE:
                events.append(ev.param)
        return bytes(data), lib.bd_get_current_angle(bd), events, before

    def _overlay(self, _handle, ov):
        """IG overlay events: the button graphics the player draws, as
        ("draw", x, y, w, h, (Y, Cr, Cb, T) most used opaque colour)."""
        if not ov:
            return
        o = ov.contents
        if o.plane != OVERLAY_IG or o.cmd != OVERLAY_DRAW or not o.img:
            return
        counts, done, total, i = {}, 0, o.w * o.h, 0
        while done < total:
            e = o.img[i]
            i += 1
            if e.len == 0:
                continue
            c = o.palette[e.color]
            if c.T:
                key = (c.Y, c.Cr, c.Cb, c.T)
                counts[key] = counts.get(key, 0) + e.len
            done += e.len
        colour = max(counts, key=counts.get) if counts else None
        self.draws.append(("draw", o.x, o.y, o.w, o.h, colour))

    def play(self, max_bytes=200 * 2**20, keys=(), audio=False):
        """Run the disc from first play the way a player does, reading the
        streams and pressing `keys` ("up", "down", "enter" ...) one by one
        whenever the disc waits (a menu); "topmenu" is pressed while a title
        plays (once some of it was read); returns the navigation events in
        order as (name, value), with ("key", name) where a key was pressed
        and ("menu", button graphics drawn) after each key, ("at_chapter", n)
        where the picture of a playlist begins; with `audio`, also
        ("audio_stream", n) when the audio stream changes."""
        names = {BD_EVENT_TITLE: "title", BD_EVENT_PLAYLIST: "playlist",
                 BD_EVENT_CHAPTER: "chapter", BD_EVENT_END_OF_TITLE: "end",
                 **({BD_EVENT_AUDIO_STREAM: "audio_stream"} if audio else {}),
                 BD_EVENT_ERROR: "error", BD_EVENT_PG_TEXTST_STREAM: "subtitle_stream",
                 BD_EVENT_PG_TEXTST: "subtitles_shown", BD_EVENT_UO_MASK_CHANGED: "uo"}
        self.draws = []
        if keys:
            # (libbluray runs menus only for a player that draws them)
            self._proc = OVERLAY_PROC(self._overlay)
            self.lib.bd_register_overlay_proc(self.bd, None, self._proc)
        if not self.lib.bd_play(self.bd):
            raise RuntimeError("bd_play failed")
        keys = list(keys)
        buf = ctypes.create_string_buffer(6144 * 16)
        ev = Event()
        out, read, idle, waiting, since, started = [], 0, 0, 0, 0, False
        for _ in range(100000):     # (a bound, should the disc never end)
            if read >= max_bytes:
                break
            n = self.lib.bd_read_ext(self.bd, buf, len(buf), ctypes.byref(ev))
            if n < 0:
                out.append(("error", n))
                break
            read += n
            since += n
            if n > 0 and started:
                # where a playlist's picture began: its chapter (1-based)
                out.append(("at_chapter", self.lib.bd_get_current_chapter(self.bd) + 1))
                started = False
            if keys and keys[0] == "topmenu" and since > 300_000:
                out.append(("key", keys.pop(0)))
                self.lib.bd_menu_call(self.bd, -1)
                since = 0
                continue
            # "live:<key>": pressed while a title plays (the pop-up menu)
            if keys and keys[0].startswith("live:") and since > 200_000:
                key = keys.pop(0)
                if self.draws:
                    out.append(("menu", list(self.draws)))
                    self.draws = []
                out.append(("key", key))
                self.lib.bd_user_input(self.bd, -1, KEYS[key[5:]])
                since = 0
                continue
            if ev.event == BD_EVENT_STILL_TIME and ev.param:
                # a picture held for some seconds: let them pass at once
                out.append(("still", ev.param))
                self.lib.bd_read_skip_still(self.bd)
                continue
            item = (names.get(ev.event), ev.param)
            if item[0] == "playlist":
                started = True
            # (the end of the last title is reported on every read after it)
            if item[0] and not (item[0] == "end" and out and out[-1] == item):
                out.append(item)
            if ev.event == BD_EVENT_ERROR:
                break
            # a menu holding its picture: press the next key
            still = n == 0 and ev.event in (0, BD_EVENT_STILL, BD_EVENT_STILL_TIME,
                                            BD_EVENT_IDLE)
            waiting = waiting + 1 if still else 0
            if waiting > 30 and keys:
                if self.draws:
                    out.append(("menu", list(self.draws)))
                    self.draws = []
                if keys[0] != "topmenu" and not keys[0].startswith("live:"):
                    key = keys.pop(0)
                    out.append(("key", key))
                    self.lib.bd_user_input(self.bd, -1, KEYS[key])
                waiting, since = 0, 0
                continue
            # after the end of a title (or a menu with no more keys), a
            # while without data or new events means nothing follows
            stopped = n == 0 and out and (out[-1][0] == "end" or (not keys and waiting > 0)) \
                and ev.event in (0, BD_EVENT_END_OF_TITLE, BD_EVENT_IDLE, BD_EVENT_STILL_TIME)
            idle = idle + 1 if stopped else 0
            if idle > 40:
                break
        if self.draws:
            out.append(("menu", list(self.draws)))
        return out
