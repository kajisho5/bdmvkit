//! bdmvkit in Rust: the parts of the Python package ported so far, each
//! giving the same bytes as the Python code (tests/test_rust_parity.py).
//!
//! * `m2ts`: reading a BDAV transport stream back (key frames, the span of
//!   its pictures, its program map table) and retyping its streams in place.

pub mod clip;
pub mod contract;
pub mod errors;
pub mod formats;
pub mod hdmv;
pub mod json;
pub mod m2ts;
pub mod nav;
pub mod playlist;
pub mod program;
pub mod py;
pub mod uops;
