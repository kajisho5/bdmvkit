"""Playlists (.mpls): play items with their streams, and chapter marks.

A play item with angles (a multi-angle title) names one clip per angle: its
own clip is angle 1, and the angle block after its still time names the
others. Where that block sits and what it holds is described in the BD-ROM
patents of the format's makers: JP 4228767 B2 (Sony; its PlayItem() syntax
table, and "is_seamless_angle_change": 0x0 an angle changed with a break,
0x1 a seamless one) and CN 1856078 B, which say that the angle with
angle_id 0 is the item's own clip and the loop names angles 1 to
number_of_angles - 1. That table is a draft: it differs from what players
read in where the is_multi_angle flag sits and in what an angle's entry
holds, so those two were observed with libbluray (a test tool here, used
through its public API, bluray.h), see angle_block.
"""

import dataclasses
import re

from .errors import BdmvError
from .formats import (AUDIO_PID, CODING_IG, CODING_PG, H264, IG_PID, PG_PID, SOUND_CODINGS, VERSION,
                      VIDEO_CODINGS, VIDEO_PID, rate_code)
from .hdmv import _u8, _u16, _u32


@dataclasses.dataclass(frozen=True)
class StreamEntry:
    """A stream of a clip as a play item lists it: its PID and the 5 bytes of
    its attributes (video: coding, format and rate, colours, 0, 0; sound:
    coding, layout and rate, language; picture subtitles: coding, language, 0).
    Those of a clip that is used as it is come from its clip information
    (clip.read_clpi) or from the playlist of the disc it was on."""
    pid: int
    attributes: bytes

    @property
    def kind(self):
        """"video", "audio" or "pg" (picture subtitles), or None: a stream
        a title made of ready clips does not list."""
        coding = self.attributes[0] if self.attributes else 0
        return "video" if coding in VIDEO_CODINGS else "audio" if coding in SOUND_CODINGS else \
            "pg" if coding == CODING_PG else None

    @property
    def lang(self):
        """The three bytes of its language (empty: a video stream)."""
        return {"audio": self.attributes[2:5], "pg": self.attributes[1:4]}.get(self.kind, b"")

    def with_lang(self, lang):
        """The same stream in another language (ISO 639-2, "eng")."""
        if self.kind not in ("audio", "pg"):
            raise BdmvError(f"the stream {self.pid:#06x} has no language")
        if not re.fullmatch(r"[A-Za-z]{3}", lang):
            raise BdmvError(f"language {lang!r} is not a code of three letters (ISO 639-2)")
        at = 2 if self.kind == "audio" else 1
        return StreamEntry(self.pid, self.attributes[:at] + lang.encode("ascii") + self.attributes[at + 3:])


def _video_attr(video_format, frame_rate, video=H264):
    return bytes([video.coding, video_format << 4 | frame_rate, video.colours, 0, 0])


def _audio_attr(track):
    """(coding, channels, lang3[, rate]): the rate 48000 unless given."""
    coding, channels, lang, *rate = track
    fmt = 6 if channels > 2 else 3
    return bytes([coding, fmt << 4 | rate_code(coding, *rate)]) + lang.encode("ascii")


def _pg_attr(lang, coding=CODING_PG):
    return bytes([coding]) + lang.encode("ascii") + b"\0"


# is_multi_angle in the 16 bits after Clip_codec_identifier, whose low 4
# bits are connection_condition. The draft table puts the flag at 0x0100;
# libbluray 1.3.4 reads no angles there, and reads them with 0x0010 (a
# PlayItem patched both ways and read back with bd_get_playlist_info's
# angle_count)
MULTI_ANGLE = 0x0010


def angle_block(angles):
    """The angle block of a play item whose other angles are the clips
    `angles` (names, angle 2 first): number_of_angles (8 bits; the item's
    own clip counted), then 8 bits written 0, then 10 bytes per angle.

    The 8 bits after number_of_angles: the draft table gives them all to
    is_seamless_angle_change, 0x0 meaning an angle changed with a break,
    which is what bdmvkit writes (each angle its own clip, not interleaved).
    No public description found says whether the final format gives some
    of these bits to other flags, so all 8 are 0.

    An angle's 10 bytes: libbluray reads the angle's clip from the first 5
    (each angle's clip played after bd_select_angle, checked by its bytes),
    and with 10 bytes an angle the stream table after the block reads back
    right (with the draft's 14, name + ref_to_STC_id + IN_time + OUT_time,
    it does not). The other 5 are written as the item's own Clip_codec_identifier
    ("M2TS") and ref_to_STC_id (0), the fields that follow the clip name
    in the item itself; libbluray shows nothing of them."""
    out = _u8(1 + len(angles)) + _u8(0)
    for name in angles:
        out += name.encode("ascii") + b"M2TS" + _u8(0)
    return out


def mpls(items, marks, uo=0, version=VERSION):
    """A playlist. items: [(clip name, in, out, video_format, frame_rate,
    audio, pg, ig, still[, uo[, angles[, video[, streams, connection]]]])]
    played one after the other, times in 45 kHz on each clip's time line,
    audio [(coding, channels, lang3, rate)], pg [lang3] (subtitles), ig: the
    clip carries menu buttons, still: 2 holds the last picture (a still
    menu), (1, s) holds it for s seconds, uo: the item's UO mask, angles: the
    clip names of its angles 2, 3 ... (a multi-angle item: angle_block),
    video: the clip's formats.VideoStream, streams: the StreamEntry of a clip
    used as it is, instead of all that the codes, audio, pg and ig say,
    connection: its connection_condition; marks: chapter marks as (item
    index, time); uo: the whole playlist's UO mask (the remote keys it does
    not allow); version: of the disc's files."""
    # (the last 16 bits: 0x0800 is sdr_conversion_notification_flag by
    # bluray.h's name; no public description says when it is set, so it stays 0)
    app = _u32(14) + bytes([0, 1]) + _u16(0) + uo.to_bytes(8, "big") + _u16(0)
    body = b""
    for it in items:
        clip, in_time, out_time, video_format, frame_rate, audio, pg, ig, still = it[:9]
        item_uo = it[9] if len(it) > 9 else 0
        angles = it[10] if len(it) > 10 else ()
        video = it[11] if len(it) > 11 else H264
        streams = it[12] if len(it) > 12 else ()
        if streams:
            # (in the order given within a kind: a player numbers them so)
            table = [[s for s in streams if s.kind == kind] for kind in ("video", "audio", "pg")] + [[]]
        else:
            table = [[StreamEntry(VIDEO_PID, _video_attr(video_format, frame_rate, video))],
                     [StreamEntry(AUDIO_PID + k, _audio_attr(tr)) for k, tr in enumerate(audio)],
                     [StreamEntry(PG_PID + k, _pg_attr(lang)) for k, lang in enumerate(pg)],
                     [StreamEntry(IG_PID, _pg_attr("und", CODING_IG))] if ig else []]
        stn = _u16(0) + bytes(len(kind) for kind in table) + bytes(4) + bytes(4)
        for s in (s for kind in table for s in kind):
            entry = _u8(1) + _u16(s.pid) + bytes(6)
            stn += _u8(len(entry)) + entry + _u8(5) + s.attributes
        still_mode, still_time = still if isinstance(still, tuple) else (still, 0)
        # connection_condition 1: the clips are not seamless; STC id 0
        connection = it[13] if len(it) > 13 else 1
        flags = connection | (MULTI_ANGLE if angles else 0)
        item = clip.encode("ascii") + b"M2TS" + _u16(flags) + _u8(0) + _u32(in_time) + \
            _u32(out_time) + item_uo.to_bytes(8, "big") + _u8(0) + _u8(still_mode) + _u16(still_time) + \
            (angle_block(angles) if angles else b"") + _u16(len(stn)) + stn
        body += _u16(len(item)) + item
    playlist = _u16(0) + _u16(len(items)) + _u16(0) + body
    playlist = _u32(len(playlist)) + playlist
    mark = _u16(len(marks))
    for ref, t in marks:
        mark += _u8(0) + _u8(1) + _u16(ref) + _u32(t) + _u16(0xFFFF) + _u32(0)
    mark = _u32(len(mark)) + mark
    list_pos = 40 + len(app)
    mark_pos = list_pos + len(playlist)
    return b"MPLS" + version + _u32(list_pos) + _u32(mark_pos) + _u32(0) + bytes(20) + app + \
        playlist + mark
