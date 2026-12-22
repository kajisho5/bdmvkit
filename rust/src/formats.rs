//! Numbers of the BD-ROM format bdmvkit writes: stream PIDs, coding types,
//! video format and frame rate codes (bdmvkit/formats.py).

use crate::errors::{bdmv, Result};
use crate::py::Num;

pub const VERSION: &[u8] = b"0200";
pub const TS_RATE: i64 = 48_000_000 / 8;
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
pub const CODING_LPCM: i64 = 0x80;
pub const CODING_AC3: i64 = 0x81;
pub const CODING_DTS: i64 = 0x82;
pub const CODING_DTSHD: i64 = 0x85;
pub const CODING_DTSHD_MA: i64 = 0x86;
pub const CODING_PG: i64 = 0x90;
pub const CODING_IG: i64 = 0x91;
pub const DTS_CODINGS: [i64; 3] = [CODING_DTS, CODING_DTSHD, CODING_DTSHD_MA];
const HIGH_RATE_CODINGS: [i64; 3] = [CODING_LPCM, CODING_DTSHD, CODING_DTSHD_MA];

/// A frame rate as Python holds it: a tuple of two numbers.
pub type Fps = (Num, Num);

fn eq(fps: Fps, num: i64, den: i64) -> bool {
    fps.0.f() == num as f64 && fps.1.f() == den as f64
}

/// formats.disc_rate: on a 720p disc, 25 and 29.97 become 50 and 59.94.
pub fn disc_rate(fps: Fps, video: &str) -> Fps {
    if video == "720" && (eq(fps, 25, 1) || eq(fps, 30000, 1001)) {
        let twice = match fps.0 {
            Num::Int(i) => Num::Int(2 * i),
            Num::Float(x) => Num::Float(2.0 * x),
        };
        return (twice, fps.1);
    }
    fps
}

/// formats.video_codes: (video_format, frame_rate) of pictures at `fps` on a
/// `video` ("1080" or "720") disc, or None.
pub fn video_codes(fps: Fps, video: &str) -> Option<(i64, i64)> {
    let fps = disc_rate(fps, video);
    let table: &[((i64, i64), (i64, i64))] = if video == "720" {
        &[((24000, 1001), (5, 1)), ((50, 1), (5, 6)), ((60000, 1001), (5, 7))]
    } else {
        &[((24000, 1001), (6, 1)), ((25, 1), (4, 3)), ((30000, 1001), (4, 4))]
    };
    table.iter().find(|((n, d), _)| eq(fps, *n, *d)).map(|(_, c)| *c)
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
