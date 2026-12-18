//! bdmvkit in Rust: the parts of the Python package ported so far, each
//! giving the same bytes as the Python code (tests/test_rust_parity.py).
//!
//! * `m2ts`: reading a BDAV transport stream back (key frames, the span of
//!   its pictures, its program map table) and retyping its streams in place.
//! * `nav` with `program`, `clip`, `playlist`, `hdmv`, `uops`, `formats`:
//!   a disc's navigation (clip information, playlists, index.bdmv,
//!   MovieObject.bdmv) written from a program.
//! * `pgs`: subtitle tracks (PGS streams) and reading them back; `igs`:
//!   the Interactive Graphics streams of menus' buttons.
//! * `plan`: the bit rates of a disc of sessions from a chapter list.

pub mod clip;
pub mod contract;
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
