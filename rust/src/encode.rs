//! Encoding with ffmpeg and x264 (bdmvkit/encode.py): the same ffmpeg and
//! ffprobe command lines, run in the same order, and the same errors.

use std::process::{Command, Stdio};

use crate::errors::{bdmv, os_error, Error, Result};
use crate::formats::{AUDIO_PID, CODING_IG, IG_PID, MAX_VIDEO_BPS, PG_PID, PMT_PID, VIDEO_PID};
use crate::m2ts;
use crate::py::{self, parse_float, strip, Num};

pub const WIDTH: i64 = 1920;
pub const HEIGHT: i64 = 1080;
pub const VBV_BUFFER: i64 = 30_000_000;
/// formats.FORMATS: the 1080-line rates, (video format, frame rate) codes
pub const FORMATS: [((i64, i64), (i64, i64)); 3] = [((24000, 1001), (6, 1)), ((25, 1), (4, 3)), ((30000, 1001), (4, 4))];

pub fn format_of(fps: (i64, i64)) -> Option<(i64, i64)> {
    FORMATS.iter().find(|f| f.0 == fps).map(|f| f.1)
}

/// shutil.which(name): the first executable file of that name on PATH.
pub fn which(name: &str) -> Option<String> {
    use std::os::unix::fs::PermissionsExt;
    let ok = |p: &str| std::fs::metadata(p).is_ok_and(|m| !m.is_dir() && m.permissions().mode() & 0o111 != 0);
    if name.contains('/') {
        return ok(name).then(|| name.to_string());
    }
    let path = std::env::var("PATH").unwrap_or_else(|_| "/bin:/usr/bin".into());
    let mut seen = Vec::new();
    for dir in path.split(':') {
        if seen.contains(&dir) {
            continue;
        }
        seen.push(dir);
        let p = crate::nav::join(dir, name);
        if ok(&p) {
            return Some(p);
        }
    }
    None
}

/// ffprobe: the one on PATH, else the one beside `ffmpeg`.
fn probe(ffmpeg: &str) -> String {
    which("ffprobe").unwrap_or_else(|| ffmpeg.replace("ffmpeg", "ffprobe"))
}

pub struct Run {
    pub ok: bool,
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
}

/// subprocess.run(cmd, capture_output=True): OSError when it cannot start.
pub fn run(cmd: &[String]) -> Result<Run> {
    let out = Command::new(&cmd[0]).args(&cmd[1..]).stdin(Stdio::inherit()).output()
        .map_err(|e| os_error(&e, &cmd[0]))?;
    Ok(Run { ok: out.status.success(), stdout: out.stdout, stderr: out.stderr })
}

/// Output read as text=True reads it: UTF-8, its line ends made "\n".
pub fn text(b: &[u8]) -> String {
    String::from_utf8_lossy(b).replace("\r\n", "\n").replace('\r', "\n")
}

/// The last `n` characters of `s`.
fn tail(s: &str, n: usize) -> String {
    let c: Vec<char> = s.chars().collect();
    c[c.len().saturating_sub(n)..].iter().collect()
}

fn s(v: &[&str]) -> Vec<String> {
    v.iter().map(|x| x.to_string()).collect()
}

/// Python's f"{x:.Nf}" of a float.
fn fixed(x: f64, n: usize) -> String {
    if x.is_nan() {
        return "nan".into();
    }
    format!("{x:.n$}")
}

/// encode.video_args
pub fn video_args(fps: (i64, i64), max_bps: i64, fast: bool, keys: &[f64], bitrate: Option<Num>) -> Result<Vec<String>> {
    let Some((format, _)) = format_of(fps) else {
        let all: Vec<String> = FORMATS.iter().map(|f| format!("{}/{}", f.0 .0, f.0 .1)).collect();
        return bdmv(format!("{}/{} fps has no Blu-ray format (use one of {})", fps.0, fps.1, all.join(", ")));
    };
    let gop = py::round(fps.0 as f64 / fps.1 as f64);
    let mut x264 = format!("bluray-compat=1:slices=4:aud=1:nal-hrd=vbr:keyint={gop}:min-keyint=1:force-cfr=1");
    if format == 4 {
        x264 += ":fake-interlaced=1:pic-struct=1";
    }
    if let Some(b) = bitrate {
        if !(0.0 < b.f() && b.f() <= max_bps as f64) {
            return bdmv(format!("a video bit rate of {b} bit/s is outside 1 to {max_bps}"));
        }
    }
    let rate = match bitrate {
        Some(b) if b.f() != 0.0 => vec!["-b:v".to_string(), match b {
            Num::Int(i) => i.to_string(),
            Num::Float(x) => (x.trunc() as i64).to_string(),
        }],
        _ => s(&["-crf", if fast { "24" } else { "19" }]),
    };
    let mut args = s(&["-c:v", "libx264", "-preset", if fast { "ultrafast" } else { "medium" }]);
    args.extend(rate);
    args.extend(s(&["-profile:v", "high", "-level", "4.1", "-maxrate"]));
    args.extend([max_bps.to_string(), "-bufsize".into(), VBV_BUFFER.to_string(), "-x264-params".into(), x264,
                 "-r".into(), format!("{}/{}", fps.0, fps.1)]);
    args.extend(s(&["-pix_fmt", "yuv420p", "-aspect", "16:9", "-color_primaries", "bt709", "-color_trc", "bt709",
                    "-colorspace", "bt709", "-forced-idr", "1"]));
    if !keys.is_empty() {
        let mut k = keys.to_vec();
        k.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        args.push("-force_key_frames".into());
        args.push(k.iter().map(|t| fixed(*t, 6)).collect::<Vec<_>>().join(","));
    }
    Ok(args)
}

/// encode.audio_args for an "ac3" track
pub fn ac3_args(channels: i64, k: usize) -> Vec<String> {
    let bitrate = if channels > 2 { 448000 } else { 192000 };
    vec![format!("-c:a:{k}"), "ac3".into(), format!("-b:a:{k}"), bitrate.to_string(), format!("-ar:a:{k}"),
         "48000".into(), format!("-ac:a:{k}"), channels.to_string()]
}

/// encode.fit_filter
pub fn fit_filter(fps: (i64, i64)) -> String {
    format!("scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,\
             setsar=1,fps={}/{}", fps.0, fps.1)
}

/// encode.AudioTrack: the audio stream `stream` of `source` (None: the
/// video file itself), encoded as `codec` ("ac3", "lpcm" or "copy").
#[derive(Clone, Debug)]
pub struct AudioTrack {
    pub source: Option<String>,
    pub codec: String,
    pub channels: i64,
    pub stream: i64,
    pub bitrate: Option<i64>,
}

impl AudioTrack {
    /// encode_clip's `audio` given as a codec: one track of the source's first audio stream.
    pub fn of_source(codec: &str, channels: i64) -> AudioTrack {
        AudioTrack { source: None, codec: codec.into(), channels, stream: 0, bitrate: None }
    }
}

/// encode.audio_args: options for audio output stream k.
pub fn audio_args(codec: &str, channels: i64, k: usize, bitrate: Option<i64>) -> Result<Vec<String>> {
    match codec {
        "copy" => Ok(vec![format!("-c:a:{k}"), "copy".into()]),
        "lpcm" => Ok(vec![format!("-c:a:{k}"), "pcm_bluray".into(), format!("-sample_fmt:a:{k}"), "s16".into(),
                          format!("-ar:a:{k}"), "48000".into(), format!("-ac:a:{k}"), "2".into()]),
        "ac3" => {
            let bitrate = bitrate.filter(|b| *b != 0).unwrap_or(if channels > 2 { 448000 } else { 192000 });
            Ok(vec![format!("-c:a:{k}"), "ac3".into(), format!("-b:a:{k}"), bitrate.to_string(),
                    format!("-ar:a:{k}"), "48000".into(), format!("-ac:a:{k}"), channels.to_string()])
        }
        _ => bdmv(format!("unknown audio codec {} (ac3, lpcm or copy)", py::repr_str(codec))),
    }
}

/// encode.encode_clip: `source` encoded into the Blu-ray clip `out`, with
/// `tracks` as its sound (silence for a file without sound), key frames at
/// `chapters`, the PGS streams `sups` muxed in, and an average video bit
/// rate `bitrate` instead of constant quality.
#[allow(clippy::too_many_arguments)]
pub fn encode_clip(source: &str, out: &str, fps: (i64, i64), chapters: &[f64], tracks: &[AudioTrack],
                   sups: &[String], max_bps: i64, fast: bool, bitrate: Option<Num>) -> Result<()> {
    let Some(ffmpeg) = which("ffmpeg") else { return bdmv("encoding needs ffmpeg (with libx264)") };
    if tracks.is_empty() {
        return bdmv("a clip needs at least one audio track");
    }
    let mut cmd = vec![ffmpeg.clone()];
    cmd.extend(s(&["-hide_banner", "-nostdin", "-v", "error", "-y", "-i", source]));
    // file (None: source, Some(""): silence) -> input number
    let mut inputs: Vec<(Option<String>, usize)> = vec![(None, 0)];
    let mut input_of = |cmd: &mut Vec<String>, key: Option<String>, args: Vec<String>| -> usize {
        if let Some((_, n)) = inputs.iter().find(|(k, _)| *k == key) {
            return *n;
        }
        let n = cmd.iter().filter(|a| *a == "-i").count();
        inputs.push((key, n));
        cmd.extend(args);
        n
    };
    let mut graph = vec![format!("[0:v:0]{}[v]", fit_filter(fps))];
    let mut sound = Vec::new();
    let mut codecs = Vec::new();
    for (k, tr) in tracks.iter().enumerate() {
        // tr.source or source
        let file = tr.source.as_deref().filter(|f| !f.is_empty()).unwrap_or(source);
        if !has_audio(file, &ffmpeg, tr.stream)? {
            if tr.codec == "copy" {
                return bdmv(format!("{file} has no audio stream {} to copy", tr.stream));
            }
            let n = input_of(&mut cmd, Some(String::new()),
                             s(&["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]));
            sound.extend(["-map".to_string(), format!("{n}:a:0")]);
        } else {
            let args = vec!["-i".to_string(), tr.source.clone().unwrap_or_else(|| "None".into())];
            let n = input_of(&mut cmd, tr.source.clone(), args);
            if tr.codec == "copy" {
                sound.extend(["-map".to_string(), format!("{n}:a:{}", tr.stream)]);
            } else {
                // padded with silence: the picture alone decides where the clip ends
                graph.push(format!("[{n}:a:{}]apad[a{k}]", tr.stream));
                sound.extend(["-map".to_string(), format!("[a{k}]")]);
            }
        }
        codecs.extend(audio_args(&tr.codec, tr.channels, k, tr.bitrate)?);
    }
    let first_sup = cmd.iter().filter(|a| *a == "-i").count();
    for sup in sups {
        cmd.extend(["-i".to_string(), sup.clone()]);
    }
    cmd.extend(["-filter_complex".to_string(), graph.join(";"), "-map".into(), "[v]".into()]);
    cmd.extend(sound);
    for k in 0..sups.len() {
        cmd.extend(["-map".to_string(), format!("{}:s:0", first_sup + k)]);
    }
    let keys: Vec<f64> = chapters.iter().copied().filter(|t| *t > 0.0).collect();
    cmd.extend(video_args(fps, max_bps, fast, &keys, bitrate)?);
    cmd.extend(codecs);
    if !sups.is_empty() {
        cmd.extend(s(&["-c:s", "copy"]));
    }
    cmd.extend(["-streamid".to_string(), format!("0:{VIDEO_PID}")]);
    for k in 0..tracks.len() {
        cmd.extend(["-streamid".to_string(), format!("{}:{}", 1 + k, AUDIO_PID as usize + k)]);
    }
    for k in 0..sups.len() {
        cmd.extend(["-streamid".to_string(), format!("{}:{}", 1 + tracks.len() + k, PG_PID as usize + k)]);
    }
    cmd.extend(["-t".to_string(), fixed(duration(source, &ffmpeg)?, 3)]);
    cmd.extend(s(&["-f", "mpegts", "-mpegts_m2ts_mode", "1", "-mpegts_pmt_start_pid"]));
    cmd.extend([PMT_PID.to_string(), out.to_string()]);
    let p = run(&cmd)?;
    if !p.ok {
        return bdmv(format!("ffmpeg could not encode {source}: {}", tail(strip(&text(&p.stderr)), 800)));
    }
    Ok(())
}

/// encode._duration: seconds of the first video stream (or of the file).
fn duration(source: &str, ffmpeg: &str) -> Result<f64> {
    let probe = probe(ffmpeg);
    for entries in [&["-select_streams", "v:0", "-show_entries", "stream=duration"][..],
                    &["-show_entries", "format=duration"][..]] {
        let mut cmd = vec![probe.clone(), "-v".into(), "error".into()];
        cmd.extend(s(entries));
        cmd.extend(s(&["-of", "csv=p=0", source]));
        let p = run(&cmd)?;
        let out = text(&p.stdout);
        if let Some(x) = py::splitlines(strip(&out)).first().and_then(|l| parse_float(l)) {
            return Ok(x);
        }
    }
    bdmv(format!("cannot tell how long {source} is"))
}

fn has_audio(source: &str, ffmpeg: &str, stream: i64) -> Result<bool> {
    let mut cmd = vec![probe(ffmpeg)];
    cmd.extend(s(&["-v", "error", "-select_streams"]));
    cmd.push(format!("a:{stream}"));
    cmd.extend(s(&["-show_entries", "stream=index", "-of", "csv=p=0", source]));
    Ok(!strip(&text(&run(&cmd)?.stdout)).is_empty())
}

/// encode.picture: a picture file as (width, height, RGBA bytes), scaled to
/// `size` when given.
pub fn picture(path: &str, size: Option<(i64, i64)>) -> Result<(i64, i64, Vec<u8>)> {
    let Some(ffmpeg) = which("ffmpeg") else { return bdmv("reading pictures needs ffmpeg") };
    let (w, h) = match size {
        Some(wh) => wh,
        None => {
            let mut cmd = vec![probe(&ffmpeg)];
            cmd.extend(s(&["-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                           "-of", "csv=p=0", path]));
            let out = text(&run(&cmd)?.stdout);
            let parts: Vec<&str> = strip(&out).split(',').take(2).collect();
            let vals: Vec<Option<i64>> = parts.iter().map(|v| py::parse_int(v)).collect();
            match vals[..] {
                [Some(w), Some(h)] => (w, h),
                _ => return bdmv(format!("cannot read the picture {path}")),
            }
        }
    };
    let mut cmd = vec![ffmpeg];
    cmd.extend(s(&["-hide_banner", "-nostdin", "-v", "error", "-i", path, "-frames:v", "1", "-vf"]));
    cmd.push(format!("scale={w}:{h}"));
    cmd.extend(s(&["-f", "rawvideo", "-pix_fmt", "rgba", "-"]));
    let p = run(&cmd)?;
    if !p.ok || p.stdout.len() as i64 != w * h * 4 {
        let why = tail(&String::from_utf8_lossy(&p.stderr), 300);
        return bdmv(format!("cannot read the picture {path}: {why}"));
    }
    Ok((w, h, p.stdout))
}

/// igs.patch_ig_stream_type: the IG stream marked 0x91 in every PMT.
pub fn patch_ig_stream_type(path: &str) -> Result<()> {
    m2ts::set_stream_types(path, &[(IG_PID, CODING_IG)], PMT_PID, 1 << 22)
}

/// encode.encode_menu
#[allow(clippy::too_many_arguments)]
pub fn encode_menu(background: &str, sup: &str, out: &str, fps: (i64, i64), seconds: f64, fast: bool, motion: bool,
                   music: Option<&str>, keys: &[f64]) -> Result<()> {
    let Some(ffmpeg) = which("ffmpeg") else { return bdmv("encoding needs ffmpeg (with libx264)") };
    if !motion {
        // a picture ffmpeg cannot decode, looped (-loop 1), keeps ffmpeg
        // trying for ever: one frame of it is decoded first, or refused
        let mut check = vec![ffmpeg.clone()];
        check.extend(s(&["-hide_banner", "-nostdin", "-v", "error", "-i", background, "-frames:v", "1", "-f", "null",
                         "-"]));
        let p = run(&check)?;
        if !p.ok {
            return bdmv(format!("cannot read the picture {background}: {}", tail(strip(&text(&p.stderr)), 300)));
        }
    }
    let mut cmd = vec![ffmpeg];
    cmd.extend(s(&["-hide_banner", "-nostdin", "-v", "error", "-y"]));
    if motion {
        cmd.extend(s(&["-i", background]));
    } else {
        cmd.extend(["-loop".to_string(), "1".into(), "-framerate".into(), format!("{}/{}", fps.0, fps.1), "-t".into(),
                    fixed(seconds, 3), "-i".into(), background.into()]);
    }
    cmd.extend(s(&["-f", "sup", "-i", sup]));
    if let Some(m) = music {
        cmd.extend(s(&["-i", m]));
    }
    let mut graph = format!("[0:v]{},format=yuv420p[v]", fit_filter(fps));
    let mut maps = s(&["-map", "[v]", "-map", "1:0"]);
    let mut ids = vec!["-streamid".to_string(), format!("0:{VIDEO_PID}"), "-streamid".into(), format!("1:{IG_PID}")];
    let mut sound = Vec::new();
    if music.is_some() {
        graph += ";[2:a:0]apad[a]";
        maps.extend(s(&["-map", "[a]"]));
        ids.extend(["-streamid".to_string(), format!("2:{AUDIO_PID}")]);
        sound = ac3_args(2, 0);
    }
    let keys: Vec<f64> = keys.iter().copied().filter(|t| *t != 0.0 && *t > 0.0).collect();
    cmd.extend(["-filter_complex".to_string(), graph]);
    cmd.extend(maps);
    cmd.extend(video_args(fps, MAX_VIDEO_BPS, fast, &keys, None)?);
    cmd.extend(sound);
    cmd.extend(s(&["-c:s", "copy"]));
    cmd.extend(ids);
    cmd.extend(["-t".to_string(), fixed(seconds, 3)]);
    cmd.extend(s(&["-f", "mpegts", "-mpegts_m2ts_mode", "1", "-mpegts_pmt_start_pid"]));
    cmd.extend([PMT_PID.to_string(), out.to_string()]);
    let p = run(&cmd)?;
    if !p.ok {
        return bdmv(format!("ffmpeg could not encode the menu {background}: {}", tail(strip(&text(&p.stderr)), 800)));
    }
    patch_ig_stream_type(out)
}

/// encode.is_video: whether `path` is a video rather than a picture.
pub fn is_video(path: &str) -> Result<bool> {
    let ffmpeg = which("ffmpeg").unwrap_or_else(|| "ffmpeg".into());
    let mut cmd = vec![probe(&ffmpeg)];
    cmd.extend(s(&["-v", "error", "-show_entries", "format=format_name", "-of", "csv=p=0", path]));
    let out = text(&run(&cmd)?.stdout);
    let name = strip(&out);
    if name.is_empty() {
        return bdmv(format!("cannot read {path}"));
    }
    Ok(!(name == "image2" || name.ends_with("_pipe")))
}

/// encode.media_seconds: how long a video or sound file lasts.
pub fn media_seconds(path: &str) -> Result<f64> {
    let ffmpeg = which("ffmpeg").unwrap_or_else(|| "ffmpeg".into());
    let mut cmd = vec![probe(&ffmpeg)];
    cmd.extend(s(&["-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]));
    match parse_float(strip(&text(&run(&cmd)?.stdout))) {
        Some(x) => Ok(x),
        None => bdmv(format!("cannot tell how long {path} is")),
    }
}

/// encode.add_ig_stream: `clip` with the IG stream `sup` muxed in, as `out`.
pub fn add_ig_stream(clip: &str, sup: &str, out: &str) -> Result<()> {
    let Some(ffmpeg) = which("ffmpeg") else { return bdmv("muxing needs ffmpeg") };
    let mut cmd = vec![probe(&ffmpeg)];
    cmd.extend(s(&["-v", "error", "-show_entries", "stream=index,id", "-of", "csv=p=0", clip]));
    let listing = text(&run(&cmd)?.stdout);
    // (ffprobe lists a stream again under its program: one each, by index)
    let mut streams: Vec<(String, String)> = Vec::new();
    for line in listing.split(py::is_space).filter(|l| !l.is_empty() && l.contains(',')) {
        let mut parts = line.splitn(3, ',');
        let (k, v) = (parts.next().unwrap().to_string(), parts.next().unwrap().to_string());
        match streams.iter_mut().find(|(a, _)| *a == k) {
            Some(e) => e.1 = v,
            None => streams.push((k, v)),
        }
    }
    let mut keyed = Vec::new();
    for (k, v) in &streams {
        keyed.push((py::int_of(k)?, v.clone()));
    }
    keyed.sort_by_key(|e| e.0);
    let mut pids = Vec::new();
    for (_, v) in &keyed {
        pids.push(py::int16(v)?);
    }
    if pids.is_empty() {
        return bdmv(format!("cannot read the streams of {clip}"));
    }
    let start = m2ts::scan_m2ts(clip, m2ts::VIDEO_PID)?.first_pts;
    let mut data = Vec::new();
    {
        use std::io::Read;
        crate::errors::open(sup)?.read_to_end(&mut data).map_err(|e| os_error(&e, sup))?;
    }
    let pts = ((start & 0xFFFF_FFFF) as u32).to_be_bytes();
    let mut i = 0;
    while i + 13 <= data.len() {
        data[i + 2..i + 6].copy_from_slice(&pts);
        data[i + 6..i + 10].copy_from_slice(&pts);
        i += 13 + u16::from_be_bytes([data[i + 11], data[i + 12]]) as usize;
    }
    let timed = format!("{out}.sup");
    std::fs::write(&timed, &data).map_err(|e| os_error(&e, &timed))?;
    let mut cmd = vec![ffmpeg];
    cmd.extend(s(&["-hide_banner", "-nostdin", "-v", "error", "-y", "-copyts", "-i", clip, "-f", "sup", "-i", &timed,
                   "-map", "0", "-map", "1:0", "-c", "copy"]));
    for (k, pid) in pids.iter().chain(std::iter::once(&IG_PID)).enumerate() {
        cmd.extend(["-streamid".to_string(), format!("{k}:{pid}")]);
    }
    cmd.extend(s(&["-f", "mpegts", "-mpegts_m2ts_mode", "1", "-mpegts_pmt_start_pid"]));
    cmd.extend([PMT_PID.to_string(), out.to_string()]);
    let p = run(&cmd);
    std::fs::remove_file(&timed).map_err(|e| os_error(&e, &timed))?;
    let p = p?;
    if !p.ok {
        return bdmv(format!("ffmpeg could not add the pop-up menu to {clip}: {}", tail(strip(&text(&p.stderr)), 800)));
    }
    patch_ig_stream_type(out)
}

/// tempfile.TemporaryDirectory(prefix="bdmvkit-"): removed when dropped.
pub struct TempDir(pub String);

impl TempDir {
    pub fn new() -> Result<TempDir> {
        use std::time::{SystemTime, UNIX_EPOCH};
        const CHARS: &[u8] = b"abcdefghijklmnopqrstuvwxyz0123456789_";
        let base = std::env::temp_dir();
        let mut seed = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_nanos() as u64)
            ^ ((std::process::id() as u64) << 32);
        for _ in 0..100 {
            let mut name = String::from("bdmvkit-");
            for _ in 0..8 {
                seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
                name.push(CHARS[((seed >> 33) % CHARS.len() as u64) as usize] as char);
            }
            let path = base.join(name);
            match std::fs::create_dir(&path) {
                Ok(()) => return Ok(TempDir(path.to_string_lossy().into_owned())),
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(os_error(&e, &path.to_string_lossy())),
            }
        }
        Err(Error::Os("[Errno 17] No usable temporary directory name found".into()))
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}
