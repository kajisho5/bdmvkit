//! Numbers of the BD-ROM format bdmvkit writes: stream PIDs, coding types,
//! video format and frame rate codes (bdmvkit/formats.py).

use crate::errors::{bdmv, Result};
use crate::py::Num;

pub const VERSION: &[u8] = b"0200";
/// ... of a disc of 2160 lines (Ultra HD Blu-ray)
pub const VERSION_2160: &[u8] = b"0300";
pub const TS_RATE: i64 = 48_000_000 / 8;
/// A disc of 2160 lines, unless a title says its own (formats.py says why).
pub const TS_RATE_2160: i64 = 63_450_000 / 8;
/// an aligned unit: 32 source packets of 192 bytes (three sectors)
pub const UNIT_PACKETS: i64 = 32;
pub const NULL_PID: i64 = 0x1FFF;
/// primary video limit
pub const MAX_VIDEO_BPS: i64 = 40_000_000;

pub const VIDEO_PID: i64 = 0x1011;
pub const AUDIO_PID: i64 = 0x1100;
pub const PG_PID: i64 = 0x1200;
pub const IG_PID: i64 = 0x1400;
pub const PMT_PID: i64 = 0x0100;

pub const MAX_AUDIO_TRACKS: usize = 32;
/// A play item's angles, its own clip among them (number_of_angles is 8 bits).
pub const MAX_ANGLES: usize = 255;

pub const CODING_H264: i64 = 0x1B;
pub const CODING_HEVC: i64 = 0x24;
pub const CODING_LPCM: i64 = 0x80;
pub const CODING_AC3: i64 = 0x81;
pub const CODING_DTS: i64 = 0x82;
pub const CODING_DTSHD: i64 = 0x85;
pub const CODING_DTSHD_MA: i64 = 0x86;
pub const CODING_PG: i64 = 0x90;
pub const CODING_IG: i64 = 0x91;
/// What a clip used as it is may carry (bd_stream_type_e of bluray.h):
/// MPEG-1, MPEG-2, H.264, HEVC and VC-1 video ...
pub const VIDEO_CODINGS: [i64; 5] = [0x01, 0x02, CODING_H264, CODING_HEVC, 0xEA];
/// ... MPEG-1 and MPEG-2 sound, LPCM, AC-3, DTS, TrueHD, Dolby Digital Plus
/// and DTS-HD.
pub const SOUND_CODINGS: [i64; 9] =
    [0x03, 0x04, CODING_LPCM, CODING_AC3, CODING_DTS, 0x83, 0x84, CODING_DTSHD, CODING_DTSHD_MA];
pub const DTS_CODINGS: [i64; 3] = [CODING_DTS, CODING_DTSHD, CODING_DTSHD_MA];
const HIGH_RATE_CODINGS: [i64; 3] = [CODING_LPCM, CODING_DTSHD, CODING_DTSHD_MA];

/// A frame rate as Python holds it: a tuple of two numbers.
pub type Fps = (Num, Num);

fn eq(fps: Fps, num: i64, den: i64) -> bool {
    fps.0.f() == num as f64 && fps.1.f() == den as f64
}

/// formats.graphics_size: the frame a `video` disc's buttons and subtitles
/// are placed on: its picture's, but 1920 x 1080 on a disc of 2160 lines.
pub fn graphics_size(video: &str) -> (i64, i64) {
    if video == "720" { (1280, 720) } else { (1920, 1080) }
}

/// formats.FRAMES: the picture of each kind of video.
pub fn frame_size(video: &str) -> (i64, i64) {
    match video {
        "720" => (1280, 720),
        "2160" => (3840, 2160),
        _ => (1920, 1080),
    }
}

/// formats.version: the version number of a `video` disc's navigation files.
pub fn version(video: &str) -> &'static [u8] {
    if video == "2160" { VERSION_2160 } else { VERSION }
}

/// formats.ts_rate: the ts_recording_rate of a `video` disc's clips.
pub fn ts_rate(video: &str) -> i64 {
    if video == "2160" { TS_RATE_2160 } else { TS_RATE }
}

/// formats.VideoStream: a clip's video stream as its attributes say it.
/// H.264 says nothing of its colours, HEVC (a disc of 2160 lines) its
/// dynamic range and colour space.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct VideoStream {
    pub coding: i64,
    pub dynamic_range: i64,
    pub color_space: i64,
}

pub const H264: VideoStream = VideoStream { coding: CODING_H264, dynamic_range: 0, color_space: 0 };

impl Default for VideoStream {
    fn default() -> Self {
        H264
    }
}

impl VideoStream {
    /// The byte that holds both: dynamic range, then colour space, 4 bits
    /// each. (cr_flag and hdr_plus_flag, in the byte after it, stay 0: no
    /// public description says what they mean.)
    pub fn colours(&self) -> u8 {
        (self.dynamic_range << 4 | self.color_space) as u8
    }
}

/// formats.DYNAMIC_RANGES (bd_dynamic_range_type_e of bluray.h)
pub fn dynamic_range_code(name: &str) -> Option<i64> {
    match name {
        "sdr" => Some(0),
        "hdr10" => Some(1),
        _ => None,
    }
}

/// formats.COLOR_SPACES (bd_color_space_e of bluray.h)
pub fn color_space_code(name: &str) -> Option<i64> {
    match name {
        "bt709" => Some(1),
        "bt2020" => Some(2),
        _ => None,
    }
}

/// formats.video_stream: H264, or on a disc of 2160 lines HEVC of the
/// dynamic range "sdr" or "hdr10", in BT.709 or BT.2020 (when `color_space`
/// does not say: HDR10 in BT.2020, else BT.709). The names are checked ones
/// (Program::check).
pub fn video_stream(video: &str, dynamic_range: &str, color_space: Option<&str>) -> VideoStream {
    if video != "2160" {
        return H264;
    }
    let space = color_space.unwrap_or(if dynamic_range == "hdr10" { "bt2020" } else { "bt709" });
    VideoStream {
        coding: CODING_HEVC,
        dynamic_range: dynamic_range_code(dynamic_range).unwrap_or(0),
        color_space: color_space_code(space).unwrap_or(1),
    }
}

/// formats.disc_rate: 25 and 29.97 become 50 and 59.94 in 720p and 1080p,
/// 29.97 becomes 59.94 on a disc of 2160 lines.
pub fn disc_rate(fps: Fps, video: &str) -> Fps {
    let doubled = match video {
        "720" | "1080p" => eq(fps, 25, 1) || eq(fps, 30000, 1001),
        "2160" => eq(fps, 30000, 1001),
        _ => false,
    };
    if doubled {
        let twice = match fps.0 {
            Num::Int(i) => Num::Int(2 * i),
            Num::Float(x) => Num::Float(2.0 * x),
        };
        return (twice, fps.1);
    }
    fps
}

/// formats.video_codes: (video_format, frame_rate) of pictures at `fps` of
/// the kind `video` ("1080", "1080p", "720" or "2160"), or None.
pub fn video_codes(fps: Fps, video: &str) -> Option<(i64, i64)> {
    let fps = disc_rate(fps, video);
    let table: &[((i64, i64), (i64, i64))] = match video {
        "720" => &[((24000, 1001), (5, 1)), ((50, 1), (5, 6)), ((60000, 1001), (5, 7))],
        "1080p" => &[((24000, 1001), (6, 1)), ((50, 1), (6, 6)), ((60000, 1001), (6, 7))],
        "2160" => &[((24000, 1001), (8, 1)), ((24, 1), (8, 2)), ((25, 1), (8, 3)), ((50, 1), (8, 6)),
                    ((60000, 1001), (8, 7))],
        _ => &[((24000, 1001), (6, 1)), ((25, 1), (4, 3)), ((30000, 1001), (4, 4))],
    };
    table.iter().find(|((n, d), _)| eq(fps, *n, *d)).map(|(_, c)| *c)
}

/// formats.RATES: the rate a frame_rate code stands for (bd_video_rate_e of
/// bluray.h).
pub fn rate_of(code: i64) -> Option<Fps> {
    let (n, d) = match code {
        1 => (24000, 1001),
        2 => (24, 1),
        3 => (25, 1),
        4 => (30000, 1001),
        6 => (50, 1),
        7 => (60000, 1001),
        _ => return None,
    };
    Some((Num::Int(n), Num::Int(d)))
}

/// formats.rate_code: a sound track's sampling_frequency code.
pub fn rate_code(coding: i64, rate: i64) -> Result<i64> {
    if rate != 48000 && !HIGH_RATE_CODINGS.contains(&coding) {
        return bdmv(format!("{rate} Hz: only LPCM and DTS-HD tracks go above 48 kHz"));
    }
    if coding == CODING_DTSHD || coding == CODING_DTSHD_MA {
        match rate {
            96000 => return Ok(14),
            192000 => return Ok(12),
            _ => {}
        }
    }
    match rate {
        48000 => Ok(1),
        96000 => Ok(4),
        192000 => Ok(5),
        _ => bdmv(format!("{rate} Hz: a sound track runs at 48, 96 or 192 kHz")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn codes(num: i64, den: i64, video: &str) -> Option<(i64, i64)> {
        video_codes((Num::Int(num), Num::Int(den)), video)
    }

    #[test]
    fn the_rates_of_each_kind() {
        assert_eq!(codes(60000, 1001, "1080p"), Some((6, 7)));
        assert_eq!(codes(30000, 1001, "1080p"), Some((6, 7)));
        assert_eq!(codes(25, 1, "1080p"), Some((6, 6)));
        assert_eq!(codes(60000, 1001, "1080"), None);
        assert_eq!(codes(24, 1, "2160"), Some((8, 2)));
        assert_eq!(codes(25, 1, "2160"), Some((8, 3)));
        assert_eq!(codes(30000, 1001, "2160"), Some((8, 7)));
        assert_eq!(codes(30, 1, "2160"), None);
    }

    #[test]
    fn colours_of_2160_alone() {
        assert_eq!(video_stream("1080", "sdr", None), H264);
        assert_eq!(video_stream("2160", "sdr", None).colours(), 0x01);
        assert_eq!(video_stream("2160", "hdr10", None).colours(), 0x12);
        assert_eq!(video_stream("2160", "sdr", Some("bt2020")).colours(), 0x02);
        assert_eq!(graphics_size("2160"), (1920, 1080));
        // (a packet takes a whole number of 27 MHz ticks at this rate)
        assert_eq!(188 * 27_000_000 % TS_RATE_2160, 0);
    }
}
