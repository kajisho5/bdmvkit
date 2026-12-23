//! bdmvkit in Rust: the Python package ported, every part giving the same
//! bytes as the Python code (tests/test_rust_parity.py).
//!
//! * `m2ts`: reading a BDAV transport stream back (key frames, the span of
//!   its pictures, its program map table) and retyping its streams in place.
//! * `nav` with `program`, `clip`, `playlist`, `hdmv`, `uops`, `formats`:
//!   a disc's navigation (clip information, playlists, index.bdmv,
//!   MovieObject.bdmv) written from a program.
//! * `cut`: a part of a clip as a clip of its own, for a title of clips used
//!   as they are (`program::ReadyPiece`).
//! * `pgs`: subtitle tracks (PGS streams) and reading them back; `igs`:
//!   the Interactive Graphics streams of menus' buttons.
//! * `plan`: the bit rates of a disc of sessions from a chapter list.
//! * `encode` and `disc`: clips and menus encoded with ffmpeg, and a BDMV
//!   folder built from them (the `encode` and `build` commands).

pub mod clip;
pub mod contract;
pub mod cut;
pub mod disc;
pub mod encode;
pub mod errors;
pub mod formats;
pub mod hdmv;
pub mod igs;
pub mod json;
pub mod m2ts;
pub mod nav;
pub mod pgs;
pub mod plan;
pub mod playlist;
pub mod program;
pub mod py;
pub mod uops;
