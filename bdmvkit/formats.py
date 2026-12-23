"""Numbers of the BD-ROM format bdmvkit writes: stream PIDs, coding types,
video format and frame rate codes, languages."""

import dataclasses

from .errors import BdmvError

VERSION = b"0200"              # of the navigation files
VERSION_2160 = b"0300"         # ... of a disc of 2160 lines (Ultra HD Blu-ray)
WIDTH, HEIGHT = 1920, 1080

MAX_VIDEO_BPS = 40_000_000     # primary video limit
VBV_BUFFER = 30_000_000        # coded picture buffer at level 4.1
TS_RATE = 48_000_000 // 8      # ts_recording_rate: the 48 Mbit/s maximum, in bytes/s
# A disc of 2160 lines, unless a title says its own (program.Title.ts_rate):
# 63.45 Mbit/s. 72 Mbit/s of disc data is the lowest rate the Blu-ray Disc
# Association names for an Ultra HD Blu-ray of 50 GB (White Paper Blu-ray
# Disc Format, General, 4th edition, 2015, 1.4.3: "72 Mbps (Low TR option)")
# and the highest for a BD-RE of 25 and 50 GB (White Paper 1.A, Physical
# Format Specifications for BD-RE, 5th edition, 2018, 3.2). No public
# description says how much of it a transport stream may take: bdmvkit keeps
# a ninth of it free, a margin of its own, which leaves 64. (64 itself is not
# used: at 63.45 a 188-byte packet takes 640 whole ticks of the 27 MHz clock)
TS_RATE_2160 = 63_450_000 // 8
UNIT_PACKETS = 32              # an aligned unit: 32 source packets of 192 bytes (three sectors)
NULL_PID = 0x1FFF

VIDEO_PID = 0x1011
AUDIO_PID = 0x1100             # + track number
PG_PID = 0x1200                # + subtitle track number
IG_PID = 0x1400                # a menu's buttons (Interactive Graphics)
PMT_PID = 0x0100

# A title's primary sound tracks: a player's PSR 1 holds the number of the
# one playing, 1 to 32 (0xFF: none), as the BD-ROM patents describe it (US
# 8,655,145 B2: "may be set to a value ranging from 1 to 32"). Their PIDs
# are AUDIO_PID to AUDIO_PID + 31.
MAX_AUDIO_TRACKS = 32

# A play item's angles, its own clip among them: number_of_angles is an
# 8-bit field (playlist.angle_block). No public description gives a lower
# limit players keep to.
MAX_ANGLES = 255

# frame rate -> (video_format, frame_rate) codes; 25 and 29.97 fps are coded
# as progressive frames in an interlaced (1080i) stream, as the format has
# no 1080p at those rates
FORMATS = {
    (24000, 1001): (6, 1),     # 1080p 23.976
    (25, 1): (4, 3),           # 1080i 25
    (30000, 1001): (4, 4),     # 1080i 29.97
}
# 720p: 1280 x 720 progressive. 50 and 59.94 frames a second stay as they
# are, so 25 and 29.97 fps pictures go on it at twice their rate (disc_rate).
# The codes are libbluray's bd_video_format_e / bd_video_rate_e (720P = 5;
# 23.976 = 1, 50 = 6, 59.94 = 7)
FORMATS_720 = {
    (24000, 1001): (5, 1),     # 720p 23.976
    (50, 1): (5, 6),           # 720p 50
    (60000, 1001): (5, 7),     # 720p 59.94
}
# 1080 lines progressive at every rate, 25 and 29.97 at twice theirs (6 =
# 1080P in bd_video_format_e): a kind of picture for a title alone, on an
# AVCHD disc for players of AVCHD Progressive (AVCHD 2.0 of 2011: 1080 lines
# at 50 and 59.94 frames a second, at most 28 Mbit/s, H.264 High Profile at
# level 4.2: https://en.wikipedia.org/wiki/AVCHD, which also says that this is
# "not compliant with the current Blu-ray Disc specification"). The BD-ROM
# format has 1080p at 23.976 and 24 only (Blu-ray Disc Association, White
# Paper 2.B, Audio Visual Application Format Specifications for BD-ROM, March
# 2005, 3.3)
FORMATS_1080P = {
    (24000, 1001): (6, 1),     # 1080p 23.976
    (50, 1): (6, 6),           # 1080p 50
    (60000, 1001): (6, 7),     # 1080p 59.94
}
# 2160 lines, an Ultra HD Blu-ray (2160P = 8 in bd_video_format_e; 24 = 2, 25
# = 3 in bd_video_rate_e). The Blu-ray Disc Association's public paper says
# "up to 60" frames a second, progressive, and lists no rates (White Paper
# Blu-ray Disc Format, General, 4th edition, 2015, 1.4.3). Whether 29.97 and 30
# are among them no public specification says, and what others write differs,
# so such pictures go on the disc at twice their rate, which is right either way
FORMATS_2160 = {
    (24000, 1001): (8, 1),     # 2160p 23.976
    (24, 1): (8, 2),           # 2160p 24
    (25, 1): (8, 3),           # 2160p 25
    (50, 1): (8, 6),           # 2160p 50
    (60000, 1001): (8, 7),     # 2160p 59.94
}
# the frame_rate codes' rates (bd_video_rate_e of bluray.h)
RATES = {1: (24000, 1001), 2: (24, 1), 3: (25, 1), 4: (30000, 1001), 6: (50, 1), 7: (60000, 1001)}
KINDS = {"1080": FORMATS, "1080p": FORMATS_1080P, "720": FORMATS_720, "2160": FORMATS_2160}
FRAMES = {"1080": (WIDTH, HEIGHT), "1080p": (WIDTH, HEIGHT), "720": (1280, 720),
          "2160": (3840, 2160)}


def graphics_size(video="1080"):
    """The frame a `video` disc's buttons and subtitles are placed on: its
    picture's, but 1920 x 1080 on a disc of 2160 lines (libbluray draws and
    presses HDMV buttons placed so over an HEVC menu)."""
    return (WIDTH, HEIGHT) if video == "2160" else FRAMES[video]


def disc_rate(fps, video="1080"):
    """The rate a picture at `fps` goes on the disc at: 25 and 29.97 become
    50 and 59.94 progressive in 720p and 1080p, 29.97 becomes 59.94 on a
    disc of 2160 lines."""
    if fps in {"720": ((25, 1), (30000, 1001)), "1080p": ((25, 1), (30000, 1001)),
               "2160": ((30000, 1001),)}.get(video, ()):
        return (2 * fps[0], fps[1])
    return fps


def video_codes(fps, video="1080"):
    """(video_format, frame_rate) codes of pictures at `fps` of the kind
    `video` ("1080", "1080p", "720" or "2160"), or None when it has no such
    format."""
    return KINDS.get(video, FORMATS).get(disc_rate(fps, video))


def version(video="1080"):
    """The version number the navigation files of a `video` disc carry."""
    return VERSION_2160 if video == "2160" else VERSION


def ts_rate(video="1080"):
    """The ts_recording_rate of a `video` disc's clips (bytes/s)."""
    return TS_RATE_2160 if video == "2160" else TS_RATE


CODING_HEVC = 0x24
CODING_H264, CODING_LPCM, CODING_AC3, CODING_DTS = 0x1B, 0x80, 0x81, 0x82
# DTS-HD High Resolution Audio and DTS-HD Master Audio: a DTS core with its
# extensions (the stream types of libbluray's bluray.h)
CODING_DTSHD, CODING_DTSHD_MA = 0x85, 0x86
CODING_PG, CODING_IG = 0x90, 0x91
# what a clip used as it is may carry besides (bd_stream_type_e of bluray.h):
# MPEG-1, MPEG-2 and VC-1 video; MPEG-1 and MPEG-2 sound, TrueHD and
# Dolby Digital Plus
CODING_MPEG1, CODING_MPEG2, CODING_VC1 = 0x01, 0x02, 0xEA
VIDEO_CODINGS = (CODING_MPEG1, CODING_MPEG2, CODING_H264, CODING_HEVC, CODING_VC1)
SOUND_CODINGS = (0x03, 0x04, CODING_LPCM, CODING_AC3, CODING_DTS, 0x83, 0x84, CODING_DTSHD,
                 CODING_DTSHD_MA)
DTS_CODINGS = (CODING_DTS, CODING_DTSHD, CODING_DTSHD_MA)

# bd_dynamic_range_type_e and bd_color_space_e of bluray.h. What libbluray
# reads them from, in the video stream's attributes and in index.bdmv, was
# found by changing bits of discs bdmvkit wrote and asking it
# (bd_get_playlist_info, bd_read_clpi, bd_get_disc_info)
DYNAMIC_RANGES = {"sdr": 0, "hdr10": 1}
COLOR_SPACES = {"bt709": 1, "bt2020": 2}


@dataclasses.dataclass(frozen=True)
class VideoStream:
    """A clip's video stream as its attributes say it: H.264 says nothing of
    its colours, HEVC (a disc of 2160 lines) its dynamic range and colour
    space."""
    coding: int = CODING_H264
    dynamic_range: int = 0
    color_space: int = 0

    @property
    def colours(self):
        """The byte that holds both: dynamic range, then colour space, 4 bits
        each. (The byte after it carries cr_flag and hdr_plus_flag, by
        bluray.h's names; no public description says what they mean, so it
        is written 0.)"""
        return self.dynamic_range << 4 | self.color_space


H264 = VideoStream()


def video_stream(video="1080", dynamic_range="sdr", color_space=None):
    """The VideoStream of a clip on a `video` disc: H264, or HEVC of the
    dynamic range "sdr" or "hdr10", in BT.709 or BT.2020 (when `color_space`
    does not say: HDR10 in BT.2020, else BT.709)."""
    if video != "2160":
        return H264
    space = color_space or ("bt2020" if dynamic_range == "hdr10" else "bt709")
    return VideoStream(CODING_HEVC, DYNAMIC_RANGES[dynamic_range], COLOR_SPACES[space])


# sampling_frequency of a sound track (bluray.h): 48, 96 and 192 kHz, and
# 96 or 192 kHz over a 48 kHz core (a DTS core runs at 48 kHz at most)
RATE_CODES = {48000: 1, 96000: 4, 192000: 5}
CORE_RATE_CODES = {96000: 14, 192000: 12}

# ISO 639-1 -> ISO 639-2/B (the disc's codes)
LANGS = {
    "ar": "ara", "bg": "bul", "ca": "cat", "cs": "cze", "da": "dan", "de": "ger",
    "el": "gre", "en": "eng", "es": "spa", "et": "est", "fa": "per", "fi": "fin",
    "fr": "fre", "he": "heb", "hi": "hin", "hr": "hrv", "hu": "hun", "id": "ind",
    "is": "ice", "it": "ita", "ja": "jpn", "ko": "kor", "lt": "lit", "lv": "lav",
    "ms": "may", "nl": "dut", "no": "nor", "pl": "pol", "pt": "por", "ro": "rum",
    "ru": "rus", "sk": "slo", "sl": "slv", "sr": "srp", "sv": "swe", "th": "tha",
    "tr": "tur", "uk": "ukr", "vi": "vie", "zh": "chi",
}


def lang3(code):
    return LANGS.get((code or "").lower(), "und")


CODECS = {"ac3": CODING_AC3, "lpcm": CODING_LPCM, "dts": CODING_DTS, "dtshd": CODING_DTSHD,
          "dtshd_ma": CODING_DTSHD_MA}
# the codings a track may have above 48 kHz
HIGH_RATE_CODINGS = (CODING_LPCM, CODING_DTSHD, CODING_DTSHD_MA)


def rate_code(coding, rate=48000):
    """A sound track's sampling_frequency code; a DTS-HD track above 48 kHz
    has its 48 kHz core's code."""
    if rate != 48000 and coding not in HIGH_RATE_CODINGS:
        raise BdmvError(f"{rate} Hz: only LPCM and DTS-HD tracks go above 48 kHz")
    if coding in (CODING_DTSHD, CODING_DTSHD_MA) and rate in CORE_RATE_CODES:
        return CORE_RATE_CODES[rate]
    if rate not in RATE_CODES:
        raise BdmvError(f"{rate} Hz: a sound track runs at 48, 96 or 192 kHz")
    return RATE_CODES[rate]
